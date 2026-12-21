"""
ipp_server.py - makes a USB printer look like a driverless IPP Everywhere printer on 127.0.0.1, so the computer
prints to it from any app with its built-in driver (Windows: "Microsoft IPP Class Driver"). Each job arrives as PWG
raster (8-bit gray, 203 dpi); this turns it into the printer's own language (protocols.py) and writes it over USB.

Copyright 2026 Zeelios. SPDX-License-Identifier: Apache-2.0
"""
import http.server
import os
import socketserver
import struct
import threading
import time
import traceback

PORT = 8631
URI = f'ipp://127.0.0.1:{PORT}/ipp/print'
DPI = 203
MODEL = 'arm-printer'
ESCPOS_DOTS = 576  # 80 mm receipt printers; 58 mm ones (384 dots) need --dots 384
# label sizes: PWG media name, width and length in hundredths of mm (the head is 80 mm wide; wider labels are centred)
MEDIA = [('iso_a7_74x105mm', 7400, 10500), ('na_index-4x6_4x6in', 10160, 15240), ('oe_4x2-label_4x2in', 10160, 5080),
         ('oe_4x3-label_4x3in', 10160, 7620), ('oe_4x4-label_4x4in', 10160, 10160), ('oe_3x2-label_3x2in', 7620, 5080),
         ('oe_2x1-label_2x1in', 5080, 2540), ('om_100x150mm_100x150mm', 10000, 15000),
         ('om_80x50mm_80x50mm', 8000, 5000), ('om_60x40mm_60x40mm', 6000, 4000), ('om_50x30mm_50x30mm', 5000, 3000),
         ('om_40x30mm_40x30mm', 4000, 3000)]
# what Windows is told the printer is: label printers, or an A4 office laser (Canon CAPT)
LABEL = {'dpi': DPI, 'media': MEDIA, 'margin': 0, 'type': 'labels', 'max': (4096, 32768)}
OFFICE = {'dpi': 600, 'media': [('iso_a4_210x297mm', 21000, 29700)], 'margin': 500, 'type': 'stationery',
          'max': (5100, 8500)}

# IPP value tags
INT, BOOL, ENUM, RES, RANGE, BEGCOL, ENDCOL, MEMBER = 0x21, 0x22, 0x23, 0x32, 0x33, 0x34, 0x37, 0x4A
TEXT, NAME, KEYWORD, URI_T, CHARSET, LANG, MIME = 0x41, 0x42, 0x44, 0x45, 0x47, 0x48, 0x49
OPS = {0x02: 'Print-Job', 0x04: 'Validate-Job', 0x05: 'Create-Job', 0x06: 'Send-Document', 0x08: 'Cancel-Job',
       0x09: 'Get-Job-Attributes', 0x0A: 'Get-Jobs', 0x0B: 'Get-Printer-Attributes'}
START = time.time()


def log(*a):
    print(time.strftime('%H:%M:%S'), *a, flush=True)


# ---- IPP encoding -------------------------------------------------------------------------------------------------

def _val(tag, v):
    if tag in (INT, ENUM):
        return struct.pack('>i', v)
    if tag == BOOL:
        return bytes([1 if v else 0])
    if tag == RES:
        return struct.pack('>iib', v, v, 3)  # dots per inch
    if tag == RANGE:
        return struct.pack('>ii', *v)
    return v.encode() if isinstance(v, str) else v


def attr(tag, name, *values):
    out = b''
    for i, v in enumerate(values):
        n = name.encode() if i == 0 else b''
        if tag == BEGCOL:  # v is a list of (tag, member name, value) triples
            out += bytes([BEGCOL]) + struct.pack('>H', len(n)) + n + b'\0\0'
            for mt, mn, mv in v:
                out += bytes([MEMBER]) + b'\0\0' + struct.pack('>H', len(mn)) + mn.encode()
                out += attr(mt, '', *mv) if isinstance(mv, tuple) else attr(mt, '', mv)
            out += bytes([ENDCOL]) + b'\0\0\0\0'
        else:
            b = _val(tag, v)
            out += bytes([tag]) + struct.pack('>H', len(n)) + n + struct.pack('>H', len(b)) + b
    return out


