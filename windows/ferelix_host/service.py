"""SCM host. Keep the ASGI process, FFmpeg and the control pipe in one lifetime."""

import logging
import os
import subprocess
import threading
import time
from logging.handlers import RotatingFileHandler
from uuid import uuid4

import pywintypes
import servicemanager
import win32api
import win32file
import win32job
import win32pipe
import win32security
import win32service
import win32serviceutil

from . import system as host

logger = logging.getLogger(__name__)


def bind_job():
    job = win32job.CreateJobObject(None, f"Ferelix-{uuid4()}")
    kind = win32job.JobObjectExtendedLimitInformation
    limits = win32job.QueryInformationJobObject(job, kind)
    limits["BasicLimitInformation"]["LimitFlags"] |= (
        win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    )
    win32job.SetInformationJobObject(job, kind, limits)
    win32job.AssignProcessToJobObject(job, win32api.GetCurrentProcess())
    return job


def status_pipe():
    security = pywintypes.SECURITY_ATTRIBUTES()
    # Local users can query status. Only the service can create instances.
    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), 0x0008)
    owner = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
    sid = win32security.ConvertSidToStringSid(owner)
    security.SECURITY_DESCRIPTOR = (
        win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
            f"D:P(A;;GA;;;{sid})(A;;0x12019b;;;AU)", 1
        )
    )
    return win32pipe.CreateNamedPipe(
        host.PIPE,
        win32pipe.PIPE_ACCESS_DUPLEX | 0x80000,
        8,
        1,
        256,
        256,
        2000,
        security,
    )


def administrator(pipe):
    win32security.ImpersonateNamedPipeClient(pipe)
    try:
        admins = win32security.CreateWellKnownSid(
            win32security.WinBuiltinAdministratorsSid
        )
        return win32security.CheckTokenMembership(None, admins)
    finally:
        win32security.RevertToSelf()


class Service(win32serviceutil.ServiceFramework):
    _svc_name_ = host.NAME
    _svc_display_name_ = "Ferelix Server"

    def __init__(self, args):
        super().__init__(args)
        self.stop = threading.Event()
        self.report = (-1, False, 0)
        self.serial = self.ack = 0

    def SvcStop(self):
        self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING, waitHint=30000)
        self.stop.set()

    SvcShutdown = SvcStop

    def send(self, command):
        self.child.stdin.write(command + "\n")
        self.child.stdin.flush()

    def reports(self):
        for line in self.child.stdout:
            match line.split():
                case ["FERELIX", count, drained, ack] if (
                    count.isdecimal() and ack.isdecimal()
                ):
                    self.report = (int(count), drained == "1", time.monotonic())
                    if int(ack):
                        self.ack = int(ack)

    def serve_client(self, pipe):
        code = host.read_byte(pipe, 2)[0]
        if code == 3:
            try:
                stamp = (host.DATA / "admin-notice").stat().st_mtime_ns
            except OSError:
                stamp = 0
            win32file.WriteFile(pipe, f"{stamp}\n".encode())
            host.read_byte(pipe, 2)
            return
        if code:
            if code not in (1, 2) or not administrator(pipe):
                return
            self.serial += 1
            self.send(f"{'drain' if code == 1 else 'cancel'} {self.serial}")
            for _ in range(50):
                if self.ack == self.serial:
                    break
                time.sleep(0.1)
            else:
                self.send("cancel 0")
                return
        count, drained, reported = self.report
        result = (
            "idle"
            if drained
            else str(count if time.monotonic() - reported < 10 else -1)
        )
        win32file.WriteFile(pipe, (result + "\n").encode())
        # Wait for the reader to close before disconnecting and discarding the buffer.
        host.read_byte(pipe, 2)

    def listen(self, pipe):
        while not self.stop.is_set():
            try:
                try:
                    win32pipe.ConnectNamedPipe(pipe, None)
                except pywintypes.error as exc:
                    if exc.winerror != 535:
                        raise
                self.serve_client(pipe)
            except pywintypes.error as exc:
                if exc.winerror not in (109, 232, 233):
                    logger.exception("Control pipe")
            except TimeoutError:
                pass
            finally:
                try:
                    win32pipe.DisconnectNamedPipe(pipe)
                except pywintypes.error:
                    pass

    def SvcDoRun(self):
        try:
            self.job = bind_job()
            pipe = status_pipe()
            self.child = subprocess.Popen(
                host.server_args(),
                cwd=host.BUNDLE / "server",
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            for target, args in [
                (self.reports, ()),
                (self.listen, (pipe,)),
                (self.errors, ()),
            ]:
                threading.Thread(target=target, args=args, daemon=True).start()
            while not self.stop.wait(0.2):
                if self.child.poll() is not None:
                    raise RuntimeError(f"Server exited: {self.child.returncode}")
            if self.child.poll() is None:
                self.send("stop")
                try:
                    self.child.wait(timeout=25)
                except subprocess.TimeoutExpired:
                    self.child.kill()
        except Exception:
            logger.exception("Service failure")
            # Setup owns recovery until activation. A crash here would also queue
            # an SCM restart ten seconds later, even after rollback succeeded.
            if host.read("Rollback") or not host.read("Active"):
                return
            os._exit(1)

    def errors(self):
        for line in self.child.stderr:
            logger.warning("%s", line.rstrip())


def run():
    logging.basicConfig(
        handlers=[
            RotatingFileHandler(
                host.DATA / "logs/service.log",
                maxBytes=4_000_000,
                backupCount=1,
                encoding="utf-8",
            )
        ]
    )
    servicemanager.Initialize()
    servicemanager.PrepareToHostSingle(Service)
    servicemanager.StartServiceCtrlDispatcher()
