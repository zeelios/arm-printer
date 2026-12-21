#!/usr/bin/env python3
"""
Builds build/win-arm64/arm-printer-windows-arm64.exe on a Mac (or any system with zig), without Windows:
win_stub.c + Python for Windows ARM64 + Pillow + the scripts in tools/. The file layout is described in win_stub.c.

Downloads are kept in build/cache; delete the Pillow wheel there to get the latest one again.
Copyright 2026 Zeelios. SPDX-License-Identifier: Apache-2.0
"""
import hashlib
import json
import os
import re
import struct
import subprocess
import time
import urllib.request
import zipfile
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
CACHE = TOOLS.parent / 'build' / 'cache'
OUT = TOOLS.parent / 'build' / 'win-arm64' / 'arm-printer-windows-arm64.exe'
APP = ('armprinter.py', 'capt.py', 'ipp_server.py', 'protocols.py', 'usbio.py', 'wt612.py')

PYTHON_URL = 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-arm64.zip'
PYTHON_SHA256 = '3065efc3d382d1cda66757ac71ade11904fa6e350f5a97eb74811acd71ba5532'
PILLOW_JSON = 'https://pypi.org/pypi/pillow/json'
WHEEL_TAG = '-cp312-cp312-win_arm64.whl'
PTH = b'python312.zip\n.\napp\nsite-packages\n'

TRAILER = struct.Struct('<8sQQQ')  # magic, payload offset, payload size, payload hash
MAGIC = b'ARMPBND1'
ARM64 = 0xAA64
ICON, GROUP_ICON, VERSION = 3, 14, 16  # resource types
SYSTEM_DLL = re.compile(r'(kernel32|ucrtbase|msvcrt|api-ms-win-[a-z0-9-]+)\.dll')


def fetch(url, path, sha256):
    """Downloads url to path unless it is there already; a file with the wrong checksum is never kept or used."""
    if path.exists():
        data = path.read_bytes()
    else:
        print(f'Downloading {url}')
        with urllib.request.urlopen(url, timeout=60) as r:
            data = r.read()
    got = hashlib.sha256(data).hexdigest()
    if got != sha256:
        raise SystemExit(f'{path.name}: wrong checksum {got}, expected {sha256}. Delete it from {CACHE} if it is there.')
    if not path.exists():
        part = path.with_suffix('.part')
        part.write_bytes(data)
        os.replace(part, path)
    return path


def pillow_wheel():
    cached = sorted(CACHE.glob('pillow-*' + WHEEL_TAG), key=lambda p: p.stat().st_mtime)
    if cached:
        return cached[-1]
    with urllib.request.urlopen(PILLOW_JSON, timeout=60) as r:
        files = json.load(r)['urls']
    f = next((f for f in files if f['filename'].endswith(WHEEL_TAG)), None)
    if not f:
        raise SystemExit(f'The latest Pillow has no {WHEEL_TAG} wheel')
    return fetch(f['url'], CACHE / Path(f['filename']).name, f['digests']['sha256'])


def build_stub():
    src, rc, exe = TOOLS / 'win_stub.c', TOOLS / 'win_stub.rc', CACHE / 'win_stub_arm64.exe'
    res = exe.with_suffix('.res')
    sources = src, rc, TOOLS.parent / 'docs' / 'brand' / 'zeelios.ico'
    if not exe.exists() or max(f.stat().st_mtime for f in sources) > exe.stat().st_mtime:
        subprocess.run(['zig', 'rc', '/:auto-includes', 'gnu', '/fo', res, '--', rc], check=True)
        subprocess.run(['zig', 'cc', '-target', 'aarch64-windows-gnu', '-std=c11', '-Wall', '-Wextra', '-Werror',
                        '-Os', '-s', '-municode', '-o', exe, src, res], check=True)
    return exe.read_bytes()


def pe_info(pe):
    """(machine, names of the DLLs it imports, delay-loaded ones too, {resource type: [data]}) of a 64-bit program."""
    nt = struct.unpack_from('<I', pe, 0x3C)[0]
    assert pe[:2] == b'MZ' and pe[nt:nt + 4] == b'PE\0\0', 'not a Windows program'
    machine, sections = struct.unpack_from('<HH', pe, nt + 4)
    opt_size = struct.unpack_from('<H', pe, nt + 20)[0]
    opt = nt + 24
    assert struct.unpack_from('<H', pe, opt)[0] == 0x20B, 'not a 64-bit program'
    table = [struct.unpack_from('<4I', pe, opt + opt_size + 40 * i + 8) for i in range(sections)]

    def offset(rva):
        for vsize, va, raw_size, raw in table:
            if va <= rva < va + max(vsize, raw_size):
                return raw + rva - va
        raise AssertionError(f'address {rva:#x} is in no section')

    dlls = []
    for directory, entry_size, name_at in ((1, 20, 12), (13, 32, 4)):  # imports, delay imports
        rva = struct.unpack_from('<I', pe, opt + 112 + 8 * directory)[0]
        at = offset(rva) if rva else None
        while at is not None and (name := struct.unpack_from('<I', pe, at + name_at)[0]):
            start = offset(name)
            dlls.append(pe[start:pe.index(b'\0', start)].decode('ascii').lower())
            at += entry_size

    names = [pe[at:at + 8].rstrip(b'\0') for at in range(opt + opt_size, opt + opt_size + 40 * sections, 40)]
    assert b'.rsrc' in names, 'no .rsrc section'
    root = table[names.index(b'.rsrc')][3]

    def leaves(at):
        """The data of every resource under the directory at this offset in .rsrc."""
        named, ids = struct.unpack_from('<HH', pe, root + at + 12)
        for i in range(named + ids):
            child = struct.unpack_from('<I', pe, root + at + 16 + 8 * i + 4)[0]
            if child >> 31:
                yield from leaves(child & 0x7FFFFFFF)
            else:
                rva, size = struct.unpack_from('<II', pe, root + child)
                yield pe[offset(rva):offset(rva) + size]

    named, ids = struct.unpack_from('<HH', pe, root + 12)
    resources = {}
    for i in range(named, named + ids):
        kind, child = struct.unpack_from('<II', pe, root + 16 + 8 * i)
        resources[kind] = list(leaves(child & 0x7FFFFFFF))
    return machine, dlls, resources


