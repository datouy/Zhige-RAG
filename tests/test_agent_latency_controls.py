from __future__ import annotations

from types import SimpleNamespace

from api.routes.agent import _agent_request_controls, _trim_answer_to_budget
from src.llm import GenerationConfig


def test_explicit_answer_budget_sets_generation_and_prompt_limit():
    agent = SimpleNamespace(llm=SimpleNamespace(gen_cfg=GenerationConfig(max_new_tokens=2048)))
    saved_agent = {
        "scope": {
            "response_policy": {
                "simple_answer_max_chars": 600,
                "complex_answer_max_chars": 1800,
            }
        }
    }
    generation, suffix, char_limit = _agent_request_controls(
        agent,
        saved_agent,
        "快速检查 git_status，只输出结论，不超过 400 字。",
    )
    assert char_limit == 400
    assert generation.max_new_tokens == 464
    assert "最多 400" in suffix
    assert agent.llm.gen_cfg.max_new_tokens == 2048


def test_answer_budget_trims_at_a_structural_boundary():
    answer = "结论\n" + "风险内容" * 120 + "\n建议动作\n" + "继续" * 80
    trimmed = _trim_answer_to_budget(answer, 500)
    assert len(trimmed) <= 500
    assert trimmed.endswith("…")
    assert "风险内容" in trimmed
