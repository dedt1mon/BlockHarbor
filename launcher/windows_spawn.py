"""Create a Windows JVM suspended and publish ownership before executing it.

The temporary unnamed job protects an incomplete handoff only. After a
successful return its kill-on-close limit has been removed; closing this
launcher or its process handles does not terminate the game. This is not the
cancelable preparation-process ownership in launcher.lifecycle.
"""

from __future__ import annotations

import ctypes
import math
import os
import subprocess
import sys
import threading
from collections.abc import Mapping


CREATE_SUSPENDED = 0x00000004
CREATE_UNICODE_ENVIRONMENT = 0x00000400
EXTENDED_STARTUPINFO_PRESENT = 0x00080000
CREATE_NO_WINDOW = 0x08000000
CREATION_FLAGS = (CREATE_SUSPENDED | CREATE_UNICODE_ENVIRONMENT |
                  EXTENDED_STARTUPINFO_PRESENT | CREATE_NO_WINDOW)
_HANDLE_LIST = 0x00020002
_JOB_LIST = 0x0002000D
_KILL_ON_CLOSE = 0x2000
_INFINITE = 0xFFFFFFFF
_WAIT_OBJECT_0 = 0
_WAIT_TIMEOUT = 258
_ROLLBACK_SECONDS = 5
_ERROR = "Не удалось безопасно завершить подготовку процесса Minecraft."


class UnsupportedHandoff(Exception):
    """A native capability is unavailable, before creation was attempted."""


class SpawnFailure(OSError):
    """An attempted handoff failed; only cleanup_safe permits file cleanup.

    process, when present, owns the original process handle or retains the
    exact exit code obtained from it. The caller may record that proven exit.
    A false cleanup_safe is deliberately conservative, even if closing the
    temporary job probably terminated the child.
    """

    def __init__(self, stage, *, cleanup_safe, process=None, cause=None):
        super().__init__(_ERROR + " Этап: " + stage + ".")
        self.stage = stage
        self.cleanup_safe = bool(cleanup_safe)
        self.process = process
        if getattr(cause, "winerror", None) is not None:
            self.winerror = cause.winerror


class _CreateProcessFailed(OSError):
    """CreateProcess returned FALSE, as opposed to losing a returned child."""


# Fixed Win32 widths keep the layouts reviewable on non-Windows test hosts.
_DWORD = ctypes.c_uint32
_WORD = ctypes.c_uint16
_HANDLE = ctypes.c_void_p
_BOOL = ctypes.c_int32
_SIZE_T = ctypes.c_size_t


class _FileTime(ctypes.Structure):
    _fields_ = [("low", _DWORD), ("high", _DWORD)]


class _StartupInfo(ctypes.Structure):
    _fields_ = [("cb", _DWORD), ("reserved", ctypes.c_void_p),
                ("desktop", ctypes.c_void_p), ("title", ctypes.c_void_p),
                *[(name, _DWORD) for name in ("x", "y", "xsize", "ysize", "xchars", "ychars", "fill", "flags")],
                ("show", _WORD), ("reserved_size", _WORD), ("reserved_bytes", ctypes.c_void_p),
                ("stdin", _HANDLE), ("stdout", _HANDLE), ("stderr", _HANDLE)]


class _StartupInfoEx(ctypes.Structure):
    _fields_ = [("startup", _StartupInfo), ("attributes", ctypes.c_void_p)]


class _ProcessInformation(ctypes.Structure):
    _fields_ = [("process", _HANDLE), ("thread", _HANDLE), ("pid", _DWORD), ("tid", _DWORD)]


class _BasicJobLimits(ctypes.Structure):
    _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64),
                ("flags", _DWORD), ("minimum_working_set", _SIZE_T), ("maximum_working_set", _SIZE_T),
                ("active_processes", _DWORD), ("affinity", _SIZE_T),
                ("priority", _DWORD), ("scheduling", _DWORD)]


