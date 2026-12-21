"""
capt.py - Canon CAPT laser printers (LBP2900, LBP3000): Hi-SCoA page compression and the conversation the printer
needs during a job (it answers every command, and the host must keep asking for its status).

A Python port of captdriver (https://github.com/mounaiban/captdriver), whose LBP2900 code has printed on real printers.
Not yet printed through this port: say so in a printer report if it works or not.

Copyright (C) 2013 Alexey Galakhov <agalakhov@gmail.com>
Copyright (C) 2016 Alexei Gordeev <KP1533TM2@gmail.com>
Copyright (C) Vitaliy Tomin, Moses Chong and the captdriver contributors
Copyright 2026 Zeelios (Python port)

This file is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License
as published by the Free Software Foundation, either version 3 of the License, or (at your option) any later version.
It is distributed WITHOUT ANY WARRANTY; see LICENSES/GPL-3.0.txt. SPDX-License-Identifier: GPL-3.0-or-later
(this file only; the rest of arm-printer is Apache-2.0, and a program that includes this file is GPL-3.0-or-later)
"""
import struct
import time

from protocols import capt_model
from usbio import log

MODELS = {'LBP2900': 'works in captdriver', 'LBP3000': 'experimental in captdriver'}
DPI = 600
LINE_BYTES = 595       # A4 width in points, used as bytes per line (captdriver's PPD); the 600 dpi page is cut to it
BAND_LINES = 70
MARGIN = 14            # 5 mm in points
WAIT = 180             # seconds any one wait may take before the job is cancelled (captdriver waits forever)
REPLY_WAIT = 15

# commands
IDENT, START_0, JOB_BEGIN, GPIO, JOB_SETUP = 0xA1A1, 0xA3A2, 0xA2A0, 0xE1A2, 0xE1A1
CHKSTATUS, CHKXSTATUS = 0xE0A0, 0xA0A8
START_1, START_2, START_3, UPLOAD_2, LBP3000_SETUP_0 = 0xE0A3, 0xE0A2, 0xE0A4, 0xE0A5, 0xE0A6
SET_PARMS, PARM_PAGE, PARM_1, PARM_2, PARM_HISCOA = 0xD0A9, 0xD0A0, 0xD0A1, 0xD0A2, 0xD0A4
PRINT_DATA, PRINT_DATA_END, FIRE, JOB_END = 0xC0A0, 0xC0A4, 0xE0A7, 0xE0A9

MAGIC_0 = bytes([0x00, 0x00, 0x1E, 0x00, 0x00, 0x00, 0x00, 0x00])
MAGIC_2 = bytes([0xEE, 0xDB, 0xEA, 0xAD]) + bytes(12)
GPIO_INIT_3010 = bytes([0x13]) + bytes(15)  # what captdriver's LBP2900 job start sends
GPIO_INIT_2900 = bytes(12)                  # what its cancel sends

# status bits: (word, bit)
BUSY, UNINIT1, UNINIT2, BUFFERFULL, NOPAPER1 = (0, 7), (0, 5), (0, 4), (0, 2), (0, 1)
NOPAPER2, PROCESSING1, PRINTING = (1, 14), (1, 7), (1, 2)


class CaptError(Exception):
    pass


# ---- Hi-SCoA compression --------------------------------------------------------------------------------------------

class _Bits:
    """MSB-first bit writer; every finished byte is XORed with 0x43."""
    def __init__(self):
        self.out, self.acc, self.n, self.total = bytearray(), 0, 0, 0

    def push(self, bits, count):
        if count <= 0:
            return
        self.acc = (self.acc << count) | (bits & ((1 << count) - 1))
        self.n += count
        self.total += count
        while self.n >= 8:
            self.n -= 8
            self.out.append(((self.acc >> self.n) & 0xFF) ^ 0x43)
        self.acc &= (1 << self.n) - 1


def _match(b, pos, d, limit):
    """How many bytes from pos repeat the bytes d earlier, up to limit (the slices may overlap: input is read-only)."""
    if b[pos] != b[pos - d]:
        return 0
    if b[pos:limit] == b[pos - d:limit - d]:
        return limit - pos
    lo, hi = 1, limit - pos - 1
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if b[pos:pos + mid] == b[pos - d:pos - d + mid]:
            lo = mid
        else:
            hi = mid - 1
    return lo


