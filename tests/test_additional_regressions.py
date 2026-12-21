from __future__ import annotations

import signal
import threading

import pytest
import yaml

import src.decision_provider as decision
import src.ingest_worker as ingest_worker
import src.settings_service as settings
import src.web_search as web_search


def test_decision_value_normalization_and_spec_validation():
    assert decision._clamp01("-1") == 0.0
    assert decision._clamp01("2") == 1.0
    assert decision._clamp01("bad", 0.4) == 0.4
    assert decision._normalize_distribution({}) == {}
    assert decision._normalize_distribution({"a": -1, "b": 3, "c": "bad"}) == {
        "a": 0.0,
        "b": 1.0,
        "c": 0.0,
    }
    assert decision._softmax_like(0, 1) == {0: 1.0}
    assert abs(sum(decision._softmax_like(1, 3).values()) - 1.0) < 1e-9

    choice = decision._validate_spec("route", {"type": "choice", "criteria": ["a", "b"]})
    assert choice["criteria"] == {"a": "", "b": ""}
    score = decision._validate_spec(
        "quality", {"type": "score", "criteria": {"low": "", "high": ""}}
    )
    assert score["criteria"] == ["low", "high"]
    with pytest.raises(ValueError):
        decision._validate_spec("bad", {"type": "unknown"})
    with pytest.raises(ValueError):
        decision._validate_spec("bad", {"type": "choice", "criteria": ["one"]})
    with pytest.raises(ValueError):
        decision._validate_spec("bad", {"type": "score", "criteria": ["one"]})


def test_decision_json_and_payload_coercion():
    assert decision._extract_json_object("") is None
    assert decision._extract_json_object("text only") is None
    assert decision._extract_json_object("```json\n{\"ok\": true}\n```") == {"ok": True}
    assert decision._extract_json_object("noise {\"ok\": 1,} tail") == {"ok": 1}

    assert decision._coerce_noul({"label": "yes"}).label == "yes"
    assert decision._coerce_noul(0.8).probability == 0.8
    assert decision._coerce_noul("no").label == "no"
    choice = decision._coerce_choice(
        {"label": "approve", "confidence": 0.8},
        {"approve": "", "reject": ""},
    )
    assert choice.label == "approve"
    assert choice.confidence == pytest.approx(0.8)
    assert decision._coerce_choice("reject", {"approve": "", "reject": ""}).label == "reject"

    criteria = ["poor", "fair", "good"]
    assert decision._score_to_index("good", criteria) == 2
    assert decision._score_to_index("2/3", criteria) == 1
    assert decision._score_to_index(0.5, criteria) == 1
    result = decision._coerce_score("good", criteria)
    assert result.score > 2.4
    assert result.normalized > 0.7
    assert decision._coerce_score(8.0, criteria).normalized > 0.7


def test_decision_provider_convenience_methods_and_llm_backend():
    class Provider(decision.BaseDecisionProvider):
        name = "fake"

        def decide(self, text, questions):
            return {
                name: {
                    "noul": decision.NoulResult(probability=0.9, label="yes"),
                    "choice": decision.ChoiceResult(
                        label="a", confidence=0.8, probabilities={"a": 0.8, "b": 0.2}
                    ),
                    "score": decision.ScoreResult(
                        score=2.0,
                        normalized=0.5,
                        confidence=0.8,
                        probabilities={"low": 0.2, "high": 0.8},
                    ),
                }[questions[name]["type"]]
                for name in questions
            }

    provider = Provider()
    assert provider.noul("text", "safe").probability == 0.9
    assert provider.choice("text", "route", ["a", "b"]).label == "a"
    assert provider.score("text", "score", ["low", "high"]).score == 2.0
    assert provider._safe_decide("", {"x": {"type": "noul"}}) == {}

    class Chat:
        def chat(self, messages, generation=None, stream=False):
            assert "需要判定的题目" in messages[-1]["content"]
            return (
                '{"safe":{"probability":0.9},'
                '"route":{"probabilities":{"a":0.7,"b":0.3}}, '
                '"quality":{"scores":{"low":0.1,"high":0.9}}}'
            )

    llm_provider = decision.LLMDecisionProvider(Chat())
    values = llm_provider.decide(
        "document",
        {
            "safe": {"type": "noul", "instructions": "safe?"},
            "route": {"type": "choice", "criteria": {"a": "", "b": ""}},
            "quality": {"type": "score", "criteria": ["low", "high"]},
        },
    )
    assert values["safe"].probability == 0.9
    assert values["route"].label == "a"
    assert values["quality"].normalized == pytest.approx(0.9)
    assert decision.create_decision_provider({"enabled": False}) is None
    assert decision.create_decision_provider({"enabled": True, "backend": "none"}) is None
    assert isinstance(
        decision.create_decision_provider(
            {"enabled": True, "backend": "llm"}, llm=Chat()
        ),
        decision.LLMDecisionProvider,
    )


