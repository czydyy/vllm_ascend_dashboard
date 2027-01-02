"""Idempotent migration to key ``daily_failure_records`` uniqueness by ``run_id``.

Previously ``daily_failure_records`` enforced
``UNIQUE (report_date, source_branch, workflow_name, job_name)`` without
``run_id``, which caused a second workflow run on the same Beijing calendar day
to collide with (and be dropped behind) an earlier run's record for the same
case.

This migration:
1. Safely merges and removes any legacy duplicate ``(run_id, workflow_name,
   job_name)`` rows while preserving all human-edited tracking fields.
2. Adds ``UNIQUE INDEX uq_daily_failure_run_wf_job (run_id, workflow_name, job_name)``.
3. Drops legacy ``uq_daily_failure_date_wf_job`` and
   ``uq_daily_failure_date_branch_wf_job`` indexes if present.
"""

from __future__ import annotations

import asyncio
import logging
import re
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import inspect, text

repository_root = Path(__file__).resolve().parents[2]
application_root = repository_root / "backend"
if not application_root.is_dir():
    application_root = repository_root
for path_entry in (str(repository_root), str(application_root)):
    if path_entry not in sys.path:
        sys.path.insert(0, path_entry)

logger = logging.getLogger(__name__)

TARGET_UNIQUE_INDEX = "uq_daily_failure_run_wf_job"
LEGACY_UNIQUE_INDEXES: tuple[str, ...] = (
    "uq_daily_failure_date_wf_job",
    "uq_daily_failure_date_branch_wf_job",
)

_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_]+$")
_ACTIONABLE_CONCLUSIONS = frozenset({"failure", "timed_out", "startup_failure"})
_AUTO_CANCELLED_NOTE = "用例被cancel"
_AUTO_CANCELLED_CATEGORY = "workflow执行问题"
_MERGEABLE_TEXT_FIELDS: tuple[str, ...] = (
    "owner",
    "problem_category",
    "problem_description",
    "dts_ticket",
    "introduced_pr",
    "fixed_pr",
    "related_pr",
    "notes",
    "updated_by",
)
_MERGEABLE_SCALAR_FIELDS: tuple[str, ...] = (
    "is_ci_issue",
    "status_updated_at",
    "processing_time",
    "closure_time",
)


def _quote_ident(name: str, *, dialect_name: str) -> str:
    if not _IDENTIFIER_RE.fullmatch(name):
        raise RuntimeError(f"Unsafe SQL identifier: {name!r}")
    quote = '"' if dialect_name == "sqlite" else "`"
    return f"{quote}{name}{quote}"


def _qualified_table(table_name: str, schema: str | None, *, dialect_name: str) -> str:
    tbl = _quote_ident(table_name, dialect_name=dialect_name)
    if schema:
        return f"{_quote_ident(schema, dialect_name=dialect_name)}.{tbl}"
    return tbl


def _is_non_empty_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _winner_rank(row: dict[str, Any]) -> tuple[int, int, int, int, int, str, int]:
    """Ascending sort key selecting the best row to keep within a duplicate group.

    Priority: active > manually edited > more manual fields > actionable failure
    > earliest timestamp (Attempt-1 baseline) > smallest row id.
    """
    is_active = 1 if row.get("deleted_at") is None else 0
    has_manual_editor = 1 if _is_non_empty_text(row.get("updated_by")) else 0
    conclusion_norm = str(row.get("conclusion") or "").strip().lower()
    is_auto_cancelled_row = conclusion_norm == "cancelled" and not has_manual_editor
    manual_field_count = 0
    for field in ("owner", "problem_description", "dts_ticket", "introduced_pr", "fixed_pr", "related_pr"):
        if _is_non_empty_text(row.get(field)):
            manual_field_count += 1
    category = row.get("problem_category")
    if isinstance(category, str) and category.strip() and not (
        is_auto_cancelled_row and category.strip() == _AUTO_CANCELLED_CATEGORY
    ):
        manual_field_count += 1
    note = row.get("notes")
    if isinstance(note, str) and note.strip() and not (
        is_auto_cancelled_row and note.strip() == _AUTO_CANCELLED_NOTE
    ):
        manual_field_count += 1
    if row.get("processing_status") not in (None, "", "未处理"):
        manual_field_count += 1
    is_actionable = 1 if conclusion_norm in _ACTIONABLE_CONCLUSIONS else 0
    ts = str(row.get("completed_at") or row.get("started_at") or "")
    has_missing_ts = 1 if not ts else 0
    row_id = int(row["id"])
    return (
        -is_active,
        -has_manual_editor,
        -manual_field_count,
        -is_actionable,
        has_missing_ts,
        ts,
        row_id,
    )


