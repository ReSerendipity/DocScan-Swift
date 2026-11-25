from __future__ import annotations

import re
from datetime import datetime, timezone
from html.parser import HTMLParser
from typing import Any

from docscan_swift.adapters.base import Block, OCRResult

GROUNDING_RE = re.compile(
    r"^\s*!\[([^\]]+)\]\(\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,"
    r"\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)\s*(.*)$"
)
TABLE_SEPARATOR_RE = re.compile(
    r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$"
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_lighton_result(text: str) -> OCRResult:
    lines = text.splitlines()
    markers: list[tuple[int, re.Match[str]]] = []
    for index, line in enumerate(lines):
        match = GROUNDING_RE.match(line)
        if match:
            markers.append((index, match))
    if not markers:
        return OCRResult(markdown=text.strip(), coordinate_space="normalized_1000", raw=text)

    clean_lines: list[str] = []
    blocks: list[Block] = []
    first_index = markers[0][0]
    preamble = "\n".join(lines[:first_index]).strip()
    if preamble:
        clean_lines.append(preamble)
        blocks.append(Block(label="text", content=preamble, order=0))

    for marker_index, (line_index, match) in enumerate(markers):
        next_index = markers[marker_index + 1][0] if marker_index + 1 < len(markers) else len(lines)
        content_lines = [match.group(6), *lines[line_index + 1 : next_index]]
        content = "\n".join(content_lines).strip()
        clean_lines.extend(content_lines)
        bbox = [
            max(0.0, min(1000.0, float(match.group(position))))
            for position in (2, 3, 4, 5)
        ]
        blocks.append(
            Block(
                label=match.group(1).strip() or "text",
                content=content,
                bbox=bbox,
                order=len(blocks),
            )
        )
    return OCRResult(
        markdown="\n".join(clean_lines).strip(),
        blocks=blocks,
        coordinate_space="normalized_1000",
        raw=text,
    )


class _TableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.table_depth = 0
        self.rows: list[list[dict[str, Any]]] = []
        self.current_row: list[dict[str, Any]] | None = None
        self.current_cell: dict[str, Any] | None = None
        self.finished = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag == "table":
            if self.finished:
                return
            self.table_depth += 1
            return
        if self.table_depth != 1:
            return
        if tag == "tr":
            self._finish_row()
            self.current_row = []
        elif tag in {"td", "th"}:
            self._finish_cell()
            if self.current_row is None:
                self.current_row = []
            values = dict(attrs)
            self.current_cell = {
                "text_parts": [],
                "header": tag == "th",
                "rowspan": self._span(values.get("rowspan"), 1),
                "colspan": self._span(values.get("colspan"), 1),
            }
        elif tag == "br" and self.current_cell is not None:
            self.current_cell["text_parts"].append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "table":
            if self.table_depth:
                self.table_depth -= 1
                if self.table_depth == 0:
                    self._finish_cell()
                    self._finish_row()
                    self.finished = True
            return
        if self.table_depth != 1:
            return
        if tag in {"td", "th"}:
            self._finish_cell()
        elif tag == "tr":
            self._finish_row()

    def handle_data(self, data: str) -> None:
        if self.table_depth == 1 and self.current_cell is not None:
            self.current_cell["text_parts"].append(data)

    @staticmethod
    def _span(raw: str | None, default: int) -> int:
        try:
            value = int(raw or default)
        except ValueError:
            value = default
        return max(1, min(value, 50))

    def _finish_cell(self) -> None:
        if self.current_cell is None:
            return
        if self.current_row is None:
            self.current_row = []
        text = re.sub(r"\s+", " ", "".join(self.current_cell["text_parts"])).strip()
        self.current_row.append(
            {
                "text": text,
                "header": self.current_cell["header"],
                "rowspan": self.current_cell["rowspan"],
                "colspan": self.current_cell["colspan"],
            }
        )
        self.current_cell = None

    def _finish_row(self) -> None:
        self._finish_cell()
        if self.current_row:
            if len(self.rows) >= 500:
                self.finished = True
                self.current_row = None
                return
            self.rows.append(self.current_row)
        self.current_row = None


def _split_pipe_row(line: str) -> list[str]:
    value = line.strip()
    if value.startswith("|"):
        value = value[1:]
    if value.endswith("|") and not value.endswith("\\|"):
        value = value[:-1]
    return [part.strip().replace("\\|", "|") for part in re.split(r"(?<!\\)\|", value)]


def _expand_grid(rows: list[dict[str, Any]]) -> list[list[int]]:
    occupied: dict[tuple[int, int], int] = {}
    indexed_rows: list[dict[str, Any]] = []
    for row_index, row in enumerate(rows):
        column_index = 0
        for cell in row:
            while (row_index, column_index) in occupied:
                column_index += 1
            cell_index = len(indexed_rows)
            indexed = dict(cell)
            indexed.update({"row": row_index, "col": column_index, "index": cell_index})
            indexed_rows.append(indexed)
            for row_offset in range(indexed["rowspan"]):
                for column_offset in range(indexed["colspan"]):
                    occupied.setdefault(
                        (row_index + row_offset, column_index + column_offset), cell_index
                    )
            column_index += indexed["colspan"]
    if not occupied:
        return []
    row_count = max(row for row, _ in occupied) + 1
    column_count = max(column for _, column in occupied) + 1
    if row_count * column_count > 50_000:
        raise ValueError("Expanded table grid is too large")
    return [
        [occupied.get((row_index, column_index), -1) for column_index in range(column_count)]
        for row_index in range(row_count)
    ]


def parse_table(content: str) -> dict[str, Any]:
    raw = content.strip()
    rows: list[dict[str, Any]] = []
    table_format = "html"
    if re.search(r"<table\b", raw, re.IGNORECASE):
        parser = _TableParser()
        try:
            parser.feed(raw)
            parser.close()
            rows = parser.rows
        except Exception:
            rows = []
    else:
        table_format = "markdown"
        lines = raw.splitlines()
        for index, line in enumerate(lines):
            if not TABLE_SEPARATOR_RE.match(line) or index == 0:
                continue
            header = _split_pipe_row(lines[index - 1])
            if len(header) < 2:
                continue
            rows.append(
                [
                    {"text": text, "header": True, "rowspan": 1, "colspan": 1}
                    for text in header
                ]
            )
            width = len(header)
            for body_line in lines[index + 1 :]:
                if not body_line.strip() or "|" not in body_line:
                    break
                values = _split_pipe_row(body_line)
                values = (values + [""] * width)[:width]
                rows.append(
                    [
                        {"text": text, "header": False, "rowspan": 1, "colspan": 1}
                        for text in values
                    ]
                )
            break
    if not rows:
        return {
            "format": table_format,
            "parse_status": "unparsed",
            "rows": [],
            "grid": [],
            "raw": raw,
        }
    try:
        grid = _expand_grid(rows)
    except ValueError:
        return {
            "format": table_format,
            "parse_status": "unparsed",
            "rows": [],
            "grid": [],
            "raw": raw,
        }
    return {"format": table_format, "parse_status": "parsed", "rows": rows, "grid": grid}


def normalize_bbox(
    bbox: list[float] | None,
    coordinate_space: str,
    segment_width: int,
    segment_height: int,
    y_offset: int,
    page_width: int,
    page_height: int,
) -> list[float] | None:
    if bbox is None or len(bbox) != 4:
        return None
    try:
        x1, y1, x2, y2 = (float(value) for value in bbox)
    except (TypeError, ValueError):
        return None
    if coordinate_space == "normalized_1000":
        x1 *= segment_width / 1000.0
        x2 *= segment_width / 1000.0
        y1 *= segment_height / 1000.0
        y2 *= segment_height / 1000.0
    elif coordinate_space != "pixel":
        return None
    x1 = max(0.0, min(float(segment_width), x1))
    x2 = max(0.0, min(float(segment_width), x2))
    y1 = max(0.0, min(float(segment_height), y1)) + y_offset
    y2 = max(0.0, min(float(segment_height), y2)) + y_offset
    if x2 < x1:
        x1, x2 = x2, x1
    if y2 < y1:
        y1, y2 = y2, y1
    return [
        round(x1 / page_width, 6),
        round(y1 / page_height, 6),
        round(x2 / page_width, 6),
        round(y2 / page_height, 6),
    ]


def build_page_output(
    page_index: int,
    page_width: int,
    page_height: int,
    segment_results: list[dict[str, Any]],
) -> dict[str, Any]:
    markdown_parts: list[str] = []
    blocks: list[dict[str, Any]] = []
    tables: list[dict[str, Any]] = []
    segments: list[dict[str, Any]] = []
    warnings: list[str] = []

    for segment_result in segment_results:
        result: OCRResult = segment_result["result"]
        segment_markdown = result.markdown.strip()
        if segment_markdown:
            markdown_parts.append(segment_markdown)
        segment_blocks: list[dict[str, Any]] = []
        for block in result.blocks:
            content = block.content.strip()
            label = block.label.strip() or "text"
            normalized = normalize_bbox(
                block.bbox,
                result.coordinate_space,
                segment_result["width"],
                segment_result["height"],
                segment_result["y0"],
                page_width,
                page_height,
            )
            block_payload = {
                "id": f"p{page_index + 1}-b{len(blocks) + 1}",
                "order": block.order if block.order is not None else len(blocks),
                "segment_index": segment_result["segment_index"],
                "label": label,
                "content": content,
                "bbox": normalized,
            }
            blocks.append(block_payload)
            segment_blocks.append(block_payload["id"])
            if label.lower() == "table":
                table = parse_table(content)
                table.update(
                    {
                        "id": f"p{page_index + 1}-t{len(tables) + 1}",
                        "page_index": page_index,
                        "block_id": block_payload["id"],
                        "bbox": normalized,
                    }
                )
                tables.append(table)
                if table["parse_status"] != "parsed":
                    warnings.append(
                        f"Block {block_payload['id']} was labeled as a table but its cell structure could not be parsed."
                    )
        segments.append(
            {
                "segment_index": segment_result["segment_index"],
                "y0": segment_result["y0"],
                "y1": segment_result["y1"],
                "width": segment_result["width"],
                "height": segment_result["height"],
                "markdown": segment_markdown,
                "block_ids": segment_blocks,
            }
        )

    markdown = "\n\n".join(markdown_parts)
    status = "SUCCEEDED" if markdown or blocks else "EMPTY"
    return {
        "page_index": page_index,
        "status": status,
        "markdown": markdown,
        "blocks": blocks,
        "tables": tables,
        "segments": segments,
        "warnings": warnings,
    }


def combine_page_markdown(pages: list[dict[str, Any]]) -> str:
    rendered: list[str] = []
    for page in pages:
        content = page.get("markdown", "").strip()
        if content:
            rendered.append(f"<!-- Page {page['page_index'] + 1} -->\n\n{content}")
    return "\n\n".join(rendered)


def build_document_payload(task: dict[str, Any], pages: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "generated_at": utc_now(),
        "task": {
            key: task.get(key)
            for key in (
                "id",
                "source_name",
                "media_type",
                "model",
                "model_label",
                "language_hint",
                "render_dpi",
                "segment_long_pages",
                "attempt",
                "retry_of",
                "created_at",
                "finished_at",
            )
        },
        "document": {
            "page_count": len(pages),
            "pages": pages,
        },
        "combined_markdown": combine_page_markdown(pages),
    }
