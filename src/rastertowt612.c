/*
 * rastertowt612 - CUPS filter for WeiTing WT612-based thermal label printers (Xprinter / Noble TP732 and kin, USB
 * 1a86:c200, 640-dot head at 203 dpi).
 *
 * These printers ignore TSPL drawing commands and ESC/POS raster. They print the "@S" command set their Windows driver
 * (NOBLE PARAGON OEM640dots.dll) sends, rebuilt here from that driver and checked on a real printer (30 Nov 2026):
 *
 *   1000 x NUL             clears whatever an earlier, unfinished job left in the printer (the vendor's Mac filter
 *                          sends it too; without it a printer that choked on foreign data stays silent)
 *   @SMS hH hL CR LF       print darkness (big-endian). On a TP732H darker up to 900, then lighter again (1000-2500
 *                          came out paler, labelled test prints 1 Dec 2026); the Windows driver sends 725
 *   @S~~ d                 darkness 0-100 in the vendor's terms; no visible effect on the TP732H, sent at 100
 *   @SGS 08 CR LF          black and white
 *   @STP CR LF             gray table (none in black and white)
 *   @SPP t                 paper type: 0 gap label, 1 black mark, 2 continuous (no CR LF)
 *   @< FF FF CR LF rL rH   page start, rows (little-endian)
 *   #< ... #>              one row of the head width, run-length coded:
 *                            00 / 01      one white / black dot
 *                            80 n / 81 n  n+1 white / black dots (n <= 251)
 *   @> CR LF               page end
 *
 * The page is centred across the head. The printer lays rows down turned 180 degrees from the page (a drawn 7 came out
 * as an L), so by default (Flip180) rows are sent last-first and right-to-left to come out upright.
 *
 * Usage (as invoked by CUPS): rastertowt612 job-id user title copies options [file]
 *
 * Copyright 2026 Zeelios
 * SPDX-License-Identifier: Apache-2.0
 */

#include <cups/cups.h>
#include <cups/ppd.h>
#include <cups/raster.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define HEAD_DOTS       640 /* dots across the print head ("Machine: 0640" on the self-test page) */
#define WHITE_THRESHOLD 201 /* 8-bit gray >= this prints as white */
#define MAX_RUN         252 /* longest run one code may carry (n = 251) */

static volatile sig_atomic_t canceled = 0;
static void cancel_job(int sig) { (void)sig; canceled = 1; }

/* Integer value of the marked choice for an option, or `def` when unset or not a number. */
static int choice_int(ppd_file_t *ppd, const char *option, int def) {
  ppd_choice_t *c = ppd ? ppdFindMarkedChoice(ppd, option) : NULL;
  char *end;
  long v;
  if (!c) return def;
  v = strtol(c->choice, &end, 10);
  return (end == c->choice || *end) ? def : (int)v;
}

/*
 * Run-length codes for one head row of dots (1 = black). Returns the number of bytes written to `out`, which must hold
 * at least 2 * HEAD_DOTS bytes (the worst case, every dot alternating, is one byte per dot).
 */
size_t wt612_encode_row(const unsigned char *black, unsigned char *out) {
  size_t n = 0;
  int cur = black[0], extra = 0;
  for (int x = 1; x <= HEAD_DOTS; x++) {
    if (x < HEAD_DOTS && black[x] == cur && extra + 1 < MAX_RUN) { extra++; continue; }
    if (extra) { out[n++] = cur ? 0x81 : 0x80; out[n++] = (unsigned char)extra; }
    else out[n++] = cur ? 0x01 : 0x00;
    if (x < HEAD_DOTS) { cur = black[x]; extra = 0; }
  }
  return n;
}

/* One raster line into head dots: centred, thresholded; dots past the page are white. */
static void line_to_dots(const cups_page_header2_t *h, const unsigned char *in, unsigned char *black, int flip) {
  int k = h->cupsColorSpace == CUPS_CSPACE_K; /* K: higher value = more ink */
  int left = ((int)HEAD_DOTS - (int)h->cupsWidth) / 2;
  memset(black, 0, HEAD_DOTS);
  for (unsigned x = 0; x < h->cupsWidth; x++) {
    int hx = left + (int)x, b;
    if (hx < 0 || hx >= HEAD_DOTS) continue;
    if (h->cupsBitsPerPixel == 1) {
      int v = (in[x >> 3] >> (7 - (x & 7))) & 1;
      b = k ? v : !v;
    } else {
      unsigned char v = in[x * (h->cupsBitsPerPixel / 8)];
      if (k) v = 255 - v;
      b = v < WHITE_THRESHOLD;
    }
    black[flip ? HEAD_DOTS - 1 - hx : hx] = (unsigned char)b;
  }
}

