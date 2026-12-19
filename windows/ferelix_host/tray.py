"""Interactive notification area, separate from the service account."""

import ctypes
import os
import subprocess
import threading
import time
from urllib.request import urlopen

import win32api
import win32con as wc
import win32event
import win32gui as gui
import win32process
import win32service
from win32com.shell import shell, shellcon

from . import system as host

NOTIFY = wc.WM_APP + 1
TICK = wc.WM_APP + 2
FRENCH = ctypes.windll.kernel32.GetUserDefaultUILanguage() & 1023 == 12


def text(fr, en):
    return fr if FRENCH else en


def elevate(action):
    try:
        proc = shell.ShellExecuteEx(
            fMask=shellcon.SEE_MASK_NOCLOSEPROCESS,
            lpVerb="runas",
            lpFile=str(host.CURRENT),
            lpParameters=subprocess.list2cmdline([*host.ARGS, action]),
            nShow=wc.SW_HIDE,
        )
        handle = proc["hProcess"]
        win32event.WaitForSingleObject(handle, win32event.INFINITE)
        return win32process.GetExitCodeProcess(handle) == 0
    except win32api.error:
        return False


def open_server():
    if host.state() == win32service.SERVICE_STOPPED and not elevate("start"):
        return
    url = f"http://127.0.0.1:{host.read('Port', 8659)}"
    for _ in range(60):
        try:
            with urlopen(url + "/health", timeout=2):
                os.startfile(url)
                return
        except OSError:
            time.sleep(1)
    gui.MessageBox(
        0,
        text(
            "Serveur indisponible. Consultez les journaux.",
            "Server unavailable. Check the logs.",
        ),
        host.NAME,
        wc.MB_ICONERROR,
    )


def count():
    try:
        return int(host.request())
    except (ValueError, win32api.error, TimeoutError):
        return -1


class Tray:
    def __init__(self):
        self.last_notice = time.time_ns()
        self.stopped = 0
        self.done = threading.Event()
        cls = gui.WNDCLASS()
        cls.lpszClassName = "Ferelix.Tray"
        cls.hInstance = win32api.GetModuleHandle(None)
        cls.lpfnWndProc = {
            NOTIFY: self.notify,
            TICK: self.tick,
            wc.WM_DESTROY: self.destroy,
            gui.RegisterWindowMessage("TaskbarCreated"): self.add,
        }
        atom = gui.RegisterClass(cls)
        self.window = gui.CreateWindow(
            atom, host.NAME, 0, 0, 0, 0, 0, 0, 0, cls.hInstance, None
        )
        self.icon = gui.LoadImage(
            0,
            str(host.BUNDLE / "Ferelix.ico"),
            wc.IMAGE_ICON,
            0,
            0,
            wc.LR_LOADFROMFILE | wc.LR_DEFAULTSIZE,
        )
        self.add()

    def add(self, *_):
        flags = gui.NIF_ICON | gui.NIF_MESSAGE | gui.NIF_TIP
        gui.Shell_NotifyIcon(
            gui.NIM_ADD, (self.window, 1, flags, NOTIFY, self.icon, host.NAME)
        )
        return 0

    def destroy(self, *_):
        self.done.set()
        gui.Shell_NotifyIcon(gui.NIM_DELETE, (self.window, 1))
        gui.PostQuitMessage(0)
        return 0

    def notify(self, hwnd, msg, wparam, event):
        if event in (wc.WM_LBUTTONDBLCLK, 0x405):  # NIN_BALLOONUSERCLICK
            threading.Thread(target=open_server, daemon=True).start()
        if event == wc.WM_RBUTTONUP:
            menu = gui.CreatePopupMenu()
            gui.AppendMenu(
                menu, wc.MF_STRING, 1, text("Ouvrir Ferelix", "Open Ferelix")
            )
            gui.AppendMenu(menu, wc.MF_SEPARATOR, 0, "")
            gui.AppendMenu(
                menu, wc.MF_STRING, 2, text("Fermer Ferelix", "Close Ferelix")
            )
            gui.SetForegroundWindow(hwnd)
            x, y = gui.GetCursorPos()
            choice = gui.TrackPopupMenu(
                menu, wc.TPM_RETURNCMD | wc.TPM_RIGHTBUTTON, x, y, 0, hwnd, None
            )
            gui.DestroyMenu(menu)
            gui.PostMessage(hwnd, wc.WM_NULL, 0, 0)
            if choice == 1:
                threading.Thread(target=open_server, daemon=True).start()
            elif choice == 2:
                n = count()
                prompt = (
                    text(
                        "État des lectures inconnu. Arrêter le serveur ?",
                        "Playback status unknown. Stop the server?",
                    )
                    if n < 0
                    else text(
                        f"Interrompre les lectures en cours ({n}) et arrêter le serveur ?",
                        f"Interrupt active streams ({n}) and stop the server?",
                    )
                )
                if (
                    n
                    and gui.MessageBox(
                        hwnd,
                        prompt,
                        host.NAME,
                        wc.MB_YESNO | wc.MB_ICONWARNING | wc.MB_DEFBUTTON2,
                    )
                    != wc.IDYES
                ):
                    return 0
                if elevate("stop" if n else "stop-idle"):
                    gui.DestroyWindow(hwnd)
        return 0

    def check_notice(self):
        try:
            stamp = int(host.request("notice"))
        except (ValueError, win32api.error, TimeoutError):
            return
        if stamp > self.last_notice:
            self.last_notice = stamp
            gui.Shell_NotifyIcon(
                gui.NIM_MODIFY,
                (self.window, 1, gui.NIF_INFO, 0, 0, "",
                 text("Nouvelle notification administrateur", "New admin notification"),
                 10000, host.NAME, 1),
            )

    def tick(self, hwnd, *_):
        if host.read("Rollback"):
            return 0
        active = host.read("Active")
        if active and active != str(host.CURRENT):
            subprocess.Popen(host.command(active, "relaunch"))
            gui.DestroyWindow(hwnd)
        elif host.state() in (None, win32service.SERVICE_STOPPED):
            self.stopped += 1
            if self.stopped >= 12:
                gui.DestroyWindow(hwnd)
        else:
            self.stopped = 0
            self.check_notice()
            n = count()
            status = (
                text("Démarrage…", "Starting…")
                if n < 0
                else text(f"Lectures en cours : {n}", f"Active streams: {n}")
            )
            gui.Shell_NotifyIcon(
                gui.NIM_MODIFY,
                (hwnd, 1, gui.NIF_TIP, 0, 0, f"Ferelix {host.BUNDLE.name} · {status}"),
            )
        return 0

    def timer(self):
        while not self.done.wait(5):
            gui.PostMessage(self.window, TICK, 0, 0)


def run(action):
    mutex = win32event.CreateMutex(None, False, r"Local\Ferelix.Tray")
    if (
        win32event.WaitForSingleObject(mutex, 5000 if action == "relaunch" else 0)
        == win32event.WAIT_TIMEOUT
    ):
        if action == "open":
            open_server()
        return
    tray = Tray()
    threading.Thread(target=tray.timer, daemon=True).start()
    if action == "open":
        threading.Thread(target=open_server, daemon=True).start()
    gui.PumpMessages()
