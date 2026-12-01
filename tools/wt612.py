#!/usr/bin/env python3
"""
wt612.py - print to a WeiTing WT612 label printer (Xprinter TP732H, USB 1a86:c200) straight over USB, without CUPS.

For systems without a CUPS driver (Windows on ARM, quick tests on Linux or macOS) and for debugging the printer.
Same page format and defaults as src/rastertowt612.c; see docs/PROTOCOL.md.

  python3 tools/wt612.py --selftest                 check the encoder (no printer needed)
  python3 tools/wt612.py --test-print               print a border, three bars and a checkerboard
  python3 tools/wt612.py label.png                  print an image (needs Pillow), scaled to the label width
  python3 tools/wt612.py label.png --out page.bin   write the printer bytes to a file instead of sending them

On Windows it writes through the built-in USB printer driver (nothing to install). Elsewhere sending needs pyusb
and libusb (pip install pyusb).
Copyright 2026 Zeelios. SPDX-License-Identifier: Apache-2.0
"""
import argparse
import random
import struct
import sys
import time

HEAD_DOTS = 640                     # dots across the head
VID, PID = 0x1A86, 0xC200           # as reported by the TP732H
INTERFACE, EP_OUT = 1, 0x02         # the printer-class interface (interface 0 is an empty mass-storage device)
DOTS_PER_MM = 8                     # 203 dpi


def encode_row(black):
    """Run-length codes for one head row (a sequence of 0/1, 1 = black): 00/01 one dot, 80/81 n = n+1 dots."""
    out, cur, extra = bytearray(), black[0], 0
    for x in range(1, HEAD_DOTS + 1):
        if x < HEAD_DOTS and black[x] == cur and extra + 1 < 252:
            extra += 1
            continue
        out += bytes([0x81 if cur else 0x80, extra]) if extra else bytes([0x01 if cur else 0x00])
        if x < HEAD_DOTS:
            cur, extra = black[x], 0
    return bytes(out)


def decode_row(codes):
    dots, i = [], 0
    while i < len(codes):
        c = codes[i]
        if c in (0, 1):
            dots.append(c); i += 1
        else:
            dots += [c & 1] * (codes[i + 1] + 1); i += 2
    return dots


def page(rows, darkness=900, paper=0, flip=True):
    """One label: rows are lists of HEAD_DOTS 0/1 values, top row first."""
    if flip:  # the printer lays the image down turned 180 degrees
        rows = [list(reversed(r)) for r in reversed(rows)]
    out = b'\x00' * 1000                                   # clears whatever an unfinished job left behind
    out += b'@SMS' + struct.pack('>H', darkness) + b'\r\n' # print darkness: darker up to ~900 on a TP732H
    out += b'@S~~' + bytes([100])                          # vendor "darkness"; no visible effect on a TP732H
    out += b'@SGS\x08\r\n' + b'@STP\r\n'                   # black and white, no gray table
    out += b'@SPP' + bytes([paper])                        # 0 gap labels, 1 black mark, 2 continuous
    out += b'@<\xff\xff\r\n' + struct.pack('<H', len(rows))
    out += b''.join(b'#<' + encode_row(r) + b'#>' for r in rows)
    return out + b'@>\r\n'


def centred(rows_of_width):
    """Pads narrower rows (a 74 mm label is 592 dots) to the head width, centred."""
    out = []
    for r in rows_of_width:
        left = (HEAD_DOTS - len(r)) // 2
        out.append([0] * left + list(r[:HEAD_DOTS]) + [0] * (HEAD_DOTS - left - min(len(r), HEAD_DOTS)))
    return out


