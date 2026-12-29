"""Shared CSV format for TankKoll ledger exports and imports."""
from __future__ import annotations

import csv
import io
from collections.abc import Iterable
from typing import Any

from fastapi import HTTPException, UploadFile

MAX_CSV_BYTES = 2 * 1024 * 1024
MAX_CSV_ROWS = 5000
FORMAT_COLUMN = "tankkoll_csv_version"


def _spreadsheet_safe(value: Any) -> Any:
    if isinstance(value, str) and (
        value.startswith(("'", "\t", "\r", "\n")) or value.lstrip().startswith(("=", "+", "-", "@"))
    ):
        return "'" + value
    return value


def export_csv(columns: list[str], rows: Iterable[dict[str, Any]]) -> Iterable[str]:
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=[FORMAT_COLUMN, *columns])
    writer.writeheader()
    for row in rows:
        writer.writerow({FORMAT_COLUMN: "1", **{key: _spreadsheet_safe(row.get(key)) for key in columns}})
        if buffer.tell() >= 65536:
            yield buffer.getvalue()
            buffer.seek(0)
            buffer.truncate()
    if buffer.tell():
        yield buffer.getvalue()


async def read_csv(file: UploadFile) -> csv.DictReader:
    raw = await file.read(MAX_CSV_BYTES + 1)
    if len(raw) > MAX_CSV_BYTES:
        raise HTTPException(413, "CSV file exceeds 2 MB limit.")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise HTTPException(400, "CSV file must be valid UTF-8.") from exc
    if not text.strip():
        raise HTTPException(400, "CSV file is empty.")
    first_line = text.splitlines()[0]
    delimiter = ";" if first_line.count(";") > first_line.count(",") else ","
    reader = csv.DictReader(io.StringIO(text, newline=""), delimiter=delimiter)
    reader.fieldnames = [name.strip() for name in reader.fieldnames or ()]
    return reader


def decode_row(row: dict) -> dict:
    version = row.pop(FORMAT_COLUMN, None)
    if version is None:
        return row
    if version != "1":
        raise ValueError("Unsupported TankKoll CSV version.")
    return {key: value[1:] if isinstance(value, str) and value.startswith("'") else value for key, value in row.items()}
