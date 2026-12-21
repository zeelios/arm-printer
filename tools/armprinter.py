#!/usr/bin/env python3
"""
arm-printer - makes cheap USB label and receipt printers and Canon LBP2900 lasers print from any app on ARM computers.
Windows on ARM first.

  arm-printer install             Windows: run in the background at startup and add the printer "arm-printer"
  arm-printer uninstall           Windows: remove all of that
  arm-printer list                USB printers attached now, and the language each one speaks
  arm-printer print label.png     print an image straight away
  arm-printer serve               run the bridge in this window (what install runs in the background)
  arm-printer selftest            check the encoders; needs no printer

Double-clicking arm-printer.exe on Windows runs "install".
Copyright 2026 Zeelios. SPDX-License-Identifier: Apache-2.0
"""
import argparse
import os
import shutil
import subprocess
import sys
import time
import traceback

TASK, QUEUE = 'arm-printer', 'arm-printer'
HOME = os.path.join(os.environ.get('ProgramFiles', r'C:\Program Files'), 'arm-printer')
LOG = os.path.join(os.environ.get('ProgramData', r'C:\ProgramData'), 'arm-printer', 'bridge.log')
INSTALL_LOG = os.path.join(os.path.dirname(LOG), 'install.log')


def self_exe():
    """The program the user started: the outer exe of win_stub.c, or PyInstaller's."""
    return os.environ.get('ARM_PRINTER_EXE') or sys.executable


def is_packaged():
    return bool(getattr(sys, 'frozen', False) or os.environ.get('ARM_PRINTER_EXE'))


def usb_id(text):
    vid, pid = text.split(':')
    return int(vid, 16), int(pid, 16)


