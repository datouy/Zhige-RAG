"""Safe structured-table querying for Excel and CSV knowledge sources."""
from __future__ import annotations

import re
import sqlite3
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

from src.db.models import DocumentTable
from src.utils import get_logger

logger = get_logger("table_query")


class TableQueryError(ValueError):
    """A user-facing table query error."""


_FORBIDDEN_SQL = re.compile(
    r"\b(insert|update|delete|drop|alter|create|attach|detach|pragma|vacuum|replace|reindex)\b",
    re.IGNORECASE,
)
_SQL_START = re.compile(r"^\s*(select|with)\b", re.IGNORECASE)
_LIMIT_RE = re.compile(r"\blimit\s+\d+\b", re.IGNORECASE)


def _load_table(table: DocumentTable) -> tuple[List[str], List[List[Any]]]:
    import json

    try:
        headers = json.loads(table.headers_json or "[]")
        rows = json.loads(table.rows_json or "[]")
    except (TypeError, ValueError) as exc:
        raise TableQueryError("表格数据损坏，无法查询") from exc
    if not isinstance(headers, list) or not isinstance(rows, list):
        raise TableQueryError("表格结构无效")
    return [str(value) for value in headers], [
        list(row) for row in rows if isinstance(row, list)
    ]


def _unique_columns(headers: Sequence[str], width: int) -> tuple[List[str], Dict[str, str]]:
    columns: List[str] = []
    lookup: Dict[str, str] = {}
    used: set[str] = set()
    for index in range(width):
        original = str(headers[index]).strip() if index < len(headers) else ""
        original = original or f"列{index + 1}"
        base = re.sub(r"[^0-9A-Za-z_\u4e00-\u9fff]+", "_", original).strip("_") or f"c{index}"
        if base[0].isdigit():
            base = f"c_{base}"
        candidate = base
        suffix = 2
        while candidate.casefold() in used:
            candidate = f"{base}_{suffix}"
            suffix += 1
        used.add(candidate.casefold())
        columns.append(candidate)
        lookup[original] = candidate
        lookup[candidate] = candidate
    return columns, lookup


def _coerce(value: Any) -> Any:
    if value is None or isinstance(value, (int, float)):
        return value
    raw = str(value).strip()
    if raw == "":
        return None
    if re.fullmatch(r"[-+]?\d{1,18}", raw):
        try:
            return int(raw)
        except ValueError:
            pass
    if re.fullmatch(r"[-+]?(?:\d+\.\d*|\d*\.\d+)(?:[eE][-+]?\d+)?", raw):
        try:
            return float(raw)
        except ValueError:
            pass
    return raw


def _quote_identifier(value: str) -> str:
    return '"' + str(value).replace('"', '""') + '"'


def _prepare_table(table: DocumentTable) -> tuple[sqlite3.Connection, List[str], Dict[str, str], int]:
    headers, rows = _load_table(table)
    width = max(
        len(headers),
        max((len(row) for row in rows), default=0),
        1,
    )
    columns, lookup = _unique_columns(headers, width)
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE records ("
        + ", ".join(_quote_identifier(column) for column in columns)
        + ")"
    )
    placeholders = ", ".join("?" for _ in columns)
    cleaned_rows = []
    for row in rows:
        padded = [_coerce(row[index]) if index < len(row) else None for index in range(width)]
        cleaned_rows.append(padded)
    if cleaned_rows:
        conn.executemany(
            f"INSERT INTO records VALUES ({placeholders})", cleaned_rows
        )
    return conn, columns, lookup, len(cleaned_rows)


def _resolve_column(value: str, columns: Sequence[str], lookup: Dict[str, str]) -> str:
    raw = str(value or "").strip()
    resolved = lookup.get(raw) or lookup.get(raw.casefold())
    if resolved in columns:
        return resolved
    lowered = {column.casefold(): column for column in columns}
    resolved = lowered.get(raw.casefold())
    if resolved:
        return resolved
    raise TableQueryError(f"未知列：{value}（可用列：{', '.join(columns)}）")


def _safe_sql(sql: str) -> str:
    clean = str(sql or "").strip()
    clean = re.sub(r"^```(?:sql)?\s*|\s*```$", "", clean, flags=re.IGNORECASE)
    clean = clean.strip().rstrip(";").strip()
    if not _SQL_START.match(clean):
        raise TableQueryError("只允许 SELECT 查询")
    if _FORBIDDEN_SQL.search(clean) or ";" in clean:
        raise TableQueryError("SQL 包含不允许的写操作或多条语句")
    if not _LIMIT_RE.search(clean):
        clean = f"SELECT * FROM ({clean}) LIMIT 200"
    return clean


