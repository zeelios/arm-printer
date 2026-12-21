#!/bin/sh
# Builds every release file into dist/ on a Mac with zig and Docker; run it with: make release VERSION=x.y.z
# Copyright 2026 Zeelios. SPDX-License-Identifier: Apache-2.0
set -eu
VERSION=${1:?usage: build_release.sh VERSION}
cd "$(dirname "$0")/.."
[ "$(uname -s)" = Darwin ] || { echo "make release needs a Mac (pkgbuild)" >&2; exit 1; }

mkdir -p dist
rm -f dist/arm-printer-* dist/SHA256SUMS

make win-arm64
cp build/win-arm64/arm-printer-windows-arm64.exe dist/

rm -rf build/root  # only this: build/cache holds the Windows downloads
make
make test
make install OWNER= DESTDIR="$PWD/build/root"
pkgbuild --root build/root --identifier com.zeelios.arm-printer --version "$VERSION" \
  --install-location / dist/arm-printer-macos-universal.pkg

# the oldest supported Ubuntu, so the .deb also runs on Debian 12 and newer
for arch in amd64 arm64; do
  docker run --rm -i --platform "linux/$arch" -e VERSION="$VERSION" -e ARCH="$arch" \
    -v "$PWD:/src:ro" -v "$PWD/dist:/out" ubuntu:22.04 bash -eu <<'LINUX'
export DEBIAN_FRONTEND=noninteractive
{ apt-get update && apt-get install -y build-essential libcups2-dev cups python3; } < /dev/null > /tmp/apt.log 2>&1 ||
  { cat /tmp/apt.log; exit 1; }
mkdir /work && cd /work  # a copy without build/, which holds the Mac binaries
cp -r /src/Makefile /src/src /src/ppd /src/tests /src/tools .
make
make test
make install OWNER= DESTDIR=/work/build/root
mkdir -p build/root/DEBIAN
cat > build/root/DEBIAN/control <<EOF
Package: arm-printer
Version: $VERSION
Architecture: $ARCH
Maintainer: zeelios <https://github.com/zeelios/arm-printer>
Depends: cups, libcups2t64 | libcups2
Section: misc
Priority: optional
Homepage: https://github.com/zeelios/arm-printer
Description: CUPS driver for WeiTing WT612 label printers (Xprinter TP732H)
EOF
dpkg-deb --root-owner-group --build build/root "/out/arm-printer-linux-$ARCH.deb"
LINUX
done

cd dist
shasum -a 256 arm-printer-* > SHA256SUMS
