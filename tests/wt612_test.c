/*
 * Tests for the WT612 row coder in src/rastertowt612.c: every row decodes back to the same dot levels, runs never
 * exceed 252 dots, and known rows give the bytes the printer was seen to accept.
 * Build: cc -DWT612_NO_MAIN tests/wt612_test.c src/rastertowt612.c -lcups
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define HEAD_DOTS 640
size_t wt612_encode_row(const unsigned char *black, unsigned char *out);
void wt612_fit_ink(const unsigned char *ink, unsigned W, unsigned H, unsigned char *out, unsigned w, unsigned lh);

static int decode(const unsigned char *c, size_t n, unsigned char *dots) {
  size_t i = 0;
  int x = 0;
  while (i < n) {
    if (c[i] < 8) { if (x >= HEAD_DOTS) return -1; dots[x++] = c[i]; i++; continue; }
    if ((c[i] & 0xF8) != 0x80 || i + 1 >= n || c[i + 1] > 251) return -1;
    for (int k = 0; k <= c[i + 1]; k++) { if (x >= HEAD_DOTS) return -1; dots[x++] = c[i] & 0x7F; }
    i += 2;
  }
  return x;
}

static int fails = 0;
static void check(const char *name, int ok) { printf("%s %s\n", ok ? "ok  " : "FAIL", name); if (!ok) fails++; }

static int roundtrip(const unsigned char *row) {
  unsigned char code[2 * HEAD_DOTS], back[HEAD_DOTS];
  size_t n = wt612_encode_row(row, code);
  return n <= sizeof code && decode(code, n, back) == HEAD_DOTS && !memcmp(back, row, HEAD_DOTS);
}

int main(void) {
  unsigned char row[HEAD_DOTS], code[2 * HEAD_DOTS];
  size_t n;

  memset(row, 0, sizeof row);
  n = wt612_encode_row(row, code);
  check("all white: 252 + 252 + 136 dots", n == 6 && !memcmp(code, "\x80\xfb\x80\xfb\x80\x87", 6));

  memset(row, 1, sizeof row);
  n = wt612_encode_row(row, code);
  check("all black: same runs, black codes", n == 6 && !memcmp(code, "\x81\xfb\x81\xfb\x81\x87", 6));

  memset(row, 4, sizeof row);
  n = wt612_encode_row(row, code);
  check("all at dot level 4: same runs, level in the code", n == 6 && !memcmp(code, "\x84\xfb\x84\xfb\x84\x87", 6));

  for (int x = 0; x < HEAD_DOTS; x++) row[x] = x % 8;
  n = wt612_encode_row(row, code);
  check("levels 0-7 in turn: one byte per dot", n == HEAD_DOTS && code[7] == 0x07 && roundtrip(row));

  for (int x = 0; x < HEAD_DOTS; x++) row[x] = x & 1;
  n = wt612_encode_row(row, code);
  check("alternating: one byte per dot", n == HEAD_DOTS && code[0] == 0x00 && code[1] == 0x01 && roundtrip(row));

  memset(row, 0, sizeof row);
  row[0] = 1; row[HEAD_DOTS - 1] = 1;
  check("single dots at both edges", roundtrip(row));

  { /* a 10 x 14 black box with margins in a 40 x 60 page fills a 20 x 28 label edge to edge */
    static unsigned char ink[40 * 60], out[20 * 28];
    int black = 0;
    for (int y = 20; y < 34; y++) for (int x = 15; x < 25; x++) ink[y * 40 + x] = 1;
    wt612_fit_ink(ink, 40, 60, out, 20, 28);
    for (int k = 0; k < 20 * 28; k++) black += out[k] == 0;
    check("fit: margins cropped, box fills the label", black == 20 * 28);
    memset(ink, 0, sizeof ink);
    wt612_fit_ink(ink, 40, 60, out, 20, 28);
    check("fit: blank page stays white", out[0] == 255 && out[20 * 28 - 1] == 255);
  }

  srand(612);
  int all = 1;
  for (int t = 0; t < 2000; t++) {
    int p = rand() % 100;
    for (int x = 0; x < HEAD_DOTS; x++) row[x] = (rand() % 100) < p ? 1 + t % 7 : 0;
    all &= roundtrip(row);
  }
  check("2000 random rows decode back exactly", all);

  printf("%d failed\n", fails);
  return fails != 0;
}
