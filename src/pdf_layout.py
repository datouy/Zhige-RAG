"""PDF layout helpers: table normalization and chunk-to-page coordinates."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence


_WHITESPACE_RE = re.compile(r"\s+")


def normalize_match_text(value: Any) -> str:
    """Normalize text for locating a chunk inside extracted PDF words."""
    return _WHITESPACE_RE.sub("", str(value or "")).casefold()


def table_to_markdown(
    rows: Iterable[Sequence[Any]],
    *,
    max_rows: int = 200,
    max_cols: int = 20,
) -> str:
    """Convert pdfplumber table rows to a retrieval-friendly Markdown table."""
    cleaned: List[List[str]] = []
    for row in rows:
        if not row:
            continue
        values = [
            _WHITESPACE_RE.sub(" ", str(cell or "")).strip().replace("|", "\\|")
            for cell in list(row)[:max_cols]
        ]
        if any(values):
            cleaned.append(values)
        if len(cleaned) >= max_rows:
            break
    if not cleaned:
        return ""
    width = max(len(row) for row in cleaned)
    padded = [row + [""] * (width - len(row)) for row in cleaned]
    header = padded[0]
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(["---"] * width) + " |",
    ]
    lines.extend("| " + " | ".join(row) + " |" for row in padded[1:])
    return "\n".join(lines)


def extract_structured_tables(page: Any) -> List[Dict[str, Any]]:
    """Extract tables with rows and independent bounding boxes."""
    try:
        tables = list(page.find_tables())
    except Exception:
        return []
    extracted: List[Dict[str, Any]] = []
    for table_index, table in enumerate(tables, start=1):
        try:
            rows = table.extract() or []
        except Exception:
            continue
        rendered = table_to_markdown(rows)
        if not rendered:
            continue
        bbox = getattr(table, "bbox", None)
        extracted.append(
            {
                "table_index": table_index,
                "rows": [list(map(lambda value: "" if value is None else str(value), row)) for row in rows],
                "markdown": rendered,
                "bbox": [float(v) for v in bbox] if bbox and len(bbox) == 4 else None,
            }
        )
    return extracted


def extract_table_markdown(page: Any) -> tuple[str, Optional[List[float]]]:
    """Extract all detected page tables and return their combined bbox."""
    tables = extract_structured_tables(page)
    if not tables:
        return "", None
    return "\n\n".join(
        f"### 表格 {item['table_index']}\n{item['markdown']}" for item in tables
    ), union_bboxes([item["bbox"] for item in tables if item.get("bbox")])


def extract_word_boxes(page: Any) -> List[List[Any]]:
    """Return compact ``[x0, top, x1, bottom, text]`` entries."""
    try:
        words = page.extract_words(use_text_flow=True, keep_blank_chars=False)
    except Exception:
        return []
    boxes: List[List[Any]] = []
    for word in words or []:
        text = str(word.get("text") or "")
        if not text:
            continue
        boxes.append(
            [
                round(float(word.get("x0", 0.0)), 2),
                round(float(word.get("top", 0.0)), 2),
                round(float(word.get("x1", 0.0)), 2),
                round(float(word.get("bottom", 0.0)), 2),
                text,
            ]
        )
    return boxes


def union_bboxes(boxes: Iterable[Sequence[Any]]) -> Optional[List[float]]:
    values = [
        [float(box[0]), float(box[1]), float(box[2]), float(box[3])]
        for box in boxes
        if box and len(box) >= 4
    ]
    if not values:
        return None
    return [
        round(min(box[0] for box in values), 2),
        round(min(box[1] for box in values), 2),
        round(max(box[2] for box in values), 2),
        round(max(box[3] for box in values), 2),
    ]


def bbox_for_chunk(
    text: str,
    word_boxes: Sequence[Sequence[Any]],
    fallback: Optional[Sequence[Any]] = None,
) -> Optional[List[float]]:
    """Find the page area covered by words that appear in a chunk."""
    haystack = normalize_match_text(text)
    if not haystack:
        return union_bboxes([fallback]) if fallback else None
    matched: List[Sequence[Any]] = []
    cursor = 0
    for box in word_boxes:
        if len(box) < 5:
            continue
        token = normalize_match_text(box[4])
        if not token:
            continue
        position = haystack.find(token, cursor)
        if position < 0:
            position = haystack.find(token)
        if position < 0:
            continue
        matched.append(box)
        cursor = position + len(token)
    return union_bboxes(matched) or (union_bboxes([fallback]) if fallback else None)


def parse_bbox(value: Any) -> Optional[List[float]]:
    """Parse a bbox serialized for Chroma metadata."""
    if isinstance(value, (list, tuple)) and len(value) == 4:
        try:
            return [round(float(v), 2) for v in value]
        except (TypeError, ValueError):
            return None
    if not value:
        return None
    try:
        parsed = json.loads(str(value))
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, list) or len(parsed) != 4:
        return None
    try:
        return [round(float(v), 2) for v in parsed]
    except (TypeError, ValueError):
        return None


def attach_layout_metadata(chunk: Any) -> None:
    """Collapse transient page words into one Chroma-safe bbox string."""
    metadata = dict(getattr(chunk, "metadata", {}) or {})
    words = metadata.pop("_pdf_word_boxes", None)
    fallback = metadata.pop("_pdf_page_bbox", None)
    if words or fallback:
        bbox = bbox_for_chunk(str(getattr(chunk, "text", "") or ""), words or [], fallback)
        if bbox:
            metadata["page_bbox"] = json.dumps(bbox, separators=(",", ":"))
    chunk.metadata = metadata


def render_pdf_page_png(
    path: str | Path,
    page_number: int,
    bbox: Optional[Sequence[Any]] = None,
    *,
    zoom: float = 2.0,
) -> bytes:
    """Render one PDF page as PNG and highlight an evidence bbox when present."""
    try:
        import pymupdf
    except ImportError as exc:
        raise RuntimeError("PDF 页面预览需要 PyMuPDF") from exc
    document = pymupdf.open(str(path))
    try:
        if page_number < 1 or page_number > document.page_count:
            raise ValueError("页码超出 PDF 范围")
        page = document.load_page(page_number - 1)
        parsed = parse_bbox(bbox)
        if parsed:
            page.draw_rect(
                pymupdf.Rect(*parsed),
                color=(0.85, 0.18, 0.08),
                width=2.0,
                overlay=True,
            )
        safe_zoom = max(0.75, min(2.5, float(zoom)))
        pixmap = page.get_pixmap(
            matrix=pymupdf.Matrix(safe_zoom, safe_zoom),
            alpha=False,
            annots=False,
        )
        return pixmap.tobytes("png")
    finally:
        document.close()