def test_pattern(width_mm=74, height_mm=60):
    w, h = width_mm * DOTS_PER_MM, height_mm * DOTS_PER_MM
    rows = []
    for y in range(h):
        r = [0] * w
        for x in range(w):
            border = x < 12 or x >= w - 12 or y < 12 or y >= h - 12
            bars = any(t <= y < t + 30 for t in (h // 5, 2 * h // 5, 3 * h // 5)) and 60 <= x < w - 60
            checker = 4 * h // 5 <= y < 4 * h // 5 + 48 and 60 <= x < w - 60 and (x // 16 + y // 16) % 2 == 0
            r[x] = 1 if (border or bars or checker) else 0
        rows.append(r)
    return centred(rows)


def image_rows(path, width_mm=74):
    try:
        from PIL import Image
    except ImportError:
        sys.exit('Printing an image needs Pillow: pip install pillow')
    img = Image.open(path).convert('L')
    w = width_mm * DOTS_PER_MM
    img = img.resize((w, round(img.height * w / img.width)))
    px = img.load()
    return centred([[1 if px[x, y] < 201 else 0 for x in range(w)] for y in range(img.height)])


def send(data):
    try:
        import usb.core, usb.util
    except ImportError:
        sys.exit('Sending needs pyusb and libusb: pip install pyusb')
    dev = usb.core.find(idVendor=VID, idProduct=PID)
    if dev is None:
        sys.exit(f'No printer {VID:04x}:{PID:04x} on USB')
    usb.util.claim_interface(dev, INTERFACE)
    sent, last = 0, time.time()
    try:
        while sent < len(data):  # small pieces, waiting while the printer's buffer is full
            try:
                n = dev.write(EP_OUT, data[sent:sent + 4096], timeout=2000)
                if n:
                    sent, last = sent + n, time.time()
            except usb.core.USBTimeoutError:
                pass
            if time.time() - last > 60:
                sys.exit(f'The printer stopped taking data at {sent} of {len(data)} bytes. Switch it off and on.')
    finally:
        usb.util.release_interface(dev, INTERFACE)
    print(f'Sent {sent} bytes')


def send_windows(data):
    """Writes straight to the printer through Windows' built-in usbprint driver: no print queue, driver or Zadig."""
    import ctypes, uuid
    from ctypes import wintypes as w
    setupapi = ctypes.WinDLL('setupapi', use_last_error=True)
    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p
    k32.CreateFileW.restype = ctypes.c_void_p
    guid = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID('28d78fad-5a12-11d1-ae5b-0000f803a8c2').bytes_le)  # USB printer

    class IFACE(ctypes.Structure):
        _fields_ = [('cbSize', w.DWORD), ('guid', ctypes.c_byte * 16), ('flags', w.DWORD), ('reserved', ctypes.c_size_t)]

    devs = ctypes.c_void_p(setupapi.SetupDiGetClassDevsW(guid, None, None, 0x12))  # DIGCF_PRESENT | DEVICEINTERFACE
    paths, i = [], 0
    while True:
        it = IFACE(); it.cbSize = ctypes.sizeof(it)
        if not setupapi.SetupDiEnumDeviceInterfaces(devs, None, guid, i, ctypes.byref(it)):
            break
        need = w.DWORD()
        setupapi.SetupDiGetDeviceInterfaceDetailW(devs, ctypes.byref(it), None, 0, ctypes.byref(need), None)
        buf = ctypes.create_string_buffer(need.value)
        ctypes.c_uint32.from_buffer(buf).value = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6  # detail cbSize
        if setupapi.SetupDiGetDeviceInterfaceDetailW(devs, ctypes.byref(it), buf, need, None, None):
            paths.append(ctypes.wstring_at(ctypes.addressof(buf) + 4))
        i += 1
    setupapi.SetupDiDestroyDeviceInfoList(devs)
    ours = [p for p in paths if f'vid_{VID:04x}&pid_{PID:04x}' in p.lower()]
    if not ours:
        sys.exit(f'No printer {VID:04x}:{PID:04x} on USB (USB printers seen: {len(paths)})')
    h = ctypes.c_void_p(k32.CreateFileW(ours[0], 0x40000000, 3, None, 3, 0, None))  # GENERIC_WRITE, OPEN_EXISTING
    if h.value in (None, ctypes.c_void_p(-1).value):
        sys.exit(f'Could not open the printer (error {ctypes.get_last_error()}). Is another program printing?')
    try:
        sent, n = 0, w.DWORD()
        while sent < len(data):
            chunk = data[sent:sent + 4096]
            if not k32.WriteFile(h, chunk, len(chunk), ctypes.byref(n), None):
                sys.exit(f'The printer stopped taking data at {sent} of {len(data)} bytes '
                         f'(error {ctypes.get_last_error()}). Switch it off and on.')
            sent += n.value
    finally:
        k32.CloseHandle(h)
    print(f'Sent {sent} bytes')


def selftest():
    blank = [0] * HEAD_DOTS
    assert encode_row(blank) == bytes.fromhex('80fb80fb8087'), 'all white'
    assert decode_row(encode_row([1] * HEAD_DOTS)) == [1] * HEAD_DOTS, 'all black'
    alt = [x & 1 for x in range(HEAD_DOTS)]
    assert len(encode_row(alt)) == HEAD_DOTS and decode_row(encode_row(alt)) == alt, 'alternating'
    rnd = random.Random(612)
    for _ in range(500):
        p = rnd.random()
        r = [1 if rnd.random() < p else 0 for _ in range(HEAD_DOTS)]
        assert decode_row(encode_row(r)) == r, 'random row'
    b = page(test_pattern())
    assert b.startswith(b'\x00' * 1000 + b'@SMS\x03\x84\r\n') and b.endswith(b'@>\r\n'), 'page framing'
    print('selftest ok')


def main():
    ap = argparse.ArgumentParser(description='Print to a WeiTing WT612 label printer over USB.')
    ap.add_argument('image', nargs='?', help='PNG/JPG to print (needs Pillow)')
    ap.add_argument('--test-print', action='store_true', help='print a test pattern')
    ap.add_argument('--selftest', action='store_true', help='check the encoder; needs no printer')
    ap.add_argument('--darkness', type=int, default=900, help='print darkness (default 900, the darkest on a TP732H)')
    ap.add_argument('--paper', type=int, default=0, choices=(0, 1, 2), help='0 gap labels, 1 black mark, 2 continuous')
    ap.add_argument('--no-flip', action='store_true', help='do not turn the image 180 degrees')
    ap.add_argument('--out', help='write the printer bytes to this file instead of sending them')
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    if not (a.image or a.test_print):
        ap.error('give an image, --test-print or --selftest')
    data = page(test_pattern() if a.test_print else image_rows(a.image), a.darkness, a.paper, not a.no_flip)
    if a.out:
        open(a.out, 'wb').write(data); print(f'Wrote {len(data)} bytes to {a.out}')
    elif sys.platform == 'win32':
        send_windows(data)
    else:
        send(data)


if __name__ == '__main__':
    main()
