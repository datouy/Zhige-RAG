from __future__ import annotations

import threading
import time

import pytest

from src.bounded_executor import BoundedThreadPool, WorkPoolBackpressureError


def test_bounded_pool_limits_workers_and_rejects_excess_pending_work():
    pool = BoundedThreadPool(
        max_workers=2,
        max_pending=2,
        queue_timeout=0.05,
        thread_name_prefix="test-bounded",
    )
    release = threading.Event()

    def blocked():
        release.wait(timeout=5)
        return "done"

    try:
        first = pool.submit(blocked)
        second = pool.submit(blocked)
        with pytest.raises(WorkPoolBackpressureError):
            pool.submit(blocked)
        release.set()
        assert first.result(timeout=5) == "done"
        assert second.result(timeout=5) == "done"
    finally:
        release.set()
        pool.shutdown(wait=True)


def test_bounded_pool_map_preserves_order_and_obeys_worker_limit():
    pool = BoundedThreadPool(
        max_workers=2,
        max_pending=8,
        queue_timeout=1,
        thread_name_prefix="test-map",
    )
    lock = threading.Lock()
    active = 0
    peak = 0

    def square(value: int) -> int:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.01)
        with lock:
            active -= 1
        return value * value

    try:
        assert pool.map(square, range(12)) == [value * value for value in range(12)]
        assert peak <= 2
    finally:
        pool.shutdown(wait=True)
