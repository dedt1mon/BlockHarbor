"""Observe the JVM of the selected Prism instance, including launches forwarded by IPC."""

import ctypes
import os
import subprocess
import threading
from pathlib import Path

from . import lifecycle
from .sessions import process_alive, process_identity

_LOCK = threading.Lock()
_WATCHING = set()

# Prism supplies its per-instance natives directory and org.prismlauncher.EntryPoint
# to Java. Check those together. Only a start signal and the exit code cross stdout.
_WATCH = r"""
$ErrorActionPreference = 'Stop'
$owner = [Diagnostics.Process]::GetProcessById([int]$env:BH_OWNER_PID)
$needles = $env:BH_PRISM_NATIVES.Split([char]10)
$filter = "(Name='javaw.exe' OR Name='java.exe') AND CommandLine LIKE '%org.prismlauncher.EntryPoint%'"
$passes = 0
while (-not $owner.HasExited) {
    foreach ($row in Get-CimInstance Win32_Process -Filter $filter -Property ProcessId,CommandLine) {
        $line = ([string]$row.CommandLine).Replace('\','/')
        $matchesDir = $false
        foreach ($dir in $needles) {
            $pattern = '(?i)(?:^|[\s"])-Djava\.library\.path="?' + [regex]::Escape($dir.TrimEnd('/')) + '/?"?(?=\s|$)'
            if ([regex]::IsMatch($line, $pattern)) {
                $matchesDir = $true
                break
            }
        }
        if (-not $matchesDir) { continue }
        try {
            $game = [Diagnostics.Process]::GetProcessById([int]$row.ProcessId)
            $null = $game.Handle
        } catch { continue }
        [Console]::WriteLine('GAME ' + $game.Id)
        [Console]::Out.Flush()
        $game.WaitForExit()
        exit $game.ExitCode
    }
    $passes++
    if ($passes % 5 -eq 0) {
        $open = Get-CimInstance Win32_Process -Filter "Name='prismlauncher.exe'" -Property ExecutablePath |
            Where-Object { $_.ExecutablePath -eq $env:BH_PRISM_EXE }
        if (-not $open) { break }
    }
    Start-Sleep -Milliseconds 1300
}
"""


def _names(instance):
    # Prism may use a DOS path if a Unicode path is not representable in the
    # current system code page. The natives subfolder can be created later.
    paths = [instance / "natives"]
    short = ctypes.create_unicode_buffer(32768)
    if ctypes.windll.kernel32.GetShortPathNameW(str(instance), short, len(short)):
        paths.append(Path(short.value) / "natives")
    return "\n".join(dict.fromkeys(p.as_posix() for p in paths))


class ObservedEngine:
    """A known Prism GUI identity, used only while waiting for its game."""
    def __init__(self, identity):
        self.identity = identity
        self.pid = identity["pid"]

    def poll(self):
        return None if process_alive(self.identity) else 0


def engine_process(engine):
    """Find the exact private Prism engine after its CLI forwards through IPC.

    No command lines, accounts, or unrelated Prism installations are inspected.
    An executable basename alone is not sufficient: verify the complete image
    path and capture its birth identity while its query handle is still held.
    The returned object observes the GUI; it never owns or terminates it.
    """
    if os.name != "nt":
        return None
    from ctypes import wintypes

    class ProcessEntry(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
                    ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]

    try:
        expected = Path(engine).resolve()
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        for name in ("Process32FirstW", "Process32NextW"):
            function = getattr(kernel, name)
            function.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
            function.restype = wintypes.BOOL
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        kernel.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL
        snapshot = kernel.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
        if not snapshot or snapshot == ctypes.c_void_p(-1).value:
            return None
        try:
            entry = ProcessEntry()
            entry.dwSize = ctypes.sizeof(entry)
            found = kernel.Process32FirstW(snapshot, ctypes.byref(entry))
            while found:
                if entry.szExeFile.casefold() == expected.name.casefold():
                    handle = kernel.OpenProcess(0x1000, False, entry.th32ProcessID)
                    if handle:
                        try:
                            image = ctypes.create_unicode_buffer(32768)
                            length = wintypes.DWORD(len(image))
                            if (kernel.QueryFullProcessImageNameW(handle, 0, image, ctypes.byref(length))
                                    and Path(image.value).resolve() == expected):
                                identity = process_identity(entry.th32ProcessID)
                                if identity is not None and identity.get("birth") != "unknown":
                                    return ObservedEngine(identity)
                        finally:
                            kernel.CloseHandle(handle)
                found = kernel.Process32NextW(snapshot, ctypes.byref(entry))
        finally:
            kernel.CloseHandle(snapshot)
    except (OSError, AttributeError, ValueError):
        return None
    return None


class ObservedGame:
    """The watcher provides exit status; identity and memory belong to Java."""
    def __init__(self, watcher, pid):
        self.watcher, self.pid = watcher, pid
        self.identity = process_identity(pid)

    def poll(self):
        # A terminated observer is not proof that Minecraft exited. Keep the
        # actual JVM protected even if PowerShell failed after its GAME signal.
        if process_alive(self.identity):
            return None
        # Wait for the observer's exit code if it is still collecting Java's
        # status; assuming zero here could hide a very recent game crash.
        return self.watcher.poll()


def observe(instance, engine, on_game, *, on_waiting=None, on_done=None):
    scope = lifecycle.current_scope()
    lifecycle.check()
    key = str(instance)
    with _LOCK:
        if key in _WATCHING:
            return
        _WATCHING.add(key)

    def watch():
        try:
            with lifecycle.bind(scope):
                observe_game()
        except (OSError, KeyError, lifecycle.OperationCancelled):
            # Optional window observation must not interrupt an authenticated game.
            return
        finally:
            with _LOCK:
                _WATCHING.discard(key)
            if on_done:
                on_done()

    def observe_game():
        release = None
        try:
            shell = (
                Path(os.environ["SystemRoot"])
                / "System32/WindowsPowerShell/v1.0/powershell.exe"
            )
            env = dict(
                os.environ,
                BH_OWNER_PID=str(os.getpid()),
                BH_PRISM_NATIVES=_names(instance),
                BH_PRISM_EXE=str(engine),
            )
            with lifecycle.guard():
                watcher = subprocess.Popen(
                    [
                        str(shell),
                        "-NoLogo",
                        "-NoProfile",
                        "-NonInteractive",
                        "-Command",
                        _WATCH,
                    ],
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                release = lifecycle.own_process(watcher)
            with watcher:
                if on_waiting:
                    on_waiting(watcher)
                response = watcher.stdout.readline().strip().split()
                if len(response) == 2 and response[0] == b"GAME" and response[1].isdigit() and 0 < int(response[1]) < 2**32:
                    on_game(ObservedGame(watcher, int(response[1])))
                watcher.wait()
        finally:
            if release:
                release()

    threading.Thread(target=watch, name="blockharbor-prism-game", daemon=True).start()
