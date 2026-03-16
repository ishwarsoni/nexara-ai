"""Data extraction pipeline — Playwright scrape → structured parsing → CSV/JSON.

This module operates entirely without LLM calls.  Data flows through:

    raw table rows → pandas DataFrame → CSV / JSON export
"""

from __future__ import annotations

import csv
import io
import re
from datetime import datetime
from typing import Any

import pandas as pd
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from ..logger import get_logger

logger = get_logger("extraction.pipeline")


def _normalise_column_name(name: str) -> str:
    """Lower-case, strip whitespace, replace non-alphanumeric with underscores."""
    name = name.strip().lower()
    name = re.sub(r"[^a-z0-9]+", "_", name)
    return name.strip("_") or "column"


def rows_to_dataframe(rows: list[list[str]]) -> pd.DataFrame:
    """Convert raw table rows (list-of-lists) into a pandas DataFrame.

    The first row is treated as the header when every cell appears
    non-numeric (heuristic).  Column names are normalised to
    ``snake_case``.  Missing values are replaced with empty strings.

    Parameters
    ----------
    rows:
        Each inner list is one row of cell text values.

    Returns
    -------
    pd.DataFrame
    """
    if not rows:
        return pd.DataFrame()

    # Sanitize input rows to a consistent list-of-lists representation.
    cleaned_rows: list[list[str]] = []
    for row in rows:
        if row is None:
            continue
        if isinstance(row, (list, tuple)):
            cells = [str(cell).strip() for cell in row]
        else:
            cells = [str(row).strip()]
        if any(cell != "" for cell in cells):
            cleaned_rows.append(cells)

    if not cleaned_rows:
        return pd.DataFrame()

    max_cols = max(len(r) for r in cleaned_rows)
    if max_cols <= 0:
        return pd.DataFrame()

    # Pad all rows so DataFrame construction is always shape-safe.
    normalized_rows = [r + [""] * (max_cols - len(r)) for r in cleaned_rows]

    # Heuristic: first row is a header if all cells are non-numeric
    first = normalized_rows[0]
    is_header = all(
        not cell.replace(".", "").replace(",", "").replace("-", "").isdigit()
        for cell in first
    )

    # Only treat first row as header when it spans all detected columns.
    if is_header and len(normalized_rows) > 1 and len(cleaned_rows[0]) == max_cols:
        columns = [_normalise_column_name(c) for c in first]
        # Deduplicate column names
        seen: dict[str, int] = {}
        unique_cols: list[str] = []
        for col in columns:
            if col in seen:
                seen[col] += 1
                unique_cols.append(f"{col}_{seen[col]}")
            else:
                seen[col] = 0
                unique_cols.append(col)
        df = pd.DataFrame(normalized_rows[1:], columns=unique_cols)
    else:
        generic_cols = [f"column_{idx + 1}" for idx in range(max_cols)]
        df = pd.DataFrame(normalized_rows, columns=generic_cols)

    # Fill missing values
    df = df.fillna("")

    logger.info("DataFrame built: %d rows × %d cols", len(df), len(df.columns))
    return df


def dataframe_to_csv(df: pd.DataFrame) -> str:
    """Serialise a DataFrame to a CSV string."""
    buf = io.StringIO()
    df.to_csv(buf, index=False, quoting=csv.QUOTE_NONNUMERIC)
    return buf.getvalue()


def rows_to_csv(rows: list[list[str]]) -> str:
    """Convenience: raw rows → CSV string."""
    df = _clean_dataframe(rows_to_dataframe(rows))
    return dataframe_to_csv(df)


def rows_to_json(rows: list[list[str]]) -> list[dict[str, Any]]:
    """Convenience: raw rows → list of dicts."""
    df = _clean_dataframe(rows_to_dataframe(rows))
    return df.to_dict(orient="records")  # type: ignore[return-value]


def _clean_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    """Normalize extracted records for stable JSON/CSV/PDF output."""
    if df.empty:
        return df

    cleaned = df.copy().astype(str)

    # Normalize whitespace and remove fully empty rows.
    cleaned = cleaned.applymap(lambda v: re.sub(r"\s+", " ", v).strip())
    cleaned = cleaned.replace("", pd.NA).dropna(how="all").fillna("")

    if cleaned.empty:
        return cleaned

    # Drop rows that are repeated headers (value equals column name).
    lower_cols = [str(c).strip().lower() for c in cleaned.columns]

    def _is_header_like(row: pd.Series) -> bool:
        for idx, col in enumerate(lower_cols):
            if str(row.iloc[idx]).strip().lower() != col:
                return False
        return True

    mask = cleaned.apply(_is_header_like, axis=1)
    cleaned = cleaned.loc[~mask]

    # If dataset has title+price semantics, enforce mandatory fields.
    lower_to_col = {str(c).strip().lower(): c for c in cleaned.columns}
    if "title" in lower_to_col and "price" in lower_to_col:
        title_col = lower_to_col["title"]
        price_col = lower_to_col["price"]
        cleaned = cleaned[
            cleaned[title_col].astype(str).str.strip().ne("")
            & cleaned[price_col].astype(str).str.strip().ne("")
        ]

    # Remove exact duplicates while preserving order.
    cleaned = cleaned.drop_duplicates(ignore_index=True)
    return cleaned


