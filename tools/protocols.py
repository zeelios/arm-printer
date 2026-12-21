"""
protocols.py - turns a 1-bit page into the bytes a printer understands, and picks the language a printer speaks.

A page is a list of rows, top row first; each row is a list of 0/1 values (1 = black) of the same width, at 203 dpi.
Only WT612 has been printed on real hardware (Xprinter TP732H). The others follow the vendors' public manuals and are
checked by golden-byte tests only, so they are marked untested until someone reports a print.

Copyright 2026 Zeelios. SPDX-License-Identifier: Apache-2.0
"""
import re

DOTS_PER_MM = 8  # 203 dpi

# Printers that do not say what they speak, or say it wrongly, by USB vendor:product
MODELS = {
    (0x1A86, 0xC200): {'protocol': 'wt612', 'name': 'Xprinter TP732H (WeiTing WT612)'},  # looks like TSPL, prints blank
}
# whole words a printer's IEEE 1284 device ID lists in its CMD: field -> our protocol, in order of preference.
# Whole words only: inkjets say ESCPL2 or ESCPR, which are not ESC/POS.
CMD_WORDS = [('WT612', 'wt612'), ('TSPL', 'tspl'), ('TSPL2', 'tspl'), ('ZPL', 'zpl'), ('ZPL2', 'zpl'),
             ('ZPLII', 'zpl'), ('EPL', 'epl'), ('EPL2', 'epl'), ('CPCL', 'cpcl'), ('ESC/POS', 'escpos'),
             ('ESCPOS', 'escpos')]
TESTED = {'wt612'}
CAPT_MODELS = ('LBP2900', 'LBP3000')  # capt.py (GPL-3.0); its job is a conversation, so it is not in ENCODERS
CAPT_USB = {(0x04A9, 0x2676): 'LBP2900', (0x04A9, 0x266A): 'LBP3000'}  # for when the device ID is empty or unreadable