def execute_sql(table: DocumentTable, sql: str, *, max_rows: int = 200) -> Dict[str, Any]:
    conn, columns, _lookup, source_rows = _prepare_table(table)
    safe = _safe_sql(sql)

    def _authorizer(action, arg1, _arg2, _db, _trigger) -> int:
        allowed = {
            sqlite3.SQLITE_SELECT,
            sqlite3.SQLITE_READ,
            sqlite3.SQLITE_FUNCTION,
            sqlite3.SQLITE_RECURSIVE,
        }
        return sqlite3.SQLITE_OK if action in allowed else sqlite3.SQLITE_DENY

    try:
        conn.set_authorizer(_authorizer)
        cursor = conn.execute(safe)
        rows = cursor.fetchmany(max(1, min(1000, int(max_rows))))
        result_columns = [description[0] for description in cursor.description or []]
        return {
            "columns": result_columns,
            "rows": [dict(row) for row in rows],
            "row_count": len(rows),
            "source_rows": source_rows,
            "sql": safe,
        }
    except sqlite3.Error as exc:
        raise TableQueryError(f"表格查询失败：{exc}") from exc
    finally:
        conn.close()


def _filter_clause(
    filters: Iterable[Dict[str, Any]],
    columns: Sequence[str],
    lookup: Dict[str, str],
) -> tuple[str, List[Any]]:
    clauses: List[str] = []
    params: List[Any] = []
    operators = {
        "eq": "=",
        "ne": "!=",
        "gt": ">",
        "gte": ">=",
        "lt": "<",
        "lte": "<=",
        "contains": "LIKE",
    }
    for item in filters:
        column = _resolve_column(str(item.get("column") or ""), columns, lookup)
        op = str(item.get("op") or "eq").lower()
        value = _coerce(item.get("value"))
        if op == "between":
            values = item.get("value")
            if not isinstance(values, list) or len(values) != 2:
                raise TableQueryError("between 需要两个边界值")
            clauses.append(f"{_quote_identifier(column)} BETWEEN ? AND ?")
            params.extend([_coerce(values[0]), _coerce(values[1])])
        elif op == "in":
            values = item.get("value")
            if not isinstance(values, list) or not values:
                raise TableQueryError("in 需要非空值列表")
            clauses.append(
                f"{_quote_identifier(column)} IN ({', '.join('?' for _ in values)})"
            )
            params.extend(_coerce(value) for value in values)
        elif op in ("contains", "like"):
            clauses.append(f"CAST({_quote_identifier(column)} AS TEXT) LIKE ?")
            params.append(f"%{value}%")
        elif op in operators:
            clauses.append(f"{_quote_identifier(column)} {operators[op]} ?")
            params.append(value)
        else:
            raise TableQueryError(f"不支持的筛选操作：{op}")
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


def query_table(
    table: DocumentTable,
    *,
    filters: Optional[Iterable[Dict[str, Any]]] = None,
    group_by: Optional[Iterable[str]] = None,
    metrics: Optional[Iterable[Dict[str, Any]]] = None,
    limit: int = 100,
) -> Dict[str, Any]:
    conn, columns, lookup, source_rows = _prepare_table(table)
    where, params = _filter_clause(filters or [], columns, lookup)
    group_columns = [
        _resolve_column(column, columns, lookup) for column in (group_by or [])
    ]
    select_parts: List[str] = [_quote_identifier(column) for column in group_columns]
    metric_inputs = list(metrics or [])
    for index, metric in enumerate(metric_inputs):
        aggregate = str(metric.get("agg") or "sum").lower()
        if aggregate not in {"sum", "avg", "min", "max", "count"}:
            raise TableQueryError(f"不支持的聚合函数：{aggregate}")
        column = _resolve_column(str(metric.get("column") or ""), columns, lookup)
        alias = str(metric.get("alias") or f"{aggregate}_{column}_{index + 1}")
        select_parts.append(
            f"{aggregate.upper()}({_quote_identifier(column)}) AS {_quote_identifier(alias)}"
        )
    if not select_parts:
        select_parts = ["*"]
    group_sql = (
        " GROUP BY " + ", ".join(_quote_identifier(column) for column in group_columns)
        if group_columns
        else ""
    )
    sql = (
        "SELECT "
        + ", ".join(select_parts)
        + " FROM records"
        + where
        + group_sql
        + f" LIMIT {max(1, min(1000, int(limit)))}"
    )
    try:
        cursor = conn.execute(sql, params)
        result_columns = [description[0] for description in cursor.description or []]
        rows = cursor.fetchmany(max(1, min(1000, int(limit))))
        return {
            "columns": result_columns,
            "rows": [dict(row) for row in rows],
            "row_count": len(rows),
            "source_rows": source_rows,
            "sql": sql,
        }
    except sqlite3.Error as exc:
        raise TableQueryError(f"表格查询失败：{exc}") from exc
    finally:
        conn.close()