def _pick_primary_text_column(df: pd.DataFrame) -> str:
    """Pick the best column for summary/highlight extraction."""
    preferred = [
        "title",
        "quote",
        "item",
        "text",
        "description",
        "summary",
        "column_1",
    ]
    cols = [str(c) for c in df.columns]
    cols_lower_map = {c.lower(): c for c in cols}
    for name in preferred:
        if name in cols_lower_map:
            return cols_lower_map[name]
    return cols[0]


def _build_highlight_bullets(df: pd.DataFrame, max_items: int = 8) -> list[str]:
    """Create concise bullet highlights from extracted records."""
    if df.empty:
        return []

    primary_col = _pick_primary_text_column(df)
    secondary_col = None
    for candidate in ["author", "url", "source", "column_2"]:
        for c in df.columns:
            if str(c).strip().lower() == candidate:
                secondary_col = c
                break
        if secondary_col is not None:
            break

    seen: set[str] = set()
    bullets: list[str] = []
    for _, row in df.iterrows():
        main = str(row.get(primary_col, "")).strip()
        if not main:
            continue
        if len(main) > 180:
            main = main[:177] + "..."

        if secondary_col is not None:
            sub = str(row.get(secondary_col, "")).strip()
            text = f"{main} ({sub})" if sub else main
        else:
            text = main

        key = text.lower()
        if key in seen:
            continue
        seen.add(key)
        bullets.append(text)
        if len(bullets) >= max_items:
            break

    return bullets


def _build_narrative_summary(df: pd.DataFrame, highlights: list[str]) -> str:
    """Build a readable paragraph summary for reports (news/articles/etc.)."""
    if df.empty:
        return "No narrative summary is available because no records were extracted."

    cols = [str(c).strip().lower() for c in df.columns]
    has_news_shape = "title" in cols and "url" in cols
    has_quote_shape = "quote" in cols

    if has_news_shape:
        lead = (
            f"This extraction captured {len(df)} news/content links. "
            "Items were filtered to reduce navigation and layout noise, focusing on likely content links."
        )
    elif has_quote_shape:
        lead = (
            f"This extraction captured {len(df)} quote records. "
            "Each row preserves quote text and corresponding attribution where available."
        )
    else:
        lead = (
            f"This extraction captured {len(df)} structured records across "
            f"{len(df.columns)} fields."
        )

    if not highlights:
        return lead

    top_points = "; ".join(highlights[:3])
    return lead + " Key points include: " + top_points + "."


def rows_to_pdf(rows: list[list[str]]) -> bytes:
    """Convenience: raw rows -> formatted PDF document bytes."""
    df = _clean_dataframe(rows_to_dataframe(rows))
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        leftMargin=0.45 * inch,
        rightMargin=0.45 * inch,
        topMargin=0.5 * inch,
        bottomMargin=0.5 * inch,
    )

    styles = getSampleStyleSheet()
    title_style = styles["Heading1"]
    section_style = styles["Heading3"]
    body_style = styles["BodyText"]
    body_style.fontSize = 10
    body_style.leading = 13
    cell_style = styles["BodyText"]
    cell_style.fontSize = 9
    cell_style.leading = 11

    elements: list[Any] = [
        Paragraph("Nexara Data Report", title_style),
        Paragraph(
            f"Generated: {datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')} UTC",
            body_style,
        ),
        Spacer(1, 10),
    ]

    if df.empty:
        elements.extend(
            [
                Paragraph("Executive Summary", section_style),
                Paragraph("No records were extracted for this task.", body_style),
                Spacer(1, 8),
                Paragraph("Recommendation", section_style),
                Paragraph(
                    "Try a more specific goal (for example: extract titles and links, or quotes and authors) and rerun.",
                    body_style,
                ),
            ]
        )
    else:
        highlights = _build_highlight_bullets(df)
        elements.extend(
            [
                Paragraph("Executive Summary", section_style),
                Paragraph(
                    f"Total Records: <b>{len(df)}</b><br/>"
                    f"Columns: <b>{len(df.columns)}</b><br/>"
                    f"Fields: <b>{', '.join(str(c) for c in df.columns)}</b>",
                    body_style,
                ),
                Spacer(1, 8),
            ]
        )

        if highlights:
            elements.append(Paragraph("Key Highlights", section_style))
            for point in highlights:
                elements.append(Paragraph("• " + point, body_style))
            elements.append(Spacer(1, 8))

        elements.append(Paragraph("Narrative Insights", section_style))
        elements.append(Paragraph(_build_narrative_summary(df, highlights), body_style))
        elements.append(Spacer(1, 8))

        elements.append(Paragraph("Detailed Records", section_style))

        cols = [str(c) for c in df.columns]
        rows_data: list[list[Any]] = [[Paragraph(f"<b>{c}</b>", cell_style) for c in cols]]

        for _, record in df.iterrows():
            row_cells = [Paragraph(str(record.get(c, "")), cell_style) for c in cols]
            rows_data.append(row_cells)

        available_width = letter[0] - doc.leftMargin - doc.rightMargin
        col_width = max(1.2 * inch, available_width / max(1, len(cols)))
        col_widths = [col_width] * len(cols)

        table = Table(rows_data, colWidths=col_widths, repeatRows=1)
        table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E5E7EB")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.black),
                    ("BACKGROUND", (0, 1), (-1, -1), colors.white),
                    ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#9CA3AF")),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 5),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ]
            )
        )
        elements.append(table)

    doc.build(elements)
    return buffer.getvalue()
