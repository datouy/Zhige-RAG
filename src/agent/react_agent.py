"""ReAct 风格的 Agent 主类。

设计要点
--------

- **Function Calling 优先，文本 ReAct 兜底**：若 ``llm`` 提供
  ``chat_with_tools``（见 :class:`src.llm_provider.OpenAICompatLLM`），则优先走
  OpenAI tools 协议——LLM 直接返回结构化 ``tool_calls``，不再依赖正则解析
  ``Action:/ActionInput:``；只有当后端不支持 tools 参数（老模型/兼容层报错）
  或 ``llm`` 根本没有该方法时，才回退到文本 ReAct 路线。本地 ``LocalLLM``
  无此方法，行为与改造前完全一致。

- **事件流**：ReActAgent.run(...) 是生成器（也支持 stream 标记），逐 yield
  ``{"event": ..., "data": ...}`` 事件，便于 UI / WebSocket 实时展示。

- **异常吸收**：工具执行失败时只把错误作为 Observation 反馈给 LLM，并不
  直接抛给调用方；只有当 ``max_steps`` 次循环内仍然没有产出 Final Answer，
  才以 ``done`` 事件给出截断收尾。

- **可注入的 LLM**：构造时传入任意 duck-typed ``llm``，仅需具备 ``chat``、
  ``gen_cfg``、可选 ``tokenizer``。这让我们在测试中可以用 fake LLM。

事件格式
========

+-----------+---------------------------+---------------------------+
| event     | data 类型                  | 说明                      |
+===========+===========================+===========================+
| decision  | {"tool": str, "confidence": float} | d1 决策预选工具（可选）|
+-----------+---------------------------+---------------------------+
| thought   | str                        | LLM 思考文本（Thought）   |
+-----------+---------------------------+---------------------------+
| action    | {"tool": str, "input": dict}| 工具调用（Action+Input）  |
+-----------+---------------------------+---------------------------+
| observation | {"result": str, "ok": bool}| 工具返回结果              |
+-----------+---------------------------+---------------------------+
| token     | str                        | 最终回答的 token          |
+-----------+---------------------------+---------------------------+
| done      | {"steps": int, "tools_used": [str]} | 循环结束             |
+-----------+---------------------------+---------------------------+
| error     | str                        | 异常信息                  |
+-----------+---------------------------+---------------------------+

d1 决策工具预选
================

ReAct 依赖 LLM 严格输出 ``Action: 工具名`` 再正则解析，小参数量模型极易
输出不合法工具名或干脆不输出。若构造时传入 ``decision_provider``（见
:mod:`src.decision_provider`），则在进入循环前用 d1 的 ``choice`` 原语
**先选一次工具**（单次前向、毫秒级）：

- 高置信命中 → 作为"建议工具"写进 scratchpad，引导 LLM 少走弯路；
- 若 LLM 该轮没有给出合法 Action，则直接执行建议工具兜底，避免空转。

provider 为 ``None`` 时行为与改造前**完全一致**。
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional

from src.utils import get_logger

from .tool import Tool, ToolRegistry, ToolResult

logger = get_logger("agent.react")


# =====================================================================
#  ReAct 提示模板
# =====================================================================
# 日期/时间意图：命中即走本地时钟确定性回答，不进 ReAct 循环
_DATETIME_INTENT_RE = re.compile(r"今天|现在.*(?:时间|日期)|几号|几点|日期|星期")

REACT_SYSTEM_PROMPT = """你是一个中文知识库助手。当前日期：{current_date}。可以使用以下工具：

{tools}

请严格按照以下格式回答（每轮输出一段，直到给出 Final Answer）：
Thought: 你的思考，说明接下来要做什么
Action: 工具名（必须是以下之一：[{tool_names}]，若无需工具则填 None）
ActionInput: 一个 JSON object，例如 {{"query": "你好"}}；若 Action 是 None 则留空 JSON {{}}
Observation: 工具返回结果（自动填充，无需手写）