def test_settings_round_trip_masking_and_clear(tmp_path, monkeypatch):
    override = tmp_path / "settings.yaml"
    monkeypatch.setenv("ZHIGE_LOCAL_OVERRIDES_PATH", str(override))
    monkeypatch.setattr("src.secret_crypto.encrypt_secret", lambda value: "enc:" + value)
    monkeypatch.setattr(
        "src.secret_crypto.decrypt_secret",
        lambda value: value[4:] if isinstance(value, str) and value.startswith("enc:") else value,
    )
    assert settings._secret_field("api_key")
    assert settings._secret_field("access_token")
    assert not settings._secret_field("username")
    assert settings._mask("${OPENAI_KEY}") == "${OPENAI_KEY}"
    assert settings._mask("short") == "已设置"
    assert settings._mask("abcdefghijk") == "abcdef…"

    settings.save_overrides(
        {"llm": {"backend": "openai", "openai": {"api_key": "secret-value"}}}
    )
    raw = yaml.safe_load(override.read_text(encoding="utf-8"))
    assert raw["llm"]["openai"]["api_key"] == "enc:secret-value"
    assert settings.load_overrides()["llm"]["openai"]["api_key"] == "secret-value"

    view = settings.get_model_settings(
        {
            "llm": {
                "backend": "openai",
                "openai": {"model": "chat", "base_url": "https://example", "api_key": "123456789"},
            },
            "embedding": {"backend": "onnx", "onnx": {"model": "bge"}},
            "document_loader": {"vision": {"enabled": True, "model": "vision"}},
        }
    )
    assert view["llm"]["openai"]["api_key"] == "123456…"
    assert view["embedding"]["onnx"]["model"] == "bge"
    assert view["vision"]["enabled"] is True
    settings.clear_overrides()
    assert settings.load_overrides() == {}


def test_ingest_worker_job_helpers_and_executor(monkeypatch):
    job = {
        "meta": {
            "kb_id": "kb-1",
            "kb_name": "制度库",
            "collection_name": "collection-1",
            "owner_id": "owner-1",
        }
    }
    assert ingest_worker._kb_from_job(job)["access_role"] == "editor"
    with pytest.raises(ValueError, match="缺少"):
        ingest_worker._kb_from_job({"meta": {}})
    assert ingest_worker._runtime({"x": 1}) == {"x": 1}

    store = object()
    monkeypatch.setattr(
        "src.factories.TenantAwareFactory.get_chroma_store_by_name",
        classmethod(lambda cls, name, cfg: store),
    )
    kb, selected = ingest_worker._store_for(job, {})
    assert kb["id"] == "kb-1"
    assert selected is store

    updates = []
    monkeypatch.setattr(ingest_worker, "update_job", lambda job_id, **fields: updates.append(fields))
    monkeypatch.setitem(ingest_worker._EXECUTORS, "fake", lambda item, report: {"ok": True})
    result = ingest_worker.execute_job({"job_id": "job-1", "kind": "fake", "meta": {}})
    assert result == {"ok": True}
    assert [item["status"] for item in updates] == ["running", "done"]
    with pytest.raises(ValueError, match="不支持"):
        ingest_worker.execute_job({"job_id": "job-2", "kind": "missing"})