def parse(body):
    """Returns (version, operation, request id, {name: [values]}, document data)."""
    ver, op, rid = struct.unpack('>HHI', body[:8])
    attrs, i, name, depth = {}, 8, None, 0
    while i < len(body):
        tag = body[i]; i += 1
        if tag == 0x03:  # end of attributes
            break
        if tag < 0x10:  # group delimiter
            continue
        nl = struct.unpack('>H', body[i:i + 2])[0]; i += 2
        n = body[i:i + nl].decode(errors='replace'); i += nl
        vl = struct.unpack('>H', body[i:i + 2])[0]; i += 2
        v = body[i:i + vl]; i += vl
        if tag == BEGCOL:
            depth += 1
        elif tag == ENDCOL:
            depth -= 1
        if depth or tag in (ENDCOL, MEMBER):  # collection contents are not needed
            continue
        if nl:
            name = n
            attrs[name] = []
        attrs[name].append(struct.unpack('>i', v)[0] if tag in (INT, ENUM) and vl == 4 else
                           v.decode(errors='replace') if 0x40 <= tag <= 0x5F else v)
    return ver, op, rid, attrs, body[i:]


# ---- printer and job state ----------------------------------------------------------------------------------------

def media_col(name, w, h, margin=0, kind='labels'):
    return [(BEGCOL, 'media-size', [(INT, 'x-dimension', w), (INT, 'y-dimension', h)]),
            (KEYWORD, 'media-size-name', name),
            (INT, 'media-bottom-margin', margin), (INT, 'media-left-margin', margin),
            (INT, 'media-right-margin', margin), (INT, 'media-top-margin', margin),
            (KEYWORD, 'media-source', 'main'), (KEYWORD, 'media-type', kind)]


def printer_attrs(state, prof=LABEL):
    dpi, media, col = prof['dpi'], prof['media'], [(*m, prof['margin'], prof['type']) for m in prof['media']]
    p = attr(URI_T, 'printer-uri-supported', URI) + attr(KEYWORD, 'uri-security-supported', 'none')
    p += attr(KEYWORD, 'uri-authentication-supported', 'none')
    p += attr(NAME, 'printer-name', MODEL) + attr(TEXT, 'printer-info', MODEL)
    p += attr(TEXT, 'printer-make-and-model', MODEL) + attr(TEXT, 'printer-location', 'USB')
    p += attr(TEXT, 'printer-device-id', f'MFG:Zeelios;MDL:{MODEL};CMD:PWGRaster;CLS:PRINTER;')
    p += attr(URI_T, 'printer-uuid', 'urn:uuid:7a1d3f52-6c1e-4f0b-9b61-0de612000001')
    p += attr(URI_T, 'printer-more-info', 'https://github.com/zeelios/arm-printer')
    p += attr(ENUM, 'printer-state', state) + attr(KEYWORD, 'printer-state-reasons', 'none')
    p += attr(BOOL, 'printer-is-accepting-jobs', True) + attr(INT, 'queued-job-count', 0)
    p += attr(INT, 'printer-up-time', int(time.time() - START) + 1)
    p += attr(KEYWORD, 'ipp-versions-supported', '1.1', '2.0') + attr(ENUM, 'operations-supported', *OPS)
    p += attr(CHARSET, 'charset-configured', 'utf-8') + attr(CHARSET, 'charset-supported', 'utf-8')
    p += attr(LANG, 'natural-language-configured', 'en') + attr(LANG, 'generated-natural-language-supported', 'en')
    p += attr(MIME, 'document-format-default', 'image/pwg-raster')
    p += attr(MIME, 'document-format-supported', 'image/pwg-raster')
    p += attr(KEYWORD, 'compression-supported', 'none') + attr(KEYWORD, 'pdl-override-supported', 'attempted')
    p += attr(BOOL, 'multiple-document-jobs-supported', False) + attr(BOOL, 'color-supported', False)
    p += attr(KEYWORD, 'pwg-raster-document-type-supported', 'sgray_8')
    p += attr(RES, 'pwg-raster-document-resolution-supported', dpi) + attr(KEYWORD, 'pwg-raster-document-sheet-back', 'normal')
    p += attr(RES, 'printer-resolution-default', dpi) + attr(RES, 'printer-resolution-supported', dpi)
    p += attr(KEYWORD, 'print-color-mode-default', 'monochrome') + attr(KEYWORD, 'print-color-mode-supported', 'monochrome')
    p += attr(ENUM, 'print-quality-default', 4) + attr(ENUM, 'print-quality-supported', 4)
    p += attr(KEYWORD, 'sides-default', 'one-sided') + attr(KEYWORD, 'sides-supported', 'one-sided')
    p += attr(INT, 'copies-default', 1) + attr(RANGE, 'copies-supported', (1, 1))
    p += attr(ENUM, 'orientation-requested-default', 3) + attr(ENUM, 'orientation-requested-supported', 3, 4)
    p += attr(ENUM, 'finishings-default', 3) + attr(ENUM, 'finishings-supported', 3)
    p += attr(KEYWORD, 'output-bin-default', 'face-up') + attr(KEYWORD, 'output-bin-supported', 'face-up')
    p += attr(KEYWORD, 'media-default', media[0][0]) + attr(KEYWORD, 'media-supported', *[m[0] for m in media])
    p += attr(KEYWORD, 'media-ready', media[0][0])
    p += attr(KEYWORD, 'media-source-supported', 'main') + attr(KEYWORD, 'media-type-supported', prof['type'])
    for n in ('bottom', 'left', 'right', 'top'):
        p += attr(INT, f'media-{n}-margin-supported', prof['margin'])
    p += attr(BEGCOL, 'media-col-default', media_col(*col[0]))
    p += attr(BEGCOL, 'media-col-ready', media_col(*col[0]))
    p += attr(BEGCOL, 'media-col-database', *[media_col(*m) for m in col])
    p += attr(KEYWORD, 'media-col-supported', 'media-size', 'media-bottom-margin', 'media-left-margin',
              'media-right-margin', 'media-top-margin', 'media-source', 'media-type')
    p += attr(KEYWORD, 'job-creation-attributes-supported', 'copies', 'media', 'media-col', 'orientation-requested',
              'print-color-mode', 'print-quality', 'printer-resolution', 'sides')
    p += attr(KEYWORD, 'which-jobs-supported', 'completed', 'not-completed')
    return p