class _IoCounters(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint64) for name in ("read_ops", "write_ops", "other_ops", "read_bytes", "write_bytes", "other_bytes")]


class _JobLimits(ctypes.Structure):
    _fields_ = [("basic", _BasicJobLimits), ("io", _IoCounters),
                ("process_memory", _SIZE_T), ("job_memory", _SIZE_T),
                ("peak_process_memory", _SIZE_T), ("peak_job_memory", _SIZE_T)]


def _command_line(command):
    if (not isinstance(command, (tuple, list)) or not command or not command[0]
            or any(not isinstance(arg, str) or "\0" in arg for arg in command)):
        raise ValueError("Недопустимая команда запуска Minecraft.")
    result = subprocess.list2cmdline(command)
    if len(result.encode("utf-16-le")) // 2 + 1 > 32767:
        raise ValueError("Команда запуска Minecraft слишком длинная.")
    return result


def _environment_block(environment):
    if not isinstance(environment, Mapping):
        raise ValueError("Не определено окружение процесса Minecraft.")
    rows = []
    keys = set()
    for key, value in environment.items():
        if (not isinstance(key, str) or not key or not isinstance(value, str)
                or "\0" in key or "\0" in value or "=" in key[1:]):
            raise ValueError("Недопустимое окружение процесса Minecraft.")
        folded = key.upper()
        if folded in keys:
            raise ValueError("Неоднозначные имена переменных окружения Minecraft.")
        keys.add(folded)
        rows.append((folded, key + "=" + value))
    # Windows environment blocks are sorted without case, contain Unicode
    # strings, and have a second NUL even for an empty mapping.
    return "\0".join(row for _, row in sorted(rows)) + "\0\0"


