"""
file_lock.py: Utilitas cross-process file locking (OS-level) dan penulisan file atomik.

Catatan isolasi:
- Stdlib Python murni (tanpa impor modul bisnis CelesteImperia).
- Windows: menggunakan `msvcrt.locking` (LK_NBLCK / LK_UNLCK) pada byte-0 file `.lock`.
- POSIX  : menggunakan `fcntl.flock` (LOCK_EX | LOCK_NB).
- Fallback aman: lockfile eksklusif `O_CREAT | O_EXCL` dengan pembersihan stale lock.
- Registry per proses memastikan re-entrancy di dalam satu proses (thread/module) bebas self-deadlock,
  sementara sinkronisasi lintas proses (mis. `main.py` vs `vault.py` standalone) dijaga oleh OS lock.
- File `.lock` tidak pernah dihapus saat unlock agar tidak memicu race condition handle/inode.
"""
import errno
import json
import os
import secrets
import threading
import time
from typing import Callable, Dict, Optional

try:
    import msvcrt  # type: ignore
except ImportError:
    msvcrt = None  # type: ignore

try:
    import fcntl  # type: ignore
except ImportError:
    fcntl = None  # type: ignore

_UNSUPPORTED_ERRNOS = frozenset(
    err for err in (
        getattr(errno, "ENOLCK", None),
        getattr(errno, "ENOSYS", None),
        getattr(errno, "EOPNOTSUPP", None),
        getattr(errno, "ENOTSUP", None),
    )
    if err is not None
)
_STALE_EXCL_SECONDS = 60.0
_DEFAULT_LOCK_TIMEOUT = 15.0


class _SharedProcessFileLock:
    """Re-entrant lock per proses yang membungkus satu OS-level file lock pada `lock_path`."""

    def __init__(self, lock_path: str, timeout: float = _DEFAULT_LOCK_TIMEOUT) -> None:
        self._lock_path = os.path.abspath(lock_path)
        self._timeout = float(timeout)
        self._rlock = threading.RLock()
        self._depth = 0
        self._fh = None
        self._excl_path: Optional[str] = None

    def _sleep_backoff(self) -> None:
        time.sleep(0.005 + secrets.randbelow(10) * 0.002)

    def _open_lock_file(self, deadline: float):
        parent = os.path.dirname(self._lock_path) or "."
        os.makedirs(parent, exist_ok=True)
        while True:
            try:
                fh = open(self._lock_path, "a+b")
                return fh
            except PermissionError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Timeout opening file lock: {self._lock_path}")
                self._sleep_backoff()

    def _acquire_excl_fallback(self, deadline: float) -> None:
        excl = self._lock_path + ".excl"
        parent = os.path.dirname(excl) or "."
        os.makedirs(parent, exist_ok=True)
        while True:
            try:
                fd = os.open(excl, os.O_CREAT | os.O_EXCL | os.O_RDWR)
                try:
                    os.write(fd, f"{os.getpid()}:{time.time():.3f}\n".encode("ascii"))
                finally:
                    os.close(fd)
                self._excl_path = excl
                return
            except FileExistsError:
                try:
                    age = time.time() - os.path.getmtime(excl)
                    if age > _STALE_EXCL_SECONDS:
                        os.remove(excl)
                        continue
                except OSError:
                    pass
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Timeout acquiring fallback file lock: {self._lock_path}")
                self._sleep_backoff()

    def _acquire_os_lock(self) -> None:
        deadline = time.monotonic() + self._timeout
        if msvcrt is not None:
            fh = self._open_lock_file(deadline)
            try:
                fh.seek(0, os.SEEK_END)
                if fh.tell() == 0:
                    fh.write(b"\0")
                    fh.flush()
                while True:
                    try:
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                        self._fh = fh
                        return
                    except OSError as exc:
                        if exc.errno in _UNSUPPORTED_ERRNOS:
                            fh.close()
                            self._acquire_excl_fallback(deadline)
                            return
                        if time.monotonic() >= deadline:
                            raise TimeoutError(f"Timeout acquiring file lock: {self._lock_path}") from exc
                        self._sleep_backoff()
            except Exception:
                if self._fh is None:
                    try:
                        fh.close()
                    except OSError:
                        pass
                raise

        if fcntl is not None:
            fh = self._open_lock_file(deadline)
            try:
                while True:
                    try:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        self._fh = fh
                        return
                    except OSError as exc:
                        if exc.errno in _UNSUPPORTED_ERRNOS:
                            fh.close()
                            self._acquire_excl_fallback(deadline)
                            return
                        if time.monotonic() >= deadline:
                            raise TimeoutError(f"Timeout acquiring file lock: {self._lock_path}") from exc
                        self._sleep_backoff()
            except Exception:
                if self._fh is None:
                    try:
                        fh.close()
                    except OSError:
                        pass
                raise

        self._acquire_excl_fallback(deadline)

    def _release_os_lock(self) -> None:
        if self._fh is not None:
            fh = self._fh
            self._fh = None
            try:
                if msvcrt is not None:
                    try:
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    except OSError:
                        pass
                elif fcntl is not None:
                    try:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                    except OSError:
                        pass
            finally:
                try:
                    fh.close()
                except OSError:
                    pass
        if self._excl_path is not None:
            excl = self._excl_path
            self._excl_path = None
            try:
                os.remove(excl)
            except OSError:
                pass

    def acquire(self) -> bool:
        self._rlock.acquire()
        if self._depth == 0:
            try:
                self._acquire_os_lock()
            except Exception:
                self._rlock.release()
                raise
        self._depth += 1
        return True

    def release(self) -> None:
        if self._depth <= 0:
            raise RuntimeError("release unlocked cross-process file lock")
        self._depth -= 1
        try:
            if self._depth == 0:
                self._release_os_lock()
        finally:
            self._rlock.release()

    def __enter__(self) -> "_SharedProcessFileLock":
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