def compress_band(band, line_bytes, last=False):
    """One band of 1-bit lines (1 = black, line_bytes each) -> Hi-SCoA, byte for byte as captdriver makes it."""
    b, size, w = bytes(band), len(band), _Bits()
    origin = [line_bytes + 0, 0, line_bytes - 7, 1, 0, 4]  # origins 0..5 with captdriver's default parameters
    stash = []  # the last 16 bytes written literally, most recent first
    pos = 0
    while pos < size:
        limit = min(size, pos + 512 + 127, (pos // line_bytes + 1) * line_bytes)
        best_len = best_cmd = 0
        for cmd in range(6):
            d = origin[cmd]
            if 0 < d <= pos:  # (a negative origin is a huge unsigned one in C: never matches)
                n = _match(b, pos, d, limit)
                if n > best_len:
                    best_cmd, best_len = cmd, n
        if best_len > 1:  # long repeat
            n = best_len
            if n > 127:
                val = n // 128
                nb = val.bit_length() - 1
                w.push(0xFC, 8); w.push(nb, 2); w.push(~val, nb)
                n %= 128
            w.push(0xFFFFFFFE, best_cmd + 1)
            if best_cmd == 2:
                w.push(0, 1)
            if n == 0:
                w.push(0x3F, 6)
            elif n == 1:
                w.push(0, 2)
            elif n == 2:
                w.push(3, 3)
            elif n == 3:
                w.push(2, 3)
            else:
                nb = n.bit_length() - 1
                w.push(0xFFFFFFFE, nb); w.push(~n, nb)
            if best_cmd == 2:
                origin[2], origin[0] = origin[0], origin[2]
            if best_cmd == 5:
                origin[5], origin[3] = origin[3], origin[5]
            pos += best_len
            continue
        byte = b[pos]
        if byte in stash:  # a recent byte again
            i = stash.index(byte)
            del stash[i]
            stash.insert(0, byte)
            w.push(0x20 | ((15 - i) & 0xF), 6)
        else:
            stash.insert(0, byte)
            del stash[16:]
            if byte == 0:
                w.push(0xFD, 8)
            else:
                w.push(0xD00 | byte, 12)
        pos += 1
    w.push(0xFE, 8)
    w.push(1 if last else 0, 2)
    w.push(0xFFFFFFFF, 32 - (w.total % 32))  # always pads, even when already aligned (as captdriver does)
    return bytes(w.out)


HISCOA_PARAMS = bytes([1, 4, 1, 1, 0, 0xF9, 0, 0])  # origins 3, 5, 0, 2 (-7), 4 (16-bit)

_BLACK = bytes(1 if i < 128 else 0 for i in range(256))


def pack_line(gray):
    """8-bit gray line (0 = black) -> 1-bit (1 = black), 8 dots a byte, first dot in the high bit."""
    # shortcut: plain threshold, photos print harsh; add dithering when someone prints photos on these
    z = gray.translate(_BLACK)
    z += bytes(-len(z) % 8)
    v = 0
    for k in range(8):
        v |= int.from_bytes(z[k::8], 'big') << (7 - k)  # each byte holds 0 or 1, so the shifts never carry
    return v.to_bytes(len(z) // 8, 'big')


def page_bands(width, height, rows, line_bytes=LINE_BYTES, band_lines=BAND_LINES):
    """A page of 8-bit gray rows -> compressed bands; the line is cut or padded to line_bytes, centred."""
    bpl = (width + 7) // 8
    cut = (bpl - line_bytes) // 2 if bpl > line_bytes else 0
    pad = bytes((line_bytes - bpl) // 2) if bpl < line_bytes else b''
    blank = bytes(line_bytes)
    out = []
    for y in range(0, height, band_lines):
        lines = []
        for r in rows[y:y + band_lines]:
            line = pad + pack_line(r)[cut:cut + line_bytes]
            lines.append(line + blank[len(line):])
        out.append(compress_band(b''.join(lines), line_bytes))
    return out


# ---- the conversation -----------------------------------------------------------------------------------------------

def frame(op, data=b''):
    return struct.pack('<HH', op, len(data) + 4) + data


def _bcd(lo, hi):
    d = [hi >> 4, hi & 15, lo >> 4, lo & 15]
    return None if max(d) > 9 else d[0] * 1000 + d[1] * 100 + d[2] * 10 + d[3]


class Job:
    """Talks to one printer over a link with send(bytes) and recv(timeout) -> bytes (b'' when nothing came)."""

    def __init__(self, link, model='LBP2900', sleep=time.sleep, clock=time.localtime):
        self.link, self.model, self.sleep, self.clock = link, model, sleep, clock
        self.buf, self.job = b'', 0
        self.st = [0] * 7
        self.pages = dict(decoding=0, printing=0, out=0, completed=0, received=0)

    # -- commands
    def send(self, op, data=b''):
        self.link.send(frame(op, data))

    def ask(self, op, data=b''):
        """Sends a command and reads its reply (the printer locks up if a reply is left unread)."""
        self.send(op, data)
        end = time.monotonic() + REPLY_WAIT
        while True:
            if len(self.buf) >= 6:
                got = struct.unpack('<H', self.buf[:2])[0]
                if got != op:
                    bad, self.buf = self.buf, b''  # so cancel() does not read these bytes as its own reply
                    raise CaptError(f'bad reply from printer: expected {op:04X}, got {len(bad)} bytes: {bad[:64].hex()}')
                sizes = {struct.unpack('<H', self.buf[2:4])[0], _bcd(self.buf[2], self.buf[3])} - {None}
                if len(self.buf) in sizes:
                    reply, self.buf = self.buf[4:], b''
                    return reply
                if len(self.buf) > max(sizes):
                    bad, self.buf = self.buf, b''
                    raise CaptError(f'bad reply length from printer: got {len(bad)} bytes: {bad[:64].hex()}')
            if time.monotonic() > end:
                self.buf = b''
                raise CaptError('no reply from printer')
            chunk = self.link.recv(max(0.1, end - time.monotonic()))  # one long read: a cancelled one can lose the reply
            if chunk:
                self.buf += chunk
            else:
                self.sleep(0.001)

    def drain(self, limit=16):
        """Throws away replies an earlier failed job left unread, so they are not taken for the next reply."""
        self.buf, total = b'', 0
        for _ in range(limit):
            chunk = self.link.recv(0.15)
            if not chunk:
                break
            total += len(chunk)
        if total > 0:
            log(f'CAPT: drained {total} stale byte(s) from USB')

    # -- status
    def _decode(self, s):
        """Fields the reply does not reach keep their last value."""
        def word(i):
            return struct.unpack('<H', s[i:i + 2])[0] if len(s) >= i + 2 else None
        for k, i in ((0, 0), (1, 8), (2, 10), (3, 12), (4, 24), (5, 30), (6, 38)):
            if word(i) is not None:
                self.st[k] = word(i)
        for k, i in (('decoding', 14), ('printing', 16), ('out', 18), ('completed', 20), ('received', 34)):
            if word(i) is not None:
                self.pages[k] = word(i)

    def flag(self, f):
        return bool(self.st[f[0]] & (1 << f[1]))

    def status(self):
        """Always the long status, as Canon's driver does: some LBP2900s never flag in the short one that it changed."""
        self._decode(self.ask(CHKXSTATUS))

    def wait_until(self, ok, what):
        end = time.monotonic() + WAIT
        while True:
            self.status()
            if ok():
                return
            if time.monotonic() > end:
                raise CaptError(f'printer still not {what} after {WAIT} s')
            self.sleep(0.1)

    def wait_ready(self):
        self.wait_until(lambda: not self.flag(BUSY), 'ready')

    def job_setup(self, fg, page):
        t = self.clock()
        head = bytes([0, 0, 0, 0, page & 255, page >> 8, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, fg, 1,
                      self.job & 255, self.job >> 8, 0xC4, 0xFF, 0x88, 0xFF])
        head += struct.pack('<H', t.tm_year - 1900) + bytes([t.tm_mon - 1, t.tm_mday, t.tm_hour, t.tm_min, t.tm_sec, 1])
        self.ask(JOB_SETUP, head + bytes(40))

    # -- job
    def begin(self):
        log(f'CAPT: connecting to {self.model} (IDENT)')
        self.drain()
        try:
            ident_reply = self.ask(IDENT)
        except CaptError as e:
            log(f'CAPT: IDENT failed: {e}; trying once more')
            self.drain()
            ident_reply = self.ask(IDENT)
        log(f'CAPT: IDENT reply ({len(ident_reply)} bytes): {ident_reply[:32].hex()}')
        self.sleep(1)
        self.st, self.pages = [0] * 7, dict.fromkeys(self.pages, 0)
        self.status()
        self.ask(START_0)
        r = self.ask(JOB_BEGIN, MAGIC_0)
        self.job = struct.unpack('<H', r[2:4])[0] if len(r) >= 4 else 0
        log(f'CAPT: printer answered, setting up job {self.job}')
        if self.model == 'LBP3000':
            self.job_setup(1, 0)
            self.ask(LBP3000_SETUP_0, b'\0\0')
        else:
            self.ask(GPIO, GPIO_INIT_3010)
            self.wait_ready()
            self.job_setup(1, 0)
        self.wait_ready()

    def page(self, bands, width, height):
        self.status()
        if self.flag(UNINIT1) or self.flag(UNINIT2):
            self.ask(START_1); self.ask(START_2); self.ask(START_3)
            self.wait_ready()
            self.ask(UPLOAD_2, MAGIC_2)
            self.wait_ready()
        self.wait_until(lambda: not self.flag(BUFFERFULL), 'taking data')
        parms = bytes([0x00, 0x00, 0x30, 0x2A, 0x02, 0x00, 0x00, 0x00,     # 0x02: A4
                       0x00, 0x1C, 0x1C, 0x1C, 0x00, 0x11, 0x04, 0x00,     # plain paper, 600 dpi
                       0x01, 0x01, 0x02, 0x00, 0x00, 0x00])                 # image refinement on, toner save off
        parms += struct.pack('<HHHHHH', MARGIN, MARGIN, LINE_BYTES, height, width, height)
        parms += bytes([0x00, 0x00, 0x01, 0x00, 0x00, 0x00])                # fuser mode 1 (plain paper)
        log(f'CAPT: sending page {width} x {height}: {len(bands)} bands, {sum(map(len, bands))} bytes')
        inner = frame(PARM_PAGE, parms) + frame(PARM_HISCOA, HISCOA_PARAMS) + frame(PARM_1) + frame(PARM_2)
        self.link.send(struct.pack('<HH', SET_PARMS, 4 + len(inner)) + inner)  # no reply to this one
        sent = 0
        for band in bands:
            for i in range(0, len(band), 0xFF00):
                sent += 1
                if sent % 16 == 0:
                    self.wait_ready()
                self.send(PRINT_DATA, band[i:i + 0xFF00])
        self.send(PRINT_DATA_END)
        end = time.monotonic() + WAIT
        while True:
            self.sleep(0.1)
            self.status()
            if self.pages['received'] == self.pages['decoding']:
                break
            if time.monotonic() > end:
                raise CaptError('printer did not take the page')
        log(f'CAPT: printer has page {self.pages["decoding"]}, printing it')
        self.job_setup(2, self.pages['decoding'])
        self.wait_ready()
        self.ask(FIRE, struct.pack('<H', self.pages['decoding']))
        self.wait_ready()
        self.job_setup(6, self.pages['decoding'])
        end = time.monotonic() + WAIT
        while True:
            self.status()
            if self.pages['out'] == self.pages['decoding']:
                log(f'CAPT: page {self.pages["out"]} came out')
                return
            if time.monotonic() > end:
                raise CaptError('page did not come out')
            if self.flag(NOPAPER2) or self.flag(NOPAPER1):
                if self.flag(PRINTING) or self.flag(PROCESSING1):
                    continue  # still printing the page: ask again straight away (as captdriver does)
                raise CaptError('out of paper: load paper and print again')
            self.sleep(0.1)

    def end(self):
        self.wait_until(lambda: self.pages['completed'] == self.pages['decoding'], 'finished')
        self.job_setup(4, self.pages['completed'])
        self.ask(JOB_END, struct.pack('<H', self.job))
        log(f'CAPT: job {self.job} finished')

    def cancel(self):
        self.drain()
        self.status()
        self.ask(GPIO, GPIO_INIT_2900)
        self.job_setup(4, self.pages['completed'])
        self.ask(JOB_END, struct.pack('<H', self.job))


def print_pages(link, pages, model='LBP2900', **kw):
    """pages: (width, height, rows of 8-bit gray) at 600 dpi, A4. Returns how many bytes of page data were sent."""
    model = capt_model(model)
    if model not in MODELS:
        raise CaptError(f'Canon {model} is not supported yet; please send a printer report')
    for width, height, _ in pages:
        if not 4800 <= width <= 5100:
            raise CaptError(f'page is {width} dots wide; Canon CAPT needs A4 at 600 dpi (about 4960)')
    j = Job(link, model, **kw)
    log(f'CAPT: compressing {len(pages)} page(s)')
    compressed = [page_bands(*p) for p in pages]  # before talking to the printer, as captdriver does
    try:
        j.begin()
        for bands, (width, height, _) in zip(compressed, pages):
            j.page(bands, width, height)
        j.end()
    except BaseException as e:
        log(f'CAPT: failed: {e!r}; status {[f"{w:04x}" for w in j.st]}, pages {j.pages}; cancelling the job')
        try:
            j.cancel()
        except Exception as e2:
            log(f'CAPT: cancelling failed too: {e2!r}')
        raise
    return sum(len(b) for bands in compressed for b in bands)


class FakePrinter:
    """Answers like an idle LBP2900 that prints every page it gets; for tests and --spool (no USB)."""

    def __init__(self):
        self.sent, self.replies, self.inbox, self.pages, self.fired = bytearray(), bytearray(), bytearray(), 0, 0

    def send(self, data):
        self.sent += data
        self.inbox += data
        while len(self.inbox) >= 4:
            op, n = struct.unpack('<HH', self.inbox[:4])
            if len(self.inbox) < n:
                return
            body, self.inbox = bytes(self.inbox[4:n]), self.inbox[n:]
            if op == PRINT_DATA_END:
                self.pages += 1
            if op == FIRE:
                self.fired = self.pages
            if op in (PRINT_DATA, PRINT_DATA_END, SET_PARMS):
                continue  # these get no reply
            if op in (CHKSTATUS, CHKXSTATUS):
                body = self.status_reply()
            elif op == JOB_BEGIN:
                body = b'\0\0\x07\x00\0\0\0\0'  # job 7
            self.replies += frame(op, body or b'\0\0')  # real replies are at least 6 bytes

    def status_reply(self, word0=0):
        s = bytearray(40)
        struct.pack_into('<HHHHH', s, 0, word0, 0, 0, 0, 0)
        struct.pack_into('<HHHH', s, 14, self.pages, self.fired, self.fired, self.fired)
        struct.pack_into('<H', s, 34, self.pages)
        return bytes(s)

    def recv(self, timeout):
        out, self.replies = bytes(self.replies), bytearray()
        return out


def test_bands():
    import random
    rnd = random.Random(2900)
    return {'blank': bytes(595 * 3), 'black': b'\xff' * (595 * 2),
            'noise': bytes(rnd.choice([0, 0, 0, 0xff, 0x0f, rnd.randrange(256)]) for _ in range(595 * 6)),
            'runs': bytes(700) + b'\x55' * 900 + bytes(1375) + (b'\xaa' * 594 + b'\x01') * 3,
            'short': bytes(range(256)) * 2 + bytes(83)}


def selftest():
    # Hi-SCoA: these hashes come from captdriver's own C compressor (src/hiscoa-compress.c) on the same bands
    import hashlib
    bands = test_bands()
    for name, band in bands.items():
        got = hashlib.sha256(compress_band(band, 595)).hexdigest()[:16]
        assert got == GOLDEN[name], (name, got)
    assert pack_line(bytes([0, 255, 255, 255, 255, 255, 255, 255, 0])) == b'\x80\x80'
    # a 1-page job against the fake printer: every command framed, every reply read, data before the end
    fake = FakePrinter()
    page = (4960, 140, [bytes([255]) * 4960] * 139 + [bytes(4960)])
    print_pages(fake, [page], 'LBP2900B', sleep=lambda s: None)
    ops, i, s = [], 0, bytes(fake.sent)
    while i < len(s):
        op, n = struct.unpack('<HH', s[i:i + 4])
        ops.append(op)
        i += 4 if op == SET_PARMS else n
    assert ops[:3] == [IDENT, CHKXSTATUS, START_0] and ops[-1] == JOB_END, [hex(o) for o in ops[:5]]
    assert ops.index(SET_PARMS) < ops.index(PRINT_DATA) < ops.index(PRINT_DATA_END) < ops.index(FIRE)
    assert GPIO in ops and LBP3000_SETUP_0 not in ops  # LBP2900B took the LBP2900 sequence
    assert CHKSTATUS not in ops
    # 50 bytes left over from a failed job: drained before the first IDENT, so it is sent once and the job prints
    stale = FakePrinter()
    stale.replies += b'\x31\x2a' + bytes(48)
    print_pages(stale, [page], sleep=lambda s: None)
    assert stale.sent.count(frame(IDENT)) == 1 and stale.fired == 1 and not stale.replies
    j = Job(fake)
    j.status()
    assert set(j.pages.values()) == {1}, j.pages  # every page counter comes with the long status
    try:
        print_pages(FakePrinter(), [page], 'LBP6000')
        raise AssertionError('an unsupported model must be refused')
    except CaptError:
        pass
    print('capt selftest ok')


GOLDEN = {'blank': '908babd2fcca30d5', 'black': 'afade3a8891a6ec0', 'noise': '5e0ce0f2b9e34c94',
          'runs': '3ba04859c618b938', 'short': '73c6bc2bd6ac4666'}  # from captdriver's C compressor

if __name__ == '__main__':
    selftest()