def split(encoded):
    """Splits encoded attributes into {name: bytes}, keeping additional values and collections with their attribute."""
    out, i, name, depth, start = {}, 0, None, 0, 0
    while i < len(encoded):
        tag = encoded[i]
        nl = struct.unpack('>H', encoded[i + 1:i + 3])[0]
        vl = struct.unpack('>H', encoded[i + 3 + nl:i + 5 + nl])[0]
        if nl and depth == 0 and tag not in (ENDCOL, MEMBER):
            if name:
                out[name] = encoded[start:i]
            name, start = encoded[i + 3:i + 3 + nl].decode(), i
        depth += (tag == BEGCOL) - (tag == ENDCOL)
        i += 5 + nl + vl
    if name:
        out[name] = encoded[start:]
    return out


def filtered(encoded, requested):
    """Only the requested attributes; 'all' (the default) leaves out media-col-database, which must be asked for."""
    attrs, want = split(encoded), set(requested or ['all'])
    if want & {'all', 'printer-description', 'job-template'}:
        want |= set(attrs) - {'media-col-database'}
    return b''.join(v for k, v in attrs.items() if k in want)


class Jobs:
    def __init__(self):
        self.lock, self.next_id, self.jobs = threading.Lock(), 1, {}

    def new(self, name):
        with self.lock:
            jid, self.next_id = self.next_id, self.next_id + 1
            self.jobs[jid] = {'state': 3, 'name': name, 'reason': 'none', 'created': int(time.time())}
            return jid

    def attrs(self, jid):
        j = self.jobs[jid]
        return (attr(INT, 'job-id', jid) + attr(URI_T, 'job-uri', f'{URI}/{jid}') +
                attr(URI_T, 'job-printer-uri', URI) + attr(NAME, 'job-name', j['name']) +
                attr(ENUM, 'job-state', j['state']) + attr(KEYWORD, 'job-state-reasons', j['reason']) +
                attr(INT, 'time-at-creation', j['created']))


# ---- PWG raster -> WT612 --------------------------------------------------------------------------------------------

def raster_info(doc):
    """Size and resolution of the first page, for the log (readable even when the job is then refused)."""
    if doc[:4] != b'RaS2' or len(doc) < 1800:
        return f'not PWG raster: {len(doc)} bytes, starts {doc[:4]!r}'
    (w, h), (xdpi, ydpi) = struct.unpack('>II', doc[376:384]), struct.unpack('>II', doc[280:288])
    return f'{w} x {h} dots at {xdpi} x {ydpi} dpi'


