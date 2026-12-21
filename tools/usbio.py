"""
usbio.py - finds USB printers, reads what each says it is (IEEE 1284 device ID) and writes bytes to it.

  Windows: Windows' built-in usbprint driver (no driver install, no Zadig)
  Linux:   /dev/usb/lp* (the usblp kernel driver; your user needs the lp group)
  macOS:   pyusb + libusb (brew install libusb; pip install pyusb)

Copyright 2026 Zeelios. SPDX-License-Identifier: Apache-2.0
"""
import glob
import os
import re
import sys
import time


def log(*a):
    """To stderr, which is bridge.log when the bridge runs in the background."""
    print(time.strftime('%H:%M:%S'), *a, file=sys.stderr, flush=True)


def _ids(text):
    m = re.search(r'vid_([0-9a-f]{4})&pid_([0-9a-f]{4})', text.lower())
    return (int(m.group(1), 16), int(m.group(2), 16)) if m else (None, None)


def _device_id(raw):
    """IEEE 1284 replies start with a 2-byte big-endian length that includes itself."""
    n = int.from_bytes(raw[:2], 'big') if len(raw) >= 2 else 0
    return raw[2:n if 2 < n <= len(raw) else len(raw)].decode('latin-1', 'replace').strip('\0')


# ---- Windows --------------------------------------------------------------------------------------------------------

def _win():
    import ctypes
    setupapi = ctypes.WinDLL('setupapi', use_last_error=True)
    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p
    k32.CreateFileW.restype = ctypes.c_void_p
    return ctypes, setupapi, k32


def _win_open(path):
    ctypes, _, k32 = _win()
    h = ctypes.c_void_p(k32.CreateFileW(path, 0x40000000, 3, None, 3, 0, None))  # GENERIC_WRITE, OPEN_EXISTING
    if h.value in (None, ctypes.c_void_p(-1).value):
        raise OSError(f'Could not open the printer (error {ctypes.get_last_error()}). Is another program printing?')
    return h


def _win_list():
    import uuid
    ctypes, setupapi, k32 = _win()
    from ctypes import wintypes as w
    guid = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID('28d78fad-5a12-11d1-ae5b-0000f803a8c2').bytes_le)

    class IFACE(ctypes.Structure):
        _fields_ = [('cbSize', w.DWORD), ('guid', ctypes.c_byte * 16), ('flags', w.DWORD), ('reserved', ctypes.c_size_t)]

    devs = ctypes.c_void_p(setupapi.SetupDiGetClassDevsW(guid, None, None, 0x12))  # DIGCF_PRESENT | DEVICEINTERFACE
    found, i = [], 0
    while True:
        it = IFACE(); it.cbSize = ctypes.sizeof(it)
        if not setupapi.SetupDiEnumDeviceInterfaces(devs, None, guid, i, ctypes.byref(it)):
            break
        i += 1
        need = w.DWORD()
        setupapi.SetupDiGetDeviceInterfaceDetailW(devs, ctypes.byref(it), None, 0, ctypes.byref(need), None)
        buf = ctypes.create_string_buffer(need.value)
        ctypes.c_uint32.from_buffer(buf).value = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6  # detail cbSize
        if not setupapi.SetupDiGetDeviceInterfaceDetailW(devs, ctypes.byref(it), buf, need, None, None):
            continue
        path = ctypes.wstring_at(ctypes.addressof(buf) + 4)
        vid, pid = _ids(path)
        did = ''
        try:
            h = _win_open(path)
            out, got = ctypes.create_string_buffer(1024), w.DWORD()
            if k32.DeviceIoControl(h, 0x220034, None, 0, out, 1024, ctypes.byref(got), None):  # IOCTL_USBPRINT_GET_1284_ID
                did = _device_id(out.raw[:got.value])
            else:
                log(f'USB printer {path}: could not read its device ID: {ctypes.WinError(ctypes.get_last_error())}')
            k32.CloseHandle(h)
        except OSError as e:
            log(f'USB printer {path}: {e}')
        found.append({'vid': vid, 'pid': pid, 'device_id': did, 'path': path})
    setupapi.SetupDiDestroyDeviceInfoList(devs)
    return found


