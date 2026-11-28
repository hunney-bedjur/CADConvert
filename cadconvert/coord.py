"""Process coordination (M4): the app mutex, the batch mutex and the
destination lock.

Win32 behaviour this relies on (Microsoft Learn, CreateMutexW, Mutex Objects,
Kernel Object Namespaces, CreateFileW):
- CreateMutexW on a name that already exists returns a handle to the existing
  mutex, and GetLastError returns ERROR_ALREADY_EXISTS.
- If a thread ends while owning a mutex, the mutex is abandoned. The next
  waiter acquires it and the wait returns WAIT_ABANDONED.
- A mutex belongs to a thread, so it is acquired and released on the thread
  that does the work.
- A name without a Global\\ prefix lives in the session namespace: the
  mutexes below are shared by the processes of one signed-in user on one
  machine, and by nothing else.
- A file opened with share mode 0 cannot be opened again by anyone, on this
  machine or over SMB, until the handle is closed; Windows closes it when the
  process ends. FILE_FLAG_DELETE_ON_CLOSE removes the file at that point.

App mutex   HunneyBedjursCADConvert, held by the window for its lifetime.
            Inno Setup's AppMutex watches it; a second launch sees it.
Batch mutex HunneyBedjursCADConvert.Batch, held by every process of this user
            on this machine that changes SOLIDWORKS preferences, for as long
            as it does: the window's worker, the command line and --diagnose.
            Only its holder may restore preferences from restore.json, so a
            second session can no longer reset a running batch's preferences
            (CC-25). Preferences are per user, so the session scope fits.
Destination lock
            <destination>/.cadconvert.lock, held open exclusively by a batch
            while it writes to that folder: staging folders, the sweep of
            leftovers, the record and the outputs. It covers batches from
            other users and other computers writing to the same folder, which
            the batch mutex cannot see (CC-46). It does not cover two batches
            whose destinations are nested one inside the other.

Off Windows, an in-memory stand-in with the same semantics replaces the
mutexes (tests, Linux CI); it covers threads of one process only. The
destination lock uses flock(2) there, which covers processes too.
"""
from __future__ import annotations

import os
import threading
from typing import Callable, Dict, Optional, Set

APP_MUTEX = "HunneyBedjursCADConvert"          # = first name in installer.iss AppMutex
BATCH_MUTEX = "HunneyBedjursCADConvert.Batch"  # = second name in installer.iss AppMutex

ACQUIRED = "acquired"
ABANDONED = "abandoned"
BUSY = "busy"

BUSY_MESSAGE = ("Another CAD Convert batch is running (window or command line). "
                "Wait for it to finish.")

_ERROR_ALREADY_EXISTS = 183
_WAIT_OBJECT_0 = 0x0
_WAIT_ABANDONED = 0x80
_WAIT_TIMEOUT = 0x102


class BatchBusy(RuntimeError):
    """Another process (or thread) holds the batch mutex."""


class _Win32Mutex:
    """A named kernel mutex. Windows only."""

    def __init__(self, name: str) -> None:
        import ctypes
        from ctypes import wintypes
        self._k32 = k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
        k32.CreateMutexW.restype = wintypes.HANDLE
        k32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        k32.WaitForSingleObject.restype = wintypes.DWORD
        k32.ReleaseMutex.argtypes = (wintypes.HANDLE,)
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        self.name = name
        self.handle = k32.CreateMutexW(None, False, name)
        self.existed = ctypes.get_last_error() == _ERROR_ALREADY_EXISTS
        if not self.handle:
            raise OSError(ctypes.get_last_error(), f"CreateMutexW({name}) failed")

    def try_acquire(self) -> str:
        r = self._k32.WaitForSingleObject(self.handle, 0)
        if r == _WAIT_OBJECT_0:
            return ACQUIRED
        if r == _WAIT_ABANDONED:
            return ABANDONED
        if r == _WAIT_TIMEOUT:
            return BUSY
        raise OSError(f"WaitForSingleObject({self.name}) returned {r:#x}")

    def release(self) -> None:
        self._k32.ReleaseMutex(self.handle)

    def close(self) -> None:
        if self.handle:
            self._k32.CloseHandle(self.handle)
            self.handle = None


