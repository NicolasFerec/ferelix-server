"""Windows paths, service control and the local playback-status protocol."""

import os
import sys
import time
import winreg
from pathlib import Path

import win32api
import win32con
import win32file
import win32pipe
import win32service
import win32serviceutil

NAME = "Ferelix"
KEY = r"SOFTWARE\Ferelix"
RUN = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Run"
BUNDLE = Path(sys.executable).parent.parent
ROOT = BUNDLE.parent.parent
DATA = Path(os.environ["ProgramData"]) / NAME
CURRENT = BUNDLE / "python/pythonw.exe"
SYSTEM = Path(win32api.GetSystemDirectory())
PIPE = r"\\.\pipe\Ferelix.status"
ARGS = ["-I", "-B", "-m", "ferelix_host"]


def read(name, default=None):
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, KEY) as key:
            return winreg.QueryValueEx(key, name)[0]
    except FileNotFoundError:
        return default


def write(name, value, path=KEY):
    with winreg.CreateKeyEx(
        winreg.HKEY_LOCAL_MACHINE, path, 0, winreg.KEY_SET_VALUE
    ) as key:
        kind = winreg.REG_DWORD if isinstance(value, int) else winreg.REG_SZ
        winreg.SetValueEx(key, name, 0, kind, value)


def command(exe, action):
    # Rollback may still target the pre-migration executable.
    return [
        str(exe),
        *(ARGS if Path(exe).name.lower() == "pythonw.exe" else []),
        action,
    ]


def server_args(*args):
    return [
        str(BUNDLE / "python/python.exe"),
        "-I",
        "-B",
        str(BUNDLE / "server/launch.py"),
        str(DATA),
        str(read("Port", 8659)),
        "lan" if read("Lan", 1) else "local",
        *args,
    ]


def state():
    try:
        return win32serviceutil.QueryServiceStatus(NAME)[1]
    except win32api.error as error:
        if error.winerror == 1060:
            return None
        raise


def change_service(start):
    target = win32service.SERVICE_RUNNING if start else win32service.SERVICE_STOPPED
    current = state()
    if current == target:
        return
    if start:
        win32serviceutil.StartService(NAME)
    elif current == win32service.SERVICE_RUNNING:
        win32serviceutil.StopService(NAME)
    win32serviceutil.WaitForServiceStatus(NAME, target, 60)


def read_byte(pipe, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if win32pipe.PeekNamedPipe(pipe, 0)[1]:
            return win32file.ReadFile(pipe, 1)[1]
        time.sleep(0.02)
    raise TimeoutError("Service pipe timed out")


def request(action="status"):
    code = {"status": 0, "drain": 1, "cancel": 2, "notice": 3}[action]
    win32pipe.WaitNamedPipe(PIPE, 2000)
    # Identification only: a pipe server must not be able to act as the updater.
    pipe = win32file.CreateFile(
        PIPE,
        win32con.GENERIC_READ | 0x0002,
        0,
        None,
        win32con.OPEN_EXISTING,
        0x00110000,
        None,
    )
    try:
        win32file.WriteFile(pipe, bytes([code]))
        result = bytearray()
        for _ in range(32):
            byte = read_byte(pipe, 8)
            if byte == b"\n":
                return result.decode("ascii").strip()
            result.extend(byte)
        raise ValueError("Invalid service response")
    finally:
        pipe.Close()