def pwg_pages(data, max_size=LABEL['max']):
    """Yields (width, height, rows) per page of an 8-bit gray PWG raster stream; rows are bytes, 0 = black."""
    if data[:4] != b'RaS2':
        raise ValueError(f'not PWG raster (starts {data[:4]!r})')
    i = 4
    while i + 1796 <= len(data):
        h = data[i:i + 1796]; i += 1796
        width, height = struct.unpack('>II', h[372:380])
        bpp, bpl = struct.unpack('>I', h[388:392])[0], struct.unpack('>I', h[392:396])[0]
        if bpp != 8:
            raise ValueError(f'{bpp} bits per pixel; only 8-bit gray is supported')
        if not (0 < width <= max_size[0] and 0 < height <= max_size[1] and bpl == width):  # no posters
            raise ValueError(f'page {width} x {height} ({bpl} bytes a line) is too big for this printer')
        rows = []
        while len(rows) < height:
            repeat = data[i] + 1; i += 1
            line = bytearray()
            while len(line) < bpl:
                c = data[i]; i += 1
                if c == 128:  # rest of the line is white
                    line += b'\xff' * (bpl - len(line))
                elif c > 128:  # 257 - c literal pixels
                    n = 257 - c
                    line += data[i:i + n]; i += n
                else:  # next pixel repeated c + 1 times
                    line += data[i:i + 1] * (c + 1); i += 1
            rows += [bytes(line[:bpl])] * repeat
        yield width, height, rows[:height]


