# arm-printer: CUPS driver for WeiTing WT612 thermal label printers (Xprinter TP732H and kin).
# Native on Apple silicon and Intel Macs, and on Linux (ARM64 such as NVIDIA DGX Spark, or x86-64).
#   make && make test && sudo make install       then add the printer and pick "Xprinter TP732 WT612"
#   sudo make uninstall

UNAME := $(shell uname -s)
CFLAGS ?= -O2 -Wall -Wextra -Werror
CFLAGS += -Wno-deprecated-declarations
LDLIBS += -lcups
BUILD := build
# the exe's own version is in tools/win_stub.rc: change both
VERSION ?= 0.3.0

ifeq ($(UNAME),Darwin)
  ARCHS      ?= -arch arm64 -arch x86_64
  CFLAGS     += -mmacosx-version-min=11.0
  # /usr/libexec/cups/filter is read-only on macOS (SIP), so the filter lives under /Library/Printers
  FILTER_DIR ?= /Library/Printers/arm-printer
  PPD_DIR    ?= /Library/Printers/PPDs/Contents/Resources
  FILTER_REF  = $(FILTER_DIR)/rastertowt612
  OWNER      ?= -o root -g wheel
else
  ARCHS      ?=
  FILTER_DIR ?= $(shell cups-config --serverbin 2>/dev/null || echo /usr/lib/cups)/filter
  PPD_DIR    ?= /usr/share/ppd/arm-printer
  FILTER_REF  = rastertowt612
  OWNER      ?= -o root -g root
endif
PPD_NAME ?= Xprinter TP732 WT612.ppd.gz

all: $(BUILD)/rastertowt612 $(BUILD)/rastertowt612.ppd

$(BUILD):
	mkdir -p $@

$(BUILD)/rastertowt612: src/rastertowt612.c | $(BUILD)
	$(CC) $(CFLAGS) $(ARCHS) $< $(LDLIBS) -o $@

$(BUILD)/rastertowt612.ppd: ppd/rastertowt612.ppd.in | $(BUILD)
	sed 's#@FILTER@#$(FILTER_REF)#' $< > $@

$(BUILD)/wt612_test: tests/wt612_test.c src/rastertowt612.c | $(BUILD)
	$(CC) $(CFLAGS) -Wno-unused-function -DWT612_NO_MAIN $^ $(LDLIBS) -o $@

test: $(BUILD)/wt612_test $(BUILD)/rastertowt612.ppd
	$(BUILD)/wt612_test
	python3 tools/wt612.py --selftest
	-cupstestppd -q $(BUILD)/rastertowt612.ppd || echo "(cupstestppd reports the filter is not installed yet; expected before make install)"

install: all
	install -d $(OWNER) -m 755 $(DESTDIR)$(FILTER_DIR) $(DESTDIR)$(PPD_DIR)
	install $(OWNER) -m 755 $(BUILD)/rastertowt612 $(DESTDIR)$(FILTER_DIR)/rastertowt612
	gzip -9nc $(BUILD)/rastertowt612.ppd > "$(DESTDIR)$(PPD_DIR)/$(PPD_NAME)"
	chmod 644 "$(DESTDIR)$(PPD_DIR)/$(PPD_NAME)"
	@echo "Installed. Add the printer and choose \"Xprinter TP732 WT612 (rastertowt612, native)\"."

uninstall:
	rm -f $(FILTER_DIR)/rastertowt612 "$(PPD_DIR)/$(PPD_NAME)"

# the Windows on ARM exe, built here with zig: no Windows needed
win-arm64:
	python3 tools/build_win_arm64.py

# every release file, into dist/: needs a Mac with zig and Docker
release:
	sh tools/build_release.sh "$(VERSION)"

clean:
	rm -rf $(BUILD)

.PHONY: all test install uninstall win-arm64 release clean
