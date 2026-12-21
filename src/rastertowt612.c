/*
 * rastertowt612 - CUPS filter for WeiTing WT612-based thermal label printers (Xprinter / Noble TP732 and kin, USB
 * 1a86:c200, 640-dot head at 203 dpi).
 *
 * These printers ignore TSPL drawing commands and ESC/POS raster. They print the "@S" command set their Windows driver
 * (NOBLE PARAGON OEM640dots.dll) sends, rebuilt here from that driver and checked on a real printer (30 Nov 2026):
 *
 *   1000 x NUL             clears whatever an earlier, unfinished job left in the printer (the vendor's Mac filter
 *                          sends it too; without it a printer that choked on foreign data stays silent)
 *   @SMS hH hL CR LF       heat time per row (big-endian; "speed" to the vendor). On a TP732H darker up to 900, then
 *                          lighter again (1000-2500 came out paler, test prints 1 Dec 2026); the Windows driver
 *                          sends 725
 *   @S~~ d                 density 0-100 in the vendor's terms; no visible effect seen on the TP732H, sent at 100
 *   @SGS 08 CR LF          highest dot level the rows may use
 *   @STP 16 bytes CR LF    heat table: 8 + 8 values, one pair per dot level. Without it black came out faded; the
 *                          table sent by default printed best on the calibration labels of 3 Dec 2026
 *                          (tools/wt612.py --calibrate, label 4); black is printed at level 2, which came out sharp
 *                          and deep black on shipping labels (level 4, picked first, printed blank, 9 Dec 2026)
 *   @SPP t                 paper type: 0 gap label, 1 black mark, 2 continuous (no CR LF)
 *   @< FF FF CR LF rL rH   page start, rows (little-endian)
 *   #< ... #>              one row of the head width, run-length coded:
 *                            level        one dot at that heat level (00 white)
 *                            80+level n   n+1 dots at that level (n <= 251)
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
#define DOT_LEVELS      8   /* sent with @SGS; black is printed at one level from 1 to 7 */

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
 * Run-length codes for one head row of dot levels (0 = white). Returns the number of bytes written to `out`, which must hold
 * at least 2 * HEAD_DOTS bytes (the worst case, every dot alternating, is one byte per dot).
 */
size_t wt612_encode_row(const unsigned char *black, unsigned char *out) {
  size_t n = 0;
  int cur = black[0], extra = 0;
  for (int x = 1; x <= HEAD_DOTS; x++) {
    if (x < HEAD_DOTS && black[x] == cur && extra + 1 < MAX_RUN) { extra++; continue; }
    if (extra) { out[n++] = (unsigned char)(0x80 | cur); out[n++] = (unsigned char)extra; }
    else out[n++] = (unsigned char)cur;
    if (x < HEAD_DOTS) { cur = black[x]; extra = 0; }
  }
  return n;
}

/* Whether pixel x of a raster line is black (thresholded; K: higher value = more ink). */
static int pixel_black(const cups_page_header2_t *h, const unsigned char *in, unsigned x) {
  int k = h->cupsColorSpace == CUPS_CSPACE_K;
  if (h->cupsBitsPerPixel == 1) {
    int v = (in[x >> 3] >> (7 - (x & 7))) & 1;
    return k ? v : !v;
  }
  unsigned char v = in[x * (h->cupsBitsPerPixel / 8)];
  if (k) v = 255 - v;
  return v < WHITE_THRESHOLD;
}

/* One raster line into head dots: centred, thresholded, black at dot level `level`; dots past the page are white. */
static void line_to_dots(const cups_page_header2_t *h, const unsigned char *in, unsigned char *black, int flip,
                         int level) {
  int left = ((int)HEAD_DOTS - (int)h->cupsWidth) / 2;
  memset(black, 0, HEAD_DOTS);
  for (unsigned x = 0; x < h->cupsWidth; x++) {
    int hx = left + (int)x;
    if (hx < 0 || hx >= HEAD_DOTS) continue;
    black[flip ? HEAD_DOTS - 1 - hx : hx] = (unsigned char)(pixel_black(h, in, x) ? level : 0);
  }
}

/*
 * FitLabel: crop a W x H ink map (1 = black) to the box around its ink and scale that box, keeping its shape, to fill
 * a w x lh label, centred; `out` gets 8-bit gray, 0 black and 255 white. Phones print the A7 label small in the middle
 * of a 4x6 page (Android lists no A7 and adds margins), so the white around it is dropped here.
 */
