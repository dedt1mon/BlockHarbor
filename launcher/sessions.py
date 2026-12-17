"""Coordinate launcher windows and independent runs of the same logical build.

The OS releases locks after crashes. Process creation times distinguish a still
running JVM from a recycled PID; a surviving JVM keeps its build protected even
if its launcher was terminated. No account credentials or command lines are kept.
"""

from __future__ import annotations

import errno
import ctypes
import itertools
import json
import os
import re
import secrets
import stat
import sys
import threading
import time
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

from . import lifecycle
from .startup_wait import StartupCancelled, StartupWait
from .store import Store

_PROFILE_ID = re.compile(r"[a-f0-9]{32}\Z")
MAX_RUNS = 128
_LEGACY_GUARD = "BlockHarborRunGuard/1"


class _DarwinProcessInfo(ctypes.Structure):
    # Public libproc PROC_PIDTBSDINFO ABI from Apple's bsd/sys/proc_info.h.
    # Names and credentials are never retained or exported.
    _fields_ = [
        ("flags", ctypes.c_uint32), ("status", ctypes.c_uint32),
        ("exit_status", ctypes.c_uint32), ("pid", ctypes.c_uint32),
        ("parent_pid", ctypes.c_uint32), ("credentials", ctypes.c_uint32 * 7),
        ("names", ctypes.c_char * 48), ("files_and_groups", ctypes.c_uint32 * 5),
        ("nice", ctypes.c_int32), ("start_seconds", ctypes.c_uint64),
        ("start_microseconds", ctypes.c_uint64),
    ]


@lru_cache(maxsize=1)
def _darwin_pidinfo():
    library = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    function = library.proc_pidinfo
    function.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64,
                         ctypes.c_void_p, ctypes.c_int]
    function.restype = ctypes.c_int
    return function


def _darwin_process_identity(pid):
    if pid >= 2**31:
        return None  # Darwin pid_t is signed, unlike the Windows DWORD above.
    info = _DarwinProcessInfo()
    try:
        count = _darwin_pidinfo()(pid, 3, 0, ctypes.byref(info), ctypes.sizeof(info))
        if count == ctypes.sizeof(info) and info.pid == pid:
            if info.status == 5:  # SZOMB: an unreaped exit is no longer a game.
                return None
            if info.start_seconds and info.start_microseconds < 1_000_000:
                return {"pid": pid, "birth": "darwin:%d:%d" % (
                    info.start_seconds, info.start_microseconds)}
    except (OSError, AttributeError):
        pass
    # A denied/short libproc read must not make a possibly running JVM disappear.
    # Unlike /proc, kill(pid, 0) exists on macOS. Preserve conservative ownership
    # if the creation timestamp is unavailable, just as on Windows/Linux.
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return None
    except PermissionError:
        pass
    return {"pid": pid, "birth": "unknown"}


def process_identity(pid):
    if type(pid) is not int or not 0 < pid < 2**32:
        return None
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.GetProcessTimes.argtypes = [wintypes.HANDLE, *([ctypes.POINTER(wintypes.FILETIME)] * 4)]
        kernel.GetProcessTimes.restype = wintypes.BOOL
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        # SYNCHRONIZE | QUERY_LIMITED_INFORMATION. A retained process object may
        # have exited with code 259, so its wait state is the authoritative test.
        handle = kernel.OpenProcess(0x100000 | 0x1000, False, pid)
        if not handle:
            # Only an absent/invalid PID proves exit. Resource exhaustion and
            # other query failures must not release a surviving game's files.
            return None if ctypes.get_last_error() == 87 else {"pid": pid, "birth": "unknown"}
        try:
            state = kernel.WaitForSingleObject(handle, 0)
            if state == 0:  # WAIT_OBJECT_0
                return None
            if state != 258:  # Only WAIT_TIMEOUT establishes a live process.
                return {"pid": pid, "birth": "unknown"}
            created, ended, system, user = (wintypes.FILETIME() for _ in range(4))
            if not kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(ended), ctypes.byref(system), ctypes.byref(user)):
                return {"pid": pid, "birth": "unknown"}
            birth = str((created.dwHighDateTime << 32) | created.dwLowDateTime)
            return {"pid": pid, "birth": birth}
        finally:
            kernel.CloseHandle(handle)
    if sys.platform == "darwin":
        return _darwin_process_identity(pid)
    try:
        raw = (Path("/proc") / str(pid) / "stat").read_text()
        fields = raw[raw.rfind(")") + 2:].split()
        if fields[0] in {"Z", "X"}:
            return None
        return {"pid": pid, "birth": fields[19]}
    except FileNotFoundError:
        return None
    except (OSError, IndexError):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return None
        except PermissionError:
            pass
        return {"pid": pid, "birth": "unknown"}