class _Win32:
    def __init__(self):
        if os.name != "nt" or sys.getwindowsversion().major < 10 or ctypes.sizeof(ctypes.c_void_p) != 8:
            raise UnsupportedHandoff("Требуется Windows 10 x64 или новее.")
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        declarations = (
            ("CreateJobObjectW", _HANDLE, [ctypes.c_void_p, ctypes.c_wchar_p]),
            ("SetInformationJobObject", _BOOL, [_HANDLE, ctypes.c_int, ctypes.c_void_p, _DWORD]),
            ("InitializeProcThreadAttributeList", _BOOL, [ctypes.c_void_p, _DWORD, _DWORD, ctypes.POINTER(_SIZE_T)]),
            ("UpdateProcThreadAttribute", _BOOL, [ctypes.c_void_p, _DWORD, _SIZE_T, ctypes.c_void_p, _SIZE_T, ctypes.c_void_p, ctypes.c_void_p]),
            ("DeleteProcThreadAttributeList", None, [ctypes.c_void_p]),
            ("GetCurrentProcess", _HANDLE, []),
            ("DuplicateHandle", _BOOL, [_HANDLE, _HANDLE, _HANDLE, ctypes.POINTER(_HANDLE), _DWORD, _BOOL, _DWORD]),
            ("CreateProcessW", _BOOL, [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_void_p,
                                      _BOOL, _DWORD, ctypes.c_void_p, ctypes.c_wchar_p,
                                      ctypes.POINTER(_StartupInfoEx), ctypes.POINTER(_ProcessInformation)]),
            ("GetProcessTimes", _BOOL, [_HANDLE, *([ctypes.POINTER(_FileTime)] * 4)]),
            ("GetProcessId", _DWORD, [_HANDLE]),
            ("ResumeThread", _DWORD, [_HANDLE]),
            ("WaitForSingleObject", _DWORD, [_HANDLE, _DWORD]),
            ("GetExitCodeProcess", _BOOL, [_HANDLE, ctypes.POINTER(_DWORD)]),
            ("TerminateProcess", _BOOL, [_HANDLE, _DWORD]),
            ("CloseHandle", _BOOL, [_HANDLE]),
        )
        try:
            for name, result, arguments in declarations:
                function = getattr(self.kernel, name)
                function.restype, function.argtypes = result, arguments
        except AttributeError as error:
            raise UnsupportedHandoff("Недоступен API передачи процесса Windows.") from error

    @staticmethod
    def error():
        return ctypes.WinError(ctypes.get_last_error())

    def close(self, handle):
        if handle and not self.kernel.CloseHandle(handle):
            raise self.error()

    def duplicate(self, handle, *, inherit=False):
        result = _HANDLE()
        current = self.kernel.GetCurrentProcess()
        if not self.kernel.DuplicateHandle(current, handle, current, ctypes.byref(result), 0, inherit, 2):
            raise self.error()
        return result.value

    def job(self):
        handle = self.kernel.CreateJobObjectW(None, None)
        if not handle:
            raise self.error()
        return handle

    def kill_on_close(self, job, enabled):
        limits = _JobLimits()
        limits.basic.flags = _KILL_ON_CLOSE if enabled else 0
        if not self.kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            raise self.error()

    def stdio(self, stderr):
        import msvcrt
        handles = []
        try:
            with open(os.devnull, "r+b", buffering=0) as null:
                source = msvcrt.get_osfhandle(null.fileno())
                handles.append(self.duplicate(source, inherit=True))
                handles.append(self.duplicate(source, inherit=True))
                if stderr == subprocess.DEVNULL:
                    error_source = source
                else:
                    fd = stderr if isinstance(stderr, int) else stderr.fileno()
                    if type(fd) is not int or fd < 0:
                        raise ValueError("Недопустимый журнал процесса Minecraft.")
                    error_source = msvcrt.get_osfhandle(fd)
                handles.append(self.duplicate(error_source, inherit=True))
            return handles
        except BaseException:
            for handle in handles:
                try:
                    self.close(handle)
                except OSError:
                    pass
            raise

    def attributes(self, job, handles):
        size = _SIZE_T()
        self.kernel.InitializeProcThreadAttributeList(None, 2, 0, ctypes.byref(size))
        if not size.value or size.value > 1024 * 1024:
            raise self.error()
        buffer = ctypes.create_string_buffer(size.value)
        if not self.kernel.InitializeProcThreadAttributeList(buffer, 2, 0, ctypes.byref(size)):
            raise self.error()
        jobs = (_HANDLE * 1)(job)
        inherited = (_HANDLE * len(handles))(*handles)
        try:
            if not self.kernel.UpdateProcThreadAttribute(buffer, 0, _JOB_LIST, jobs, ctypes.sizeof(jobs), None, None):
                error = self.error()
                if error.winerror in {50, 87, 120}:
                    raise UnsupportedHandoff("Windows не поддерживает назначение job при создании процесса.") from error
                raise error
            if not self.kernel.UpdateProcThreadAttribute(buffer, 0, _HANDLE_LIST, inherited, ctypes.sizeof(inherited), None, None):
                raise self.error()
            # Attribute values must remain alive until the list is destroyed.
            return buffer, jobs, inherited
        except BaseException:
            self.kernel.DeleteProcThreadAttributeList(buffer)
            raise

    def delete_attributes(self, attributes):
        self.kernel.DeleteProcThreadAttributeList(attributes[0])

    def create_process(self, command, cwd, environment, handles, attributes):
        startup = _StartupInfoEx()
        startup.startup.cb = ctypes.sizeof(startup)
        startup.startup.flags = 0x100  # STARTF_USESTDHANDLES.
        startup.startup.stdin, startup.startup.stdout, startup.startup.stderr = handles
        startup.attributes = ctypes.cast(attributes[0], ctypes.c_void_p)
        information = _ProcessInformation()
        command_buffer = ctypes.create_unicode_buffer(command)
        environment_buffer = ctypes.create_unicode_buffer(environment)
        if not self.kernel.CreateProcessW(None, command_buffer, None, None, True, CREATION_FLAGS,
                                          environment_buffer, cwd, ctypes.byref(startup), ctypes.byref(information)):
            original = self.error()
            error = _CreateProcessFailed("CreateProcessW returned FALSE")
            error.winerror = original.winerror
            raise error from original
        return information.process, information.thread, int(information.pid)

    def identity(self, handle, pid):
        actual = int(self.kernel.GetProcessId(handle))
        if actual != pid or not actual:
            raise OSError("Идентификатор созданного процесса не подтверждён.")
        created, ended, kernel, user = (_FileTime() for _ in range(4))
        if not self.kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(ended), ctypes.byref(kernel), ctypes.byref(user)):
            raise self.error()
        birth = (created.high << 32) | created.low
        if birth <= 0:
            raise OSError("Время создания процесса не подтверждено.")
        return {"pid": actual, "birth": str(birth)}

    def resume(self, thread):
        previous = int(self.kernel.ResumeThread(thread))
        if previous == _INFINITE:
            raise self.error()
        if previous != 1:
            raise OSError("Неожиданное состояние приостановленного потока Minecraft.")

    def wait(self, handle, milliseconds):
        status = self.kernel.WaitForSingleObject(handle, milliseconds)
        if status == _WAIT_OBJECT_0:
            return True
        if status == _WAIT_TIMEOUT:
            return False
        raise self.error()

    def exit_code(self, handle):
        code = _DWORD()
        if not self.kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
            raise self.error()
        return int(code.value)

    def terminate(self, handle):
        if not self.kernel.TerminateProcess(handle, 1):
            raise self.error()