void wt612_fit_ink(const unsigned char *ink, unsigned W, unsigned H, unsigned char *out, unsigned w, unsigned lh) {
  unsigned x0 = W, y0 = H, x1 = 0, y1 = 0;
  memset(out, 255, (size_t)w * lh);
  for (unsigned y = 0; y < H; y++)
    for (unsigned x = 0; x < W; x++)
      if (ink[(size_t)y * W + x]) {
        if (x < x0) x0 = x;
        if (x > x1) x1 = x;
        if (y < y0) y0 = y;
        if (y > y1) y1 = y;
      }
  if (x0 > x1) return; /* blank page */
  unsigned bw = x1 - x0 + 1, bh = y1 - y0 + 1;
  double s = (double)w / bw < (double)lh / bh ? (double)w / bw : (double)lh / bh;
  unsigned ow = (unsigned)(bw * s), oh = (unsigned)(bh * s), ox = (w - ow) / 2, oy = (lh - oh) / 2;
  for (unsigned y = 0; y < oh; y++)
    for (unsigned x = 0; x < ow; x++) {
      unsigned sx = x0 + (unsigned)(x / s), sy = y0 + (unsigned)(y / s);
      if (sx <= x1 && sy <= y1 && ink[(size_t)sy * W + sx]) out[(size_t)(oy + y) * w + ox + x] = 0;
    }
}

#ifndef WT612_NO_MAIN
/* @STP heat tables by HeatTable choice (0 sends none): 8 + 8 values, index = dot level */
static const unsigned char heat_tables[][16] = {
  {90, 5, 10, 20, 40, 60, 80, 100, 90, 100, 100, 100, 100, 100, 100, 100}, /* 1: printed best (calibration label 4) */
  {90, 10, 20, 20, 20, 20, 20, 20, 90, 100, 80, 80, 80, 80, 80, 80},       /* 2: the vendor's Windows driver */
};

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
  int density = choice_int(ppd, "Density", 100);
  int level = choice_int(ppd, "DotLevel", 2);
  int table = choice_int(ppd, "HeatTable", 1);
  if (level < 1) level = 1;
  if (level >= DOT_LEVELS) level = DOT_LEVELS - 1;
  if (table < 0 || table > (int)(sizeof heat_tables / sizeof *heat_tables)) table = 1;
  int paper = choice_int(ppd, "PaperType", 0);
  int flip = choice_int(ppd, "Flip180", 1);
  int fit = choice_int(ppd, "FitLabel", 0); /* phone queue: crop the white away and fill one A7 label */
  if (density < 0) density = 0;
  if (density > 100) density = 100;

  ras = cupsRasterOpen(fd, CUPS_RASTER_READ);
  while (!canceled && cupsRasterReadHeader2(ras, &h)) {
    unsigned char *line;
    if (h.cupsBitsPerPixel != 1 && h.cupsBitsPerPixel % 8) {
      fprintf(stderr, "ERROR: Unsupported cupsBitsPerPixel %u\n", h.cupsBitsPerPixel);
      break;
    }
    unsigned char *fitted = NULL;
    if (fit) {
      /* A7, 74 x 105 mm, at the page's resolution */
      unsigned w = (unsigned)(74 * h.HWResolution[0] / 25.4), lh = (unsigned)(105 * h.HWResolution[1] / 25.4);
      unsigned char *row = malloc(h.cupsBytesPerLine), *ink = malloc((size_t)h.cupsWidth * h.cupsHeight);
      fitted = malloc((size_t)w * lh);
      if (!row || !ink || !fitted) { fputs("ERROR: Out of memory\n", stderr); return 1; }
      for (unsigned y = 0; y < h.cupsHeight; y++) {
        if (cupsRasterReadPixels(ras, row, h.cupsBytesPerLine) < 1)
          memset(row, h.cupsColorSpace == CUPS_CSPACE_K ? 0 : 0xFF, h.cupsBytesPerLine);
        for (unsigned x = 0; x < h.cupsWidth; x++) ink[(size_t)y * h.cupsWidth + x] = (unsigned char)pixel_black(&h, row, x);
      }
      wt612_fit_ink(ink, h.cupsWidth, h.cupsHeight, fitted, w, lh);
      free(row);
      free(ink);
      h.cupsWidth = w;
      h.cupsHeight = lh;
      h.cupsBitsPerPixel = h.cupsBitsPerColor = 8;
      h.cupsBytesPerLine = w;
      h.cupsColorSpace = CUPS_CSPACE_W;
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
    printf("@SGS%c\r\n@STP", DOT_LEVELS);
    if (table) fwrite(heat_tables[table - 1], 1, 16, stdout);
    fputs("\r\n", stdout);
    printf("@SPP%c", paper);
    printf("@<\xFF\xFF\r\n%c%c", h.cupsHeight & 0xFF, (h.cupsHeight >> 8) & 0xFF);
    /* Code every row first: flipped, they go out last-first */
    size_t cap = (size_t)h.cupsHeight * (2 * HEAD_DOTS + 4), used = 0;
    unsigned char *page_codes = malloc(cap);
    size_t *start = malloc(((size_t)h.cupsHeight + 1) * sizeof *start);
    if (!page_codes || !start) { fputs("ERROR: Out of memory\n", stderr); return 1; }
    for (unsigned y = 0; y < h.cupsHeight && !canceled; y++) {
      if (fitted) memcpy(line, fitted + (size_t)y * h.cupsBytesPerLine, h.cupsBytesPerLine);
      else if (cupsRasterReadPixels(ras, line, h.cupsBytesPerLine) < 1)
        memset(line, h.cupsColorSpace == CUPS_CSPACE_K ? 0 : 0xFF, h.cupsBytesPerLine);
      line_to_dots(&h, line, black, flip, level);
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
    free(fitted);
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