class MemoryMutex:
    """Stand-in for a named mutex inside one process: owned by a thread,
    recursive for its owner, abandoned when the owner is gone."""

    _lock = threading.Lock()
    _owners: Dict[str, Optional[threading.Thread]] = {}
    _counts: Dict[str, int] = {}
    _abandoned: Set[str] = set()

    def __init__(self, name: str) -> None:
        self.name = name
        with self._lock:
            self.existed = name in self._owners
            self._owners.setdefault(name, None)

    def try_acquire(self) -> str:
        me = threading.current_thread()
        with self._lock:
            owner = self._owners.get(self.name)
            if owner is me:
                self._counts[self.name] += 1
                return ACQUIRED
            gone = owner is not None and not owner.is_alive()
            if owner is not None and not gone:
                return BUSY
            self._owners[self.name], self._counts[self.name] = me, 1
            if gone or self.name in self._abandoned:
                self._abandoned.discard(self.name)
                return ABANDONED
            return ACQUIRED

    def release(self) -> None:
        with self._lock:
            if self._owners.get(self.name) is threading.current_thread():
                self._counts[self.name] -= 1
                if self._counts[self.name] <= 0:
                    self._owners[self.name] = None

    def close(self) -> None:
        pass

    # test helpers --------------------------------------------------------
    @classmethod
    def abandon(cls, name: str) -> None:
        """Simulate the owner dying without releasing."""
        with cls._lock:
            cls._owners[name] = None
            cls._abandoned.add(name)

    @classmethod
    def reset(cls) -> None:
        with cls._lock:
            cls._owners.clear()
            cls._counts.clear()
            cls._abandoned.clear()


def open_mutex(name: str):
    """A named mutex: the kernel object on Windows, the stand-in elsewhere."""
    return _Win32Mutex(name) if os.name == "nt" else MemoryMutex(name)


MutexFactory = Callable[[str], object]

_held_lock = threading.Lock()
_held_by: Dict[int, int] = {}    # thread ident -> nesting depth of the batch lock in this process


def batch_lock_held() -> bool:
    """True when the calling thread holds the batch lock."""
    with _held_lock:
        return _held_by.get(threading.get_ident(), 0) > 0


class BatchLock:
    """Context manager for the batch mutex. Raises BatchBusy if another batch
    holds it. `abandoned` is True when the previous holder died mid-run."""

    def __init__(self, factory: Optional[MutexFactory] = None) -> None:
        self._factory = factory or open_mutex      # looked up per use, so tests can swap it
        self._mutex = None
        self.abandoned = False

    def __enter__(self) -> "BatchLock":
        self._mutex = self._factory(BATCH_MUTEX)
        state = self._mutex.try_acquire()
        if state == BUSY:
            self._mutex.close()
            self._mutex = None
            raise BatchBusy(BUSY_MESSAGE)
        self.abandoned = state == ABANDONED
        with _held_lock:
            me = threading.get_ident()
            _held_by[me] = _held_by.get(me, 0) + 1
        return self

    def __exit__(self, *exc) -> None:
        with _held_lock:
            me = threading.get_ident()
            if _held_by.get(me, 0) > 1:
                _held_by[me] -= 1
            else:
                _held_by.pop(me, None)
        if self._mutex is not None:
            self._mutex.release()
            self._mutex.close()
            self._mutex = None


class AppInstance:
    """The app mutex, held for the life of the window process."""

    def __init__(self, factory: Optional[MutexFactory] = None) -> None:
        self._mutex = (factory or open_mutex)(APP_MUTEX)
        self.first = not getattr(self._mutex, "existed", False)


# --- destination lock (CC-46) -------------------------------------------------------
DEST_LOCK_NAME = ".cadconvert.lock"    # leading dot: the scanner never lists it

DEST_BUSY_MESSAGE = ("Another CAD Convert batch is writing to this destination folder, "
                     "from this or another computer. Wait for it to finish.")