#ifndef WT612_NO_MAIN
int main(int argc, char *argv[]) {
  int fd = 0, page = 0;
  cups_raster_t *ras;
  cups_page_header2_t h;
  ppd_file_t *ppd;
  unsigned char black[HEAD_DOTS];

  if (argc < 6 || argc > 7) {
    fputs("ERROR: rastertowt612 job-id user title copies options [file]\n", stderr);
    return 1;
  }
  if (argc == 7 && (fd = open(argv[6], O_RDONLY)) < 0) {
    perror("ERROR: Unable to open raster file");
    return 1;
  }
  signal(SIGTERM, cancel_job);
  signal(SIGPIPE, SIG_IGN);

  ppd = ppdOpenFile(getenv("PPD"));
  if (ppd) {
    cups_option_t *options = NULL;
    int num = cupsParseOptions(argv[5], 0, &options);
    ppdMarkDefaults(ppd);
    cupsMarkOptions(ppd, num, options);
    cupsFreeOptions(num, options);
  }
  int speed = choice_int(ppd, "HeatTime", 900);
  int density = choice_int(ppd, "Darkness", 100);
  int paper = choice_int(ppd, "PaperType", 0);
  int flip = choice_int(ppd, "Flip180", 1);
  if (density < 0) density = 0;
  if (density > 100) density = 100;

  ras = cupsRasterOpen(fd, CUPS_RASTER_READ);
  while (!canceled && cupsRasterReadHeader2(ras, &h)) {
    unsigned char *line;
    if (h.cupsBitsPerPixel != 1 && h.cupsBitsPerPixel % 8) {
      fprintf(stderr, "ERROR: Unsupported cupsBitsPerPixel %u\n", h.cupsBitsPerPixel);
      break;
    }
    if (h.cupsHeight > 0xFFFF) {
      fputs("ERROR: Page too tall for the printer\n", stderr);
      break;
    }
    page++;
    fprintf(stderr, "PAGE: %d %d\n", page, h.NumCopies);
    line = malloc(h.cupsBytesPerLine);
    if (!line) { fputs("ERROR: Out of memory\n", stderr); return 1; }

    static const unsigned char nuls[1000];
    fwrite(nuls, 1, sizeof nuls, stdout);
    printf("@SMS%c%c\r\n", (speed >> 8) & 0xFF, speed & 0xFF);
    printf("@S~~%c", density);
    fputs("@SGS\x08\r\n@STP\r\n", stdout);
    printf("@SPP%c", paper);
    printf("@<\xFF\xFF\r\n%c%c", h.cupsHeight & 0xFF, (h.cupsHeight >> 8) & 0xFF);
    /* Code every row first: flipped, they go out last-first */
    size_t cap = (size_t)h.cupsHeight * (2 * HEAD_DOTS + 4), used = 0;
    unsigned char *page_codes = malloc(cap);
    size_t *start = malloc(((size_t)h.cupsHeight + 1) * sizeof *start);
    if (!page_codes || !start) { fputs("ERROR: Out of memory\n", stderr); return 1; }
    for (unsigned y = 0; y < h.cupsHeight && !canceled; y++) {
      if (cupsRasterReadPixels(ras, line, h.cupsBytesPerLine) < 1)
        memset(line, h.cupsColorSpace == CUPS_CSPACE_K ? 0 : 0xFF, h.cupsBytesPerLine);
      line_to_dots(&h, line, black, flip);
      start[y] = used;
      used += wt612_encode_row(black, page_codes + used);
    }
    start[h.cupsHeight] = used;
    for (unsigned i = 0; i < h.cupsHeight && !canceled; i++) {
      unsigned y = flip ? h.cupsHeight - 1 - i : i;
      fputs("#<", stdout);
      fwrite(page_codes + start[y], 1, start[y + 1] - start[y], stdout);
      fputs("#>", stdout);
    }
    free(page_codes);
    free(start);
    fputs("@>\r\n", stdout);
    fflush(stdout);
    free(line);
  }
  cupsRasterClose(ras);
  if (ppd) ppdClose(ppd);
  if (fd) close(fd);
  if (page == 0) { fputs("ERROR: No pages found!\n", stderr); return 1; }
  return canceled ? 1 : 0;
}
#endif
