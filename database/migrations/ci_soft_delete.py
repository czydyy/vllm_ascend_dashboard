"""Idempotent migration to add soft-delete columns (``deleted_at``, ``deleted_by``)
to ``ci_results`` and ``daily_failure_records``.

Rows with ``deleted_at IS NOT NULL`` remain stored in MySQL for auditability and
restoration, are never resurrected by incremental or full collector syncs, and are
excluded from lists, failure tracking, auto-analysis, and comprehensive reports.
"""

from __future__ import annotations

import logging

from sqlalchemy import inspect, text

from infrastructure.db.base import engine

logger = logging.getLogger(__name__)

_TARGETS: tuple[tuple[str, str], ...] = (
    ("ci_results", "ix_ci_results_deleted_at"),
    ("daily_failure_records", "ix_daily_failure_records_deleted_at"),
)


def _migrate_sync(sync_conn) -> dict[str, int]:
    inspector = inspect(sync_conn)
    existing_tables = set(inspector.get_table_names())
    is_sqlite = (sync_conn.dialect.name or "").lower() == "sqlite"
    columns_added = 0
    indexes_added = 0

    for table_name, index_name in _TARGETS:
        if table_name not in existing_tables:
            continue

        cols = {c["name"] for c in inspector.get_columns(table_name)}
        if "deleted_at" not in cols:
            sync_conn.execute(
                text(f"ALTER TABLE {table_name} ADD COLUMN deleted_at TIMESTAMP NULL")
            )
            columns_added += 1
        if "deleted_by" not in cols:
            sync_conn.execute(
                text(f"ALTER TABLE {table_name} ADD COLUMN deleted_by VARCHAR(50) NULL")
            )
            columns_added += 1

        existing_indexes = {
            idx["name"] for idx in inspect(sync_conn).get_indexes(table_name)
        }
        if index_name not in existing_indexes:
            if is_sqlite:
                sync_conn.execute(
                    text(f"CREATE INDEX IF NOT EXISTS {index_name} ON {table_name} (deleted_at)")
                )
            else:
                sync_conn.execute(
                    text(f"ALTER TABLE {table_name} ADD INDEX {index_name} (deleted_at)")
                )
            indexes_added += 1

    return {"columns_added": columns_added, "indexes_added": indexes_added}


async def run() -> dict[str, int]:
    async with engine.begin() as conn:
        stats = await conn.run_sync(_migrate_sync)
    logger.info("Applied ci_soft_delete migration: %s", stats)
    return stats