def bundle_files(python_zip, wheel):
    """{path in the bundle: contents}"""
    files = {}
    with zipfile.ZipFile(python_zip) as z:
        files.update((i.filename, z.read(i)) for i in z.infolist() if not i.is_dir())
    assert 'python312._pth' in files and 'python.exe' in files, 'not the Python 3.12 embeddable package'
    files['python312._pth'] = PTH
    with zipfile.ZipFile(wheel) as z:
        files.update((f'site-packages/{i.filename}', z.read(i)) for i in z.infolist()
                     if not i.is_dir() and not i.filename.split('/')[0].endswith('.dist-info'))
    files.update((f'app/{name}', (TOOLS / name).read_bytes()) for name in APP)
    return files


def pack(files):
    out = []
    for path, data in files.items():
        name = path.encode()
        out += struct.pack('<I', len(name)), name, struct.pack('<I', len(data)), data
    return b''.join(out) + struct.pack('<I', 0)


def hash64(payload):
    return int.from_bytes(hashlib.sha256(payload).digest()[:8], 'little')


def unpack(exe):
    """Reads a finished exe the way win_stub.c does: {path: contents}"""
    end = len(exe) - TRAILER.size
    magic, at, size, digest = TRAILER.unpack_from(exe, end)
    assert magic == MAGIC and at + size == end, 'bad trailer'
    assert digest == hash64(exe[at:end]), 'bad payload hash'
    files = {}
    while n := struct.unpack_from('<I', exe, at)[0]:
        path = exe[at + 4:at + 4 + n].decode()
        at += 4 + n
        size = struct.unpack_from('<I', exe, at)[0]
        files[path] = exe[at + 4:at + 4 + size]
        assert len(files[path]) == size, f'{path} is cut short'
        at += 4 + size
    assert at + 4 == end, 'bytes after the last entry'
    return files


def main():
    start = time.monotonic()
    CACHE.mkdir(parents=True, exist_ok=True)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    files = bundle_files(fetch(PYTHON_URL, CACHE / PYTHON_URL.rsplit('/', 1)[1], PYTHON_SHA256), pillow_wheel())
    stub, payload = build_stub(), pack(files)
    OUT.write_bytes(stub + payload + TRAILER.pack(MAGIC, len(stub), len(payload), hash64(payload)))

    exe = OUT.read_bytes()
    machine, dlls, resources = pe_info(exe)
    assert machine == ARM64, f'built for machine {machine:#06x}, not ARM64'
    foreign = [d for d in dlls if not SYSTEM_DLL.fullmatch(d)]
    assert dlls and not foreign, f'needs DLLs that Windows does not have: {foreign}'
    missing = {ICON, GROUP_ICON, VERSION} - {kind for kind, data in resources.items() if data}
    assert not missing, f'resource types missing from .rsrc: {missing}'
    group = resources[GROUP_ICON][0]
    icons = [group[6 + 14 * i] or 256 for i in range(struct.unpack_from('<H', group, 4)[0])]  # 0 means 256
    assert unpack(exe) == files, 'the exe does not hold what was packed'
    print(f'{OUT}\n  machine  0x{machine:04X} (ARM64)\n  imports  {", ".join(dlls)}\n'
          f'  .rsrc    RT_ICON ({ICON}) x{len(resources[ICON])}, RT_GROUP_ICON ({GROUP_ICON}) x{len(resources[GROUP_ICON])}, '
          f'RT_VERSION ({VERSION}) x{len(resources[VERSION])}\n  icons    {", ".join(f"{n}x{n}" for n in icons)}\n'
          f'  entries  {len(files)}\n'
          f'  size     {len(exe):,} bytes\n  sha256   {hashlib.sha256(exe).hexdigest()}\n'
          f'  time     {time.monotonic() - start:.2f} s')


if __name__ == '__main__':
    main()
