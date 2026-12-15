"""Single GPU worker thread — serializes all model access.

Stream jobs (priority 0) are served before file jobs (priority 1); at most
`file_queue_max` file jobs may be outstanding (bounded queue, callers get a
busy error when full). Every job returns a concurrent Future the caller can
await without blocking the event loop.
"""
import concurrent.futures
import logging
import queue
import threading
import time

log = logging.getLogger("asr_service.worker")


class BusyError(Exception):
    def __init__(self, message="file queue full"):
        super().__init__(message)
        self.code = "busy"


class GPUWorker:
    def __init__(self, metrics=None, file_queue_max=2):
        self.metrics = metrics
        self.file_queue_max = file_queue_max
        self._q = queue.PriorityQueue()
        self._seq = 0
        self._lock = threading.Lock()
        self._file_jobs = 0
        self._thread = threading.Thread(target=self._loop, name="asr-gpu-worker", daemon=True)
        self._stopping = False

    def start(self):
        self._thread.start()
        log.info("gpu worker started (file_queue_max=%d)", self.file_queue_max)

    def stop(self):
        self._stopping = True
        self._q.put((9, self._next_seq(), None, None, None, time.monotonic()))

    def _next_seq(self):
        with self._lock:
            self._seq += 1
            return self._seq

    def _submit(self, priority, fn, args, kwargs):
        fut = concurrent.futures.Future()
        self._q.put((priority, self._next_seq(), fut, fn, (args, kwargs), time.monotonic()))
        return fut

    def submit_stream(self, fn, *args, **kwargs):
        fut = self._submit(0, fn, args, kwargs)
        return fut

    def submit_file(self, fn, *args, **kwargs):
        with self._lock:
            if self._file_jobs >= self.file_queue_max:
                raise BusyError()
            self._file_jobs += 1
        fut = self._submit(1, fn, args, kwargs)
        fut.add_done_callback(self._file_done)
        return fut

    def _file_done(self, _fut):
        with self._lock:
            self._file_jobs -= 1

    def _loop(self):
        while not self._stopping:
            priority, _seq, fut, fn, payload, enqueued = self._q.get()
            if fut is None or fn is None:
                continue
            # Claim the job atomically. A disconnected client can cancel a
            # queued Future, but cannot change a running Future to CANCELLED
            # while the GPU finishes. Otherwise set_result/set_exception can
            # raise InvalidStateError and kill the only decoder thread.
            if not fut.set_running_or_notify_cancel():
                continue
            args, kwargs = payload
            if self.metrics is not None:
                self.metrics.observe("queue_wait_ms", (time.monotonic() - enqueued) * 1000)
            t0 = time.perf_counter()
            try:
                result = fn(*args, **kwargs)
            except BaseException as e:  # deliver to the awaiting caller
                fut.set_exception(e)
            else:
                fut.set_result(result)
            finally:
                elapsed_ms = (time.perf_counter() - t0) * 1000
                if elapsed_ms > 1000:
                    log.warning("slow gpu job %.0f ms (%s)", elapsed_ms, getattr(fn, "__name__", fn))

    @property
    def alive(self):
        return self._thread.is_alive() and not self._stopping

    @property
    def queue_depth(self):
        return self._q.qsize()

    @property
    def file_queue_depth(self):
        with self._lock:
            return self._file_jobs
