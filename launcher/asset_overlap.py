"""Overlap one audited offline NeoForge installer with Minecraft assets.

The preparation environment already owns the launcher-lib lock. This narrower
context must end before the installed profile is checked or a receipt is saved.
It changes scheduling only: the original asset downloader, checksums and shared
download limit remain in use.
"""

from __future__ import annotations

from concurrent.futures import CancelledError
from contextlib import contextmanager
import copy
from pathlib import Path
import threading

from . import lifecycle


_LOCAL = threading.local()
_SUPPORTED = ("1.21.1", "neoforge", "21.1.267")


class _DeferredAssets:
    def __init__(self, cache, version, pin, original):
        self.cache = Path(cache).resolve()
        self.version, self.pin, self.original = version, pin, original
        self.scope = lifecycle.CancellationScope()
        self.call = None
        self.started = False
        self.executor = self.future = None
        self.error = None
        self.error_lock = threading.Lock()

    def capture(self, data, path, callback, max_workers=None):
        if (Path(path).resolve() != self.cache or data.get("id") != self.version
                or "assetIndex" not in data):
            return self.original(data, path, callback, max_workers=max_workers)
        self.check()
        # The library may continue to work with the manifest and callbacks
        # after this call returns. Freeze JSON data, but retain callback objects
        # (bound Progress methods contain locks and must not be deep-copied).
        call = (copy.deepcopy(data), str(path), dict(callback), max_workers)
        if self.call is None:
            self.call = call
        elif self.call != call:
            # An unexpected second descriptor keeps its synchronous semantics;
            # only an identical request can share the deferred work.
            self.finish()
            return self.original(data, path, callback, max_workers=max_workers)
        return None

    def _run(self):
        try:
            data, path, callback, max_workers = self.call
            self.original(data, path, callback, max_workers=max_workers)
            self.scope.check()
        except BaseException as error:
            # Preserve the actual asset failure before cancellation wakes the
            # Java branch. Errors caused by a prior cancellation are secondary.
            with self.error_lock:
                if (not isinstance(error, lifecycle.OperationCancelled)
                        and not self.scope.event.is_set() and self.error is None):
                    self.error = error
            self.scope.cancel()
            raise

    def check(self):
        with self.error_lock:
            error = self.error
        if error is not None:
            raise error
        self.scope.check()
        if self.future is not None and self.future.done():
            # A queued future can be cancelled before _run starts. Check the
            # owning scope first so CancelledError never becomes a UI error.
            try:
                self.future.result()
            except CancelledError:
                # Cancellation can also race the scope check immediately above.
                self.scope.check()
                raise lifecycle.OperationCancelled("Подготовка ресурсов остановлена.") from None

    def start(self):
        self.check()
        if self.started or self.call is None:
            return
        self.started = True
        self.executor = lifecycle.Executor(max_workers=1, thread_name_prefix="bh-assets")
        self.future = self.executor.submit(self._run)

    def flush(self):
        self.check()
        if not self.started and self.call is not None:
            self.started = True
            self._run()

    def finish(self):
        self.flush()
        if self.executor is not None:
            self.executor.shutdown(wait=True)
        self.check()

    def cancel_and_join(self):
        self.scope.cancel()
        if self.executor is not None:
            self.executor.shutdown(wait=True, cancel_futures=True)


def _active(cache):
    job = getattr(_LOCAL, "job", None)
    return job if job is not None and cache is not None and Path(cache).resolve() == job.cache else None


@contextmanager
def defer_for_installer(cache, version, loader, pin):
    """Defer base assets until the audited offline installer is ready.

    Called inside preparation.environment, around base preparation and the
    vendor installer only. All workers finish before the original alias and
    parent cancellation scope are restored, including on failure or close.
    """
    if (version, loader, pin) != _SUPPORTED or getattr(_LOCAL, "job", None) is not None:
        yield
        return

    from minecraft_launcher_lib import install

    # Capture an existing benchmark/tracing wrapper as well as the real call.
    original = install.install_assets
    job = _DeferredAssets(cache, version, pin, original)
    parent = lifecycle.current_scope()
    remove_cancel = parent.on_cancel(job.scope.cancel) if parent else lambda: None
    try:
        with lifecycle.bind(job.scope):
            install.install_assets = job.capture
            _LOCAL.job = job
            try:
                yield
                job.finish()
            except BaseException as error:
                job.cancel_and_join()
                with job.error_lock:
                    asset_error = job.error
                if isinstance(error, (lifecycle.OperationCancelled, CancelledError)) and asset_error is not None:
                    raise asset_error from None
                raise
            finally:
                install.install_assets = original
                del _LOCAL.job
    finally:
        remove_cancel()


def start_verified(cache, version, pin):
    """Start assets after the adapter has authenticated every offline input."""
    job = _active(cache)
    if job is not None and (version, pin) == (job.version, job.pin):
        job.start()


def before_processor(cache):
    """Flush before unknown Java installers; leave verified overlap running."""
    job = _active(cache)
    if job is not None:
        job.flush()