def test_ingest_worker_turns_termination_signal_into_stop_event(monkeypatch):
    registered = {}
    monkeypatch.setattr(
        ingest_worker.signal,
        "getsignal",
        lambda signum: ("previous", signum),
    )
    monkeypatch.setattr(
        ingest_worker.signal,
        "signal",
        lambda signum, handler: registered.__setitem__(signum, handler),
    )

    stop_event = threading.Event()
    restore = ingest_worker._install_stop_handlers(stop_event)
    termination_handler = registered[signal.SIGTERM]
    termination_handler(signal.SIGTERM, None)
    assert stop_event.is_set()

    restore()
    assert registered[signal.SIGTERM] == ("previous", signal.SIGTERM)
    assert registered[signal.SIGINT] == ("previous", signal.SIGINT)


def test_ingest_worker_releases_jobs_and_heartbeat_on_graceful_stop(monkeypatch):
    stop_event = threading.Event()
    events = []
    monkeypatch.setattr(ingest_worker, "_validate_worker_runtime", lambda: None)
    monkeypatch.setattr(ingest_worker, "_ensure_job_database", lambda: None)
    monkeypatch.setattr(
        ingest_worker,
        "write_worker_heartbeat",
        lambda worker_id: events.append(("heartbeat", worker_id)),
    )
    monkeypatch.setattr(
        ingest_worker,
        "remove_worker_heartbeat",
        lambda worker_id: events.append(("remove", worker_id)),
    )
    monkeypatch.setattr(
        ingest_worker,
        "interrupt_owner",
        lambda worker_id, message: events.append(("interrupt", worker_id)) or 0,
    )
    monkeypatch.setattr(
        ingest_worker,
        "_install_stop_handlers",
        lambda _event: (lambda: events.append(("restore", "signals"))),
    )

    def stop_after_one_poll():
        events.append(("poll", ingest_worker.WORKER_ID))
        stop_event.set()
        return False

    monkeypatch.setattr(ingest_worker, "_run_once_impl", stop_after_one_poll)
    ingest_worker.run_forever(0.2, stop_event=stop_event)

    assert events == [
        ("heartbeat", ingest_worker.WORKER_ID),
        ("poll", ingest_worker.WORKER_ID),
        ("restore", "signals"),
        ("interrupt", ingest_worker.WORKER_ID),
        ("remove", ingest_worker.WORKER_ID),
    ]


def test_web_search_normalization_status_and_partial_engine_failures(monkeypatch):
    assert web_search.normalize_result_url("HTTPS://Example.COM/a?b=1#fragment") == (
        "https://example.com/a?b=1"
    )
    assert web_search.normalize_result_url("javascript:alert(1)") == ""
    disabled = web_search.service_status({"web_search": {"enabled": False}})
    assert disabled["status"] == "disabled"

    def fake_request(url, *, section, timeout, payload=None):
        assert "/mega/search?" in url
        return {
            "results": [
                {"type": "organic", "title": "A", "url": "https://a.example", "rank": 1},
                {"type": "organic", "title": "Dup", "url": "https://a.example"},
                {"type": "image", "url": "https://ignored.example"},
                {"type": "organic", "title": "B", "url": "javascript:bad"},
            ],
            "meta": {"engines_failed": ["google"], "took_ms": 12},
        }

    monkeypatch.setattr(web_search, "_request_json", fake_request)
    result = web_search.search_web(
        {
            "web_search": {
                "enabled": True,
                "base_url": "http://search.local",
                "engines": ["baidu", "bing"],
            }
        },
        query=" policy ",
        engine="auto",
        limit=5,
    )
    assert len(result["results"]) == 1
    assert result["results"][0]["url"] == "https://a.example/"

    monkeypatch.setattr(web_search, "_request_json", lambda *args, **kwargs: {"status": "healthy"})
    healthy = web_search.service_status({"web_search": {"enabled": True}})
    assert healthy["available"] is True
    assert healthy["status"] == "healthy"
