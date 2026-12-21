#!/usr/bin/env python3
"""
wt612.py - print to a WeiTing WT612 label printer (Xprinter TP732H, USB 1a86:c200) straight over USB, without CUPS.

For systems without a CUPS driver (Windows on ARM, quick tests on Linux or macOS) and for debugging the printer.
Same page format and defaults as src/rastertowt612.c; see docs/PROTOCOL.md.

  python3 tools/wt612.py --selftest                 check the encoder (no printer needed)
  python3 tools/wt612.py --test-print               print a border, three bars and a checkerboard
  python3 tools/wt612.py label.png                  print an image (needs Pillow), scaled to the label width
  python3 tools/wt612.py label.png --out page.bin   write the printer bytes to a file instead of sending them
  python3 tools/wt612.py --calibrate --out cal      the 5 darkness test labels, as cal1.bin .. cal5.bin

Sending uses usbio.py: on Windows the built-in USB printer driver, on Linux /dev/usb/lp*, elsewhere pyusb + libusb.
For printing from any app, and for other printers, use armprinter.py.
Copyright 2026 Zeelios. SPDX-License-Identifier: Apache-2.0
"""
import argparse
import random
import struct
import sys

HEAD_DOTS = 640                     # dots across the head
VID, PID = 0x1A86, 0xC200           # as reported by the TP732H
DOTS_PER_MM = 8                     # 203 dpi


def encode_row(black):
    """Run-length codes for one head row. Each dot is a heat level (0 = white): a single dot is the level itself,
    a run is 80+level, n for n+1 dots."""
    out, cur, extra = bytearray(), black[0], 0
    for x in range(1, HEAD_DOTS + 1):
        if x < HEAD_DOTS and black[x] == cur and extra + 1 < 252:
            extra += 1
            continue
        out += bytes([0x80 | cur, extra]) if extra else bytes([cur])
        if x < HEAD_DOTS:
            cur, extra = black[x], 0
    return bytes(out)


def decode_row(codes):
    dots, i = [], 0
    while i < len(codes):
        c = codes[i]
        if c < 0x80:
            dots.append(c); i += 1
        else:
            dots += [c & 0x7F] * (codes[i + 1] + 1); i += 2
    return dots


# The heat table the vendor's Windows driver sends with every page: 8 + 8 values, by the look of it one pair per level
VENDOR_TABLE = bytes([90, 10, 20, 20, 20, 20, 20, 20, 90, 100, 80, 80, 80, 80, 80, 80])
# What printed best on a TP732H (calibration label 4, 3 Dec 2026): the second value 100 at every level
TUNED_TABLE = bytes([90, 5, 10, 20, 40, 60, 80, 100, 90] + [100] * 7)
LEVEL = 2                           # dot level black is printed at (4 printed blank on a TP732H, 9 Dec 2026)


def page(rows, darkness=900, paper=0, flip=True, density=100, levels=8, table=TUNED_TABLE):
    """One label: rows are lists of HEAD_DOTS dot levels (0 = white, 1 and up = heat level), top row first.
    The vendor's Windows driver sends darkness 725, density 69, levels 2 and VENDOR_TABLE, and prints black as 1."""
    assert len(table) in (0, 16) and b'\r\n' not in table, 'heat table: 16 bytes with no CR LF inside'
    if flip:  # the printer lays the image down turned 180 degrees
        rows = [list(reversed(r)) for r in reversed(rows)]
    out = b'\x00' * 1000                                   # clears whatever an unfinished job left behind
    out += b'@SMS' + struct.pack('>H', darkness) + b'\r\n' # print darkness: darker up to ~900 on a TP732H
    out += b'@S~~' + bytes([density])                      # vendor "density", 0-100
    out += b'@SGS' + bytes([levels]) + b'\r\n'             # highest dot level the rows may use
    out += b'@STP' + table + b'\r\n'                       # heat table (empty: the printer keeps its own)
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


FONT = {  # 5 x 7 dots, one number per row: enough to print the strip codes on the calibration labels
    '0': (14, 17, 19, 21, 25, 17, 14), '1': (4, 12, 4, 4, 4, 4, 14), '2': (14, 17, 1, 2, 4, 8, 31),
    '3': (31, 2, 4, 2, 1, 17, 14), '4': (2, 6, 10, 18, 31, 2, 2), '5': (31, 16, 30, 1, 1, 17, 14),
    '6': (6, 8, 16, 30, 17, 17, 14), '7': (31, 1, 2, 4, 8, 8, 8), '8': (14, 17, 17, 14, 17, 17, 14),
    '9': (14, 17, 17, 15, 1, 2, 12), 'L': (16, 16, 16, 16, 16, 16, 31), '-': (0, 0, 0, 31, 0, 0, 0),
}
# One label each: (darkness, density, levels, heat table, dot level of each strip). Only what the vendor's driver
# sends is varied, within the range it uses, except the last table, which goes up to 127 to look for more heat.
CALIBRATION = [
    (900, 100, 8, b'', range(1, 8)),            # 1: strip 1-L1 is what this driver printed until now
    (900, 100, 8, VENDOR_TABLE, range(1, 8)),   # 2: the same with the vendor's heat table
    (725, 69, 2, VENDOR_TABLE, (1, 2)),         # 3: byte for byte the vendor's Windows defaults
    (900, 100, 8, TUNED_TABLE, range(1, 8)),    # 4: first half varies; printed best, now the default
    (900, 100, 8, bytes([90] + [10] * 7 + [90, 40, 60, 80, 100, 110, 120, 127]), range(1, 8)),   # 5: second half
]


