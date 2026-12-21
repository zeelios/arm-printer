# arm-printer

<img src="docs/brand/hero.png" alt="arm-printer: cheap USB printers, any ARM computer, any app. Six printer languages: WT612 (tested), TSPL, ESC/POS, ZPL, EPL, CPCL." width="100%">

Makes cheap USB **label and receipt printers** print from any app on **ARM computers** their makers never wrote drivers
for: **Windows on ARM** (Snapdragon laptops), **Apple silicon Macs** and **ARM64 Linux**. No vendor code, no driver
signing, free.

On Windows it runs a small background program that shows up as a standard driverless printer. Windows prints to it
with its own built-in driver, and arm-printer turns each page into the printer's own language and sends it over USB.

| Printer language | Typical printers | Status |
|------------------|------------------|--------|
| WT612 | Xprinter / Noble TP732H (WeiTing heads) | **Tested** on a TP732H |
| TSPL | most Chinese label printers: Xprinter, HPRT, iDPRT, Munbyn… | Untested: please report |
| ESC/POS | almost every receipt printer | Untested: please report |
| ZPL / EPL | Zebra and compatible label printers | Untested: please report |
| CPCL | mobile label printers | Untested: please report |
| CAPT | Canon LBP2900, LBP3000 (A4 lasers) | LBP2900: **Tested** on Windows 11 on ARM (Snapdragon). LBP3000: experimental, untested: please report |

Most printers say which language they speak; arm-printer reads that and picks it. "Untested" means the output follows
the language's public manual (for CAPT: matches [captdriver](https://github.com/mounaiban/captdriver)'s output byte
for byte) and is checked automatically, but nobody has printed on that printer through arm-printer yet. On ARM Linux,
Canon LBP2900 owners can use captdriver itself.