def pack(row, black_bit=1):
    """Row of 0/1 to bytes, 8 dots per byte, first dot in the high bit, padded with white."""
    out = bytearray((len(row) + 7) // 8)
    if black_bit == 0:
        out = bytearray(b'\xff' * len(out))
    for x, b in enumerate(row):
        if b:
            out[x >> 3] ^= 0x80 >> (x & 7)
    return bytes(out)


def tspl(rows, gap_mm=2, darkness=8, **_):
    w, h = len(rows[0]), len(rows)
    data = b''.join(pack(r, 0) for r in rows)  # TSPL BITMAP: 0 prints black
    return (f'SIZE {w / DOTS_PER_MM:.1f} mm,{h / DOTS_PER_MM:.1f} mm\r\nGAP {gap_mm} mm,0 mm\r\n'
            f'DENSITY {darkness}\r\nDIRECTION 1\r\nCLS\r\nBITMAP 0,0,{(w + 7) // 8},{h},0,').encode() + data + \
        b'\r\nPRINT 1,1\r\n'


def escpos(rows, cut=True, band=255, **_):
    """ESC @, then GS v 0 raster in bands (some printers' buffers are small), feed and cut."""
    w = (len(rows[0]) + 7) // 8
    out = b'\x1b@'
    for y in range(0, len(rows), band):
        part = rows[y:y + band]
        out += b'\x1dv0\x00' + bytes([w & 255, w >> 8, len(part) & 255, len(part) >> 8])
        out += b''.join(pack(r) for r in part)
    out += b'\x1bd\x04'  # feed 4 lines past the cutter
    return out + (b'\x1dVB\x00' if cut else b'')


def zpl(rows, **_):
    w, h = len(rows[0]), len(rows)
    data = b''.join(pack(r) for r in rows)
    return (f'^XA^PW{w}^LL{h}^FO0,0^GFA,{len(data)},{len(data)},{(w + 7) // 8},{data.hex().upper()}^FS^XZ\r\n').encode()


def epl(rows, **_):
    w, h = len(rows[0]), len(rows)
    data = b''.join(pack(r, 0) for r in rows)  # EPL2 GW: 0 prints black
    return f'\r\nN\r\nq{w}\r\nQ{h},24\r\nGW0,0,{(w + 7) // 8},{h},'.encode() + data + b'\r\nP1\r\n'


def cpcl(rows, **_):
    w, h = len(rows[0]), len(rows)
    data = b''.join(pack(r) for r in rows)
    return (f'! 0 200 200 {h} 1\r\nEG {(w + 7) // 8} {h} 0 0 {data.hex().upper()}\r\nFORM\r\nPRINT\r\n').encode()


def wt612(rows, darkness=900, **_):
    import wt612 as w
    return w.page([[d * w.LEVEL for d in r] for r in w.centred(rows)], darkness)


ENCODERS = {'wt612': wt612, 'tspl': tspl, 'escpos': escpos, 'zpl': zpl, 'epl': epl, 'cpcl': cpcl}
LANGUAGES = sorted([*ENCODERS, 'capt'])


def capt_model(name):
    """The CAPT_MODELS name for its regional variants (LBP2900B, LBP2900+, LBP2900i, LBP3000...), else name as it is."""
    m = re.fullmatch(r'(LBP2900)[B+i]?|(LBP3000).*', name.strip(), re.I)
    return (m[1] or m[2]).upper() if m else name.strip()


def _id_fields(device_id):
    """(model, command set) from an IEEE 1284 device ID, '' for what it does not say."""
    fields = dict(f.split(':', 1) for f in device_id.split(';') if ':' in f)
    return ((fields.get('MDL') or fields.get('MODEL') or '').strip(),
            (fields.get('CMD') or fields.get('COMMAND SET') or '').strip().upper())


def model_name(vid=None, pid=None, device_id=''):
    """The model a printer says it is, by USB ID for Canon CAPT printers that do not say, or ''."""
    model, cmd = _id_fields(device_id)
    model = capt_model(model)
    if model not in CAPT_MODELS and not (model and cmd):
        model = CAPT_USB.get((vid, pid), model)
    return model


def detect(vid=None, pid=None, device_id=''):
    """Returns (protocol, how it was decided) or (None, reason)."""
    if (vid, pid) in MODELS:
        return MODELS[(vid, pid)]['protocol'], 'known model'
    model, cmd = model_name(vid, pid, device_id), _id_fields(device_id)[1]
    if model in CAPT_MODELS:  # Canon CAPT lasers: the model decides the job sequence
        return 'capt', f'Canon {model} (CAPT)'
    if 'CAPT' in {w.strip() for w in cmd.split(',')}:
        return None, f'Canon {model or "CAPT printer"} is not supported yet: please send a printer report'
    words = {w.strip() for w in cmd.split(',')}
    for word, proto in CMD_WORDS:
        if word in words:
            return proto, f'printer says CMD:{cmd}'
    return None, f'unknown command set {cmd!r}' if cmd else 'printer gave no command set'


def choose(found, usb_id=None, protocol=None):
    """Picks (printer, protocol) from usbio.printers(): never guesses a language for a printer that did not say it."""
    if not found:
        raise LookupError(f'No printer {"%04x:%04x" % usb_id if usb_id else "at all"} on USB (USB printers seen: 0)')
    if usb_id:
        found = [p for p in found if (p['vid'], p['pid']) == tuple(usb_id)]
        if not found:
            raise LookupError(f'No printer {usb_id[0]:04x}:{usb_id[1]:04x} on USB')
    known = [(p, detect(p['vid'], p['pid'], p['device_id'])[0]) for p in found]
    if protocol:  # the user named the language: only for the one printer they mean
        if len(found) > 1:
            raise LookupError(f'{len(found)} USB printers attached: add --usb to say which one speaks {protocol}')
        return found[0], protocol
    for p, proto in known:
        if proto:
            return p, proto
    p = found[0]
    raise LookupError(f'printer {p["vid"] or 0:04x}:{p["pid"] or 0:04x}: {detect(p["vid"], p["pid"], p["device_id"])[1]}; '
                      'use --protocol')


def selftest():
    page = [[1, 0, 0, 0, 0, 0, 0, 0, 1], [0] * 9]  # 9 dots wide: a black dot at each end of the first row
    assert pack(page[0]) == b'\x80\x80' and pack(page[0], 0) == b'\x7f\x7f' and pack(page[1], 0) == b'\xff\xff'
    assert tspl(page) == (b'SIZE 1.1 mm,0.2 mm\r\nGAP 2 mm,0 mm\r\nDENSITY 8\r\nDIRECTION 1\r\nCLS\r\n'
                          b'BITMAP 0,0,2,2,0,\x7f\x7f\xff\xff\r\nPRINT 1,1\r\n')
    assert escpos(page) == b'\x1b@\x1dv0\x00\x02\x00\x02\x00\x80\x80\x00\x00\x1bd\x04\x1dVB\x00'
    assert escpos([[1]] * 3, cut=False, band=2) == b'\x1b@\x1dv0\x00\x01\x00\x02\x00\x80\x80' \
                                                  b'\x1dv0\x00\x01\x00\x01\x00\x80\x1bd\x04'
    assert zpl(page) == b'^XA^PW9^LL2^FO0,0^GFA,4,4,2,80800000^FS^XZ\r\n'
    assert epl(page) == b'\r\nN\r\nq9\r\nQ2,24\r\nGW0,0,2,2,\x7f\x7f\xff\xff\r\nP1\r\n'
    assert cpcl(page) == b'! 0 200 200 2 1\r\nEG 2 2 0 0 80800000\r\nFORM\r\nPRINT\r\n'
    assert detect(0x1A86, 0xC200, 'CMD:TSPL;')[0] == 'wt612'
    assert detect(1, 2, 'MFG:Xprinter;CMD:TSPL,ZPL;MDL:XP-365B;')[0] == 'tspl'
    assert detect(1, 2, 'MANUFACTURER:EPSON;COMMAND SET:ESC/POS;')[0] == 'escpos'
    assert detect(1, 2, 'MFG:x;MDL:y;')[0] is None
    assert detect(1, 2, 'MFG:EPSON;CMD:ESCPL2,BDC,D4,ESCPR1;MDL:ET-2850;')[0] is None  # an inkjet, not ESC/POS
    assert detect(0x04A9, 1, 'MFG:Canon;CMD:CAPT;MDL:LBP2900;CLS:PRINTER;')[0] == 'capt'
    assert detect(0x04A9, 1, 'MFG:Canon;CMD:CAPT;MDL:LBP6000;')[0] is None
    for name, want in (('LBP2900', 'LBP2900'), ('LBP2900B', 'LBP2900'), ('LBP2900+', 'LBP2900'), ('LBP2900i', 'LBP2900'),
                       ('LBP3000', 'LBP3000'), ('LBP3000B', 'LBP3000'), ('LBP6000', 'LBP6000')):
        assert capt_model(name) == want, name
    assert detect(0x04A9, 1, 'MFG:Canon;CMD:CAPT;MDL:LBP2900B;') == ('capt', 'Canon LBP2900 (CAPT)')
    for silent in ('', 'MFG:Canon;CMD:;MDL:;', 'MFG:Canon;CMD:CAPT;'):  # no usable device ID: go by the USB ID
        assert detect(0x04A9, 0x2676, silent) == ('capt', 'Canon LBP2900 (CAPT)'), silent
        assert detect(0x04A9, 0x266A, silent) == ('capt', 'Canon LBP3000 (CAPT)'), silent
    assert detect(0x04A9, 0x1234, '')[0] is None
    office = {'vid': 0x04B8, 'pid': 1, 'device_id': 'MFG:EPSON;CMD:ESCPL2,ESCPR1;'}
    label = {'vid': 0x2D37, 'pid': 2, 'device_id': 'MFG:Xprinter;CMD:TSPL;'}
    assert choose([office, label]) == (label, 'tspl')
    assert choose([office, label], (0x2D37, 2), 'zpl') == (label, 'zpl')
    for bad in (([], None, None), ([office], None, None), ([office, label], None, 'tspl')):
        try:
            choose(*bad)
            raise AssertionError(f'choose{bad} should refuse')
        except LookupError:
            pass
    print('protocols selftest ok')


if __name__ == '__main__':
    selftest()