def text(rows, x, y, s, scale, v):
    for i, ch in enumerate(s):
        for gy, bits in enumerate(FONT[ch]):
            for gx in (g for g in range(5) if bits >> (4 - g) & 1):
                for r in rows[y + gy * scale:y + (gy + 1) * scale]:
                    r[x + (i * 6 + gx) * scale:x + (i * 6 + gx + 1) * scale] = [v] * scale


def strip(rows, y, code, v):
    """One 60-row test strip at dot level v: its code, print in three sizes, fine lines, a checker, a solid block."""
    text(rows, 8, y + 12, code, 5, v)
    text(rows, 144, y + 4, '0123456789', 3, v)
    text(rows, 144, y + 34, '0123456789', 2, v)
    text(rows, 272, y + 38, '0123456789', 1, v)
    for dy, r in enumerate(rows[y:y + 60]):
        r[336:366] = [v * (x % 2) for x in range(30)]            # upright lines one dot wide, like a fine barcode
        r[372:404] = [v * (x % 4 < 2) for x in range(32)]        # two dots wide
        r[410:440] = [v * (dy % 2)] * 30                         # lines across, one dot high
        r[446:476] = [v * ((x + dy) % 2) for x in range(30)]     # every other dot
        r[484:584] = [v] * 100                                   # solid


def calibration():
    """The test labels as [printer bytes]. Every strip is marked label-Llevel (2-L5: label 2, dot level 5)."""
    out = []
    for n, (darkness, density, levels, table, strips) in enumerate(CALIBRATION, 1):
        rows = [[0] * 592 for _ in range(16 + 68 * len(strips))]  # 2 mm clear of the label's edge
        for i, v in enumerate(strips):
            strip(rows, 16 + 68 * i, f'{n}-L{v}', v)
        out.append(page(centred(rows), darkness, density=density, levels=levels, table=table))
    return out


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
    import usbio
    print(f'Sent {usbio.write(usbio.find(VID, PID), data)} bytes')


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
    gray = [x % 8 for x in range(HEAD_DOTS)]
    assert decode_row(encode_row(gray)) == gray and encode_row([7] * HEAD_DOTS)[:2] == b'\x87\xfb', 'dot levels'
    b = page(test_pattern())
    assert b.startswith(b'\x00' * 1000 + b'@SMS\x03\x84\r\n@S~~\x64@SGS\x08\r\n@STP' + TUNED_TABLE +
                        b'\r\n@SPP\x00@<\xff\xff\r\n') \
        and b.endswith(b'@>\r\n'), 'page framing'
    cal = calibration()
    assert len(cal) == 5 and cal[2][1000:].startswith(b'@SMS\x02\xd5\r\n@S~~\x45@SGS\x02\r\n@STP' + VENDOR_TABLE +
                                                       b'\r\n@SPP\x00@<\xff\xff\r\n\x98\x00#<'), 'vendor defaults'
    for label, (_, _, levels, _, strips) in zip(cal, CALIBRATION):  # every strip's level is in the data, none above
        used = {c & 0x7F for row in label.split(b'#<')[1:] for c in _codes(row.split(b'#>')[0])}
        assert used == {0, *strips} and max(strips) <= levels, 'calibration levels'
    print('selftest ok')


def _codes(row):
    """The level codes of one coded row, without the run lengths."""
    i = 0
    while i < len(row):
        yield row[i]
        i += 2 if row[i] & 0x80 else 1


def main():
    ap = argparse.ArgumentParser(description='Print to a WeiTing WT612 label printer over USB.')
    ap.add_argument('image', nargs='?', help='PNG/JPG to print (needs Pillow)')
    ap.add_argument('--test-print', action='store_true', help='print a test pattern')
    ap.add_argument('--selftest', action='store_true', help='check the encoder; needs no printer')
    ap.add_argument('--calibrate', action='store_true',
                    help='the 5 darkness test labels; with --out NAME writes NAME1.bin .. NAME5.bin')
    ap.add_argument('--darkness', type=int, default=900,
                    help='@SMS, "speed" to the vendor: time per row, so higher is slower and darker up to about 900 '
                         '(default 900; Windows driver 725)')
    ap.add_argument('--density', type=int, default=100, help='@S~~, vendor density 0-100 (default 100; Windows 69)')
    ap.add_argument('--levels', type=int, default=8,
                    help='@SGS, the highest dot level the page may use (default 8; Windows 2 for black and white)')
    ap.add_argument('--level', type=int, default=LEVEL,
                    help=f'dot level black is printed at, 1 to --levels (default {LEVEL})')
    ap.add_argument('--table', default='tuned',
                    help='@STP heat table: "tuned" (default), "vendor", "none" or 16 numbers with commas')
    ap.add_argument('--paper', type=int, default=0, choices=(0, 1, 2), help='0 gap labels, 1 black mark, 2 continuous')
    ap.add_argument('--no-flip', action='store_true', help='do not turn the image 180 degrees')
    ap.add_argument('--out', help='write the printer bytes to this file instead of sending them')
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    if a.calibrate:
        for n, data in enumerate(calibration(), 1):
            if a.out:
                open(f'{a.out}{n}.bin', 'wb').write(data)
            else:
                send(data)
        return
    if not (a.image or a.test_print):
        ap.error('give an image, --test-print, --calibrate or --selftest')
    named = {'tuned': TUNED_TABLE, 'vendor': VENDOR_TABLE, 'none': b''}
    table = named[a.table] if a.table in named else bytes(int(v) for v in a.table.split(','))
    rows = [[d * a.level for d in r] for r in (test_pattern() if a.test_print else image_rows(a.image))]
    data = page(rows, a.darkness, a.paper, not a.no_flip, a.density, a.levels, table)
    if a.out:
        open(a.out, 'wb').write(data); print(f'Wrote {len(data)} bytes to {a.out}')
    else:
        send(data)


if __name__ == '__main__':
    main()
