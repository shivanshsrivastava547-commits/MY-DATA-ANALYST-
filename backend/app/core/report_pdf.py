"""Dependency-free PDF renderer for structured analyst reports.

Uses only Python's standard library and the PDF built-in Type1 fonts
(Helvetica / Helvetica-Bold) so report export works in the slim backend
environment. Tables, paragraphs, bullets and charts are laid out with
automatic page breaks.
"""

from __future__ import annotations

import math
import unicodedata
from datetime import datetime, timezone
from typing import Any

from app.core.report_builder import CHART_COLORS, _chart_bounds, _tick, format_cell

PAGE_W = 595.28
PAGE_H = 841.89
MARGIN = 40.0
CONTENT_W = PAGE_W - 2 * MARGIN
BOTTOM_LIMIT = PAGE_H - 46.0

DARK = (0.12, 0.16, 0.22)
MUTED = (0.42, 0.45, 0.50)
BLUE = (0.18, 0.43, 0.93)
GRID = (0.80, 0.83, 0.87)
HEADER_BG = (0.90, 0.93, 0.98)
ROW_ALT = (0.97, 0.98, 0.99)
BORDER = (0.80, 0.82, 0.85)


def _ascii(text: Any) -> str:
    value = unicodedata.normalize("NFKD", str(text))
    return value.encode("ascii", "replace").decode("ascii")


def _pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _hex_color(value: str) -> tuple[float, float, float]:
    value = value.lstrip("#")
    return tuple(int(value[i:i + 2], 16) / 255.0 for i in (0, 2, 4))  # type: ignore[return-value]


def _char_width(ch: str, bold: bool = False) -> float:
    if ch == " ":
        width = 0.28
    elif ch in "il.,:;'|!()[]":
        width = 0.27
    elif ch in "ftjJr-":
        width = 0.34
    elif ch in "mwMW":
        width = 0.86
    elif ch.isupper():
        width = 0.68
    elif ch.isdigit():
        width = 0.56
    else:
        width = 0.52
    return width * (1.04 if bold else 1.0)


def _text_width(text: str, size: float, bold: bool = False) -> float:
    return sum(_char_width(ch, bold) for ch in text) * size


def _wrap_text(text: str, max_width: float, size: float, bold: bool = False) -> list[str]:
    lines: list[str] = []
    for paragraph in _ascii(text).splitlines() or [""]:
        words = paragraph.split()
        if not words:
            lines.append("")
            continue
        current = ""
        for word in words:
            candidate = f"{current} {word}".strip()
            if _text_width(candidate, size, bold) <= max_width or not current:
                if _text_width(word, size, bold) > max_width and not current:
                    # Hard-break very long tokens so they never overflow.
                    chunk = ""
                    for char in word:
                        if chunk and _text_width(chunk + char, size, bold) > max_width:
                            lines.append(chunk)
                            chunk = char
                        else:
                            chunk += char
                    current = chunk
                else:
                    current = candidate
            else:
                lines.append(current)
                current = word
        if current:
            lines.append(current)
    return lines or [""]


