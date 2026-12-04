"""Small shared thread pool with an explicit pending-work limit."""
from __future__ import annotations

import threading
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Callable, Iterable, List, TypeVar


T = TypeVar("T")
R = TypeVar("R")


class WorkPoolBackpressureError(RuntimeError):
    """The shared pool could not accept another task before the timeout."""


class BoundedThreadPool:
    """A fixed worker pool that bounds both execution and queued work.

    ``ThreadPoolExecutor`` has an unbounded internal queue, so limiting only
    ``max_workers`` still lets a traffic burst allocate one future per request.
    A semaphore caps all accepted-but-unfinished work and makes overload
    visible to callers instead of growing memory without limit.
    """

    def __init__(
        self,
        *,
        max_workers: int,
        max_pending: int,
        queue_timeout: float,
        thread_name_prefix: str,
    ) -> None:
        self.max_workers = max(1, int(max_workers))
        self.max_pending = max(self.max_workers, int(max_pending))
        self.queue_timeout = max(0.001, float(queue_timeout))
        self._slots = threading.BoundedSemaphore(self.max_pending)
        self._executor = ThreadPoolExecutor(
            max_workers=self.max_workers,
            thread_name_prefix=thread_name_prefix,
        )

    def submit(
        self, fn: Callable[..., R], /, *args: Any, **kwargs: Any
    ) -> Future[R]:
        if not self._slots.acquire(timeout=self.queue_timeout):
            raise WorkPoolBackpressureError(
                f"共享工作池繁忙：{self.max_pending} 个任务仍未完成"
            )
        return self._submit_acquired(fn, args, kwargs)

    def submit_nowait(
        self, fn: Callable[..., R], /, *args: Any, **kwargs: Any
    ) -> Future[R]:
        """Submit only when a slot is immediately available.

        Async request handlers use this variant so overload is returned to the
        event loop immediately instead of blocking the loop for queue_timeout.
        """
        if not self._slots.acquire(blocking=False):
            raise WorkPoolBackpressureError(
                f"共享工作池繁忙：{self.max_pending} 个任务仍未完成"
            )
        return self._submit_acquired(fn, args, kwargs)

    def _submit_acquired(
        self,
        fn: Callable[..., R],
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
    ) -> Future[R]:
        try:
            future = self._executor.submit(fn, *args, **kwargs)
        except Exception:
            self._slots.release()
            raise
        future.add_done_callback(lambda _future: self._slots.release())
        return future

    def map(self, fn: Callable[[T], R], items: Iterable[T]) -> List[R]:
        futures: List[Future[R]] = []
        try:
            for item in items:
                futures.append(self.submit(fn, item))
            return [future.result() for future in futures]
        except Exception:
            for future in futures:
                future.cancel()
            raise

    def shutdown(self, *, wait: bool = False) -> None:
        self._executor.shutdown(wait=wait, cancel_futures=not wait)