def _win_write(p, data):
    ctypes, _, k32 = _win()
    from ctypes import wintypes as w
    h = _win_open(p['path'])
    try:
        sent, n = 0, w.DWORD()
        while sent < len(data):
            chunk = data[sent:sent + 4096]
            if not k32.WriteFile(h, chunk, len(chunk), ctypes.byref(n), None):
                raise OSError(f'The printer stopped taking data at {sent} of {len(data)} bytes '
                              f'(error {ctypes.get_last_error()}). Switch it off and on.')
            sent += n.value
    finally:
        k32.CloseHandle(h)
    return sent


# ---- Linux ----------------------------------------------------------------------------------------------------------

def _linux_list():
    found = []
    for lp in sorted(glob.glob('/sys/class/usbmisc/lp*')):
        dev = os.path.join(lp, 'device')

        def read(*p):
            try:
                return open(os.path.join(dev, *p)).read().strip()
            except OSError:
                return ''
        vid, pid = read('..', 'idVendor'), read('..', 'idProduct')
        found.append({'vid': int(vid, 16) if vid else None, 'pid': int(pid, 16) if pid else None,
                      'device_id': read('ieee1284_id'), 'path': '/dev/usb/' + os.path.basename(lp)})
    return found


def _linux_write(p, data):
    with open(p['path'], 'wb', buffering=0) as f:
        sent = 0
        while sent < len(data):
            sent += f.write(data[sent:sent + 4096]) or 0
    return sent


# ---- macOS and anything with libusb ---------------------------------------------------------------------------------

def _libusb_list():
    try:
        import usb.core
    except ImportError:
        sys.exit('Printing over USB here needs pyusb and libusb: pip install pyusb (macOS: also brew install libusb)')
    found = []
    for dev in usb.core.find(find_all=True):
        try:
            cfg = dev.get_active_configuration()
        except usb.core.USBError:
            continue
        for intf in cfg:
            if intf.bInterfaceClass != 7:  # USB printer class
                continue
            did = ''
            try:
                raw = dev.ctrl_transfer(0xA1, 0, cfg.bConfigurationValue - 1, intf.bInterfaceNumber << 8 | intf.bAlternateSetting, 1024)
                did = _device_id(bytes(raw))
            except usb.core.USBError:
                pass
            found.append({'vid': dev.idVendor, 'pid': dev.idProduct, 'device_id': did, 'dev': dev,
                          'interface': intf.bInterfaceNumber, 'path': f'usb:{dev.bus}:{dev.address}'})
            break
    return found


def _libusb_write(p, data):
    import usb.core, usb.util
    dev, n = p['dev'], p['interface']
    intf = dev.get_active_configuration()[(n, 0)]
    ep = usb.util.find_descriptor(intf, custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress) == usb.util.ENDPOINT_OUT)
    try:
        if dev.is_kernel_driver_active(n):
            dev.detach_kernel_driver(n)
    except (NotImplementedError, usb.core.USBError):
        pass
    usb.util.claim_interface(dev, n)
    sent, last = 0, time.time()
    try:
        while sent < len(data):  # small pieces, waiting while the printer's buffer is full
            try:
                k = ep.write(data[sent:sent + 4096], timeout=2000)
                if k:
                    sent, last = sent + k, time.time()
            except usb.core.USBTimeoutError:
                pass
            if time.time() - last > 60:
                raise OSError(f'The printer stopped taking data at {sent} of {len(data)} bytes. Switch it off and on.')
    finally:
        usb.util.release_interface(dev, n)
    return sent


# ---- two-way links (printers that answer, such as Canon CAPT) -------------------------------------------------------

