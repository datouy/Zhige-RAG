"""Gunicorn lifecycle hooks for the Zhige API."""
from __future__ import annotations

import os


def child_exit(server, worker) -> None:
    """Remove a dead worker's Prometheus multiprocess files."""
    del server
    metrics_dir = os.getenv("PROMETHEUS_MULTIPROC_DIR", "").strip()
    if not metrics_dir:
        return
    try:
        from prometheus_client import multiprocess

        multiprocess.mark_process_dead(worker.pid, metrics_dir)
    except Exception:
        # Metrics cleanup must never affect process shutdown.
        return
