"""Merge-only destination sinks with null-stripping, bisect isolation, and ledgered deletes."""

from __future__ import annotations

import csv
import json
import re
import sqlite3
from pathlib import Path
from typing import Any, Callable

from openprospect.contracts import utc_now_iso
from openprospect.ports import SinkPort, WriteReport

_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _is_empty_value(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str) and value.strip() == "":
        return True
    if isinstance(value, (list, dict)) and len(value) == 0:
        return True
    return False


def strip_nulls_for_merge(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    """Merge incoming row into existing without overwriting non-empty fields with nulls/blanks."""
    merged = dict(existing)
    for key, val in incoming.items():
        if _is_empty_value(val):
            if key in merged and not _is_empty_value(merged[key]):
                continue
            if key not in merged:
                merged[key] = val
        else:
            merged[key] = val
    return merged


def _validate_identifier(name: str, kind: str = "identifier") -> str:
    if not _IDENTIFIER_RE.match(name):
        raise ValueError(f"Unsafe SQL {kind}: {name!r}")
    return name


class SQLiteSink:
    """Merge-only SQLite sink with bisect failure isolation and double-guarded ledgered deletes."""

    def __init__(
        self,
        db_path: str | Path = ":memory:",
        *,
        row_validator: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._db_path)
        self._conn.row_factory = sqlite3.Row
        self._row_validator = row_validator
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS sink_rows (
                table_name TEXT NOT NULL,
                row_key TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (table_name, row_key)
            );
            CREATE TABLE IF NOT EXISTS deletion_ledger (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                table_name TEXT NOT NULL,
                row_key TEXT NOT NULL,
                reason TEXT NOT NULL,
                confirm_token TEXT NOT NULL,
                deleted_at TEXT NOT NULL,
                snapshot_json TEXT NOT NULL
            );
            """
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def _prepare_row(
        self,
        table: str,
        row: dict[str, Any],
        key_field: str,
    ) -> tuple[str, str, bool]:
        if not isinstance(row, dict):
            raise ValueError("Row must be a dict")
        raw_key = row.get(key_field)
        if raw_key is None or str(raw_key).strip() == "":
            raise ValueError(f"Missing required key_field {key_field!r}")
        row_key = str(raw_key)
        existing_row = self._conn.execute(
            "SELECT payload_json FROM sink_rows WHERE table_name = ? AND row_key = ?",
            (table, row_key),
        ).fetchone()
        existed = existing_row is not None
        existing_dict = json.loads(existing_row["payload_json"]) if existing_row else {}
        merged = strip_nulls_for_merge(existing_dict, row)
        if self._row_validator is not None:
            self._row_validator(table, merged)
        serialized = json.dumps(merged, allow_nan=False)
        return row_key, serialized, existed

    def _write_single_row(
        self,
        table: str,
        row_key: str,
        serialized: str,
    ) -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO sink_rows (table_name, row_key, payload_json, updated_at)
            VALUES (?, ?, ?, ?)
            """,
            (table, row_key, serialized, utc_now_iso()),
        )

    def _count_table(self, table: str) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) AS n FROM sink_rows WHERE table_name = ?",
            (table,),
        ).fetchone()
        return int(row["n"]) if row is not None else 0

    def upsert_rows(
        self,
        table: str,
        rows: list[dict[str, Any]],
        key_field: str,
    ) -> WriteReport:
        _validate_identifier(table, "table")
        inserted = 0
        updated = 0
        failed = 0
        bisected_failures: list[dict[str, Any]] = []

        # Optimistic batch commit first; on any row error, roll back and bisect per row.
        try:
            self._conn.execute("BEGIN")
            batch_ins = 0
            batch_upd = 0
            for row in rows:
                row_key, serialized, existed = self._prepare_row(table, row, key_field)
                self._write_single_row(table, row_key, serialized)
                if existed:
                    batch_upd += 1
                else:
                    batch_ins += 1
            self._conn.commit()
            inserted = batch_ins
            updated = batch_upd
        except Exception:
            self._conn.rollback()
            for idx, row in enumerate(rows):
                try:
                    self._conn.execute("BEGIN")
                    row_key, serialized, existed = self._prepare_row(table, row, key_field)
                    self._write_single_row(table, row_key, serialized)
                    self._conn.commit()
                    if existed:
                        updated += 1
                    else:
                        inserted += 1
                except Exception as row_exc:
                    self._conn.rollback()
                    failed += 1
                    bisected_failures.append(
                        {
                            "index": idx,
                            "key": row.get(key_field) if isinstance(row, dict) else None,
                            "error": str(row_exc),
                        }
                    )

        return WriteReport(
            destination=f"sqlite:{table}",
            inserted=inserted,
            updated=updated,
            skipped=0,
            failed=failed,
            deleted=0,
            bisected_failures=bisected_failures,
            readback_count=self._count_table(table),
        )

    def delete_rows(
        self,
        table: str,
        keys: list[str],
        *,
        confirm_token: str,
        reason: str,
        expected_token: str | None = None,
    ) -> WriteReport:
        """Double-guarded deletion writing full row snapshots into deletion_ledger first."""
        _validate_identifier(table, "table")
        clean_reason = reason.strip()
        if not clean_reason:
            raise ValueError("Ledgered deletion requires a non-empty reason")
        required_token = expected_token or f"DELETE:{table}:{len(keys)}"
        if confirm_token != required_token:
            raise PermissionError(
                f"Deletion confirmation token mismatch: expected {required_token!r}"
            )

        deleted = 0
        now = utc_now_iso()
        self._conn.execute("BEGIN")
        try:
            for key in keys:
                key_str = str(key)
                existing = self._conn.execute(
                    "SELECT payload_json FROM sink_rows WHERE table_name = ? AND row_key = ?",
                    (table, key_str),
                ).fetchone()
                if existing is None:
                    continue
                self._conn.execute(
                    """
                    INSERT INTO deletion_ledger
                        (table_name, row_key, reason, confirm_token, deleted_at, snapshot_json)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (table, key_str, clean_reason, confirm_token, now, existing["payload_json"]),
                )
                self._conn.execute(
                    "DELETE FROM sink_rows WHERE table_name = ? AND row_key = ?",
                    (table, key_str),
                )
                deleted += 1
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise

        return WriteReport(
            destination=f"sqlite:{table}",
            deleted=deleted,
            readback_count=self._count_table(table),
        )

    def read_deletion_ledger(self, table: str | None = None) -> list[dict[str, Any]]:
        if table is not None:
            rows = self._conn.execute(
                "SELECT * FROM deletion_ledger WHERE table_name = ? ORDER BY id ASC",
                (table,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM deletion_ledger ORDER BY id ASC"
            ).fetchall()
        return [
            {
                "id": row["id"],
                "table_name": row["table_name"],
                "row_key": row["row_key"],
                "reason": row["reason"],
                "confirm_token": row["confirm_token"],
                "deleted_at": row["deleted_at"],
                "snapshot": json.loads(row["snapshot_json"]),
            }
            for row in rows
        ]

    def read_rows(self, table: str) -> list[dict[str, Any]]:
        _validate_identifier(table, "table")
        rows = self._conn.execute(
            "SELECT payload_json FROM sink_rows WHERE table_name = ? ORDER BY row_key ASC",
            (table,),
        ).fetchall()
        return [json.loads(row["payload_json"]) for row in rows]


class CsvSink:
    """Merge-only CSV file sink with atomic writes and live readback verification."""

    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory)

    def _path(self, table: str) -> Path:
        _validate_identifier(table, "table")
        return self.directory / f"{table}.csv"

    def read_rows(self, table: str) -> list[dict[str, Any]]:
        path = self._path(table)
        if not path.exists():
            return []
        with path.open("r", encoding="utf-8", newline="") as handle:
            return [dict(row) for row in csv.DictReader(handle)]

    def upsert_rows(
        self,
        table: str,
        rows: list[dict[str, Any]],
        key_field: str,
    ) -> WriteReport:
        existing_list = self.read_rows(table)
        by_key: dict[str, dict[str, Any]] = {}
        order: list[str] = []
        for item in existing_list:
            k = str(item.get(key_field, ""))
            if k:
                by_key[k] = dict(item)
                order.append(k)

        inserted = 0
        updated = 0
        failed = 0
        bisected: list[dict[str, Any]] = []

        for idx, row in enumerate(rows):
            raw_key = row.get(key_field)
            if raw_key is None or str(raw_key).strip() == "":
                failed += 1
                bisected.append({"index": idx, "key": None, "error": f"Missing {key_field}"})
                continue
            key = str(raw_key)
            if key in by_key:
                by_key[key] = strip_nulls_for_merge(by_key[key], row)
                updated += 1
            else:
                by_key[key] = strip_nulls_for_merge({}, row)
                order.append(key)
                inserted += 1

        fieldnames: list[str] = []
        seen_fields: set[str] = set()
        for key in order:
            for col in by_key[key]:
                if col not in seen_fields:
                    seen_fields.add(col)
                    fieldnames.append(col)

        self.directory.mkdir(parents=True, exist_ok=True)
        target = self._path(table)
        tmp = target.with_suffix(".csv.tmp")
        with tmp.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames)
            if fieldnames:
                writer.writeheader()
                for key in order:
                    out_row = {
                        col: (
                            json.dumps(val)
                            if isinstance(val, (dict, list))
                            else ("" if val is None else val)
                        )
                        for col, val in by_key[key].items()
                    }
                    writer.writerow(out_row)
        tmp.replace(target)

        return WriteReport(
            destination=str(target),
            inserted=inserted,
            updated=updated,
            failed=failed,
            bisected_failures=bisected,
            readback_count=len(self.read_rows(table)),
        )


class JsonlSink:
    """Merge-only JSONL file sink with atomic writes and live readback verification."""

    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory)

    def _path(self, table: str) -> Path:
        _validate_identifier(table, "table")
        return self.directory / f"{table}.jsonl"

    def read_rows(self, table: str) -> list[dict[str, Any]]:
        path = self._path(table)
        if not path.exists():
            return []
        out: list[dict[str, Any]] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped:
                out.append(json.loads(stripped))
        return out

    def upsert_rows(
        self,
        table: str,
        rows: list[dict[str, Any]],
        key_field: str,
    ) -> WriteReport:
        existing_list = self.read_rows(table)
        by_key: dict[str, dict[str, Any]] = {}
        order: list[str] = []
        for item in existing_list:
            k = str(item.get(key_field, ""))
            if k:
                by_key[k] = dict(item)
                order.append(k)

        inserted = 0
        updated = 0
        failed = 0
        bisected: list[dict[str, Any]] = []

        for idx, row in enumerate(rows):
            raw_key = row.get(key_field)
            if raw_key is None or str(raw_key).strip() == "":
                failed += 1
                bisected.append({"index": idx, "key": None, "error": f"Missing {key_field}"})
                continue
            key = str(raw_key)
            if key in by_key:
                by_key[key] = strip_nulls_for_merge(by_key[key], row)
                updated += 1
            else:
                by_key[key] = strip_nulls_for_merge({}, row)
                order.append(key)
                inserted += 1

        self.directory.mkdir(parents=True, exist_ok=True)
        target = self._path(table)
        tmp = target.with_suffix(".jsonl.tmp")
        lines = [json.dumps(by_key[k]) for k in order]
        tmp.write_text(("\n".join(lines) + "\n") if lines else "", encoding="utf-8")
        tmp.replace(target)

        return WriteReport(
            destination=str(target),
            inserted=inserted,
            updated=updated,
            failed=failed,
            bisected_failures=bisected,
            readback_count=len(self.read_rows(table)),
        )


def build_merge_upsert_sql(table: str, columns: list[str], key_field: str) -> str:
    """Build parameterized PostgreSQL merge-only upsert SQL preventing null/blank overwrites."""
    safe_table = _validate_identifier(table, "table")
    safe_key = _validate_identifier(key_field, "column")
    safe_cols = [_validate_identifier(col, "column") for col in columns]
    if safe_key not in safe_cols:
        raise ValueError(f"key_field {safe_key!r} must be present in columns")

    col_list = ", ".join(safe_cols)
    placeholders = ", ".join(["%s"] * len(safe_cols))
    updates = [
        f"{col} = COALESCE(NULLIF(EXCLUDED.{col}::text, '')::text, {safe_table}.{col})"
        for col in safe_cols
        if col != safe_key
    ]
    if not updates:
        return (
            f"INSERT INTO {safe_table} ({col_list}) VALUES ({placeholders}) "
            f"ON CONFLICT ({safe_key}) DO NOTHING"
        )
    set_clause = ", ".join(updates)
    return (
        f"INSERT INTO {safe_table} ({col_list}) VALUES ({placeholders}) "
        f"ON CONFLICT ({safe_key}) DO UPDATE SET {set_clause}"
    )


class PostgresMergeSink:
    """DB-API 2.0 PostgreSQL merge-only sink with parameterized upsert and per-row bisect."""

    def __init__(self, *, connection: Any | None = None, dsn: str = "") -> None:
        self._conn = connection
        self.dsn = dsn

    def _require_conn(self) -> Any:
        if self._conn is None:
            raise RuntimeError(
                "PostgresMergeSink requires an injected DB-API connection (psycopg/psycopg2)"
            )
        return self._conn

    def upsert_rows(
        self,
        table: str,
        rows: list[dict[str, Any]],
        key_field: str,
    ) -> WriteReport:
        conn = self._require_conn()
        safe_table = _validate_identifier(table, "table")
        inserted = 0
        failed = 0
        bisected: list[dict[str, Any]] = []

        for idx, row in enumerate(rows):
            if row.get(key_field) in (None, ""):
                failed += 1
                bisected.append({"index": idx, "key": None, "error": f"Missing {key_field}"})
                continue
            cleaned = {k: v for k, v in row.items() if not _is_empty_value(v) or k == key_field}
            columns = list(cleaned.keys())
            sql = build_merge_upsert_sql(safe_table, columns, key_field)
            params = tuple(cleaned[col] for col in columns)
            try:
                cur = conn.cursor()
                cur.execute(sql, params)
                conn.commit()
                inserted += 1
            except Exception as exc:
                if hasattr(conn, "rollback"):
                    conn.rollback()
                failed += 1
                bisected.append({"index": idx, "key": row.get(key_field), "error": str(exc)})

        readback: int | None = None
        try:
            cur = conn.cursor()
            cur.execute(f"SELECT COUNT(*) FROM {safe_table}")
            fetched = cur.fetchone()
            if fetched is not None:
                readback = int(fetched[0])
        except Exception:
            readback = None

        return WriteReport(
            destination=f"postgres:{safe_table}",
            inserted=inserted,
            failed=failed,
            bisected_failures=bisected,
            readback_count=readback,
        )

    def read_rows(self, table: str) -> list[dict[str, Any]]:
        conn = self._require_conn()
        safe_table = _validate_identifier(table, "table")
        cur = conn.cursor()
        cur.execute(f"SELECT * FROM {safe_table}")
        cols = [desc[0] for desc in (cur.description or [])]
        return [dict(zip(cols, row)) for row in cur.fetchall()]


class GoogleSheetsSafeSink:
    """Backup-first, additive-chunk Google Sheets sink with live readback verification."""

    def __init__(
        self,
        *,
        transport: Any | None = None,
        spreadsheet_id: str = "",
        backup_dir: str | Path | None = None,
        chunk_size: int = 500,
    ) -> None:
        self.transport = transport
        self.spreadsheet_id = spreadsheet_id
        self.backup_dir = Path(backup_dir) if backup_dir is not None else None
        self.chunk_size = max(1, int(chunk_size))
        self.backups: list[dict[str, Any]] = []

    def _require_transport(self) -> Any:
        if self.transport is None:
            raise RuntimeError("GoogleSheetsSafeSink requires an injected sheets transport")
        return self.transport

    def read_rows(self, table: str) -> list[dict[str, Any]]:
        transport = self._require_transport()
        return list(transport.read_sheet(self.spreadsheet_id, table))

    def upsert_rows(
        self,
        table: str,
        rows: list[dict[str, Any]],
        key_field: str,
    ) -> WriteReport:
        transport = self._require_transport()
        existing_rows = list(transport.read_sheet(self.spreadsheet_id, table))

        snapshot = {
            "spreadsheet_id": self.spreadsheet_id,
            "sheet": table,
            "captured_at": utc_now_iso(),
            "rows": existing_rows,
        }
        self.backups.append(snapshot)
        if self.backup_dir is not None:
            self.backup_dir.mkdir(parents=True, exist_ok=True)
            backup_path = self.backup_dir / f"{table}_backup_{len(self.backups):04d}.json"
            backup_path.write_text(json.dumps(snapshot, indent=2) + "\n", encoding="utf-8")

        by_key: dict[str, dict[str, Any]] = {}
        order: list[str] = []
        for item in existing_rows:
            k = str(item.get(key_field, ""))
            if k:
                by_key[k] = dict(item)
                order.append(k)

        inserted = 0
        updated = 0
        failed = 0
        bisected: list[dict[str, Any]] = []

        for idx, row in enumerate(rows):
            raw_key = row.get(key_field)
            if raw_key is None or str(raw_key).strip() == "":
                failed += 1
                bisected.append({"index": idx, "key": None, "error": f"Missing {key_field}"})
                continue
            key = str(raw_key)
            if key in by_key:
                by_key[key] = strip_nulls_for_merge(by_key[key], row)
                updated += 1
            else:
                by_key[key] = strip_nulls_for_merge({}, row)
                order.append(key)
                inserted += 1

        merged_rows = [by_key[k] for k in order]
        for start in range(0, len(merged_rows), self.chunk_size):
            chunk = merged_rows[start : start + self.chunk_size]
            transport.write_sheet(self.spreadsheet_id, table, chunk, replace=(start == 0))

        readback = len(transport.read_sheet(self.spreadsheet_id, table))
        return WriteReport(
            destination=f"google-sheets:{self.spreadsheet_id}/{table}",
            inserted=inserted,
            updated=updated,
            failed=failed,
            bisected_failures=bisected,
            readback_count=readback,
        )


__all__ = [
    "CsvSink",
    "GoogleSheetsSafeSink",
    "JsonlSink",
    "PostgresMergeSink",
    "SQLiteSink",
    "SinkPort",
    "build_merge_upsert_sql",
    "strip_nulls_for_merge",
]