def process_alive(identity):
    if not isinstance(identity, dict) or type(identity.get("pid")) is not int or not isinstance(identity.get("birth"), str):
        return False
    current = process_identity(identity["pid"])
    return bool(current and (current["birth"] == "unknown" or current == identity))


def atomic_json(path, value):
    if path.is_symlink() or path.resolve().parent != path.parent.resolve():
        raise ValueError("Файл состояния окна перенаправлен.")
    temp = path.with_name(path.name + "." + secrets.token_hex(6) + ".tmp")
    created = False
    try:
        with temp.open("x", encoding="utf-8") as output:
            created = True
            json.dump(value, output, ensure_ascii=False, separators=(",", ":"))
            output.flush()
            os.fsync(output.fileno())
        # External readers and antivirus scanners may briefly hold a handle
        # without FILE_SHARE_DELETE. A tiny bounded retry preserves atomic
        # replacement instead of leaving a stale "preparing" game claim.
        for attempt in range(6):
            try:
                _replace_record(temp, path)
                break
            except OSError as error:
                if getattr(error, "winerror", None) not in {5, 32, 33} or attempt == 5:
                    raise
                time.sleep(min(.01 * (attempt + 1), .05))
    finally:
        if created:
            temp.unlink(missing_ok=True)


def _windows_record_change(path, target=None):
    """Publish/unlink with POSIX semantics while existing snapshots stay valid.

    MoveFileEx (os.replace) rejects an open destination even when every reader
    shares DELETE. The POSIX rename/disposition classes preserve open snapshots;
    unsupported filesystems retain the ordinary atomic operation and its retry.
    """
    import ctypes
    from ctypes import wintypes

    class AttributeTagInfo(ctypes.Structure):
        _fields_ = [("FileAttributes", ctypes.c_uint32), ("ReparseTag", ctypes.c_uint32)]

    class RenameInfo(ctypes.Structure):
        _fields_ = [("Flags", ctypes.c_uint32), ("RootDirectory", ctypes.c_void_p),
            ("FileNameLength", ctypes.c_uint32), ("FileName", ctypes.c_uint16 * 1)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    kernel.GetFileType.argtypes = [wintypes.HANDLE]
    kernel.GetFileType.restype = wintypes.DWORD
    kernel.GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.GetFileInformationByHandleEx.restype = wintypes.BOOL
    kernel.SetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.SetFileInformationByHandle.restype = wintypes.BOOL
    # DELETE | FILE_READ_ATTRIBUTES; non-inheritable and never follow a leaf
    # reparse point. Readers must still grant DELETE sharing; ACLs still apply.
    handle = kernel.CreateFileW(str(path.absolute()), 0x10000 | 0x80, 1 | 2 | 4, None, 3, 0x00200000, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        info = AttributeTagInfo()
        if not kernel.GetFileInformationByHandleEx(handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        if kernel.GetFileType(handle) != 1 or info.FileAttributes & (0x10 | 0x400):
            raise ValueError("Файл состояния окна перенаправлен.")
        if target is None:
            # FILE_DISPOSITION_DELETE | FILE_DISPOSITION_POSIX_SEMANTICS.
            disposition = ctypes.c_uint32(1 | 2)
            changed = kernel.SetFileInformationByHandle(handle, 21, ctypes.byref(disposition), ctypes.sizeof(disposition))
        else:
            # DWORD sizes and the UTF-16 byte count are independent of Python's
            # wchar_t width; HANDLE retains its native pointer alignment.
            name = str(target.absolute()).encode("utf-16-le")
            buffer = ctypes.create_string_buffer(max(ctypes.sizeof(RenameInfo), RenameInfo.FileName.offset + len(name) + 2))
            rename = RenameInfo.from_buffer(buffer)
            rename.Flags = 1 | 2  # REPLACE_IF_EXISTS | POSIX_SEMANTICS, never IGNORE_READONLY.
            rename.RootDirectory = None
            rename.FileNameLength = len(name)
            ctypes.memmove(ctypes.addressof(buffer) + RenameInfo.FileName.offset, name, len(name))
            changed = kernel.SetFileInformationByHandle(handle, 22, buffer, len(buffer))
        if changed:
            return True
        error = ctypes.get_last_error()
        if error in {1, 50, 87, 120}:  # Unsupported information class/API/filesystem.
            return False
        raise ctypes.WinError(error)
    finally:
        kernel.CloseHandle(handle)


def _replace_record(source, target):
    if os.name == "nt" and _windows_record_change(source, target):
        return
    os.replace(source, target)


def _unlink_record(path):
    if os.name == "nt":
        try:
            if _windows_record_change(path):
                return
        except FileNotFoundError:
            return
    path.unlink(missing_ok=True)


def _record_reader(path):
    """Read a stable snapshot without preventing another window's atomic swap."""
    if os.name != "nt":
        return path.open("rb")

    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    # Share read and delete/rename, but not in-place writes. OPEN_REPARSE_POINT
    # lets us reject a last-component reparse point on the actual opened file.
    handle = kernel.CreateFileW(str(path), 0x80000000, 1 | 4, None, 3, 0x00200000, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY | os.O_NOINHERIT)
    except BaseException:
        kernel.CloseHandle(handle)
        raise
    # open_osfhandle transfers ownership to the CRT descriptor. From here,
    # exactly one fd/file close owns the native handle, including failures.
    try:
        reader = os.fdopen(descriptor, "rb")
    except BaseException:
        os.close(descriptor)
        raise
    try:
        info = os.fstat(reader.fileno())
        if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("Файл состояния окна перенаправлен.")
    except BaseException:
        reader.close()
        raise
    return reader


def read_record(path):
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 65536:
            return {}
        with _record_reader(path) as reader:
            raw = reader.read(65537)
        if len(raw) > 65536:
            return {}
        value = json.loads(raw.decode("utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, UnicodeError):
        return {}


def remove_record(path):
    """Remove an owned record despite a short Windows reader/scanner handle.

    The caller still owns its session/operation lock or verified handoff; this
    helper does not revoke another session's record or ignore persistent denial.
    """
    for attempt in range(6):
        try:
            _unlink_record(path)
            return
        except OSError as error:
            if getattr(error, "winerror", None) not in {5, 32, 33} or attempt == 5:
                raise
            time.sleep(min(.01 * (attempt + 1), .05))


class FileMutex:
    """Nonblocking advisory byte lock, compatible with the older launcher lock."""

    def __init__(self, path, *, shared=False, create=True):
        self.path, self.shared, self.create = Path(path), shared, create
        self.handle = None
        self._windows = None

    def _lock_windows(self, fd):
        import ctypes
        import msvcrt
        from ctypes import wintypes

        class Overlapped(ctypes.Structure):
            _fields_ = [("Internal", ctypes.c_size_t), ("InternalHigh", ctypes.c_size_t), ("Offset", wintypes.DWORD), ("OffsetHigh", wintypes.DWORD), ("hEvent", wintypes.HANDLE)]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.LockFileEx.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(Overlapped)]
        kernel.LockFileEx.restype = wintypes.BOOL
        kernel.UnlockFileEx.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(Overlapped)]
        kernel.UnlockFileEx.restype = wintypes.BOOL
        overlapped = Overlapped()  # Offset zero, hEvent NULL; synchronous CRT handle.
        native = msvcrt.get_osfhandle(fd)
        if kernel.LockFileEx(native, 1 | (0 if self.shared else 2), 0, 1, 0, ctypes.byref(overlapped)):
            self._windows = kernel, native, overlapped
            return True
        error = ctypes.get_last_error()
        # Only ERROR_LOCK_VIOLATION means another owner holds this byte range.
        # WinError(5) also maps to errno.EACCES, but is an access/ACL failure,
        # not evidence that an older launcher is running.
        if error == 33:
            return False
        raise ctypes.WinError(error)

    @staticmethod
    def _lock_posix(handle, shared):
        import fcntl

        try:
            fcntl.flock(handle, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                return False
            raise
        return True

    def acquire(self):
        if self.handle is not None:
            return True
        if self.create:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.is_symlink() or self.path.resolve().parent != self.path.parent.resolve():
            raise ValueError("Файл блокировки перенаправлен.")
        fd = os.open(self.path, os.O_RDWR | (os.O_CREAT if self.create else 0)
                     | getattr(os, "O_NOFOLLOW", 0), 0o600)
        handle = os.fdopen(fd, "r+b", buffering=0)
        try:
            if os.name == "nt":
                acquired = self._lock_windows(fd)
            else:
                acquired = self._lock_posix(handle, self.shared)
        except BaseException:
            handle.close()
            raise
        if not acquired:
            handle.close()
            return False
        self.handle = handle
        return True

    def close(self):
        if self.handle is not None:
            handle, self.handle = self.handle, None
            windows, self._windows = self._windows, None
            try:
                if windows is not None:
                    import ctypes
                    kernel, native, overlapped = windows
                    if not kernel.UnlockFileEx(native, 0, 1, 0, ctypes.byref(overlapped)):
                        raise ctypes.WinError(ctypes.get_last_error())
            finally:
                handle.close()

    def __del__(self):
        try:
            self.close()
        except (OSError, AttributeError, ImportError):
            pass


class SessionBusy(ValueError):
    """A peer owns a file transaction; read-only window startup may continue."""


class WindowStore(Store):
    """Keep the selected build local, and the launcher slot's player persistent."""
    LOCAL = Store.PLAYER_FIELDS | {"active"}

    def __init__(self, root, *, recover=True, player_slot=1):
        if type(player_slot) is not int or not 1 <= player_slot <= MAX_RUNS:
            raise ValueError("Неверный номер окна лаунчера.")
        self.player_slot = player_slot
        self.local = {}
        self.local_lock = threading.RLock()
        super().__init__(root, recover=recover)
        if player_slot != 1:
            # Seed a new window once from the upgraded player's defaults.
            # No credentials or wardrobe IDs are duplicated. The marker also
            # preserves fields that were deliberately left empty on first run.
            marker = "launcherPlayer:" + str(player_slot) + ":initialized"
            with self.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute("INSERT OR IGNORE INTO settings VALUES (?, '1')", (marker,)).rowcount:
                    db.executemany("INSERT OR IGNORE INTO settings SELECT ?,value FROM settings WHERE key=?",
                                   [(self.player_key(key), key) for key in self.PLAYER_FIELDS])
        values = super().settings()
        # Piggyback on the settings already read for this desktop slot. Only
        # appearance keys may survive here, never session/account information.
        self.opening_appearance = self._appearance_fields(values)
        self.local = {key: values.get(self.player_key(key)) for key in self.LOCAL}

    @staticmethod
    def _appearance_fields(values):
        return {
            k: v for k, v in values.items()
            if k in {"uiTheme", "uiAccent", "uiThemeColor", "uiAccentColor", "uiSurfaceColor",
                     "uiTextColor", "uiSeason", "uiScale"} or k.startswith("uiDetail:")
        }

    def remember(self, values):
        with self.local_lock:
            self.local.update({k: str(v) if v is not None else None for k, v in values.items() if k in self.LOCAL})

    def get(self, key, default=""):
        if key in self.LOCAL:
            with self.local_lock:
                value = self.local.get(key)
                return default if value is None else value
        return super().get(key, default)

    def settings(self):
        values = {k: v for k, v in super().settings().items() if not k.startswith("launcherPlayer:")}
        with self.local_lock:
            for key, value in self.local.items():
                if value is None:
                    values.pop(key, None)
                else:
                    values[key] = value
        return values

    def set_many(self, values):
        super().set_many(dict(self.player_items(values)))
        self.remember(values)
        # Publish one immutable snapshot only after a committed preferences write.
        fields = self._appearance_fields(values)
        if fields and hasattr(self, "opening_appearance"):
            with self.local_lock:
                self.opening_appearance = {**self.opening_appearance, **fields}

    def _create(self, db, *args, **kwargs):
        pid = super()._create(db, *args, **kwargs)
        if kwargs.get("activate", True):
            self.remember({"active": pid})
        return pid

    def move_profile(self, pid, *, restore=False):
        result = super().move_profile(pid, restore=restore)
        if not restore and self.get("active") == pid:
            self.remember({"active": super().get("active")})
        return result


class SessionCoordinator:
    def __init__(self, root, *, startup_timeout=30, legacy_timeout=190, startup_status=None, startup_cancel=None):
        self.root = Path(root).resolve()
        self.directory = self.root / "launcher-sessions"
        self.directory.mkdir(parents=True, exist_ok=True)
        if self.directory.is_symlink() or self.directory.resolve().parent != self.root:
            raise ValueError("Каталог сеансов перенаправлен.")
        self.session = secrets.token_hex(12)
        self.owner = process_identity(os.getpid())
        self.claims = {}
        # Development may supplement lost session rows from durable execution
        # journals. Stable never installs a provider or changes its disk schema.
        self.supplemental_runs = None
        self.guard_paths = set()
        self.record_lock = threading.RLock()
        self.thread_lock = threading.RLock()
        self.depth = 0
        self.operation_lock = FileMutex(self.directory / "operations.lock")
        self.legacy = FileMutex(self.root / "activation-v10" / ".session" / "owner.lock", shared=True)
        self.slot_lock = None
        self.slot = 0
        self.path = None
        self.closed = False
        self.recover = None
        # The installer can start the new application from its Finish page just
        # before the helper exits. Wait without holding any lifetime/session lock,
        # otherwise the installer's running-app check would wait on this process.
        deadline = time.monotonic() + startup_timeout
        while True:
            try:
                self._require_no_update()
                break
            except ValueError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)
        try:
            self._acquire_legacy(legacy_timeout, startup_status, startup_cancel)
            with self.registry():
                self._require_no_update()
                self._prune_guards()
                for slot in range(1, 129):
                    candidate = FileMutex(self.directory / (str(slot) + ".lock"))
                    old = read_record(self.directory / (str(slot) + ".json"))
                    previous_profiles = old.get("profiles", {})
                    if isinstance(previous_profiles, dict) and any(process_alive(row.get("process")) for row in previous_profiles.values() if isinstance(row, dict)):
                        continue
                    if candidate.acquire():
                        self.slot, self.slot_lock = slot, candidate
                        break
                if not self.slot:
                    raise ValueError("Открыто слишком много окон BlockHarbor. Закрой неиспользуемые окна.")
                self.path = self.directory / (str(self.slot) + ".json")
                self._save()
        except BaseException:
            self.close()
            raise

    def _acquire_legacy(self, timeout, status, cancel):
        if cancel is not None and cancel.is_set():
            raise StartupCancelled()
        if self.legacy.acquire():
            return
        # Version 2.0 can keep its HTTP process alive for three minutes after
        # the browser window closes. Wait for its real OS lock to be released;
        # never delete/recreate owner.lock or trust leftover metadata to unlock it.
        deadline = time.monotonic() + max(0, timeout)
        message = (
            "Ожидаем освобождения файлов BlockHarbor. Новое окно откроется автоматически.\n\n"
            "Если предыдущая версия ещё открыта, закрой её и запущенный через неё Minecraft. "
            "После закрытия старого окна завершение может занять до трёх минут."
        )
        wait_window = StartupWait() if status is None else None
        report = wait_window.update if wait_window is not None else status
        try:
            while True:
                if (cancel is not None and cancel.is_set()) or report(message) is False:
                    raise StartupCancelled()
                self._require_no_update()
                if self.legacy.acquire():
                    return
                if time.monotonic() >= deadline:
                    raise ValueError(
                        "Файлы BlockHarbor всё ещё заняты. Закрой предыдущую версию лаунчера "
                        "и запущенные через неё игры, затем открой BlockHarbor снова."
                    )
                time.sleep(0.1)
        finally:
            if wait_window is not None:
                wait_window.close()

    @property
    def namespace(self):
        return "" if self.slot == 1 else "window-" + str(self.slot)

    @contextmanager
    def registry(self):
        lifecycle.check()
        mutex = FileMutex(self.directory / "registry.lock")
        deadline = time.monotonic() + 15
        while not mutex.acquire():
            lifecycle.check()
            if time.monotonic() >= deadline:
                raise ValueError("Другое окно запускается. Повтори запуск BlockHarbor.")
            lifecycle.wait(0.05)
        try:
            lifecycle.check()
            yield
        finally:
            mutex.close()

    def _guard_path(self, run_id):
        # Numeric records remain readable by versions before per-run claims.
        # The high namespace can never collide with launcher slots 1..128.
        return self.directory / (str((1 << 128) + int(run_id, 16)) + ".json")

    def _prune_guards(self):
        """Remove only our stale compatibility records while registry is held."""
        for path in itertools.islice(self.directory.glob("*.json"), 512):
            if not path.stem.isdecimal() or len(path.stem) < 30:
                continue
            row = read_record(path)
            run_id = row.get("runId")
            if (row.get("compatibility") != _LEGACY_GUARD
                    or not isinstance(run_id, str) or not _PROFILE_ID.fullmatch(run_id)
                    or path != self._guard_path(run_id)):
                continue
            slot = row.get("launcherSlot")
            owner = read_record(self.directory / (str(slot) + ".json")) if type(slot) is int and 1 <= slot <= 128 else {}
            if owner.get("session") == row.get("session") and process_alive(owner.get("owner")):
                # attach() can replace a dead preparing/observer identity with
                # Java without taking registry. Let live owners clean their own
                # records, avoiding a prune racing that publication.
                continue
            profiles = row.get("profiles", {})
            if isinstance(profiles, dict) and not any(
                process_alive(info.get("process")) for info in profiles.values() if isinstance(info, dict)
            ):
                remove_record(path)

    def _save(self, *, orphan=False):
        with self.record_lock:
            if self.path is not None:
                guards = {}
                for run_id, info in self.claims.items():
                    profile = info.get("profile", run_id)
                    if run_id == profile:
                        continue  # Old one-claim-per-profile rows already guard themselves.
                    identity = info.get("process") or (None if orphan else self.owner)
                    guards[self._guard_path(run_id)] = {
                        "format": 1, "compatibility": _LEGACY_GUARD, "runId": run_id,
                        "session": self.session, "launcherSlot": self.slot, "owner": None,
                        "profiles": {profile: {"stage": info.get("stage", "preparing"), "process": identity}},
                    }
                created = set(guards) - self.guard_paths
                extra = sum(not path.exists() for path in created) + (not self.path.exists())
                if extra and sum(1 for _ in itertools.islice(self.directory.glob("*.json"), 257)) + extra > 256:
                    # An old reader truncates before filtering update/stale
                    # records. Leave no active guard beyond that scan limit.
                    raise ValueError("Открыто слишком много окон BlockHarbor или Minecraft. Закрой неиспользуемые окна.")
                try:
                    # Publish protection before the main record. If publishing a
                    # preparing claim fails, no live-parent guard may be left behind.
                    for path, row in guards.items():
                        atomic_json(path, row)
                    atomic_json(self.path, {"format": 1, "session": self.session,
                                           "owner": None if orphan else self.owner, "profiles": dict(self.claims)})
                except BaseException:
                    for path in created:
                        try:
                            remove_record(path)
                        except OSError:
                            pass
                    raise
                obsolete = self.guard_paths - set(guards)
                self.guard_paths.update(guards)
                for path in obsolete:
                    remove_record(path)
                    self.guard_paths.discard(path)

    def _records(self):
        for path in list(self.directory.glob("*.json"))[:256]:
            if not path.stem.isdecimal():
                continue
            row = read_record(path)
            if row.get("compatibility") == _LEGACY_GUARD:
                continue
            live = process_alive(row.get("owner"))
            yield row, live

    @staticmethod
    def _runs(row, owner_live):
        """Read new per-run rows and old one-row-per-profile records alike."""
        records = row.get("profiles", {})
        if not isinstance(records, dict):
            return
        for run_id, info in records.items():
            if not isinstance(run_id, str) or not _PROFILE_ID.fullmatch(run_id) or not isinstance(info, dict):
                continue
            profile = info.get("profile", run_id)
            slot = info.get("slot", 0)
            if (not isinstance(profile, str) or not _PROFILE_ID.fullmatch(profile)
                    or type(slot) is not int or not 0 <= slot < MAX_RUNS):
                continue
            child_alive = process_alive(info.get("process"))
            if owner_live or child_alive:
                yield {"runId": run_id, "profile": profile, "slot": slot,
                       "stage": info.get("stage", "preparing"), "process": info.get("process"),
                       "session": row.get("session"), "ownerLive": owner_live,
                       "processAlive": child_alive}

    def active_runs(self, profile_id=None):
        """Return reserved run/slot identities for internal workspace management.

        Unlike snapshot(), this includes process identities. These records are
        not needed by the browser UI and contain no accounts or command lines.
        A live owner retains its reservation until its process observer releases
        it; after owner exit only genuinely surviving processes retain slots.
        """
        runs = [run for row, live in self._records() for run in self._runs(row, live)]
        return [run for run in self._merge_runs(runs)
                if profile_id is None or run["profile"] == profile_id]

    def _merge_runs(self, runs):
        provider = getattr(self, "supplemental_runs", None)
        if provider is None:
            return runs
        supplemental = provider()
        if not isinstance(supplemental, list) or len(supplemental) > MAX_RUNS * 32:
            raise ValueError("Не удалось проверить дополнительные записи запущенных игр.")
        by_binding = {}
        for run in runs:
            if not isinstance(run.get("session"), str) or not re.fullmatch(r"[a-f0-9]{24}", run["session"]):
                continue  # Preserve old/corrupt reservations without guessing a match.
            key = tuple(run.get(field) for field in ("runId", "profile", "slot", "session"))
            by_binding.setdefault(key, []).append(run)
        for extra in supplemental:
            process = extra.get("process") if isinstance(extra, dict) else None
            if (not isinstance(extra, dict)
                    or not {"runId", "profile", "slot", "stage", "process", "session", "ownerLive", "processAlive"}.issubset(extra)
                    or any(not isinstance(extra.get(key), str) or not _PROFILE_ID.fullmatch(extra[key]) for key in ("runId", "profile"))
                    or type(extra.get("slot")) is not int or not 0 <= extra["slot"] < MAX_RUNS
                    or not isinstance(extra.get("stage"), str)
                    or extra.get("stage") not in {"preparing", "game", "prism"}
                    or type(extra.get("ownerLive")) is not bool or type(extra.get("processAlive")) is not bool
                    or extra.get("processAlive") and process is None
                    or (extra.get("session") is not None and (not isinstance(extra["session"], str) or not re.fullmatch(r"[a-f0-9]{24}", extra["session"])))
                    or (process is not None and (not isinstance(process, dict) or set(process) != {"pid", "birth"}
                        or type(process.get("pid")) is not int or not 0 < process["pid"] < 2**32
                        or not isinstance(process.get("birth"), str) or not 0 < len(process["birth"]) <= 128))):
                raise ValueError("Не удалось проверить дополнительные записи запущенных игр.")
            supplied = extra.get("execution")
            extra = {key: extra[key] for key in ("runId", "profile", "slot", "stage", "process", "session", "ownerLive", "processAlive")}
            if process is not None:
                extra["process"] = dict(process)
            key = tuple(extra[field] for field in ("runId", "profile", "slot", "session"))
            original = None if extra["session"] is None else next((run for run in by_binding.get(key, ())
                             if run.get("process") == process or run.get("process") is None or process is None), None)
            execution = None
            fields = {"status", "scope", "revisionId", "fileCount", "byteCount"}
            if (isinstance(supplied, dict) and set(supplied) in (fields, fields | {"initialConfig"})
                    and supplied.get("status") == "isolated" and supplied.get("scope") in ("classpath", "classpath-java", "classpath-java-mods")
                    and ("initialConfig" not in supplied or
                         (supplied["initialConfig"] == "neoforge-common-v1" and supplied["scope"] == "classpath-java-mods"))
                    and isinstance(supplied.get("revisionId"), str) and re.fullmatch(r"[a-f0-9]{64}", supplied["revisionId"])
                    and type(supplied.get("fileCount")) is int and 1 <= supplied["fileCount"] <= 4096
                    and type(supplied.get("byteCount")) is int and 0 <= supplied["byteCount"] <= 8 * 1024**3
                    and extra["processAlive"] and extra["stage"] == "game" and process is not None and process["birth"] != "unknown"):
                execution = dict(supplied)
            if original is None:
                if execution is not None:
                    extra["execution"] = execution
                runs.append(extra)
                by_binding.setdefault(key, []).append(extra)
                continue
            if original.get("process") is None and process is not None:
                original.update({key: extra[key] for key in ("process", "processAlive", "stage")})
            else:
                original["processAlive"] = original["processAlive"] or extra["processAlive"]
                if original["stage"] == "preparing" and extra["stage"] == "game":
                    original["stage"] = "game"
            original["ownerLive"] = original["ownerLive"] or extra["ownerLive"]
            if execution is not None and original.get("process") == process:
                original["execution"] = execution
        return runs

    def snapshot(self):
        launchers, profiles, preparing, counts = 0, set(), set(), {}
        runs = []
        for row, live in self._records():
            if live:
                launchers += 1
            runs.extend(self._runs(row, live))
        for run in self._merge_runs(runs):
            pid = run["profile"]
            profiles.add(pid)
            if run["stage"] == "game":
                # Preparing and Prism waiting claims protect files but are
                # not open Minecraft windows. Identity-less owned records
                # remain conservative until the owner's observer cleans up.
                if run["processAlive"] or run["ownerLive"] and run["process"] is None:
                    counts[pid] = counts.get(pid, 0) + 1
            else:
                preparing.add(pid)
        return {"runningProfiles": sorted(profiles), "runningCounts": counts,
                "preparingProfiles": sorted(preparing), "launcherCount": launchers}

    def _require_no_update(self, *, allow_owner=False):
        gate = read_record(self.directory / "update.json")
        if (not allow_owner or gate.get("session") != self.session) and (process_alive(gate.get("owner")) or process_alive(gate.get("helper"))):
            raise ValueError("Устанавливается обновление BlockHarbor. Дождись завершения установщика и открой лаунчер снова.")

    @contextmanager
    def operation(self, *, wait=False, timeout=300, status=None):
        lifecycle.check()
        deadline = time.monotonic() + timeout
        while not self.thread_lock.acquire(blocking=False):
            lifecycle.check()
            if not wait or time.monotonic() >= deadline:
                raise SessionBusy("В этом окне изменяются файлы. Дождись завершения операции.")
            if status:
                status("Ожидаем завершения другой операции в этом окне BlockHarbor…")
                status = None
            lifecycle.wait(0.1)
        acquired = False
        try:
            lifecycle.check()
            if not self.depth:
                while not self.operation_lock.acquire():
                    lifecycle.check()
                    if not wait or time.monotonic() >= deadline:
                        raise SessionBusy("В другом окне BlockHarbor изменяются файлы. Дождись завершения операции и повтори.")
                    if status:
                        status("Ожидаем завершения подготовки в другом окне BlockHarbor…")
                        status = None
                    lifecycle.wait(0.1)
                acquired = True
            self.depth += 1
            try:
                lifecycle.check()
                # The updater may re-enter its own held transaction. Once it
                # hands off and releases that transaction, even this window's
                # previously queued jobs must not launch games or change files.
                self._require_no_update(allow_owner=self.depth > 1)
                if acquired and self.recover is not None:
                    self.recover()
                yield
            finally:
                self.depth -= 1
        finally:
            try:
                if acquired:
                    self.operation_lock.close()
            finally:
                self.thread_lock.release()

    def claim(self, pid, *, concurrent=False, share_worlds=False):
        """Reserve one run and its smallest unused workspace slot.

        The caller still holds operation() until startup publishes the child
        identity. The registry lock also makes direct competing claims atomic.
        Existing callers keep exclusive profile claims; only launch paths which
        provide independent writable game directories opt into concurrent runs.
        """
        if not isinstance(pid, str) or not _PROFILE_ID.fullmatch(pid):
            raise ValueError("Некорректный идентификатор сборки.")
        with self.registry():
            self._require_no_update()
            self._prune_guards()
            active = self.active_runs()
            matching = [run for run in active if run["profile"] == pid]
            if matching and not concurrent:
                raise ValueError("Эта сборка уже запущена в Minecraft или готовится в другом окне. Для ещё одного запуска сначала сделай отдельную копию сборки.")
            if len(active) >= MAX_RUNS:
                raise ValueError("Открыто слишком много окон Minecraft. Закрой неиспользуемые окна.")
            occupied = {run["slot"] for run in matching}
            if matching and share_worlds:
                # The remaining games can hold session.lock in the original
                # saves tree, even after slot zero exited. Leave that workspace
                # alone until the last run ends, including during preparation.
                occupied.add(0)
            slot = next((number for number in range(MAX_RUNS) if number not in occupied), None)
            if slot is None:
                raise ValueError("Открыто слишком много окон Minecraft этой сборки. Закрой неиспользуемые окна.")
            run_id = pid
            if concurrent:
                used = {run["runId"] for run in active} | set(self.claims)
                for _ in range(MAX_RUNS):
                    run_id = secrets.token_hex(16)
                    if run_id not in used:
                        break
                else:
                    raise ValueError("Не удалось создать отдельный сеанс Minecraft. Повтори запуск.")
            with self.record_lock:
                lifecycle.check()
                if self.closed:
                    raise ValueError("Окно BlockHarbor уже закрывается.")
                if len(self.claims) >= MAX_RUNS:
                    raise ValueError("Открыто слишком много окон Minecraft. Закрой неиспользуемые окна.")
                self.claims[run_id] = {"profile": pid, "slot": slot, "stage": "preparing", "process": None}
                try:
                    self._save()
                except BaseException:
                    self.claims.pop(run_id, None)
                    raise
                return run_id

    def run_slot(self, run_id):
        """Return the slot reserved by this window's owned run claim."""
        with self.record_lock:
            if run_id not in self.claims:
                raise ValueError("Сеанс Minecraft больше не принадлежит этому окну.")
            return self.claims[run_id].get("slot", 0)

    def attach(self, run_id, process, *, stage="game"):
        with self.record_lock:
            previous = self.claims.get(run_id, {"profile": run_id, "slot": 0})
            self.claims[run_id] = {**previous, "stage": stage, "process": process_identity(getattr(process, "pid", None))}
            self._save()

    def release(self, run_id):
        with self.record_lock:
            if self.claims.pop(run_id, None) is not None:
                self._save()

    @contextmanager
    def update_guard(self):
        with self.operation(wait=True, timeout=15):
            with self.registry():
                state = self.snapshot()
                if state["launcherCount"] > 1 or state["runningProfiles"]:
                    raise ValueError("Закрой все Minecraft и остальные окна BlockHarbor перед установкой обновления.")
                path = self.directory / "update.json"
                atomic_json(path, {"format": 1, "session": self.session, "owner": self.owner})
            try:
                yield
            finally:
                gate = read_record(path)
                if gate.get("session") == self.session and not process_alive(gate.get("helper")):
                    remove_record(path)

    def handoff(self):
        return {"sessionRoot": str(self.root), "launcherSession": self.session}

    def cancel_update(self):
        """Clear only our stopped helper's handoff; the caller serializes installs."""
        # Cleanup must also work after this window's cancellation event is set.
        with lifecycle.bind(None), self.registry():
            path = self.directory / "update.json"
            gate = read_record(path)
            if gate.get("session") != self.session or process_alive(gate.get("helper")):
                return False
            remove_record(path)
            return True

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            if self.path:
                with self.record_lock:
                    # Retain a surviving JVM's identity if the owner closes abnormally.
                    self.claims = {key: row for key, row in self.claims.items() if process_alive(row.get("process"))}
                    if self.claims:
                        self._save(orphan=True)
                    else:
                        for path in tuple(self.guard_paths):
                            remove_record(path)
                            self.guard_paths.discard(path)
                        remove_record(self.path)
        except OSError:
            pass  # A temporary/test data directory may already have been removed.
        finally:
            try:
                if self.slot_lock:
                    self.slot_lock.close()
            finally:
                self.legacy.close()

    def __del__(self):
        try:
            self.close()
        except (OSError, AttributeError, ImportError):
            pass

