# The WeiTing WT612 label protocol

What a WeiTing WT612 printer board (sold as the Xprinter / Noble **TP732H**, and probably its siblings) accepts over
USB, as worked out for this driver. It is written from the bytes the vendor's Windows driver produces and from test
prints on a real TP732H. No vendor code is included in this repository.

## What does **not** work

These printers look like ordinary TSPL label printers, and that is the trap:

| Sent                                   | Result on a TP732H                                       |
|----------------------------------------|----------------------------------------------------------|
| TSPL drawing (`SIZE`, `TEXT`, `BAR`, `BITMAP`, `PRINT`) | Feeds a blank label. Only `SELFTEST` is obeyed.     |
| ESC/POS text and `GS v 0` raster        | Blank, or nothing.                                       |
| EPL, ZPL, CPCL                          | Blank.                                                   |
| `ESC @` (ESC/POS reset)                 | Leaves the printer ignoring everything until it is switched off. Do not send it. |

## A page

All numbers are bytes in hex unless written as text. Commands are sent in this order for every label:

| Bytes                         | Meaning |
|-------------------------------|---------|
| `00` × 1000                   | Clears anything an earlier, unfinished job left in the printer. |
| `@SMS` hH hL `0D 0A`          | "Speed" in the vendor's driver, big-endian; it behaves like time per row. On a TP732H the print gets darker up to about **900** and **paler again above ~1000** (1200 to 2500 came out lighter). The vendor's Windows driver sends 725 for 640-dot heads. |
| `@S~~` d                      | The vendor's "density", 0-100; its driver sends 69. No visible effect seen on a TP732H. No line ending. |
| `@SGS` n `0D 0A`              | The highest dot level the rows use. The vendor's driver sends `02` for black and white (black is level 1; level 2 is meant for long black runs) and up to `08` for gray. This driver sends `08` and prints black at level 2 (1 to 7 can be chosen; level 4 printed blank on a TP732H). |
| `@STP` 16 bytes `0D 0A`       | Heat table, 8 + 8 values. The vendor's driver always sends `5A 0A 14 14 14 14 14 14` `5A 64 50 50 50 50 50 50`. The printer also accepts none, but then prints faded. By the look of it value k of each half belongs to dot level k. This driver sends `5A 05 0A 14 28 3C 50 64` `5A 64 64 64 64 64 64 64` (second half 100 at every level), the table that printed best of the 5 calibration labels (`tools/wt612.py --calibrate`, label 4, 3 Dec 2026). What the first half does is not known. |
| `@SPP` t                      | Paper: `00` gap labels, `01` black mark, `02` continuous. No line ending. |
| `@<` `FF FF` `0D 0A` rL rH     | Page start, then the number of rows, little-endian. |
| `#<` … `#>`                   | One row (see below), repeated for every row. |
| `@>` `0D 0A`                  | Page end: the printer prints and feeds to the next label. |

## A row

Every row covers the whole head: **640 dots** on a TP732H (the self-test page shows `Machine: 0640`). A 74 mm label is
592 dots wide, so it is centred with 24 blank dots on each side. Between `#<` and `#>` the dots are run-length coded,
left to right:

| Code       | Dots |
|------------|------|
| level      | 1 dot at that level: `00` white, `01` and up printed |
| `80`+level, n | n+1 dots at that level (this driver keeps n ≤ 251; the vendor's goes to 255) |

An all-white row is `80 FB 80 FB 80 87` (252 + 252 + 136 = 640).

## Orientation

The printer lays the image down **turned 180°** from the order it is sent in: a drawn `7` comes out as an `L`. The driver
sends the rows last-first and each row right-to-left so the label leaves the printer upright.

## Practical notes

* **Large black areas print grey and streaky.** A dark-background label (about 70 % black) came out grey with vertical
  streaks while the same label on white was crisp. Keep solid black to small shapes.
* **The printer can stop taking data** while it prints. Send in pieces and wait (the CUPS USB backend does this).
* **USB:** vendor `1a86`, product `c200`, product string `USB Printer WT`, no serial number. Interface 0 is an empty
  mass-storage device; print data goes to **interface 1, endpoint `0x02`**.
* The vendor's macOS driver identifies a USB printer by its serial number and a product-ID table that does not include
  `c200`, so on this printer it converts every page and then sends **nothing** (the job "completes" with 0 bytes).
* In the vendor's Windows package, product ID `0xC200` is listed as **TP732H**, paired with its 640-dot driver.