可以重复多轮 Thought/Action/Observation，直到你有足够信息给出最终回答：
Thought: 我现在可以回答了
Final Answer: 你的最终中文回答

约束：
1. 只使用列出的工具，不允许编造工具名；
2. ActionInput 必须是合法 JSON；
3. 涉及"今天/现在/当前时间/日期"的问题，必须调用 get_current_time 工具获取，禁止凭记忆猜测日期；
4. 最终回答只依据工具返回结果；工具没有提供的信息，明确说明无法得知；
3. 若工具出错，按 Observation 中的错误提示继续推理或改用其它工具；
4. 当不需要工具也能直接回答时，Action 写 None 并在下一行直接给 Final Answer。
"""

FC_SYSTEM_PROMPT = """你是中文知识库助手。当前日期：{current_date}。
你可以使用工具回答用户问题。涉及"今天/现在/当前时间/日期"的问题，必须调用 get_current_time 工具，禁止凭记忆猜测。
回答只依据工具返回结果；工具没有提供的信息，明确说明无法得知。
不需要工具时直接用中文回答。"""


@dataclass
class ReActConfig:
    """ReAct Agent 配置容器。"""

    max_steps: int = 5
    temperature: float = 0.2
    max_new_tokens: int = 512
    system_prompt: Optional[str] = None  # 覆盖默认 ReAct 提示模板


# =====================================================================
#  工具描述块构造
# =====================================================================
def _format_tools_block(tools: List[Tool]) -> str:
    """将工具列表格式化为 prompt 中"工具说明"那段文本。"""
    if not tools:
        return "（暂无可用工具）"
    lines: List[str] = []
    for t in tools:
        params = t.parameters or {"type": "object", "properties": {}}
        lines.append(f"- {t.name}: {t.description}")
        lines.append(f"  参数 JSON Schema: {json.dumps(params, ensure_ascii=False)}")
    return "\n".join(lines)


# =====================================================================
#  ReAct 输出解析
# =====================================================================
#  抓取 Thought / Action / ActionInput / Observation / Final Answer
#  说明：Observation 应由程序填充，因此 LLM 输出中即便出现也会被忽略。
_ACTION_RE = re.compile(r"Action\s*:\s*([^\n]+)")
_ACTION_INPUT_RE = re.compile(r"ActionInput\s*:\s*(\{.*?\})", re.DOTALL)
_THOUGHT_RE = re.compile(r"Thought\s*:\s*([^\n]*)")
_FINAL_RE = re.compile(r"Final\s*Answer\s*:\s*(.+?)(?:\n\s*$|\Z)", re.DOTALL)


@dataclass
class _ParsedStep:
    thought: str = ""
    action: Optional[str] = None
    action_input: Dict[str, Any] = field(default_factory=dict)
    final_answer: Optional[str] = None


def _parse_llm_output(text: str) -> _ParsedStep:
    """从 LLM 输出中抽取结构化字段。

    Args:
        text: LLM 单轮输出文本（可能包含多行）。

    Returns:
        :class:`_ParsedStep`（仅含 LLM 实际输出的字段；缺失则默认）。
    """
    step = _ParsedStep()

    thought_m = _THOUGHT_RE.search(text)
    if thought_m:
        step.thought = thought_m.group(1).strip()

    action_m = _ACTION_RE.search(text)
    if action_m:
        raw = action_m.group(1).strip()
        # 容错：去掉常见的尾部逗号、句号；遇到 None / 无 也视作空
        raw = raw.rstrip(",.; ")
        if raw.lower() in ("none", "null", "", "无", "不需要"):
            step.action = None
        else:
            step.action = raw

    input_m = _ACTION_INPUT_RE.search(text)
    if input_m:
        raw_json = input_m.group(1).strip()
        try:
            parsed = json.loads(raw_json)
            if isinstance(parsed, dict):
                step.action_input = parsed
            else:
                step.action_input = {"value": parsed}
        except Exception:
            # 尝试简单修复：去掉末尾多余逗号
            fixed = re.sub(r",\s*([\]}])", r"\1", raw_json)
            try:
                parsed = json.loads(fixed)
                step.action_input = parsed if isinstance(parsed, dict) else {"value": parsed}
            except Exception:
                step.action_input = {"_raw": raw_json}

    final_m = _FINAL_RE.search(text)
    if final_m:
        step.final_answer = final_m.group(1).strip()

    return step


# =====================================================================
#  ReAct Agent 主类
# =====================================================================
class ReActAgent:
    """ReAct 风格 Agent。

    典型用法::

        agent = ReActAgent(llm=my_llm, tools=BuiltinTools.create(vector_store=my_store))
        for ev in agent.run("2+3=?"):
            print(ev)
    """

    def __init__(
        self,
        llm: Any,
        tools: ToolRegistry,
        max_steps: int = 5,
        decision_provider: Optional[Any] = None,
        tool_select_min_confidence: float = 0.5,
        system_prompt: Optional[str] = None,
    ) -> None:
        if llm is None:
            raise ValueError("llm 不能为空")
        if not isinstance(tools, ToolRegistry):
            raise TypeError("tools 必须是 ToolRegistry 实例")
        self.llm = llm
        self.tools = tools
        self.max_steps = max(1, int(max_steps))
        # 可选 d1 决策 provider：用于工具预选（None → 行为同改造前）
        self.decision_provider = decision_provider
        self.tool_select_min_confidence = float(tool_select_min_confidence)
        self.system_prompt = (system_prompt or "").strip() or None
        self.history: List[Dict[str, Any]] = []

    # ------------------------------------------------------------------
    #  d1 决策工具预选（choice 原语）
    # ------------------------------------------------------------------
    _TOOL_SELECT_INSTRUCTION = (
        "根据用户问题，判断应当调用哪一个工具。若无需任何工具即可直接回答，"
        "选择「__none__」。只依据问题本身与各工具描述判断。"
    )
    _NO_TOOL_OPTION = "__none__"

    def _select_tool_by_decision(self, query: str) -> Optional[Any]:
        """用 d1 ``choice`` 原语预选一个工具。

        Returns:
            :class:`~src.decision_provider.ChoiceResult`；未启用 / 工具不足 2 个 /
            置信度不足 / 决策失败时返回 ``None``。
        """
        if self.decision_provider is None:
            return None
        names = self.tools.list_names()
        if len(names) < 2:
            return None
        criteria: Dict[str, str] = {}
        for t in self.tools.list_tools():
            criteria[t.name] = (t.description or t.name).strip()[:160]
        criteria[self._NO_TOOL_OPTION] = "不需要任何工具，可以直接回答"
        try:
            res = self.decision_provider.choice(
                f"用户问题：{query.strip()}",
                self._TOOL_SELECT_INSTRUCTION,
                criteria,
                key="tool",
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("决策工具预选失败（忽略）: %s", exc)
            return None
        if res is None:
            return None
        if res.label == self._NO_TOOL_OPTION or res.label not in names:
            return None
        if res.confidence < self.tool_select_min_confidence:
            return None
        return res

    # ------------------------------------------------------------------
    def _build_system_prompt(self, suffix: str = "") -> str:
        tool_list = self.tools.list_tools()
        names = self.tools.list_names()
        from datetime import datetime

        prompt = REACT_SYSTEM_PROMPT.format(
            tools=_format_tools_block(tool_list),
            tool_names=", ".join(names),
            current_date=datetime.now().strftime("%Y年%m月%d日"),
        )
        if self.system_prompt:
            prompt += f"\n\n当前 Agent 的额外工作说明：\n{self.system_prompt}"
        if suffix:
            prompt += f"\n\n本次请求约束：\n{suffix.strip()}"
        return prompt

    def _build_fc_system_prompt(self, suffix: str = "") -> str:
        from datetime import datetime

        prompt = FC_SYSTEM_PROMPT.format(
            current_date=datetime.now().strftime("%Y年%m月%d日"),
        )
        if self.system_prompt:
            prompt += f"\n\n当前 Agent 的额外工作说明：\n{self.system_prompt}"
        if suffix:
            prompt += f"\n\n本次请求约束：\n{suffix.strip()}"
        return prompt

    def _supports_function_calling(self) -> bool:
        return callable(getattr(self.llm, "chat_with_tools", None))

    def run(
        self,
        query: str,
        stream: bool = True,
        generation: Optional[Any] = None,
        prompt_suffix: str = "",
    ) -> Iterator[Dict[str, Any]]:
        """Run one request with optional per-request generation and prompt limits."""
        if self._supports_function_calling():
            yield from self._run_fc(
                query,
                stream=stream,
                generation=generation,
                prompt_suffix=prompt_suffix,
            )
        else:
            yield from self._run_text_react(
                query,
                stream=stream,
                generation=generation,
                prompt_suffix=prompt_suffix,
            )

    def _run_fc(
        self,
        query: str,
        stream: bool = True,
        generation: Optional[Any] = None,
        prompt_suffix: str = "",
    ) -> Iterator[Dict[str, Any]]:
        self.history = []
        tools_used: List[str] = []
        if not query or not isinstance(query, str):
            yield {"event": "error", "data": "query 不能为空"}
            return
        if _DATETIME_INTENT_RE.search(query):
            from datetime import datetime
            now = datetime.now()
            answer = f"今天是 {now.strftime('%Y年%m月%d日')}，当前时间 {now.strftime('%H:%M:%S')}。"
            yield {"event": "done", "data": {"steps": 1, "tools_used": ["local_clock"], "answer": answer}}
            return
        self._ensure_llm_loaded()
        tool_names = self.tools.list_names()
        schemas = self.tools.to_openai_schemas()
        msgs: List[Dict[str, Any]] = [
            {"role": "system", "content": self._build_fc_system_prompt(prompt_suffix)},
            {"role": "user", "content": query.strip()},
        ]
        steps = 0
        try:
            for step_idx in range(self.max_steps):
                steps = step_idx + 1
                try:
                    llm_started = time.perf_counter()
                    resp = self.llm.chat_with_tools(msgs, schemas, generation=generation)
                    llm_ms = round((time.perf_counter() - llm_started) * 1000.0, 2)
                except Exception as exc:
                    msg = str(exc)
                    if "tool" in msg.lower() or "function" in msg.lower() or "400" in msg or "422" in msg:
                        logger.warning("FC不可用回退文本ReAct: %s", exc)
                        yield from self._run_text_react(
                            query,
                            stream=stream,
                            generation=generation,
                            prompt_suffix=prompt_suffix,
                        )
                        return
                    raise
                yield {
                    "event": "llm",
                    "data": {
                        "step": steps,
                        "mode": "function_calling",
                        "latency_ms": llm_ms,
                        "input_chars": sum(len(str(item.get("content") or "")) for item in msgs),
                        "output_chars": len(resp.get("content") or "") if isinstance(resp, dict) else len(str(resp)),
                        "tool_call_count": len((resp.get("tool_calls") or [])) if isinstance(resp, dict) else 0,
                    },
                }
                if isinstance(resp, str):
                    logger.warning("FC返回str回退文本ReAct")
                    yield from self._run_text_react(
                        query,
                        stream=stream,
                        generation=generation,
                        prompt_suffix=prompt_suffix,
                    )
                    return
                content = (resp.get("content") or "").strip()
                calls = resp.get("tool_calls") or []
                self.history.append({"step": steps, "fc_content": content, "calls": calls})
                if content:
                    yield {"event": "thought", "data": content}
                if not calls:
                    final = content or "已完成。"
                    if stream:
                        for piece in self._yield_tokens(final):
                            yield {"event": "token", "data": piece}
                    yield {"event": "done", "data": {"steps": steps, "tools_used": tools_used, "answer": final}}
                    return
                for tc in calls[:3]:
                    name = tc.get("name", "")
                    args = tc.get("arguments") or {}
                    if name not in tool_names:
                        obs = f"未知工具 '{name}'，可用：{tool_names}"
                        yield {"event": "observation", "data": {"result": obs, "ok": False}}
                        msgs.append({"role": "assistant", "content": content or ""})
                        msgs.append({"role": "user", "content": f"工具名错误：{obs}，请重试或直接回答。"})
                        continue
                    tool = self.tools.get(name)
                    yield {"event": "action", "data": {"tool": name, "input": args}}
                    t0 = time.perf_counter()
                    try:
                        result = tool.safe_run(**(args if isinstance(args, dict) else {}))
                    except Exception as exc:
                        result = ToolResult(success=False, content=None, error=f"{type(exc).__name__}: {exc}")
                    ms = round((time.perf_counter() - t0) * 1000.0, 2)
                    if result.success and name not in tools_used:
                        tools_used.append(name)
                    obs = self._format_observation(result)
                    yield {"event": "observation", "data": {"result": obs, "ok": result.success, "latency_ms": ms}}
                    msgs.append({"role": "assistant", "content": content or "", "tool_calls": [{"id": tc.get("id", name), "type": "function", "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]})
                    msgs.append({"role": "tool", "tool_call_id": tc.get("id", name), "name": name, "content": obs})
            try:
                end = self.llm.chat(
                    msgs + [{"role": "user", "content": "请综合以上工具结果，给出最终中文回答。"}],
                    generation=generation,
                    stream=False,
                )
            except Exception:
                end = "抱歉，Agent 达到最大步数仍未得出最终结论。"
            if not isinstance(end, str):
                end = str(end)
            if stream:
                for piece in self._yield_tokens(end.strip()):
                    yield {"event": "token", "data": piece}
            yield {"event": "done", "data": {"steps": steps, "tools_used": tools_used, "answer": end.strip(), "truncated": True}}
        except Exception:
            logger.exception("FC链路失败回退文本ReAct")
            yield from self._run_text_react(
                query,
                stream=stream,
                generation=generation,
                prompt_suffix=prompt_suffix,
            )
            return

    def _ensure_llm_loaded(self) -> None:
        """若 LLM 是 :class:`LocalLLM` 风格懒加载的，触发 ensure。"""
        if hasattr(self.llm, "ensure_llm"):
            try:
                self.llm.ensure_llm()  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass
        if getattr(self.llm, "model", None) is None and hasattr(self.llm, "_load_model"):
            try:
                self.llm._load_model()  # type: ignore[attr-defined]
                self.llm._load_tokenizer()  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------
    def _run_text_react(
        self,
        query: str,
        stream: bool = True,
        generation: Optional[Any] = None,
        prompt_suffix: str = "",
    ) -> Iterator[Dict[str, Any]]:
        """文本 ReAct 路线（LocalLLM / 不支持 tools 时的兜底）。"""
        self.history = []
        tools_used: List[str] = []
        steps = 0

        if not query or not isinstance(query, str):
            yield {"event": "error", "data": "query 不能为空"}
            return

        # A3 确定性短路：日期/时间类问题直接用本地时钟回答。
        # 1.5B 模型在 ReAct 协议下经常不调用 get_current_time 而凭训练记忆
        # 编造日期（实测答"2023年4月1日"），这类确定性事实不交给模型。
        if _DATETIME_INTENT_RE.search(query):
            from datetime import datetime

            now = datetime.now()
            answer = f"今天是 {now.strftime('%Y年%m月%d日')}，当前时间 {now.strftime('%H:%M:%S')}。"
            steps = 1
            yield {
                "event": "done",
                "data": {"steps": steps, "tools_used": ["local_clock"], "answer": answer},
            }
            return

        self._ensure_llm_loaded()

        tool_names = self.tools.list_names()
        sys_prompt = self._build_system_prompt(prompt_suffix)
        scratchpad = (
            "用户问题："
            + query.strip()
            + "\n\n"
            "Thought: 我需要先看看有哪些工具，并选择合适的步骤回答这个问题。\n"
            "Action: None\n"
            "ActionInput: {}\n"
        )

        # d1 决策工具预选（可选）：单次前向先选一次工具，作为引导与兜底
        suggested_tool: Optional[str] = None
        suggestion = self._select_tool_by_decision(query)
        if suggestion is not None:
            suggested_tool = suggestion.label
            yield {
                "event": "decision",
                "data": {"tool": suggested_tool, "confidence": round(suggestion.confidence, 4)},
            }
            scratchpad += (
                f"Thought: 决策层建议优先使用工具 {suggested_tool}"
                f"（置信度 {suggestion.confidence:.2f}）。\n"
            )
        suggested_consumed = False

        final_answer: Optional[str] = None

        for step_idx in range(self.max_steps):
            steps = step_idx + 1
            messages = [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": scratchpad},
            ]

            try:
                llm_started = time.perf_counter()
                llm_out = self.llm.chat(messages, generation=generation, stream=False)
                llm_ms = round((time.perf_counter() - llm_started) * 1000.0, 2)
            except Exception as exc:  # noqa: BLE001
                logger.exception("LLM 调用失败")
                yield {"event": "error", "data": f"LLM 调用失败: {exc}"}
                return

            if not isinstance(llm_out, str):
                llm_out = str(llm_out)

            yield {
                "event": "llm",
                "data": {
                    "step": steps,
                    "mode": "text_react",
                    "latency_ms": llm_ms,
                    "input_chars": sum(len(str(item.get("content") or "")) for item in messages),
                    "output_chars": len(llm_out),
                },
            }

            parsed = _parse_llm_output(llm_out)

            # 1) Thought
            if parsed.thought:
                yield {"event": "thought", "data": parsed.thought}

            self.history.append(
                {
                    "step": steps,
                    "raw_llm": llm_out,
                    "parsed": {
                        "thought": parsed.thought,
                        "action": parsed.action,
                        "action_input": parsed.action_input,
                        "final_answer": parsed.final_answer,
                    },
                }
            )

            # 2) Final Answer 优先返回
            if parsed.final_answer is not None:
                final_answer = parsed.final_answer
                # 流式 yield 每个字符（也支持非字符 token）
                if stream:
                    for piece in self._yield_tokens(final_answer):
                        yield {"event": "token", "data": piece}
                yield {
                    "event": "done",
                    "data": {"steps": steps, "tools_used": tools_used, "answer": final_answer},
                }
                return

            # 3) Action —— 验证是否在白名单
            action = parsed.action
            if action is None:
                # d1 决策兜底：LLM 没给出合法 Action 时，若决策层已高置信预选工具，
                # 直接执行该工具，避免白白空转一轮（小模型常见失败模式）。
                if suggested_tool and not suggested_consumed:
                    action = suggested_tool
                    suggested_consumed = True
                    yield {
                        "event": "thought",
                        "data": f"决策层建议使用工具 {action}，直接执行。",
                    }
                else:
                    # Agent 自评：没想用工具也没产出 Final Answer，提示它产出结论
                    scratchpad += (
                        "\nThought: 我暂时不需要工具，但还没给出最终回答。"
                        "请直接给出 Final Answer。\n"
                    )
                    continue

            if action not in tool_names:
                obs_text = f"未知工具 '{action}'，可用工具：{tool_names}"
                yield {"event": "observation", "data": {"result": obs_text, "ok": False}}
                scratchpad += (
                    f"\nThought: {parsed.thought or '选择工具'}\n"
                    f"Action: {action}\nActionInput: {json.dumps(parsed.action_input, ensure_ascii=False)}\n"
                    f"Observation: {obs_text}\n"
                )
                continue

            # 4) 执行工具（try/except 保护；safe_run 已吸收大部分异常）
            tool = self.tools.get(action)
            params = parsed.action_input or {}
            yield {
                "event": "action",
                "data": {"tool": action, "input": params},
            }
            t0 = time.perf_counter()
            try:
                result = tool.safe_run(**params)
            except Exception as exc:  # noqa: BLE001 - 最后一层保险
                logger.exception("工具 %s 执行崩溃", action)
                result = ToolResult(success=False, content=None, error=f"{type(exc).__name__}: {exc}")
            elapsed_ms = (time.perf_counter() - t0) * 1000.0

            if result.success and action not in tools_used:
                tools_used.append(action)

            obs_text = self._format_observation(result)
            yield {
                "event": "observation",
                "data": {"result": obs_text, "ok": result.success, "latency_ms": round(elapsed_ms, 2)},
            }

            scratchpad += (
                f"\nThought: {parsed.thought or '执行工具'}\n"
                f"Action: {action}\nActionInput: {json.dumps(params, ensure_ascii=False)}\n"
                f"Observation: {obs_text}\n"
            )

        # 5) 超过 max_steps 仍未给出 Final Answer → 截断
        try:
            fallback = self._summarize_fallback(scratchpad, tool_names, generation=generation)
        except Exception as exc:  # noqa: BLE001
            logger.warning("生成截断 fallback 失败：%s", exc)
            fallback = "抱歉，Agent 达到最大步数仍未得出最终结论。"

        if stream:
            for piece in self._yield_tokens(fallback):
                yield {"event": "token", "data": piece}
        yield {
            "event": "done",
            "data": {
                "steps": steps,
                "tools_used": tools_used,
                "answer": fallback,
                "truncated": True,
            },
        }

    # ------------------------------------------------------------------
    @staticmethod
    def _yield_tokens(text: str):
        """尽量按"感知上"的 token 切分文本，便于流式 UI 逐字显示。"""
        # 简单按字符切分（中文友好），一次 2-4 个字符
        if not text:
            return
        i = 0
        n = len(text)
        while i < n:
            chunk = text[i : i + 4]
            i += 4
            yield chunk

    @staticmethod
    def _format_observation(result: ToolResult) -> str:
        """把 ToolResult 序列化成 Observation 文本。"""
        if result.success:
            content = result.content
            try:
                if isinstance(content, (dict, list)):
                    return json.dumps(content, ensure_ascii=False)
                return str(content)
            except Exception:  # noqa: BLE001
                return str(content)
        return f"[error] {result.error or '未知错误'}"

    def _summarize_fallback(
        self,
        scratchpad: str,
        tool_names: List[str],
        generation: Optional[Any] = None,
    ) -> str:
        """超过 max_steps 时的兜底：让 LLM 综合已用工具结果给一个简洁回答。"""
        summary_messages = [
            {
                "role": "system",
                "content": (
                    "你是中文知识库助手。下面是一段 ReAct 推理过程的全部历史。"
                    "请综合信息给出对用户问题的简洁回答；如无足够信息请直接说明。"
                ),
            },
            {
                "role": "user",
                "content": scratchpad + "\n\n请仅输出最终中文回答，不要写 Thought/Action 标记。",
            },
        ]
        try:
            text = self.llm.chat(summary_messages, generation=generation, stream=False)
        except Exception as exc:  # noqa: BLE001
            logger.warning("fallback LLM 调用失败: %s", exc)
            return "Agent 达到最大步数仍未得出最终结论。"
        text = (text or "").strip()
        # 去掉可能残留的标记
        text = re.sub(r"Thought:.*?(?=\n|$)", "", text, flags=re.DOTALL)
        text = re.sub(r"Action:.*?(?=\n|$)", "", text)
        text = re.sub(r"ActionInput:.*?(?=\n|$)", "", text)
        text = re.sub(r"Observation:.*?(?=\n|$)", "", text)
        return text.strip() or "Agent 达到最大步数仍未得出最终结论。"


__all__ = ["ReActAgent", "ReActConfig"]