def deduplicate_daily_failure_records_sync(
    sync_conn,
    *,
    table_name: str = "daily_failure_records",
    schema: str | None = None,
) -> int:
    """Merge and remove duplicate ``(run_id, workflow_name, job_name)`` rows without losing edits."""
    inspector = inspect(sync_conn)
    if table_name not in inspector.get_table_names(schema=schema):
        return 0

    dialect_name = (sync_conn.dialect.name or "").lower()
    qualified = _qualified_table(table_name, schema, dialect_name=dialect_name)
    cols = {c["name"] for c in inspector.get_columns(table_name, schema=schema)}
    if not {"id", "run_id", "workflow_name", "job_name"}.issubset(cols):
        return 0

    duplicate_groups = sync_conn.execute(
        text(
            f"SELECT run_id, workflow_name, job_name FROM {qualified} "
            "WHERE run_id IS NOT NULL AND workflow_name IS NOT NULL AND job_name IS NOT NULL "
            "GROUP BY run_id, workflow_name, job_name HAVING COUNT(*) > 1"
        )
    ).all()
    if not duplicate_groups:
        return 0

    candidate_cols = [
        col
        for col in (
            "id",
            "deleted_at",
            "conclusion",
            "completed_at",
            "started_at",
            "processing_status",
            *_MERGEABLE_TEXT_FIELDS,
            *_MERGEABLE_SCALAR_FIELDS,
        )
        if col in cols
    ]
    select_cols_sql = ", ".join(_quote_ident(col, dialect_name=dialect_name) for col in candidate_cols)

    deleted_total = 0
    for run_id, workflow_name, job_name in duplicate_groups:
        raw_rows = sync_conn.execute(
            text(
                f"SELECT {select_cols_sql} FROM {qualified} "
                "WHERE run_id = :run_id AND workflow_name = :workflow_name AND job_name = :job_name"
            ),
            {
                "run_id": run_id,
                "workflow_name": workflow_name,
                "job_name": job_name,
            },
        ).mappings().all()
        if len(raw_rows) <= 1:
            continue

        rows = [dict(r) for r in raw_rows]
        rows.sort(key=_winner_rank)
        winner = rows[0]
        losers = rows[1:]
        winner_is_actionable = (
            str(winner.get("conclusion") or "").strip().lower() in _ACTIONABLE_CONCLUSIONS
        )

        def _is_auto_cancelled_default(
            loser_row: dict[str, Any],
            field_name: str,
            value: Any,
            *,
            winner_actionable: bool = winner_is_actionable,
        ) -> bool:
            if not winner_actionable:
                return False
            if str(loser_row.get("conclusion") or "").strip().lower() != "cancelled":
                return False
            if _is_non_empty_text(loser_row.get("updated_by")):
                return False
            if field_name == "notes":
                return isinstance(value, str) and value.strip() == _AUTO_CANCELLED_NOTE
            if field_name == "problem_category":
                return isinstance(value, str) and value.strip() == _AUTO_CANCELLED_CATEGORY
            if field_name == "is_ci_issue":
                return value in (True, 1)
            return False

        updates: dict[str, Any] = {}
        for field in _MERGEABLE_TEXT_FIELDS:
            if field not in cols or _is_non_empty_text(winner.get(field)):
                continue
            for loser in losers:
                val = loser.get(field)
                if _is_non_empty_text(val) and not _is_auto_cancelled_default(loser, field, val):
                    updates[field] = val
                    winner[field] = val
                    break

        if "processing_status" in cols and winner.get("processing_status") in (None, "", "未处理"):
            for loser in losers:
                status_val = loser.get("processing_status")
                if isinstance(status_val, str) and status_val.strip() and status_val.strip() != "未处理":
                    updates["processing_status"] = status_val
                    winner["processing_status"] = status_val
                    break

        for field in _MERGEABLE_SCALAR_FIELDS:
            if field not in cols or winner.get(field) is not None:
                continue
            for loser in losers:
                val = loser.get(field)
                if val is not None and not _is_auto_cancelled_default(loser, field, val):
                    updates[field] = val
                    winner[field] = val
                    break

        if updates:
            set_sql = ", ".join(
                f"{_quote_ident(col, dialect_name=dialect_name)} = :val_{idx}"
                for idx, col in enumerate(updates)
            )
            params: dict[str, Any] = {
                f"val_{idx}": val for idx, val in enumerate(updates.values())
            }
            params["winner_id"] = winner["id"]
            sync_conn.execute(
                text(f"UPDATE {qualified} SET {set_sql} WHERE id = :winner_id"),
                params,
            )

        for loser in losers:
            sync_conn.execute(
                text(f"DELETE FROM {qualified} WHERE id = :loser_id"),
                {"loser_id": loser["id"]},
            )
            deleted_total += 1

    return deleted_total