def _get_api():
    return _Win32()


class Process:
    """Small Popen-compatible view over an owned native process handle."""

    def __init__(self, api, handle, pid, command):
        self._api, self._handle = api, handle
        self._lock = threading.RLock()
        self.pid, self.args = pid, tuple(command)
        self.identity = None
        self.returncode = None
        self.stdin = self.stdout = self.stderr = None

    def _borrow(self):
        with self._lock:
            if self.returncode is not None:
                return None
            if self._handle is None:
                raise OSError("Дескриптор процесса Minecraft уже закрыт.")
            # A waiter holds only a duplicate process handle, never a job
            # handle. terminate/close remain usable from another thread.
            return self._api.duplicate(self._handle)

    def wait(self, timeout=None):
        if timeout is not None and (not isinstance(timeout, (int, float)) or not math.isfinite(timeout)):
            raise ValueError("Недопустимое время ожидания процесса.")
        handle = self._borrow()
        if handle is None:
            return self.returncode
        milliseconds = _INFINITE if timeout is None else min(_INFINITE - 1, max(0, math.ceil(timeout * 1000)))
        try:
            if not self._api.wait(handle, milliseconds):
                raise subprocess.TimeoutExpired("Minecraft", timeout)
            # WAIT_OBJECT_0 proves termination; exit code 259 is then an
            # ordinary application exit code, not STILL_ACTIVE evidence.
            code = self._api.exit_code(handle)
            with self._lock:
                self.returncode = code
            return code
        finally:
            try:
                self._api.close(handle)
            except BaseException:
                # Releasing an optional duplicate must not replace a proven
                # exit or TimeoutExpired and hide the successful handoff.
                pass

    def poll(self):
        try:
            return self.wait(timeout=0)
        except subprocess.TimeoutExpired:
            return None

    def terminate(self):
        handle = self._borrow()
        if handle is None:
            return
        try:
            try:
                self._api.terminate(handle)
            except OSError:
                if not self._api.wait(handle, 0):
                    raise
                with self._lock:
                    self.returncode = self._api.exit_code(handle)
        finally:
            try:
                self._api.close(handle)
            except BaseException:
                pass

    kill = terminate

    def close(self):
        with self._lock:
            handle, self._handle = self._handle, None
        if handle is not None:
            try:
                self._api.close(handle)
            except BaseException:
                pass

    def __del__(self):
        try:
            self.close()
        except BaseException:
            pass


