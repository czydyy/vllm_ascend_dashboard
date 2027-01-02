"""Idempotent migration to backfill ``pull_requests.updated_at`` and index ``ci_results.head_sha``.

1. Ensures ``ix_ci_results_head_sha`` exists on ``ci_results (head_sha)`` so PR CI
   lookups and NPU demand queries avoid full table scans.
2. On MySQL, strips any column-level ``ON UPDATE CURRENT_TIMESTAMP`` from
   ``pull_requests.updated_at`` so background CI/review updates preserve GitHub's
   real PR update timestamp.
3. Backfills ``pull_requests.updated_at`` from ``JSON_EXTRACT(data, '$.updated_at')``
   in batches, preserving all rows and all other columns.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any

from sqlalchemy import inspect, text

from infrastructure.db.base import engine
from pr_pipeline.rules import parse_pr_datetime

logger = logging.getLogger(__name__)
MIGRATION_VERSION = "20270102_01_pr_pipeline_updated_at_and_indexes"
CI_RESULTS_HEAD_SHA_INDEX = "ix_ci_results_head_sha"


def _decode_json_scalar(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8", errors="ignore")
    if isinstance(value, str):
        text_val = value.strip()
        if not text_val or text_val.lower() == "null":
            return None
        if text_val.startswith('"') and text_val.endswith('"'):
            try:
                loaded = json.loads(text_val)
                return loaded if isinstance(loaded, str) else None
            except (TypeError, ValueError):
                return text_val.strip('"')
        return text_val
    return None


def _to_naive_utc(value: Any) -> datetime | None:
    parsed = parse_pr_datetime(value)
    return parsed.replace(tzinfo=None) if parsed is not None else None


def _marker_exists(sync_conn, table_names: set[str]) -> bool:
    if "migration_history" not in table_names:
        return False
    row = sync_conn.execute(
        text("SELECT 1 FROM migration_history WHERE version = :version LIMIT 1"),
        {"version": MIGRATION_VERSION},
    ).first()
    return row is not None


def _record_marker(sync_conn, table_names: set[str]) -> None:
    if "migration_history" not in table_names or _marker_exists(sync_conn, table_names):
        return
    sync_conn.execute(
        text("INSERT INTO migration_history (version) VALUES (:version)"),
        {"version": MIGRATION_VERSION},
    )


def ensure_ci_results_head_sha_index_sync(sync_conn) -> bool:
    """Create ``ix_ci_results_head_sha`` if ``ci_results`` exists and lacks a head_sha index."""
    inspector = inspect(sync_conn)
    table_names = set(inspector.get_table_names())
    if "ci_results" not in table_names:
        return False
    existing_indexes = inspector.get_indexes("ci_results")
    for idx in existing_indexes:
        if idx.get("name") == CI_RESULTS_HEAD_SHA_INDEX or idx.get("column_names") == ["head_sha"]:
            return False
    sync_conn.execute(
        text(f"CREATE INDEX {CI_RESULTS_HEAD_SHA_INDEX} ON ci_results (head_sha)")
    )
    return True


def _strip_mysql_updated_at_on_update_sync(sync_conn) -> bool:
    """Remove MySQL column-level ON UPDATE CURRENT_TIMESTAMP on pull_requests.updated_at if present."""
    if sync_conn.dialect.name != "mysql":
        return False
    row = sync_conn.execute(
        text(
            """
            SELECT EXTRA
            FROM information_schema.columns
            WHERE table_schema = DATABASE()
              AND table_name = 'pull_requests'
              AND column_name = 'updated_at'
            LIMIT 1
            """
        )
    ).first()
    extra = str(row[0] or "").lower() if row else ""
    if "on update" not in extra:
        return False
    sync_conn.execute(
        text("ALTER TABLE pull_requests MODIFY COLUMN updated_at TIMESTAMP NULL DEFAULT NULL")
    )
    return True


def backfill_pr_updated_at_sync(sync_conn, *, batch_size: int = 500) -> dict[str, int]:
    """Backfill ``pull_requests.updated_at`` from ``data.updated_at`` in batches."""
    inspector = inspect(sync_conn)
    table_names = set(inspector.get_table_names())
    if "pull_requests" not in table_names:
        return {"scanned": 0, "updated": 0}

    scanned = 0
    updated = 0
    last_id = 0

    select_sql = text(
        """
        SELECT
            id,
            updated_at,
            JSON_EXTRACT(data, '$.updated_at') AS raw_updated_at
        FROM pull_requests
        WHERE id > :last_id
        ORDER BY id ASC
        LIMIT :limit
        """
    )
    update_sql = text(
        """
        UPDATE pull_requests
        SET updated_at = :updated_at
        WHERE id = :id
        """
    )

    while True:
        rows = sync_conn.execute(
            select_sql, {"last_id": last_id, "limit": batch_size}
        ).mappings().all()
        if not rows:
            break
        for row in rows:
            scanned += 1
            last_id = int(row["id"])
            raw_stamp = _decode_json_scalar(row.get("raw_updated_at"))
            if not raw_stamp:
                continue
            source_updated = _to_naive_utc(raw_stamp)
            if source_updated is None:
                continue
            current_updated = _to_naive_utc(row.get("updated_at"))
            if current_updated != source_updated:
                sync_conn.execute(
                    update_sql, {"id": last_id, "updated_at": source_updated}
                )
                updated += 1

    return {"scanned": scanned, "updated": updated}


def _migrate_sync(sync_conn, *, batch_size: int = 500) -> dict[str, int]:
    inspector = inspect(sync_conn)
    table_names = set(inspector.get_table_names())
    index_created = int(ensure_ci_results_head_sha_index_sync(sync_conn))
    if "pull_requests" not in table_names:
        return {
            "index_created": index_created,
            "on_update_stripped": 0,
            "scanned": 0,
            "updated": 0,
            "skipped": 1,
        }
    if _marker_exists(sync_conn, table_names):
        return {
            "index_created": index_created,
            "on_update_stripped": 0,
            "scanned": 0,
            "updated": 0,
            "skipped": 1,
        }

    on_update_stripped = int(_strip_mysql_updated_at_on_update_sync(sync_conn))
    stats = backfill_pr_updated_at_sync(sync_conn, batch_size=batch_size)
    _record_marker(sync_conn, table_names)
    return {
        "index_created": index_created,
        "on_update_stripped": on_update_stripped,
        **stats,
        "skipped": 0,
    }


async def run() -> dict[str, int]:
    async with engine.begin() as conn:
        stats = await conn.run_sync(_migrate_sync)
    logger.info("Applied %s migration: %s", MIGRATION_VERSION, stats)
    return stats