class _WinLink:
    """One handle for the whole job, overlapped so a read can time out (usbprint reads block otherwise)."""

    def __init__(self, path):
        import ctypes
        from ctypes import wintypes as w
        self.c, self.w = ctypes, w
        k = self.k = ctypes.WinDLL('kernel32', use_last_error=True)
        k.CreateFileW.restype = k.CreateEventW.restype = ctypes.c_void_p
        k.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p, w.DWORD, w.DWORD, ctypes.c_void_p]
        k.CreateEventW.argtypes = [ctypes.c_void_p, w.BOOL, w.BOOL, ctypes.c_void_p]
        for f in (k.ReadFile, k.WriteFile):
            f.argtypes = [ctypes.c_void_p, ctypes.c_void_p, w.DWORD, ctypes.c_void_p, ctypes.c_void_p]
        k.GetOverlappedResult.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, w.BOOL]
        k.WaitForSingleObject.argtypes = [ctypes.c_void_p, w.DWORD]
        k.CancelIoEx.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        h = k.CreateFileW(path, 0xC0000000, 3, None, 3, 0x40000000, None)  # read+write, OPEN_EXISTING, OVERLAPPED
        if h in (None, ctypes.c_void_p(-1).value):
            raise OSError(f'Could not open the printer (error {ctypes.get_last_error()}). Is another program printing?')
        self.h = h

    def _io(self, fn, buf, n, timeout):
        c, w, k = self.c, self.w, self.k

        class OVERLAPPED(c.Structure):
            _fields_ = [('Internal', c.c_size_t), ('InternalHigh', c.c_size_t), ('Offset', w.DWORD),
                        ('OffsetHigh', w.DWORD), ('hEvent', c.c_void_p)]
        ov, got = OVERLAPPED(), w.DWORD()
        ov.hEvent = k.CreateEventW(None, True, False, None)
        try:
            if not fn(self.h, buf, n, None, c.byref(ov)) and c.get_last_error() != 997:  # ERROR_IO_PENDING
                raise OSError(f'USB error {c.get_last_error()}')
            if k.WaitForSingleObject(ov.hEvent, int(timeout * 1000)) != 0:  # timed out: cancel, then collect
                k.CancelIoEx(self.h, c.byref(ov))
            if not k.GetOverlappedResult(self.h, c.byref(ov), c.byref(got), True):
                if c.get_last_error() == 995:  # ERROR_OPERATION_ABORTED: our cancel; the byte count means nothing
                    return 0
                raise OSError(f'USB error {c.get_last_error()}')
            return got.value
        finally:
            k.CloseHandle(ov.hEvent)

    def send(self, data):
        sent = 0
        while sent < len(data):
            chunk = data[sent:sent + 4096]
            n = self._io(self.k.WriteFile, chunk, len(chunk), 60)
            if not n:
                raise OSError(f'The printer stopped taking data at {sent} of {len(data)} bytes. Switch it off and on.')
            sent += n

    def recv(self, timeout):
        buf = self.c.create_string_buffer(65536)
        n = self._io(self.k.ReadFile, buf, 65536, timeout)  # before buf.raw, which copies the buffer
        return buf.raw[:n]

    def close(self):
        self.k.CloseHandle(self.h)


class _FileLink:
    """Linux /dev/usb/lp*: the usblp driver reads back from printers that answer."""

    def __init__(self, path):
        self.fd = os.open(path, os.O_RDWR)

    def send(self, data):
        sent = 0
        while sent < len(data):
            sent += os.write(self.fd, data[sent:sent + 4096])

    def recv(self, timeout):
        import select
        return os.read(self.fd, 65536) if select.select([self.fd], [], [], timeout)[0] else b''

    def close(self):
        os.close(self.fd)