def schema_for_prompt(table: DocumentTable) -> Dict[str, Any]:
    headers, rows = _load_table(table)
    samples = rows[:5]
    return {
        "table": "records",
        "source": table.source,
        "sheet": table.sheet_name,
        "columns": headers,
        "sample_rows": samples,
        "row_count": len(rows),
    }


def _extract_sql(text: str) -> str:
    raw = str(text or "").strip()
    fenced = re.search(r"```(?:sql)?\s*(.*?)```", raw, flags=re.IGNORECASE | re.DOTALL)
    if fenced:
        return fenced.group(1).strip()
    match = re.search(r"(?is)\b(select|with)\b.+", raw)
    return match.group(0).strip() if match else raw


def natural_language_to_sql(
    table: DocumentTable,
    question: str,
    *,
    completion: Optional[Callable[[str], str]] = None,
) -> Dict[str, Any]:
    import json

    schema = schema_for_prompt(table)
    if completion is not None:
        prompt = (
            "你是 SQLite 表格查询生成器。只生成一条只读 SELECT，不得写 SQL 注释或多条语句。"
            "表名固定为 records，列名必须来自提供的 schema；字符串值用单引号。"
            "结果默认 LIMIT 200。只输出 SQL 本身。\n"
            + json.dumps(schema, ensure_ascii=False, default=str)
            + f"\n用户问题：{question}"
        )
        try:
            generated = _extract_sql(completion(prompt))
            result = execute_sql(table, generated)
            result["method"] = "llm"
            return result
        except Exception as exc:  # noqa: BLE001 - deterministic fallback follows
            logger.warning("自然语言转 SQL 失败，使用规则回退：%s", exc)

    headers, _rows = _load_table(table)
    lowered_question = str(question or "").lower()
    aggregate = None
    for keyword, function in (
        ("平均", "avg"), ("均值", "avg"), ("合计", "sum"), ("总和", "sum"), ("汇总", "sum"),
        ("最大", "max"), ("最高", "max"), ("最小", "min"), ("最低", "min"),
        ("数量", "count"), ("多少", "count"),
    ):
        if keyword in question:
            aggregate = function
            break
    matched_columns = [
        column for column in headers if column and column.lower() in lowered_question
    ]
    group_columns = [
        column
        for column in matched_columns
        if re.search(rf"(?:按|各|分)\s*{re.escape(column)}", question)
    ]
    numeric_hints = ("金额", "数量", "人数", "金额", "价格", "成本", "收入", "总额", "余额", "分数", "比例", "百分比")
    metric_column = next(
        (column for column in matched_columns if any(hint in column for hint in numeric_hints)),
        next((column for column in matched_columns if column not in group_columns), None),
    )
    filters: List[Dict[str, Any]] = []
    for column in headers:
        if not column or column.lower() not in lowered_question:
            continue
        tail = question.split(column, 1)[1][:80]
        quoted = re.search(r"[\"'“”‘’]([^\"'“”‘’]{1,80})[\"'“”‘’]", tail)
        if quoted:
            filters.append({"column": column, "op": "contains", "value": quoted.group(1)})
            continue
        direct = re.match(
            r"\s*(?:为|是|等于|包含|大于等于|小于等于|大于|小于)\s*([^，,。；;\s]{1,80})",
            tail,
        )
        if direct:
            operator_word = re.search(r"(?:为|是|等于|包含|大于等于|小于等于|大于|小于)", tail)
            op = {
                "包含": "contains",
                "大于": "gt",
                "小于": "lt",
                "大于等于": "gte",
                "小于等于": "lte",
            }.get(operator_word.group(0) if operator_word else "", "eq")
            filters.append({"column": column, "op": op, "value": direct.group(1)})
    if aggregate and metric_column:
        result = query_table(
            table,
            filters=filters,
            group_by=group_columns,
            metrics=[{"column": metric_column, "agg": aggregate}],
        )
    elif aggregate == "count":
        result = query_table(
            table,
            filters=filters,
            group_by=group_columns,
            metrics=[{"column": headers[0] if headers else "", "agg": "count"}],
        )
    else:
        result = query_table(table, filters=filters)
    result["method"] = "rules"
    return result


__all__ = [
    "TableQueryError",
    "execute_sql",
    "natural_language_to_sql",
    "query_table",
    "schema_for_prompt",
]