_REGISTRY_GUARD = threading.Lock()
_REGISTRY: Dict[str, _SharedProcessFileLock] = {}


def get_process_file_lock(lock_path: str, timeout: float = _DEFAULT_LOCK_TIMEOUT) -> _SharedProcessFileLock:
    """Ambil instance `_SharedProcessFileLock` tunggal per proses untuk `lock_path` kanonis."""
    key = os.path.normcase(os.path.abspath(lock_path))
    with _REGISTRY_GUARD:
        lk = _REGISTRY.get(key)
        if lk is None:
            lk = _SharedProcessFileLock(os.path.abspath(lock_path), timeout=timeout)
            _REGISTRY[key] = lk
        return lk


class DynamicCrossProcessRLock:
    """
    Wrapper re-entrant lock berbasis path dinamis.
    Memastikan `release()` selalu melepas instance lock yang tepat melalui thread-local stack,
    sekaligus mendukung monkeypatch path direktori data saat pengujian terisolasi.
    """

    def __init__(self, path_getter: Callable[[], str], timeout: float = _DEFAULT_LOCK_TIMEOUT) -> None:
        self._path_getter = path_getter
        self._timeout = float(timeout)
        self._local = threading.local()

    def _stack(self):
        st = getattr(self._local, "stack", None)
        if st is None:
            st = []
            self._local.stack = st
        return st

    def acquire(self) -> bool:
        lock_path = self._path_getter()
        lk = get_process_file_lock(lock_path, timeout=self._timeout)
        lk.acquire()
        self._stack().append(lk)
        return True

    def release(self) -> None:
        st = self._stack()
        if not st:
            raise RuntimeError("release unlocked DynamicCrossProcessRLock")
        lk = st.pop()
        lk.release()

    def __enter__(self) -> "DynamicCrossProcessRLock":
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


# ═══════════════════════════════════════════════════════════════
# UTILITAS PENULISAN ATOMIK & PEMBACAAN AMAN (WINDOWS-SAFE)
# ═══════════════════════════════════════════════════════════════

def atomic_replace_with_retry(tmp_path: str, target_path: str, max_retries: int = 8) -> None:
    """`os.replace` dengan retry singkat untuk `PermissionError` transien Windows."""
    last_exc: Optional[BaseException] = None
    for attempt in range(max(1, int(max_retries))):
        try:
            os.replace(tmp_path, target_path)
            return
        except PermissionError as exc:
            last_exc = exc
            if attempt >= max_retries - 1:
                break
            time.sleep(0.01 * (attempt + 1))
    if last_exc is not None:
        raise last_exc


def write_bytes_atomic(path: str, data: bytes, *, tmp_path: Optional[str] = None) -> None:
    """Tulis bytes secara atomik dengan sufiks temp acak `<path>.<pid>.<hex12>.tmp` + fsync."""
    parent = os.path.dirname(path) or "."
    os.makedirs(parent, exist_ok=True)
    if tmp_path is None:
        tmp_path = f"{path}.{os.getpid()}.{secrets.token_hex(6)}.tmp"
    try:
        with open(tmp_path, "wb") as f:
            f.write(data)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        atomic_replace_with_retry(tmp_path, path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise


def write_text_atomic(path: str, text: str) -> None:
    write_bytes_atomic(path, text.encode("utf-8"))


def write_json_atomic(path: str, payload: dict, *, compact: bool = False) -> None:
    if compact:
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    else:
        raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    write_bytes_atomic(path, raw)


def read_json_safe_retry(path: str, default: dict, retries: int = 4) -> dict:
    """Baca JSON dict dengan retry singkat pada `PermissionError` transien Windows."""
    if not os.path.exists(path):
        return default
    for attempt in range(max(1, int(retries))):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else default
        except PermissionError:
            if attempt >= retries - 1:
                return default
            time.sleep(0.01)
        except Exception:
            return default
    return default
