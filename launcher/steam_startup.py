"""Observe Steam without activating it; serialize optional Windows startup.

Only executable paths and Windows session IDs are read. No Steam account data,
command lines, windows, or foreground state are inspected or changed.
"""

from __future__ import annotations

import ctypes
import os
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path


class _ProcessEntry(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260),
    ]


def _canonical(path):
    return os.path.normcase(str(Path(path).resolve()))


class _WindowsSteam:
    def __init__(self):
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        signatures = {
            "CreateMutexW": (wintypes.HANDLE, [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]),
            "WaitForSingleObject": (wintypes.DWORD, [wintypes.HANDLE, wintypes.DWORD]),
            "ReleaseMutex": (wintypes.BOOL, [wintypes.HANDLE]),
            "CloseHandle": (wintypes.BOOL, [wintypes.HANDLE]),
            "CreateToolhelp32Snapshot": (wintypes.HANDLE, [wintypes.DWORD, wintypes.DWORD]),
            "Process32FirstW": (wintypes.BOOL, [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry)]),
            "Process32NextW": (wintypes.BOOL, [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry)]),
            "ProcessIdToSessionId": (wintypes.BOOL, [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]),
            "OpenProcess": (wintypes.HANDLE, [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]),
            "GetExitCodeProcess": (wintypes.BOOL, [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]),
            "QueryFullProcessImageNameW": (wintypes.BOOL, [wintypes.HANDLE, wintypes.DWORD,
                wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]),
        }
        for name, (result, arguments) in signatures.items():
            function = getattr(self.kernel, name)
            function.restype, function.argtypes = result, arguments

    def running(self, executable):
        """True for a live exact image in this session; None if inconclusive."""
        kernel = self.kernel
        expected = _canonical(executable)
        session = wintypes.DWORD()
        if not kernel.ProcessIdToSessionId(os.getpid(), ctypes.byref(session)):
            return None
        snapshot = kernel.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
        if not snapshot or snapshot == ctypes.c_void_p(-1).value:
            return None
        uncertain = False
        try:
            entry = _ProcessEntry()
            entry.dwSize = ctypes.sizeof(entry)
            found = kernel.Process32FirstW(snapshot, ctypes.byref(entry))
            while found:
                if entry.szExeFile.casefold() == Path(executable).name.casefold():
                    candidate_session = wintypes.DWORD()
                    if not kernel.ProcessIdToSessionId(entry.th32ProcessID, ctypes.byref(candidate_session)):
                        uncertain = True
                    elif candidate_session.value == session.value:
                        handle = kernel.OpenProcess(0x1000, False, entry.th32ProcessID)
                        if not handle:
                            # A process that exited between snapshot and query
                            # is absent; access denied does not prove absence.
                            uncertain |= ctypes.get_last_error() != 87
                        else:
                            try:
                                code = wintypes.DWORD()
                                if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
                                    uncertain = True
                                elif code.value == 259:  # STILL_ACTIVE
                                    image = ctypes.create_unicode_buffer(32768)
                                    length = wintypes.DWORD(len(image))
                                    if not kernel.QueryFullProcessImageNameW(handle, 0, image, ctypes.byref(length)):
                                        uncertain = True
                                    elif _canonical(image.value) == expected:
                                        return True
                                    else:
                                        # Another installation can share the
                                        # same Steam IPC endpoint. Do not send
                                        # it a command through a second EXE.
                                        uncertain = True
                            finally:
                                kernel.CloseHandle(handle)
                found = kernel.Process32NextW(snapshot, ctypes.byref(entry))
            if ctypes.get_last_error() != 18:  # ERROR_NO_MORE_FILES
                uncertain = True
            return None if uncertain else False
        finally:
            kernel.CloseHandle(snapshot)


@contextmanager
def startup_guard(executable):
    """Yield permission for one quiet spawn, never a command to existing Steam.

    The session-local mutex covers check plus CreateProcess. A concurrent
    launcher simply skips this optional startup; it never delays its UI.
    Unknown native state also skips startup instead of risking activation.
    """
    api, mutex, acquired, ready = None, None, False, False
    try:
        if os.name == "nt":
            try:
                api = _WindowsSteam()
                mutex = api.kernel.CreateMutexW(None, False, "Local\\BlockHarbor.SteamStartup.v1")
                if mutex:
                    result = api.kernel.WaitForSingleObject(mutex, 0)
                    acquired = result in (0, 0x80)  # WAIT_OBJECT_0 / WAIT_ABANDONED
                    if acquired:
                        ready = api.running(executable) is False
            except (OSError, AttributeError, ValueError):
                ready = False
        # Keep the spawn outside the setup exception handler: a real launch
        # failure must still reach the caller's existing error handling.
        yield ready
    finally:
        if api and mutex:
            if acquired:
                api.kernel.ReleaseMutex(mutex)
            api.kernel.CloseHandle(mutex)
