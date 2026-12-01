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
            k32.CloseHandle(h)
        except OSError:
            pass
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


def selftest():
    assert _ids(r'\\?\usb#vid_1a86&pid_c200&mi_01#7&1#{28d78fad-5a12-11d1-ae5b-0000f803a8c2}') == (0x1A86, 0xC200)
    raw = b'\x00\x1aMFG:Xprinter;CMD:TSPL;\x00\x00\x00'
    assert _device_id(raw) == 'MFG:Xprinter;CMD:TSPL;', _device_id(raw)
    print('usbio selftest ok')


if __name__ == '__main__':
    selftest()
