# arm-printer

A native driver for **WeiTing WT612 thermal label printers** (sold as the **Xprinter / Noble TP732H**) on computers
the vendor never built a working driver for: **Apple silicon Macs**, **ARM64 Linux** machines such as the NVIDIA DGX
Spark, and anything else that can run CUPS. It is plain C against CUPS, with no vendor code.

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

## What works

| Platform | Status |
|----------|--------|
| macOS, Apple silicon (macOS 27) | **Tested** with a TP732H: prints from any app, including the browser print dialog. |
| macOS, Intel | Builds (universal binary). Not tested on hardware. |
| Linux ARM64 (NVIDIA DGX Spark, Raspberry Pi, Ampere…) | Builds and passes the tests on aarch64 Debian; a page converts correctly. Not yet tested with a printer: reports welcome. |
| Linux x86-64 | Should build the same way. Untested. |
| Windows on ARM (Snapdragon) | No CUPS there. Use [`tools/wt612.py`](tools/wt612.py) to print images straight over USB. Experimental. |

Printers: tested on a **TP732H** (USB `1a86:c200`, self-test shows `WT612…`, `Machine: 0640`). Other WeiTing/Noble
models with a 640-dot head and the same firmware family will probably work; models with other head widths need
`HEAD_DOTS` changed in `src/rastertowt612.c`.

## Install

Requirements: a C compiler and CUPS development files (macOS: Xcode Command Line Tools; Debian/Ubuntu:
`sudo apt install build-essential libcups2-dev`).

```sh
git clone https://github.com/zeelios/arm-printer.git
cd arm-printer
make && make test
sudo make install
```

Then add the printer:

* **macOS:** System Settings → Printers & Scanners → Add Printer, pick the USB printer (`USB Printer WT`) and choose
  **Xprinter TP732 WT612 (rastertowt612, native)** as the driver. Or from Terminal:

  ```sh
  sudo lpadmin -p TP732 -E -v "$(lpinfo -v | awk '/USB%20Printer%20WT/{print $2; exit}')" \
    -P "/Library/Printers/PPDs/Contents/Resources/Xprinter TP732 WT612.ppd.gz" -o PageSize=A7
  ```

* **Linux:** `sudo lpadmin -p TP732 -E -v "$(lpinfo -v | awk '/USB%20Printer%20WT/{print $2; exit}')" -m "arm-printer/Xprinter TP732 WT612.ppd.gz" -o PageSize=A7`
  (or add it in your desktop's printer settings and pick the same driver).

Uninstall with `sudo make uninstall`, then remove the printer.

## Printing

Print with **paper size A7** (74 × 105 mm, the default) and **scale 100 % / Actual size**. Options in the print dialog:

| Option | Default | Notes |
|--------|---------|-------|
| Print Darkness | **900** | Darkest on a TP732H. Lower (650-850) prints lighter and faster. Values above ~1000 print *paler*, so they are not offered. |
| Paper Type | Gap labels | Black mark and continuous are also available. |
| Turn Label 180 Degrees | On | The printer lays images down upside down; this turns them back. |

Other sizes from 1 × 1 in to 4 × 8 in are available, plus custom sizes up to the head width.

## Windows on ARM and quick tests: `tools/wt612.py`

```sh
pip install pyusb pillow
python3 tools/wt612.py --selftest          # checks the encoder, needs no printer
python3 tools/wt612.py --test-print        # border, bars and a checkerboard
python3 tools/wt612.py label.png           # any image, scaled to the label width
```

On Windows, bind the printer to the WinUSB driver with [Zadig](https://zadig.akeo.ie/) first so libusb can reach it
(this replaces the Windows printer driver for that USB device).

## Troubleshooting

* **Labels feed but stay blank, or nothing moves:** the printer may be stuck on data it did not understand (another
  driver, a TSPL test, an `ESC @`). Switch it off, unplug the power for 30 seconds, switch it on, print again.
* **Faint or streaky print:** raise Print Darkness to 900, and clean the print head (cold) with isopropyl alcohol;
  label glue on the head causes white streaks. Large solid black areas always print a little grey on this printer.
* **Self-test page:** switch the printer off, hold FEED, switch it on. It shows the firmware, head width and USB ID.

## How it was worked out

By testing on the printer and reading what the vendor's drivers send, for interoperability. The protocol notes in
[docs/PROTOCOL.md](docs/PROTOCOL.md) are our own description; no vendor files are included. The CUPS filter layout
follows [rastertotspl](https://github.com/mike-marcacci/rastertotspl) by Mike Marcacci (Apache-2.0), a native driver
for TSPL printers that solved the same "Intel-only filter" problem for another label printer.

Not affiliated with or endorsed by Xprinter, Noble, Shininger or WeiTing. Product names are trademarks of their owners.

## License

Apache License 2.0, see [LICENSE](LICENSE).