**Does your printer work?** [Send a printer report](https://github.com/zeelios/arm-printer/issues/new?template=printer-report.yml):
it is how each printer moves from "untested" to "tested".

## Download

Free, from the [latest release](https://github.com/zeelios/arm-printer/releases/latest):

| System | File | Status |
|--------|------|--------|
| macOS 11+ (Apple silicon and Intel) | `arm-printer-macos-universal.pkg` | **Tested** on a TP732H (Apple silicon, macOS 27) |
| Ubuntu / Debian, ARM64 | `arm-printer-linux-arm64.deb` | Builds and installs; not yet tested with a printer |
| Ubuntu / Debian, x86-64 | `arm-printer-linux-amd64.deb` | Builds and installs; not yet tested with a printer |
| Windows 11 on ARM (Snapdragon) | `arm-printer-windows-arm64.exe` | **Tested** on a Canon LBP2900 (Snapdragon); not yet tested with a label or receipt printer |

`SHA256SUMS` lists the checksum of every file.

The macOS and Linux packages are the WT612 CUPS driver; the other printer languages come to them next.

## Install

### macOS

1. Open the `.pkg`. The package is not signed yet, so macOS blocks it the first time: open **System Settings →
   Privacy & Security** and click **Open Anyway**.
2. **System Settings → Printers & Scanners → Add Printer**, pick `USB Printer WT` and choose the driver
   **Xprinter TP732 WT612 (rastertowt612, native)**.

Uninstall: remove the printer, then
`sudo rm -r /Library/Printers/arm-printer "/Library/Printers/PPDs/Contents/Resources/Xprinter TP732 WT612.ppd.gz"`.

### Ubuntu / Debian

```sh
sudo apt install ./arm-printer-linux-arm64.deb      # or -amd64
sudo lpadmin -p TP732 -E -v "$(lpinfo -v | awk '/USB%20Printer%20WT/{print $2; exit}')" \
  -m "arm-printer/Xprinter TP732 WT612.ppd.gz" -o PageSize=A7
```

Or add the printer in your desktop's printer settings and pick the same driver. Uninstall: `sudo apt remove arm-printer`.

### Windows 11 on ARM (Snapdragon)

1. Plug the printer in and switch it on.
2. Double-click `arm-printer-windows-arm64.exe` and accept the administrator prompt. If SmartScreen warns, click
   **More info → Run anyway** (the file is not signed yet).
3. Print from any app to the printer **arm-printer**. Pick your label size (Canon: A4) and scale 100 %.

It starts with Windows from then on. Remove it with `arm-printer-windows-arm64.exe uninstall`. More from a terminal:

```bat
arm-printer-windows-arm64.exe list                    :: printers found and the language each speaks
arm-printer-windows-arm64.exe install --protocol tspl :: if your printer does not say (or says wrongly)
arm-printer-windows-arm64.exe install --dots 384      :: 58 mm receipt printers (80 mm is the default)
```

### From source (any system with CUPS)

```sh
# macOS: Xcode Command Line Tools.  Debian/Ubuntu: sudo apt install build-essential libcups2-dev
git clone https://github.com/zeelios/arm-printer.git && cd arm-printer
make && make test && sudo make install      # sudo make uninstall to remove
```

On a Mac, the release files are built locally, without Windows or a Linux machine:

```sh
make win-arm64      # the Windows on ARM exe, in build/win-arm64/ (needs zig)
make release        # all packages and SHA256SUMS, in dist/ (needs zig and Docker)
```

## Why this exists

We run a small online shop and print shipping labels on a TP732H. On a Windows PC it works. On an Apple silicon Mac,
nothing did:

* The printer looks like a standard TSPL label printer, so TSPL drivers install fine and then print **blank labels**.
  So do ESC/POS, EPL, ZPL and CPCL.
* The vendor's own macOS driver installs, converts every page, and then sends **zero bytes**: it only recognises
  printers by a USB product ID that this model does not have.
* Many vendor label drivers ship **Intel-only** print filters. macOS 27 no longer runs Intel filters through Rosetta,
  ARM64 Linux never could, and Windows on ARM (Snapdragon laptops) often cannot install them either.

The same wall stands in front of anyone with a cheap label printer and an ARM computer. So we worked out what the
printer actually wants (the vendor's "WT612" command set, see [docs/PROTOCOL.md](docs/PROTOCOL.md)), wrote a small
CUPS filter for it, and tuned it on the real printer until labels came out right.

## Printing on the TP732H

Print with **paper size A7** (74 × 105 mm, the default) and **scale 100 % / Actual size**. Options in the print dialog:

| Option | Default | Notes |
|--------|---------|-------|
| Heat Level of Black | **2** | Which of 7 heat levels black dots are printed at. Each level has its own pair of values in the heat table. Try the others if print is faint or too heavy. |
| Heat Table | Tuned | The 16 heat values sent with every page. *Tuned* gives every level full heat (100) and printed clearly darker in tests; *Windows driver* is the vendor's table; *None* leaves the printer's own, which prints faded. |
| Heat Time per Row | **900** | Darkest on a TP732H. Lower (650-850) prints lighter and faster. Values above ~1000 print *paler*, so they are not offered. |
| Density | 100 | The vendor's density setting (its Windows driver sends 69). Little visible effect on a TP732H. |
| Paper Type | Gap labels | Black mark and continuous are also available. |
| Turn Label 180 Degrees | On | The printer lays images down upside down; this turns them back. |

Other sizes from 1 × 1 in to 4 × 8 in are available, plus custom sizes up to the head width.

## Without installing: `tools/armprinter.py`

The same program runs from source on any system with Python 3 (`pip install pillow`, plus `pyusb` on macOS):

```sh
python3 tools/armprinter.py selftest           # checks every encoder; needs no printer
python3 tools/armprinter.py list               # USB printers and their languages
python3 tools/armprinter.py print label.png    # print an image now
python3 tools/armprinter.py serve              # the driverless printer on 127.0.0.1:8631
```

## Troubleshooting

* **Wrong or garbled output:** run `list`. If the language shown is wrong, reinstall with `--protocol`, and open an
  issue with the `list` output so the printer can be added to `tools/protocols.py`.
* **Windows logs:** `C:\ProgramData\arm-printer\bridge.log` (printing) and `C:\ProgramData\arm-printer\install.log`
  (install and uninstall). Attach them when you open an issue.
* **TP732H: labels feed but stay blank, or nothing moves:** the printer may be stuck on data it did not understand (another
  driver, a TSPL test, an `ESC @`). Switch it off, unplug the power for 30 seconds, switch it on, print again.
* **TP732H: faint or streaky print:** keep Heat Table on Tuned and Heat Time per Row at 900, then try the other Heat
  Levels of Black. `python3 tools/wt612.py --calibrate` prints 5 test labels with every level side by side (label 4
  is the default table). Clean the print head (cold) with isopropyl alcohol; label glue on the head causes white
  streaks. Large solid black areas always print a little grey on this printer.
* **Self-test page:** switch the printer off, hold FEED, switch it on. It shows the firmware, head width and USB ID.

## How it was worked out

By testing on the printer and reading what the vendor's drivers send, for interoperability. The protocol notes in
[docs/PROTOCOL.md](docs/PROTOCOL.md) are our own description; no vendor files are included. The CUPS filter layout
follows [rastertotspl](https://github.com/mike-marcacci/rastertotspl) by Mike Marcacci (Apache-2.0), a native driver
for TSPL printers that solved the same "Intel-only filter" problem for another label printer.

Canon CAPT support (`tools/capt.py`) is a Python port of [captdriver](https://github.com/mounaiban/captdriver) by
Alexey Galakhov, Alexei Gordeev, Vitaliy Tomin, Moses Chong and contributors, which built on reverse-engineering by
Nicolas Boichat and Benoit Bolsee. No Canon files are used.

Not affiliated with or endorsed by Xprinter, Noble, Shininger, WeiTing or Canon. Product names are trademarks of their
owners.

<img src="docs/brand/printers.png" alt="Speaks the printer languages used by Xprinter, Zebra, Epson, TSC, HPRT, Rongta, Gainscha, iDPRT, Munbyn and Bixolon. Not affiliated; tested so far on an Xprinter TP732H." width="100%">

## License

Apache License 2.0, see [LICENSE](LICENSE), except `tools/capt.py`, which is GPL-3.0-or-later like the captdriver
code it is ported from ([LICENSES/GPL-3.0.txt](LICENSES/GPL-3.0.txt)). The Windows `.exe` includes it, so the `.exe` as
a whole is distributed under GPL-3.0-or-later; its full source is this repository.