def powershell(script):
    r = subprocess.run(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', script],
                       capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(f'Windows said: {(r.stderr or r.stdout).strip()}')
    return r.stdout


def is_admin():
    import ctypes
    return bool(ctypes.windll.shell32.IsUserAnAdmin())


def elevate(args):
    """Runs this exe again as administrator (the Windows UAC prompt) and waits for it."""
    import ctypes
    r = ctypes.windll.shell32.ShellExecuteW(None, 'runas', self_exe(), subprocess.list2cmdline(args), None, 1)
    if r <= 32:
        sys.exit('Installing needs administrator rights.')


class Tee:
    """Writes to the console and to install.log."""

    def __init__(self, *files):
        self.files = files

    def write(self, text):
        for f in self.files:
            f.write(text)
            f.flush()
        return len(text)

    def flush(self):
        pass  # write already did


def install(a):
    """Runs setup() with its output also in install.log, and keeps the window open if it would close at the end."""
    if not is_packaged():
        sys.exit('install works from arm-printer.exe (the release download)')
    pause = a.pause or len(sys.argv) == 1  # the administrator window, or double-clicked
    try:
        if not is_admin():
            elevate([*(sys.argv[1:] or ['install']), '--pause'])
            pause = False  # the administrator window shows the messages and waits
            return
        os.makedirs(os.path.dirname(INSTALL_LOG), exist_ok=True)
        f = open(INSTALL_LOG, 'a', encoding='utf-8')
        sys.stdout, sys.stderr = Tee(sys.stdout, f), Tee(sys.stderr, f)
        setup(a)
    except BaseException as e:
        print(e if isinstance(e, SystemExit) else traceback.format_exc(), file=sys.stderr)
        sys.exit(1)
    finally:
        if pause:
            try:
                input('Press Enter to close this window.')
            except EOFError:
                pass


def setup(a):
    print(time.strftime('%Y-%m-%d %H:%M:%S'), 'Installing arm-printer')
    print(f'Log files:\n    bridge:  {LOG}\n    install: {INSTALL_LOG}')
    usb = f'{a.usb[0]:04x}:{a.usb[1]:04x}' if a.usb else None
    extra = [f'--{k} {v}' for k, v in (('protocol', a.protocol), ('usb', usb), ('dots', a.dots), ('spool', a.spool),
                                        ('log', LOG)) if v]
    os.makedirs(HOME, exist_ok=True)
    exe = os.path.join(HOME, 'arm-printer.exe')
    uninstall(quiet=True)
    print('USB printers attached now:')
    try:
        list_printers()
    except Exception as e:  # only information: the bridge looks again for every job
        print(f'Could not list them: {e}')
    shutil.copy2(self_exe(), exe)
    args = ' '.join(['serve'] + [e.replace(' ', ' "', 1) + '"' for e in extra])
    print('Starting the bridge in the background (it also starts with Windows)...')
    # a scheduled task, not a service: runs as SYSTEM at startup, restarted if it stops, no time limit
    powershell(f"""
$a = New-ScheduledTaskAction -Execute '{exe}' -Argument '{args.replace("'", "''")}'
$t = New-ScheduledTaskTrigger -AtStartup
$s = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit 0 -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName '{TASK}' -Action $a -Trigger $t -Settings $s -User 'SYSTEM' -RunLevel Highest -Force | Out-Null
Start-ScheduledTask -TaskName '{TASK}'""")
    import socket
    for _ in range(30):  # Windows asks the printer what it can do when the queue is added, so wait for it
        try:
            socket.create_connection(('127.0.0.1', 8631), 1).close()
            break
        except OSError:
            time.sleep(1)
    else:
        sys.exit('The bridge did not start. Run "arm-printer serve" in a window to see why.')
    print('Adding the printer "arm-printer"...')
    powershell(f"Add-Printer -Name '{QUEUE}' -IppURL 'http://127.0.0.1:8631/ipp/print'")
    print('Done. Print from any app to "arm-printer". Paper size: pick your label size, scale 100 %.')
    print(f'If a job does not print, the reason is in {LOG}')


def uninstall(quiet=False):
    powershell(f"""
Remove-Printer -Name '{QUEUE}' -ErrorAction SilentlyContinue
Stop-ScheduledTask -TaskName '{TASK}' -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName '{TASK}' -Confirm:$false -ErrorAction SilentlyContinue
Get-Process arm-printer -ErrorAction SilentlyContinue | Where-Object Path -like '{HOME}*' | Stop-Process -Force
exit 0""")  # nothing to remove is not a failure: Get-Process sets exit code 1 even when silenced
    time.sleep(1)
    if not quiet:
        shutil.rmtree(HOME, ignore_errors=True)
        rt = os.path.dirname(sys.executable)
        if rt.startswith(os.path.join(HOME, 'rt-')):  # win_stub.c: this Python runs from HOME, so finish once it exits
            subprocess.Popen(['powershell.exe', '-NoProfile', '-Command', f"""
Wait-Process -Id {os.getpid()} -ErrorAction SilentlyContinue
Remove-Item -LiteralPath '{rt}' -Recurse -Force
[IO.Directory]::Delete('{HOME}')"""], creationflags=subprocess.CREATE_NO_WINDOW)
        print('Removed the arm-printer printer and background task.')


def list_printers():
    import protocols, usbio
    ps = usbio.printers()
    if not ps:
        print('No USB printers found.')
    for p in ps:
        proto, why = protocols.detect(p['vid'], p['pid'], p['device_id'])
        mark = '' if proto in protocols.TESTED else ' (untested)' if proto else ''
        print(f'{p["vid"] or 0:04x}:{p["pid"] or 0:04x}  {proto or "?"}{mark}  [{why}]\n    {p["device_id"] or "(no device ID)"}')


def print_image(a):
    import protocols, usbio, wt612
    try:
        p, proto = protocols.choose(usbio.printers(), a.usb, a.protocol)
    except LookupError as e:
        sys.exit(str(e))
    if proto == 'capt':
        sys.exit('Canon CAPT printers print through the "arm-printer" printer: install, then print from any app.')
    rows = wt612.image_rows(a.image, a.width_mm)
    if proto != 'wt612':  # undo the WT612 head centring
        w = a.width_mm * protocols.DOTS_PER_MM
        left = (wt612.HEAD_DOTS - w) // 2
        rows = [r[left:left + w] for r in rows]
    print(f'Sent {usbio.write(p, protocols.ENCODERS[proto](rows))} bytes of {proto}')


def main():
    import protocols
    ap = argparse.ArgumentParser(prog='arm-printer', description=__doc__.split('\n')[1])
    ap.add_argument('command', nargs='?', choices=('install', 'uninstall', 'list', 'print', 'serve', 'selftest'))
    ap.add_argument('image', nargs='?', help='for print: a PNG or JPG')
    ap.add_argument('--protocol', choices=protocols.LANGUAGES, help='the printer language, if it does not say')
    ap.add_argument('--usb', type=usb_id, help='use this printer (vendor:product in hex, from "list")')
    ap.add_argument('--dots', type=int, help='ESC/POS head width in dots (576 for 80 mm, 384 for 58 mm)')
    ap.add_argument('--width-mm', type=int, default=74, help='for print: label width (default 74)')
    ap.add_argument('--spool', help='for serve: save jobs to this folder instead of printing (testing)')
    ap.add_argument('--log', help='for serve: append messages to this file')
    ap.add_argument('--pause', action='store_true', help=argparse.SUPPRESS)  # set by install for its own window
    a = ap.parse_args()
    if a.command is None and sys.platform == 'win32' and is_packaged():
        a.command = 'install'  # double-clicked
    if a.command == 'install':
        return install(a)
    if a.command == 'uninstall':
        if not is_admin():
            return elevate(['uninstall'])
        return uninstall()
    if a.command == 'list':
        return list_printers()
    if a.command == 'print':
        if not a.image:
            ap.error('print needs an image')
        return print_image(a)
    if a.command == 'serve':
        import ipp_server
        if a.log:
            os.makedirs(os.path.dirname(a.log), exist_ok=True)
            sys.stdout = sys.stderr = open(a.log, 'a', buffering=1, encoding='utf-8')
        kw = {'dots': a.dots} if a.dots else {}
        return ipp_server.serve(a.spool, a.protocol, a.usb, **kw)
    if a.command == 'selftest':
        import capt, ipp_server, usbio, wt612
        wt612.selftest(); protocols.selftest(); usbio.selftest(); ipp_server.selftest(); capt.selftest()
        return print('all selftests ok')
    ap.print_help()


if __name__ == '__main__':
    main()