class PreparedSpawn:
    def __init__(self, api, command, cwd, environment, stderr, checkpoint):
        self._api = api
        self.command = tuple(command)
        self._line, self._environment = _command_line(command), _environment_block(environment)
        self._cwd = os.fspath(cwd)
        if not isinstance(self._cwd, str) or "\0" in self._cwd:
            raise ValueError("Недопустимая папка запуска Minecraft.")
        self._checkpoint = checkpoint
        self._job = self._thread = self._attributes = None
        self._handles = []
        self._started = self._closed = False
        try:
            self._job = api.job()
            api.kill_on_close(self._job, True)
            self._handles = api.stdio(stderr)
            self._attributes = api.attributes(self._job, self._handles)
        except BaseException:
            self.close()
            raise

    def __enter__(self):
        if self._closed:
            raise ValueError("Подготовка процесса уже закрыта.")
        return self

    def __exit__(self, *_):
        self.close()

    def _close_job(self):
        job, self._job = self._job, None
        if job is not None:
            try:
                self._api.close(job)
            except BaseException:
                pass

    def close(self):
        if self._closed:
            return
        self._closed = True
        attributes, self._attributes = self._attributes, None
        if attributes is not None:
            try:
                self._api.delete_attributes(attributes)
            except BaseException:
                pass
        for handle in [self._thread, *self._handles]:
            if handle is not None:
                try:
                    self._api.close(handle)
                except BaseException:
                    pass
        self._thread, self._handles = None, []
        self._close_job()

    def start(self, *, bind, _checkpoint=None):
        if self._started or self._closed or not callable(bind):
            raise ValueError("Недопустимая передача процесса Minecraft.")
        self._started = True
        checkpoint = _checkpoint if _checkpoint is not None else self._checkpoint
        process = None
        candidate = None
        attempted = released = False
        stage = "before-create"

        def point(name):
            nonlocal stage
            stage = name
            if checkpoint is not None:
                checkpoint(name, process)

        try:
            # Allocate the Python owner before asking Windows for handles.
            # An allocation failure after CreateProcess must not lose them.
            candidate = Process(self._api, None, 0, self.command)
            point("before-create")
            attempted = True
            candidate._handle, self._thread, candidate.pid = self._api.create_process(
                self._line, self._cwd, self._environment, self._handles, self._attributes)
            process = candidate
            point("created")
            process.identity = self._api.identity(process._handle, process.pid)
            point("identified")
            if bind(process) is not True:
                raise OSError("Не подтверждена запись владельца процесса Minecraft.")
            point("bound")
            self._api.resume(self._thread)
            point("resumed")
            self._api.kill_on_close(self._job, False)
            released = True
            point("released")
            return process
        except BaseException as error:
            if released:
                # Once the child can survive our exit, no optional checkpoint
                # or context-finalizer error may lose the returned owner.
                return process
            safe = not attempted or isinstance(error, _CreateProcessFailed)
            if process is not None:
                try:
                    process.terminate()
                except BaseException:
                    pass
                self._close_job()
                try:
                    process.wait(timeout=_ROLLBACK_SECONDS)
                    safe = True
                except BaseException:
                    safe = False
                if safe:
                    process.close()  # poll/wait continue to return cached exit.
            else:
                self._close_job()
            raise SpawnFailure(stage, cleanup_safe=safe, process=process, cause=error) from error
        finally:
            self.close()
            if process is None and candidate is not None:
                candidate.close()


def prepare(command, *, cwd, env, stderr, _checkpoint=None):
    """Acquire a suspended-spawn capability without creating a child.

    UnsupportedHandoff may be handled by the caller's legacy protocol. Other
    input/IO errors must be reported, and no fallback is allowed after start.
    """
    return PreparedSpawn(_get_api(), command, cwd, env, stderr, _checkpoint)
