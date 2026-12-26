"""Jadwalkan cleanup cache AI dengan lock yang dipakai antrean render."""

import atexit
import gc
import logging
import threading
import time


_logger = logging.getLogger("uvicorn.error.render_idle")


class RenderIdleLifecycle:
    def __init__(self, clock_fn=time.monotonic):
        self.condition = threading.Condition(threading.Lock())
        self._shutdown_lock = threading.Lock()
        self._clock_fn = clock_fn
        self._pending = None
        self._worker = None
        self._stopping = False

    def resume(self):
        with self._shutdown_lock, self.condition:
            self._stopping = False

    def stop(self):
        with self._shutdown_lock:
            with self.condition:
                self._stopping = True
                self.cancel_idle()
                worker = self._worker
            if worker is not None:
                worker.join()

    def cancel_idle(self):
        """Batalkan tenggat. Pemanggil harus memegang condition."""
        self._pending = None
        self.condition.notify()

    def schedule_idle(self, timeout, cleanup):
        """Pasang tenggat saat antrean kosong, sambil memegang condition."""
        if (
            self._stopping
            or not isinstance(timeout, (int, float))
            or not 0 < timeout <= threading.TIMEOUT_MAX
        ):
            return
        idle_since = self._clock_fn()
        self._pending = (idle_since, idle_since + timeout, cleanup)
        if self._worker is None:
            worker = threading.Thread(target=self._run, name="render-idle-unload", daemon=True)
            try:
                worker.start()
            except (OSError, RuntimeError) as exc:
                self._pending = None
                _logger.warning("Worker idle-unload gagal dimulai (%s)", type(exc).__name__)
                return
            self._worker = worker
        self.condition.notify()

    def _run(self):
        with self.condition:
            try:
                while not self._stopping:
                    if self._pending is None:
                        self.condition.wait()
                        continue
                    idle_since, deadline, cleanup = self._pending
                    now = self._clock_fn()
                    if now < deadline:
                        self.condition.wait(deadline - now)
                        continue

                    self._pending = None
                    # Tetap pegang lock hingga cleanup selesai sebelum tiket baru bisa aktif.
                    try:
                        released = cleanup()
                        if released:
                            _logger.info(
                                "Idle-unload %s setelah %.1f detik",
                                ", ".join(released), now - idle_since,
                            )
                            gc.collect()
                    except Exception as exc:
                        _logger.warning("Cleanup idle-unload gagal (%s)", type(exc).__name__)
            finally:
                self._worker = None


render_idle_lifecycle = RenderIdleLifecycle()
atexit.register(render_idle_lifecycle.stop)