def _migrate_sync(
    sync_conn,
    *,
    table_name: str = "daily_failure_records",
    schema: str | None = None,
) -> dict[str, int]:
    inspector = inspect(sync_conn)
    if table_name not in inspector.get_table_names(schema=schema):
        return {"deduplicated": 0, "indexes_dropped": 0, "indexes_added": 0}

    dialect_name = (sync_conn.dialect.name or "").lower()
    qualified = _qualified_table(table_name, schema, dialect_name=dialect_name)
    droppable_indexes = {
        idx["name"]
        for idx in inspector.get_indexes(table_name, schema=schema)
        if idx.get("name")
    }
    all_unique_names = set(droppable_indexes)
    if dialect_name == "sqlite":
        all_unique_names.update(
            uc["name"]
            for uc in inspector.get_unique_constraints(table_name, schema=schema)
            if uc.get("name")
        )

    deduplicated = 0
    indexes_added = 0
    indexes_dropped = 0

    if TARGET_UNIQUE_INDEX not in all_unique_names:
        deduplicated = deduplicate_daily_failure_records_sync(
            sync_conn,
            table_name=table_name,
            schema=schema,
        )
        if dialect_name == "sqlite":
            sync_conn.execute(
                text(
                    f"CREATE UNIQUE INDEX IF NOT EXISTS {TARGET_UNIQUE_INDEX} "
                    f"ON {qualified} (run_id, workflow_name, job_name)"
                )
            )
        else:
            sync_conn.execute(
                text(
                    f"ALTER TABLE {qualified} "
                    f"ADD UNIQUE INDEX `{TARGET_UNIQUE_INDEX}` (run_id, workflow_name, job_name)"
                )
            )
        indexes_added += 1

    for legacy_idx in LEGACY_UNIQUE_INDEXES:
        if legacy_idx not in droppable_indexes:
            continue
        if dialect_name == "sqlite":
            sync_conn.execute(text(f"DROP INDEX IF EXISTS {legacy_idx}"))
        else:
            sync_conn.execute(
                text(f"ALTER TABLE {qualified} DROP INDEX `{legacy_idx}`")
            )
        indexes_dropped += 1

    return {
        "deduplicated": deduplicated,
        "indexes_dropped": indexes_dropped,
        "indexes_added": indexes_added,
    }


async def run() -> dict[str, int]:
    from database.migrations.mysql_schema import _resolve_table_target
    from infrastructure.db.base import SessionLocal, engine

    table_name = "daily_failure_records"
    schema: str | None = None
    if engine.dialect.name == "mysql":
        async with SessionLocal() as db:
            target = await _resolve_table_target(db, "daily_failure_records")
            table_name = target.physical_table
            schema = target.physical_schema

    async with engine.begin() as conn:
        stats = await conn.run_sync(
            lambda sync_conn: _migrate_sync(
                sync_conn,
                table_name=table_name,
                schema=schema,
            )
        )
    logger.info("Applied daily_failure_unique_by_run migration: %s", stats)
    return stats


async def main() -> None:
    from infrastructure.db.base import engine

    try:
        await run()
    finally:
        await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    asyncio.run(main())
