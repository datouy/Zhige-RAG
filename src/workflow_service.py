"""Validation and execution for small visual Agent DAGs."""
from __future__ import annotations

import re
from collections import defaultdict, deque
from typing import Any, Dict, Iterable, List, Tuple

from src.utils import get_logger


logger = get_logger("workflow_service")

WORKFLOW_NODE_TYPES = frozenset({"input", "retrieval", "answer", "template", "output"})
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_MAX_NODES = 100
_MAX_EDGES = 300


class WorkflowValidationError(ValueError):
    """Invalid DAG or unsafe workflow definition."""


def _nodes(definition: Dict[str, Any]) -> List[Dict[str, Any]]:
    nodes = definition.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        raise WorkflowValidationError("工作流至少需要一个节点")
    if len(nodes) > _MAX_NODES:
        raise WorkflowValidationError(f"工作流最多 {_MAX_NODES} 个节点")
    if any(not isinstance(item, dict) for item in nodes):
        raise WorkflowValidationError("节点必须是对象")
    return list(nodes)


def _edges(definition: Dict[str, Any]) -> List[Dict[str, Any]]:
    edges = definition.get("edges") or []
    if not isinstance(edges, list):
        raise WorkflowValidationError("edges 必须是数组")
    if len(edges) > _MAX_EDGES:
        raise WorkflowValidationError(f"工作流最多 {_MAX_EDGES} 条连线")
    if any(not isinstance(item, dict) for item in edges):
        raise WorkflowValidationError("连线必须是对象")
    return list(edges)


def validate_workflow(definition: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(definition, dict):
        raise WorkflowValidationError("工作流定义必须是对象")
    nodes = _nodes(definition)
    node_ids: List[str] = []
    for node in nodes:
        node_id = str(node.get("id") or "")
        if not _ID_RE.fullmatch(node_id):
            raise WorkflowValidationError("节点 id 必须为 1-64 位字母、数字、下划线或连字符")
        if node_id in node_ids:
            raise WorkflowValidationError(f"节点 id 重复: {node_id}")
        node_type = str(node.get("type") or "")
        if node_type not in WORKFLOW_NODE_TYPES:
            raise WorkflowValidationError(f"不支持的节点类型: {node_type}")
        config = node.get("config", {})
        if not isinstance(config, dict):
            raise WorkflowValidationError(f"节点 {node_id} 的 config 必须是对象")
        node_ids.append(node_id)
    node_set = set(node_ids)

    edge_ids: set[Tuple[str, str]] = set()
    graph: Dict[str, List[str]] = defaultdict(list)
    indegree = {node_id: 0 for node_id in node_ids}
    for edge in _edges(definition):
        source = str(edge.get("source") or "")
        target = str(edge.get("target") or "")
        if source not in node_set or target not in node_set:
            raise WorkflowValidationError("连线引用了不存在的节点")
        if source == target:
            raise WorkflowValidationError("节点不能连接自身")
        if (source, target) in edge_ids:
            continue
        edge_ids.add((source, target))
        graph[source].append(target)
        indegree[target] += 1

    queue = deque(node_id for node_id in node_ids if indegree[node_id] == 0)
    visited = 0
    while queue:
        current = queue.popleft()
        visited += 1
        for target in graph[current]:
            indegree[target] -= 1
            if indegree[target] == 0:
                queue.append(target)
    if visited != len(node_ids):
        raise WorkflowValidationError("工作流连线存在环")
    return {"nodes": nodes, "edges": [
        {"source": source, "target": target} for source, target in sorted(edge_ids)
    ]}


def _predecessor_values(
    node_id: str,
    predecessors: Dict[str, List[str]],
    values: Dict[str, Any],
) -> Any:
    incoming = predecessors.get(node_id, [])
    if not incoming:
        return None
    if len(incoming) == 1:
        return values.get(incoming[0])
    return {parent: values.get(parent) for parent in incoming}


def _render(template: str, value: Any, input_text: str) -> str:
    rendered = str(template or "")
    rendered = rendered.replace("{{input}}", input_text)
    if isinstance(value, str):
        rendered = rendered.replace("{{value}}", value)
    return rendered.strip()


def _top_k(value: Any) -> int:
    try:
        parsed = int(value or 5)
    except (TypeError, ValueError) as exc:
        raise WorkflowValidationError("top_k 必须是 1 到 30 的整数") from exc
    return max(1, min(30, parsed))


def execute_workflow(
    definition: Dict[str, Any],
    *,
    input_text: str,
    pipeline: Any,
    user_id: str,
    allowed_groups: Iterable[str],
) -> Dict[str, Any]:
    """Execute the validated DAG with deterministic topological order."""
    validated = validate_workflow(definition)
    nodes = {str(item["id"]): item for item in validated["nodes"]}
    outgoing: Dict[str, List[str]] = defaultdict(list)
    incoming: Dict[str, List[str]] = defaultdict(list)
    indegree = {node_id: 0 for node_id in nodes}
    for edge in validated["edges"]:
        source = str(edge["source"])
        target = str(edge["target"])
        outgoing[source].append(target)
        incoming[target].append(source)
        indegree[target] += 1
    ready = deque(node_id for node_id in nodes if indegree[node_id] == 0)
    groups = list(dict.fromkeys(str(group) for group in allowed_groups))
    values: Dict[str, Any] = {}
    steps: List[Dict[str, Any]] = []
    citations: List[Dict[str, Any]] = []
    while ready:
        node_id = ready.popleft()
        node = nodes[node_id]
        node_type = str(node.get("type") or "")
        config = node.get("config") if isinstance(node.get("config"), dict) else {}
        parent_value = _predecessor_values(node_id, incoming, values)
        if node_type == "input":
            value: Any = input_text
        elif node_type == "retrieval":
            query = _render(str(config.get("query") or "{{input}}"), parent_value, input_text)
            if not query:
                raise WorkflowValidationError(f"检索节点 {node_id} 的查询为空")
            top_k = _top_k(config.get("top_k"))
            hits = pipeline.retrieve(
                query,
                top_k=top_k,
                allowed_groups=groups,
            )
            value = [
                {
                    "id": hit.id,
                    "text": hit.text,
                    "score": float(hit.score),
                    "metadata": dict(hit.metadata or {}),
                }
                for hit in hits
            ]
        elif node_type == "answer":
            query = _render(str(config.get("query") or "{{input}}"), parent_value, input_text)
            if not query:
                raise WorkflowValidationError(f"回答节点 {node_id} 的查询为空")
            top_k = _top_k(config.get("top_k"))
            result = pipeline.answer(
                query,
                top_k=top_k,
                user_id=user_id,
                allowed_groups=groups,
            )
            value = result.answer
            citations.extend(dict(item) for item in (result.sources or []))
        elif node_type == "template":
            value = _render(
                str(config.get("template") or "{{input}}"), parent_value, input_text
            )
        else:  # output
            value = parent_value if parent_value is not None else input_text
        values[node_id] = value
        steps.append(
            {
                "id": node_id,
                "type": node_type,
                "summary": str(value)[:1000] if not isinstance(value, list) else f"{len(value)} 个结果",
            }
        )
        for target in outgoing[node_id]:
            indegree[target] -= 1
            if indegree[target] == 0:
                ready.append(target)

    outputs = [values[node_id] for node_id, node in nodes.items() if node.get("type") == "output"]
    return {
        "output": outputs[-1] if outputs else values.get(list(nodes)[-1]),
        "steps": steps,
        "citations": citations,
    }


__all__ = [
    "WORKFLOW_NODE_TYPES",
    "WorkflowValidationError",
    "execute_workflow",
    "validate_workflow",
]
