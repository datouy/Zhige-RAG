from __future__ import annotations

import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor

import pytest

import src.llm as llm_module
from src.llm import GenerationConfig, LocalLLM
from src.llm_concurrency import (
    LLMConcurrencyGate,
    LLMConcurrencyLimitError,
    LLMConcurrencyTimeoutError,
)


def _new_local_llm() -> LocalLLM:
    llm = object.__new__(LocalLLM)
    llm.gen_cfg = GenerationConfig(max_new_tokens=4)
    llm.max_retries = 0
    llm._active_generate = 0
    llm._active_lock = threading.Lock()
    llm._stop_states = {}
    llm._next_generation_counter = 0
    return llm


def test_stream_generation_holds_shared_permit_until_closed(monkeypatch):
    gate = LLMConcurrencyGate(max_concurrent=1, max_queue=0, queue_timeout=0.2)
    llm = _new_local_llm()
    monkeypatch.setattr(llm_module, "get_llm_call_gate", lambda: gate)

    def fake_stream(prompt, gen_cfg):
        del prompt, gen_cfg
        yield "first"
        yield "second"

    monkeypatch.setattr(llm, "_stream_generate", fake_stream)
    stream = llm._stream_generate_with_gate("prompt", llm.gen_cfg, timeout=0.2)

    assert next(stream) == "first"
    assert gate.stats()["active"] == 1
    with pytest.raises(LLMConcurrencyLimitError):
        with gate.blocking(timeout=0.05):
            pass

    stream.close()
    assert gate.stats()["active"] == 0


def test_stream_generation_rejects_excess_queue(monkeypatch):
    gate = LLMConcurrencyGate(max_concurrent=1, max_queue=1, queue_timeout=0.05)
    llm = _new_local_llm()
    monkeypatch.setattr(llm_module, "get_llm_call_gate", lambda: gate)

    def fake_stream(prompt, gen_cfg):
        del prompt, gen_cfg
        yield "first"

    monkeypatch.setattr(llm, "_stream_generate", fake_stream)
    first = llm._stream_generate_with_gate("first", llm.gen_cfg, timeout=0.2)
    assert next(first) == "first"

    second = llm._stream_generate_with_gate("second", llm.gen_cfg, timeout=0.2)
    second_results: list[str] = []

    def consume_second():
        try:
            second_results.append(next(second))
        finally:
            second.close()

    second_thread = threading.Thread(target=consume_second)
    second_thread.start()
    deadline = time.monotonic() + 1
    while gate.stats()["waiting"] != 1 and time.monotonic() < deadline:
        time.sleep(0.002)
    assert gate.stats()["waiting"] == 1

    third = llm._stream_generate_with_gate("third", llm.gen_cfg, timeout=0.05)
    with pytest.raises(LLMConcurrencyLimitError):
        next(third)

    first.close()
    second_thread.join(timeout=1)
    assert second_results == ["first"]
    assert gate.stats()["active"] == 0
    assert gate.stats()["waiting"] == 0


def test_stream_generation_reports_queue_timeout(monkeypatch):
    gate = LLMConcurrencyGate(max_concurrent=1, max_queue=1, queue_timeout=0.05)
    llm = _new_local_llm()
    monkeypatch.setattr(llm_module, "get_llm_call_gate", lambda: gate)

    def fake_stream(prompt, gen_cfg):
        del prompt, gen_cfg
        yield "first"

    monkeypatch.setattr(llm, "_stream_generate", fake_stream)
    first = llm._stream_generate_with_gate("first", llm.gen_cfg, timeout=0.2)
    assert next(first) == "first"

    second = llm._stream_generate_with_gate("second", llm.gen_cfg, timeout=0.05)
    with pytest.raises(LLMConcurrencyTimeoutError):
        next(second)

    first.close()
    assert gate.stats()["active"] == 0
    assert gate.stats()["waiting"] == 0


def test_non_stream_acquires_permit_before_submitting_to_timeout_pool(monkeypatch):
    gate = LLMConcurrencyGate(max_concurrent=1, max_queue=0, queue_timeout=0.2)
    llm = _new_local_llm()
    monkeypatch.setattr(llm_module, "get_llm_call_gate", lambda: gate)
    submitted_with_active: list[int] = []

    class RecordingPool:
        def submit(self, fn, *args, **kwargs):
            submitted_with_active.append(gate.stats()["active"])
            future = Future()
            future.set_result(fn(*args, **kwargs))
            return future

    monkeypatch.setattr(llm_module, "_get_timeout_pool", lambda: RecordingPool())
    monkeypatch.setattr(llm, "_generate", lambda prompt, gen_cfg, generation_id=None: "ok")

    assert llm._generate_with_timeout("prompt", llm.gen_cfg, timeout=0.2) == "ok"
    assert submitted_with_active == [1]
    assert gate.stats()["active"] == 0
    assert llm.active_generate_count() == 0


def test_excess_non_stream_request_fails_before_entering_executor(monkeypatch):
    gate = LLMConcurrencyGate(max_concurrent=1, max_queue=0, queue_timeout=0.2)
    llm = _new_local_llm()
    monkeypatch.setattr(llm_module, "get_llm_call_gate", lambda: gate)

    class RecordingPool:
        def __init__(self):
            self.executor = ThreadPoolExecutor(max_workers=1)
            self.submissions = 0

        def submit(self, fn, *args, **kwargs):
            self.submissions += 1
            return self.executor.submit(fn, *args, **kwargs)

        def close(self):
            self.executor.shutdown(wait=True)

    pool = RecordingPool()
    monkeypatch.setattr(llm_module, "_get_timeout_pool", lambda: pool)
    started = threading.Event()
    release = threading.Event()

    def blocked_generate(prompt, gen_cfg, generation_id=None):
        del prompt, gen_cfg, generation_id
        started.set()
        release.wait(timeout=2)
        return "first"

    monkeypatch.setattr(llm, "_generate", blocked_generate)
    results: list[object] = []

    def run_first():
        try:
            results.append(llm._generate_with_timeout("first", llm.gen_cfg, timeout=2))
        except BaseException as exc:  # pragma: no cover - asserted below
            results.append(exc)

    first_thread = threading.Thread(target=run_first)
    first_thread.start()
    try:
        assert started.wait(timeout=1)
        with pytest.raises(LLMConcurrencyLimitError):
            llm._generate_with_timeout("second", llm.gen_cfg, timeout=0.05)
        assert pool.submissions == 1
    finally:
        release.set()
        first_thread.join(timeout=2)
        pool.close()

    assert results == ["first"]
    assert gate.stats()["active"] == 0
    assert llm.active_generate_count() == 0