class _UsbLink:
    def __init__(self, p):
        import usb.core, usb.util
        self.u, self.dev, self.n = usb, p['dev'], p['interface']
        intf = self.dev.get_active_configuration()[(self.n, 0)]
        ep = lambda d: usb.util.find_descriptor(intf, custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress) == d)
        self.out, self.inp = ep(usb.util.ENDPOINT_OUT), ep(usb.util.ENDPOINT_IN)
        if self.inp is None:
            raise OSError('This printer cannot answer over USB (no IN endpoint)')
        try:
            if self.dev.is_kernel_driver_active(self.n):
                self.dev.detach_kernel_driver(self.n)
        except (NotImplementedError, usb.core.USBError):
            pass
        usb.util.claim_interface(self.dev, self.n)

    def send(self, data):
        sent = 0
        while sent < len(data):
            sent += self.out.write(data[sent:sent + 4096], timeout=60000)

    def recv(self, timeout):
        try:
            return bytes(self.inp.read(65536, timeout=int(timeout * 1000)))
        except self.u.core.USBTimeoutError:
            return b''

    def close(self):
        self.u.util.release_interface(self.dev, self.n)


class open_link:
    """with usbio.open_link(printer) as link: link.send(bytes); link.recv(timeout) -> bytes, b'' if nothing came."""

    def __init__(self, p):
        self.p = p

    def __enter__(self):
        if sys.platform == 'win32':
            self.link = _WinLink(self.p['path'])
        elif 'dev' in self.p:
            self.link = _UsbLink(self.p)
        else:
            self.link = _FileLink(self.p['path'])
        return self.link

    def __exit__(self, *exc):
        self.link.close()


# ---- public ---------------------------------------------------------------------------------------------------------

def printers():
    """USB printers attached now: dicts with vid, pid, device_id (may be empty) and path."""
    if sys.platform == 'win32':
        return _win_list()
    if sys.platform.startswith('linux') and glob.glob('/sys/class/usbmisc/lp*'):
        return _linux_list()
    return _libusb_list()


def find(vid=None, pid=None):
    """The first printer matching vid:pid (or the first printer of all), or exits with a clear message."""
    ps = printers()
    match = [p for p in ps if vid is None or (p['vid'], p['pid']) == (vid, pid)]
    if not match:
        want = f'{vid:04x}:{pid:04x}' if vid is not None else 'at all'
        sys.exit(f'No printer {want} on USB (USB printers seen: {len(ps)})')
    return match[0]


def write(p, data):
    if sys.platform == 'win32':
        return _win_write(p, data)
    if 'dev' in p:
        return _libusb_write(p, data)
    return _linux_write(p, data)


def _selftest_winlink():
    """_WinLink.recv against a fake kernel32, so it runs on every system."""
    import ctypes
    from ctypes import wintypes
    from types import SimpleNamespace
    reply = b'\xa1\xa1\x06\x00\x00\x00'

    def recv(ok, error):
        def read_file(h, buf, n, got, ov):
            ctypes.memmove(buf, reply, len(reply))
            return True

        def overlapped_result(h, ov, got, wait):
            got._obj.value = len(reply)
            return ok
        link = _WinLink.__new__(_WinLink)  # no __init__: it opens a real device
        link.c = SimpleNamespace(**{**vars(ctypes), 'get_last_error': lambda: error})  # Windows only in real ctypes
        link.w, link.h = wintypes, None
        link.k = SimpleNamespace(ReadFile=read_file, GetOverlappedResult=overlapped_result,
                                 CreateEventW=lambda *a: None, WaitForSingleObject=lambda *a: 0,
                                 CancelIoEx=lambda *a: True, CloseHandle=lambda *a: True)
        return link.recv(1.0)
    assert recv(True, 0) == reply, recv(True, 0)  # was all zeros: buf.raw was copied before the read
    assert recv(False, 995) == b''                # cancelled read: ignore the byte count
    try:
        recv(False, 31)
    except OSError:
        pass
    else:
        raise AssertionError('a failed read must raise')


def selftest():
    assert _ids(r'\\?\usb#vid_1a86&pid_c200&mi_01#7&1#{28d78fad-5a12-11d1-ae5b-0000f803a8c2}') == (0x1A86, 0xC200)
    raw = b'\x00\x1aMFG:Xprinter;CMD:TSPL;\x00\x00\x00'
    assert _device_id(raw) == 'MFG:Xprinter;CMD:TSPL;', _device_id(raw)
    _selftest_winlink()
    print('usbio selftest ok')


if __name__ == '__main__':
    selftest()