def job_bytes(doc, protocol, dots=ESCPOS_DOTS):
    import protocols
    out, pages = b'', []
    for width, height, rows in pwg_pages(doc):
        black = [[1 if px < 201 else 0 for px in r] for r in rows]  # same threshold as wt612.image_rows
        if protocol == 'escpos':  # a receipt is as long as its content: drop trailing white, fit the head
            while len(black) > 1 and not any(black[-1]):
                black.pop()
            if width > dots:  # shortcut: nearest-neighbour shrink; dithering would keep thin lines better
                black = [[r[x * width // dots] for x in range(dots)] for r in black]
        out += protocols.ENCODERS[protocol](black)
        pages.append((width, height, rows))
    return out, pages


# ---- HTTP ----------------------------------------------------------------------------------------------------------

class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'  # also answers "Expect: 100-continue"

    def log_message(self, fmt, *args):
        pass

    def body(self):
        if 'chunked' in self.headers.get('Transfer-Encoding', '').lower():
            out = bytearray()
            while True:
                size = int(self.rfile.readline().split(b';')[0].strip() or b'0', 16)
                if size == 0:
                    while self.rfile.readline() not in (b'\r\n', b'\n', b''):
                        pass
                    return bytes(out)
                out += self.rfile.read(size)
                self.rfile.readline()
        return self.rfile.read(int(self.headers.get('Content-Length', 0)))

    def fail(self, code):
        self.send_response(code)
        self.send_header('Content-Length', '0'); self.send_header('Connection', 'close')
        self.end_headers()
        self.close_connection = True

    def do_GET(self):
        msg = f'{MODEL}: IPP printer at {URI}\n'.encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/plain'); self.send_header('Content-Length', str(len(msg)))
        self.end_headers(); self.wfile.write(msg)

    def do_POST(self):
        # Only IPP clients on this computer: a web page can POST text/plain to 127.0.0.1 without asking, and DNS
        # rebinding can make one look local, so require the IPP content type and a local Host header.
        host = self.headers.get('Host', '').lower()
        if self.headers.get('Content-Type', '').split(';')[0].strip() != 'application/ipp' or \
                host not in (f'127.0.0.1:{PORT}', f'localhost:{PORT}', f'[::1]:{PORT}'):
            return self.fail(403)
        try:
            ver, op, rid, attrs, doc = parse(self.body())
        except (struct.error, IndexError, ValueError):
            return self.fail(400)
        status, groups = self.server.ipp(op, attrs, doc)
        head = struct.pack('>HHI', ver if ver in (0x0101, 0x0200) else 0x0200, status, rid)
        head += b'\x01' + attr(CHARSET, 'attributes-charset', 'utf-8') + attr(LANG, 'attributes-natural-language', 'en')
        out = head + b''.join(bytes([t]) + g for t, g in groups) + b'\x03'
        self.send_response(200)
        self.send_header('Content-Type', 'application/ipp'); self.send_header('Content-Length', str(len(out)))
        self.end_headers(); self.wfile.write(out)


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, spool=None, protocol=None, usb_id=None, dots=ESCPOS_DOTS):
        super().__init__(('127.0.0.1', PORT), Handler)  # local only: nothing on the network can print or probe
        self.spool, self.jobs, self.print_lock = spool, Jobs(), threading.Lock()
        self.protocol, self.usb_id, self.dots = protocol, usb_id, dots
        self.prof = OFFICE if protocol == 'capt' else LABEL if protocol else None  # None: from the printer, once seen

    def profile(self):
        """Label or A4 office: from --protocol, else from the first printer seen (never re-read during a job)."""
        if self.prof is None and not self.spool and not self.print_lock.locked():
            try:
                self.prof = OFFICE if self.target()[1] == 'capt' else LABEL
            except (Exception, SystemExit):
                return LABEL  # no printer yet: ask again next time
        return self.prof or LABEL

    def target(self):
        """The USB printer to use now and the language it speaks (looked up per job: printers come and go)."""
        import protocols, usbio
        if self.spool:
            return None, self.protocol or 'wt612'
        return protocols.choose(usbio.printers(), self.usb_id, self.protocol)

    def ipp(self, op, attrs, doc):
        name = OPS.get(op, hex(op))
        log(name, {k: v for k, v in attrs.items() if k not in ('attributes-charset', 'attributes-natural-language')},
            f'{len(doc)} bytes' if doc else '')
        if op == 0x0B:
            return 0, [(0x04, filtered(printer_attrs(4 if self.print_lock.locked() else 3, self.profile()),
                                      attrs.get('requested-attributes')))]
        if op == 0x04:
            return 0, []
        if op in (0x02, 0x05):
            jid = self.jobs.new((attrs.get('job-name') or ['label'])[0])
            if op == 0x02:
                self.start(jid, doc)
            return 0, [(0x02, self.jobs.attrs(jid))]
        jid = (attrs.get('job-id') or [0])[0]
        if op == 0x06:
            if jid not in self.jobs.jobs:
                return 0x0406, []  # client-error-not-found
            self.start(jid, doc)
            return 0, [(0x02, self.jobs.attrs(jid))]
        if op == 0x09:
            return (0, [(0x02, self.jobs.attrs(jid))]) if jid in self.jobs.jobs else (0x0406, [])
        if op == 0x0A:
            return 0, [(0x02, self.jobs.attrs(j)) for j in sorted(self.jobs.jobs)[-20:]]
        if op == 0x08:
            if jid in self.jobs.jobs and self.jobs.jobs[jid]['state'] < 7:
                self.jobs.jobs[jid].update(state=7, reason='job-canceled-by-user')
            return 0, []
        return 0x0501, []  # server-error-operation-not-supported

    def start(self, jid, doc):
        """Label jobs print before the reply (a second at most); a laser page takes longer, so it runs alongside."""
        if self.profile() is OFFICE:
            self.jobs.jobs[jid].update(state=5, reason='job-printing')
            threading.Thread(target=self.run, args=(jid, doc), daemon=True).start()
        else:
            self.run(jid, doc)

    def run(self, jid, doc):
        job = self.jobs.jobs[jid]
        job.update(state=5, reason='job-printing')
        try:
            log(f'job {jid}: {raster_info(doc)}')
            with self.print_lock:
                printer, proto = self.target()
                log(f'job {jid}: to {describe(printer) if printer else "the spool folder"}, as {proto}')
                if proto == 'capt':
                    data, pages, sent = capt_job(printer, doc, self.spool)
                else:
                    data, pages = job_bytes(doc, proto, self.dots)
                    sent = len(data)
                if self.spool:
                    save_spool(self.spool, jid, doc, data, pages)
                elif proto != 'capt':
                    import usbio
                    usbio.write(printer, data)
            job.update(state=9, reason='job-completed-successfully')
            log(f'job {jid}: {len(pages)} page(s), {sent} bytes of {proto}')
        except BaseException as e:  # SystemExit from the USB code included: keep serving
            job.update(state=8, reason='aborted-by-system')
            log(f'job {jid} failed: {e}\n{traceback.format_exc()}')


def capt_job(printer, doc, spool=None):
    """Canon CAPT: a conversation with the printer, not a byte stream. With spool, a fake printer answers instead
    and the bytes it was sent are kept for the spool folder."""
    import capt
    pages = list(pwg_pages(doc, OFFICE['max']))
    if spool:
        link = capt.FakePrinter()
        capt.print_pages(link, pages, 'LBP2900')
        return bytes(link.sent), pages, len(link.sent)
    import protocols, usbio
    model = protocols.model_name(printer['vid'], printer['pid'], printer['device_id']) or 'LBP2900'
    with usbio.open_link(printer) as link:
        return b'', pages, capt.print_pages(link, pages, model)


def save_spool(d, jid, doc, data, pages):
    os.makedirs(d, exist_ok=True)
    open(os.path.join(d, f'job{jid}.pwg'), 'wb').write(doc)
    open(os.path.join(d, f'job{jid}.bin'), 'wb').write(data)
    try:
        from PIL import Image
        for n, (w, h, rows) in enumerate(pages, 1):
            Image.frombytes('L', (w, h), b''.join(rows)).save(os.path.join(d, f'job{jid}-page{n}.png'))
    except ImportError:
        pass


def describe(p):
    import protocols
    ids = p['vid'], p['pid'], p['device_id']
    proto, why = protocols.detect(*ids)
    return (f'{p["vid"] or 0:04x}:{p["pid"] or 0:04x} {protocols.model_name(*ids) or "(no model name)"}, '
            f'protocol {proto or "unknown"} [{why}]')


def log_printers(srv):
    """What is attached and what Windows is told the printer is, for bridge.log."""
    import usbio
    try:
        found = usbio.printers()
        log(f'USB printers attached: {len(found)}')
        for p in found:
            log(f'  {describe(p)}')
    except (Exception, SystemExit) as e:  # only information: keep serving
        log(f'could not list the USB printers: {e}')
    log('advertising', 'Canon CAPT: A4 at 600 dpi' if srv.profile() is OFFICE else f'label printer: {DPI} dpi')


def serve(spool=None, protocol=None, usb_id=None, dots=ESCPOS_DOTS):
    srv = Server(spool, protocol, usb_id, dots)
    log(f'{MODEL}: listening on {URI}' + (f', spooling to {spool}' if spool else ''))
    log_printers(srv)
    srv.serve_forever()


def selftest():
    """PWG decode on a hand-built 2-page stream, and IPP request parsing."""
    def page(w, h, lines):
        hdr = bytearray(1796)
        hdr[276:284] = struct.pack('>II', DPI, DPI)
        hdr[372:380] = struct.pack('>II', w, h)
        hdr[384:396] = struct.pack('>III', 8, 8, w)  # bits per color, per pixel, bytes per line
        return bytes(hdr) + lines
    # page 1, 4x3: row "black, white x3" repeated twice, then a literal row; page 2, 2x1: "clear to end of line"
    p1 = bytes([1, 0, 0x00, 2, 0xFF]) + bytes([0, 257 - 4, 1, 2, 3, 4])  # 253: four literal pixels
    p2 = bytes([0, 128])
    pages = list(pwg_pages(b'RaS2' + page(4, 3, p1) + page(2, 1, p2)))
    assert pages[0] == (4, 3, [b'\x00\xff\xff\xff'] * 2 + [b'\x01\x02\x03\x04']), pages[0]
    assert pages[1] == (2, 1, [b'\xff\xff']), pages[1]
    assert raster_info(b'RaS2' + page(4, 3, p1)) == '4 x 3 dots at 203 x 203 dpi'
    assert raster_info(b'%PDF').startswith('not PWG raster')
    try:
        list(pwg_pages(b'RaS2' + page(100000, 100000, b'')))
        raise AssertionError('a huge page must be refused')
    except ValueError:
        pass
    req = struct.pack('>HHI', 0x0200, 0x02, 7) + b'\x01' + attr(CHARSET, 'attributes-charset', 'utf-8')
    req += attr(NAME, 'job-name', 'x') + b'\x02' + attr(BEGCOL, 'media-col', [(INT, 'a', 1)])
    req += attr(INT, 'copies', 2) + b'\x03' + b'RaS2'
    ver, op, rid, a, doc = parse(req)
    assert (ver, op, rid, doc) == (0x0200, 2, 7, b'RaS2') and a['job-name'] == ['x'] and a['copies'] == [2], a
    full = printer_attrs(3)
    assert b''.join(split(full).values()) == full and len(split(full)) > 50
    assert b'media-col-database' not in filtered(full, None) and b'media-col-database' in filtered(full, ['media-col-database'])
    assert set(split(filtered(full, ['media-default', 'copies-default']))) == {'media-default', 'copies-default'}
    print('ipp selftest ok')