# Win32 CreateFileW arguments for the destination lock
_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_DELETE = 0x00010000                   # access right FILE_FLAG_DELETE_ON_CLOSE needs
_SHARE_NONE = 0
_OPEN_ALWAYS = 4
_FILE_ATTRIBUTE_HIDDEN = 0x2
_FILE_FLAG_DELETE_ON_CLOSE = 0x04000000
_ERROR_SHARING_VIOLATION = 32
_ERROR_LOCK_VIOLATION = 33
_LOCK_FILE_MODE = 0o644                # POSIX permissions of the lock file: owner writes, all read


class DestinationBusy(BatchBusy):
    """Another batch holds the destination lock."""


class DestinationUnavailable(RuntimeError):
    """The destination folder cannot be created or written to."""


class DestinationLock:
    """Context manager: hold `<folder>/.cadconvert.lock` exclusively.

    Windows: CreateFileW with share mode 0 and delete-on-close, so a second
    holder fails with a sharing violation, also over a network share, and the
    file goes away with the handle, also when the process is killed.
    Elsewhere: a non-blocking flock(2); the file is removed on release, and a
    holder checks after locking that the name still points at the file it
    locked, so a file removed in between is never mistaken for the lock.
    Raises DestinationBusy, or DestinationUnavailable when the folder cannot
    be written.
    """

    def __init__(self, folder) -> None:
        from pathlib import Path
        self.folder = Path(folder)
        self.path = self.folder / DEST_LOCK_NAME
        self._handle = None
        self._fd: Optional[int] = None

    def __enter__(self) -> "DestinationLock":
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise DestinationUnavailable(
                f"The destination folder {self.folder} could not be created ({exc}).") from exc
        if os.name == "nt":
            self._enter_windows()
        else:
            self._enter_posix()
        return self

    def _enter_windows(self) -> None:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
        k32.CreateFileW.restype = wintypes.HANDLE
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)    # 64-bit handle, never truncated
        k32.CloseHandle.restype = wintypes.BOOL
        h = k32.CreateFileW(str(self.path), _GENERIC_READ | _GENERIC_WRITE | _DELETE, _SHARE_NONE,
                            None, _OPEN_ALWAYS, _FILE_ATTRIBUTE_HIDDEN | _FILE_FLAG_DELETE_ON_CLOSE,
                            None)
        invalid = ctypes.c_void_p(-1).value
        if h is None or h == invalid:
            err = ctypes.get_last_error()
            if err in (_ERROR_SHARING_VIOLATION, _ERROR_LOCK_VIOLATION):
                raise DestinationBusy(DEST_BUSY_MESSAGE)
            raise DestinationUnavailable(
                f"The destination folder {self.folder} cannot be written to "
                f"({ctypes.FormatError(err).strip()}, error {err}).")
        self._handle = (k32, h)

    def _enter_posix(self) -> None:
        import fcntl
        try:
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT, _LOCK_FILE_MODE)
        except OSError as exc:
            raise DestinationUnavailable(
                f"The destination folder {self.folder} cannot be written to ({exc}).") from exc
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            raise DestinationBusy(DEST_BUSY_MESSAGE) from None
        except OSError as exc:
            os.close(fd)
            raise DestinationUnavailable(
                f"The destination folder {self.folder} cannot be locked ({exc}).") from exc
        # The previous holder removes the file before it unlocks; a file
        # opened just before that removal is no longer the lock.
        try:
            same = os.path.samestat(os.fstat(fd), os.stat(self.path))
        except OSError:
            same = False
        if not same:
            os.close(fd)
            raise DestinationBusy(DEST_BUSY_MESSAGE)
        self._fd = fd

    def __exit__(self, *exc) -> None:
        if self._handle is not None:
            k32, h = self._handle
            k32.CloseHandle(h)               # delete-on-close removes the file
            self._handle = None
        if self._fd is not None:
            try:
                os.unlink(self.path)         # before unlocking, so no holder keeps a removed file
            except OSError:
                pass
            os.close(self._fd)
            self._fd = None