class _PdfDocument:
    """Tiny PDF writer supporting text, vector rectangles/lines and pages."""

    def __init__(self, title: str):
        self.title = _ascii(title)
        self.pages: list[list[str]] = []
        self.ops: list[str] = []
        self.new_page()

    def new_page(self) -> None:
        self.ops = []
        self.pages.append(self.ops)
        self.y = MARGIN

    def rect(
        self,
        x: float,
        y_top: float,
        width: float,
        height: float,
        *,
        fill: tuple[float, float, float] | None = None,
        stroke: tuple[float, float, float] | None = None,
        line_width: float = 0.6,
    ) -> None:
        pdf_y = PAGE_H - y_top - height
        if fill is not None:
            self.ops.append(f"{fill[0]:.3f} {fill[1]:.3f} {fill[2]:.3f} rg")
        if stroke is not None:
            self.ops.append(f"{stroke[0]:.3f} {stroke[1]:.3f} {stroke[2]:.3f} RG {line_width} w")
        op = "B" if fill is not None and stroke is not None else "f" if fill is not None else "S"
        self.ops.append(f"{x:.2f} {pdf_y:.2f} {width:.2f} {height:.2f} re {op}")

    def line(
        self,
        x1: float,
        y1_top: float,
        x2: float,
        y2_top: float,
        *,
        color: tuple[float, float, float] = GRID,
        line_width: float = 0.6,
    ) -> None:
        self.ops.append(
            f"{color[0]:.3f} {color[1]:.3f} {color[2]:.3f} RG {line_width} w "
            f"{x1:.2f} {PAGE_H - y1_top:.2f} m {x2:.2f} {PAGE_H - y2_top:.2f} l S"
        )

    def text(
        self,
        x: float,
        baseline_top: float,
        value: str,
        *,
        size: float = 9.2,
        bold: bool = False,
        color: tuple[float, float, float] = DARK,
        align: str = "left",
    ) -> None:
        text = _pdf_escape(_ascii(value))
        if not text:
            return
        if align == "right":
            x -= _text_width(_ascii(value), size, bold)
        elif align == "center":
            x -= _text_width(_ascii(value), size, bold) / 2
        font = "F2" if bold else "F1"
        self.ops.append(
            f"BT /{font} {size:.2f} Tf {color[0]:.3f} {color[1]:.3f} {color[2]:.3f} rg "
            f"1 0 0 1 {x:.2f} {PAGE_H - baseline_top:.2f} Tm ({text}) Tj ET"
        )

    def build(self) -> bytes:
        page_count = len(self.pages)
        for index, ops in enumerate(self.pages):
            self.ops = ops
            ops.append(
                f"{GRID[0]:.3f} {GRID[1]:.3f} {GRID[2]:.3f} RG 0.5 w "
                f"{MARGIN:.2f} {36.0:.2f} m {PAGE_W - MARGIN:.2f} {36.0:.2f} l S"
            )
            self.text(MARGIN, PAGE_H - 24.0, self.title, size=7.0, color=MUTED)
            self.text(PAGE_W - MARGIN, PAGE_H - 24.0, f"Page {index + 1} of {page_count}",
                      size=7.0, color=MUTED, align="right")

        created = datetime.now(timezone.utc).strftime("D:%Y%m%d%H%M%SZ")
        objects: list[bytes] = [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier /Encoding /WinAnsiEncoding >>",
            (
                f"<< /Title ({_pdf_escape(self.title)}) /Producer (DataViz AI Report Builder) "
                f"/CreationDate ({created}) >>"
            ).encode("latin-1", "replace"),
        ]
        page_ids: list[int] = []
        for ops in self.pages:
            content = "\n".join(ops).encode("latin-1", "replace")
            page_id = len(objects) + 1
            content_id = page_id + 1
            page_ids.append(page_id)
            objects.append(
                (
                    f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {PAGE_W:.2f} {PAGE_H:.2f}] "
                    "/Resources << /Font << /F1 3 0 R /F2 4 0 R /F3 5 0 R >> >> "
                    f"/Contents {content_id} 0 R >>"
                ).encode("latin-1")
            )
            objects.append(
                b"<< /Length " + str(len(content)).encode("ascii") + b" >>\nstream\n"
                + content + b"\nendstream"
            )
        kids = " ".join(f"{page_id} 0 R" for page_id in page_ids)
        objects[1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("latin-1")

        out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets: list[int] = []
        for number, body in enumerate(objects, start=1):
            offsets.append(len(out))
            out.extend(f"{number} 0 obj\n".encode("ascii"))
            out.extend(body)
            out.extend(b"\nendobj\n")
        xref_offset = len(out)
        out.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
        out.extend(b"0000000000 65535 f \n")
        for offset in offsets:
            out.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
        out.extend(
            (
                f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info 6 0 R >>\n"
                f"startxref\n{xref_offset}\n%%EOF\n"
            ).encode("ascii")
        )
        return bytes(out)


class _ReportPdfRenderer:
    def __init__(self, report: dict[str, Any]):
        self.report = report
        self.doc = _PdfDocument(report.get("title", "Analyst Report"))
        self.y = MARGIN

    def _ensure(self, needed: float) -> None:
        if self.y + needed > BOTTOM_LIMIT:
            self.doc.new_page()
            self.y = MARGIN

    def _line(self, text: str, x: float, size: float, *, bold: bool = False,
              color: tuple[float, float, float] = DARK) -> None:
        self.doc.text(x, self.y + size * 0.82, text, size=size, bold=bold, color=color)
        self.y += size * 1.38

    def add_title_block(self) -> None:
        self._ensure(90)
        self.y += 4
        self._line(self.report.get("title", ""), MARGIN, 18, bold=True)
        self.y += 2
        dataset = self.report.get("dataset") or {}
        ruleset = self.report.get("ruleset") or {}
        meta_parts = []
        if dataset.get("table_count"):
            meta_parts.append(f"Tables: {dataset['table_count']}")
        if dataset.get("hash"):
            meta_parts.append(f"Dataset hash: {dataset['hash']}")
        if ruleset.get("version"):
            meta_parts.append(f"Ruleset: {ruleset['version']}")
        if self.report.get("generated_at"):
            meta_parts.append(f"Generated: {self.report['generated_at']}")
        for line in _wrap_text(" | ".join(meta_parts), CONTENT_W, 8.2):
            self._line(line, MARGIN, 8.2, color=MUTED)
        self.y += 6
        self.doc.line(MARGIN, self.y, PAGE_W - MARGIN, self.y, color=BLUE, line_width=1.2)
        self.y += 14

    def add_section(self, section: dict[str, Any]) -> None:
        self._ensure(52)
        self.y += 6
        self.doc.rect(MARGIN, self.y, 3.6, 15.5, fill=BLUE)
        self._line(f"{section.get('number')}. {section.get('title')}", MARGIN + 9, 14, bold=True)
        self.doc.line(MARGIN, self.y - 2, PAGE_W - MARGIN, self.y - 2, color=GRID, line_width=0.6)
        self.y += 10
        for block in section.get("blocks") or []:
            self.add_block(block)

    def add_block(self, block: dict[str, Any]) -> None:
        kind = block.get("type")
        if kind == "paragraph":
            self.add_paragraph(block.get("text", ""))
        elif kind == "bullets":
            self.add_bullets(block.get("items") or [])
        elif kind == "table":
            self.add_table(block)
        elif kind == "chart":
            self.add_chart(block)

    def add_paragraph(self, text: str) -> None:
        size, leading = 9.2, 12.4
        for line in _wrap_text(text, CONTENT_W, size):
            self._ensure(leading)
            self._line(line, MARGIN, size)
        self.y += 4

    def add_bullets(self, items: list[str]) -> None:
        size, leading = 9.2, 12.4
        for item in items:
            lines = _wrap_text(item, CONTENT_W - 12, size)
            for index, line in enumerate(lines):
                self._ensure(leading)
                if index == 0:
                    self.doc.text(MARGIN, self.y + size * 0.82, "-", size=size, color=BLUE, bold=True)
                self._line(line, MARGIN + 12, size)
            self.y += 2
        self.y += 3

    @staticmethod
    def _column_widths(columns: list[dict[str, Any]], rows: list[list[str]], total: float) -> list[float]:
        weights: list[float] = []
        for index, column in enumerate(columns):
            label = _ascii(column.get("label", ""))
            longest = len(label)
            for row in rows[:60]:
                longest = max(longest, len(row[index]))
            weights.append(float(max(4, min(longest, 34))))
        weight_sum = sum(weights) or 1.0
        return [total * weight / weight_sum for weight in weights]

    def _table_header(self, columns, widths) -> None:
        size, leading, pad = 7.4, 9.0, 3.0
        wrapped = [
            _wrap_text(col.get("label", ""), widths[i] - 2 * pad, size, bold=True)
            for i, col in enumerate(columns)
        ]
        lines_count = max(len(item) for item in wrapped)
        row_h = lines_count * leading + 2 * pad + 1
        self._ensure(row_h + 10)
        self.doc.rect(MARGIN, self.y, CONTENT_W, row_h, fill=HEADER_BG, stroke=BORDER, line_width=0.5)
        x = MARGIN
        for index, col in enumerate(columns):
            y_text = self.y + pad + size * 0.82
            for line in wrapped[index]:
                self.doc.text(x + pad, y_text, line, size=size, bold=True, color=DARK)
                y_text += leading
            if index:
                self.doc.line(x, self.y, x, self.y + row_h, color=BORDER, line_width=0.4)
            x += widths[index]
        self.y += row_h

    def add_table(self, block: dict[str, Any]) -> None:
        columns = block.get("columns") or []
        raw_rows = block.get("rows") or []
        if not columns or not raw_rows:
            return
        formatted = []
        for row in raw_rows:
            formatted.append([
                format_cell(
                    row.get(col.get("key")),
                    col,
                    row.get("_fmt") if col.get("key") == "count" else None,
                )
                for col in columns
            ])
        widths = self._column_widths(columns, formatted, CONTENT_W)
        title = block.get("title")
        if title:
            self._ensure(26)
            self._line(title, MARGIN, 9.6, bold=True)
            self.y += 2
        self._table_header(columns, widths)
        size, leading, pad = 7.4, 9.0, 3.0
        for row_index, cells in enumerate(formatted):
            wrapped = [
                _wrap_text(cell, widths[i] - 2 * pad, size)
                for i, cell in enumerate(cells)
            ]
            lines_count = max(len(item) for item in wrapped)
            row_h = lines_count * leading + 2 * pad
            if self.y + row_h > BOTTOM_LIMIT:
                self.doc.new_page()
                self.y = MARGIN
                self._table_header(columns, widths)
            if row_index % 2 == 1:
                self.doc.rect(MARGIN, self.y, CONTENT_W, row_h, fill=ROW_ALT)
            self.doc.rect(MARGIN, self.y, CONTENT_W, row_h, stroke=BORDER, line_width=0.4)
            x = MARGIN
            for index, lines in enumerate(wrapped):
                y_text = self.y + pad + size * 0.82
                for line in lines:
                    self.doc.text(x + pad, y_text, line, size=size, color=DARK)
                    y_text += leading
                if index:
                    self.doc.line(x, self.y, x, self.y + row_h, color=BORDER, line_width=0.3)
                x += widths[index]
            self.y += row_h
        self.y += 10

    def add_chart(self, block: dict[str, Any]) -> None:
        height = 196.0
        self._ensure(height + 12)
        x = MARGIN
        y_top = self.y
        width = CONTENT_W
        self.doc.rect(x, y_top, width, height, fill=(1, 1, 1), stroke=BORDER, line_width=0.6)
        self.doc.text(x + 10, y_top + 15, block.get("title", ""), size=9.6, bold=True, color=DARK)

        labels = [str(item) for item in (block.get("labels") or [])]
        series = [
            {"name": str(item.get("name", f"Series {i + 1}")), "values": list(item.get("values") or [])}
            for i, item in enumerate(block.get("series") or [])
        ]
        values = [
            float(value)
            for item in series
            for value in item["values"]
            if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
        ]
        if len(labels) and series and values:
            low, high = _chart_bounds(block)
            unit = block.get("unit", "count")
            show_legend = len(series) > 1
            plot_top = y_top + (44 if show_legend else 34)
            plot_bottom = y_top + height - 28
            plot_left = x + 54
            plot_right = x + width - 12
            plot_w = plot_right - plot_left
            plot_h = plot_bottom - plot_top
            if show_legend:
                legend_x = plot_left
                for index, item in enumerate(series):
                    color = _hex_color(CHART_COLORS[index % len(CHART_COLORS)])
                    self.doc.rect(legend_x, y_top + 23, 8, 6, fill=color)
                    self.doc.text(legend_x + 11, y_top + 29, item["name"], size=7.4, color=MUTED)
                    legend_x += 16 + max(34, _text_width(_ascii(item["name"]), 7.4) + 6)

            def y_of(value: float) -> float:
                return plot_bottom - ((value - low) / (high - low)) * plot_h

            for tick in range(5):
                value = low + (high - low) * tick / 4
                y = y_of(value)
                self.doc.line(plot_left, y, plot_right, y, color=GRID, line_width=0.4)
                self.doc.text(plot_left - 6, y + 2.6, _tick(value, unit), size=7.0, color=MUTED, align="right")
            count = len(labels)
            group_w = plot_w / count
            if block.get("chart_type") == "line":
                for s_index, item in enumerate(series):
                    color = _hex_color(CHART_COLORS[s_index % len(CHART_COLORS)])
                    points: list[tuple[float, float]] = []
                    for i, value in enumerate(item["values"][:count]):
                        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
                            points.append((plot_left + (i + 0.5) * group_w, y_of(float(value))))
                    for (x1, y1), (x2, y2) in zip(points, points[1:]):
                        self.doc.line(x1, y1, x2, y2, color=color, line_width=1.8)
                    for px, py in points:
                        self.doc.rect(px - 1.4, py - 1.4, 2.8, 2.8, fill=color)
            else:
                inner = group_w * 0.78
                bar_w = max(0.6, inner / max(1, len(series)))
                base_value = low if low <= 0 <= high else 0.0
                base_y = y_of(base_value)
                for s_index, item in enumerate(series):
                    color = _hex_color(CHART_COLORS[s_index % len(CHART_COLORS)])
                    for i, value in enumerate(item["values"][:count]):
                        if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
                            continue
                        bx = plot_left + i * group_w + (group_w - inner) / 2 + s_index * bar_w
                        by = y_of(float(value))
                        bar_y = min(by, base_y)
                        bar_h = abs(base_y - by)
                        self.doc.rect(bx, bar_y, bar_w, bar_h, fill=color)

            step = max(1, math.ceil(count / 11))
            for index, label in enumerate(labels):
                if index % step:
                    continue
                cx = plot_left + (index + 0.5) * group_w
                text = label if len(label) <= 12 else label[:11] + "."
                self.doc.text(cx, plot_bottom + 12, text, size=7.0, color=MUTED, align="center")
            self.doc.line(plot_left, plot_top, plot_left, plot_bottom, color=GRID, line_width=0.5)
            self.doc.line(plot_left, plot_bottom, plot_right, plot_bottom, color=GRID, line_width=0.5)
        self.y += height + 10

    def render(self) -> bytes:
        self.add_title_block()
        for section in self.report.get("sections") or []:
            self.add_section(section)
        return self.doc.build()


def render_pdf(report: dict[str, Any]) -> bytes:
    """Render a structured analyst report to PDF bytes."""
    return _ReportPdfRenderer(report).render()
