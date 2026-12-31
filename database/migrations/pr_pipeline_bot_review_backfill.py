"""Idempotent migration to strip historical bot/self reviews from ``pull_requests``.

Scans existing ``pull_requests`` rows and recomputes ``reviewers``,
``first_review_at``, ``first_approved_at``, ``review_status``, and
``pipeline_stage`` from ``data.reviews`` (falling back to ``reviewers``) using
the hardened ``pr_pipeline.rules.reviewer_login`` rules.

Never deletes any PR rows and preserves ``updated_at`` and raw ``data``.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any

from sqlalchemy import inspect, text

from infrastructure.db.base import engine
from pr_pipeline.rules import parse_pr_datetime, recompute_pr_review_fields

logger = logging.getLogger(__name__)
MIGRATION_VERSION = "20261231_01_pr_pipeline_bot_review_backfill"


def _parse_json_list(value: Any) -> list[Any] | None:
    if value is None:
        return None
    if isinstance(value, list):
        return value
    if isinstance(value, (str, bytes)):
        try:
            loaded = json.loads(value)
        except (TypeError, ValueError):
            return None
        return loaded if isinstance(loaded, list) else None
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
    if "migration_history" not in table_names:
        return
    if _marker_exists(sync_conn, table_names):
        return
    sync_conn.execute(
        text("INSERT INTO migration_history (version) VALUES (:version)"),
        {"version": MIGRATION_VERSION},
    )


def _compute_row_update(row: dict[str, Any]) -> dict[str, Any] | None:
    """Compute updated review fields for a single ``pull_requests`` row, or None if unchanged."""
    raw_reviews = _parse_json_list(row.get("raw_reviews"))
    stored_reviewers = _parse_json_list(row.get("reviewers"))

    if raw_reviews is not None and len(raw_reviews) > 0:
        source_reviews: list[Any] = raw_reviews
    elif stored_reviewers is not None and len(stored_reviewers) > 0:
        source_reviews = stored_reviewers
    elif raw_reviews is not None:
        source_reviews = []
    else:
        return None

    created_naive = _to_naive_utc(row.get("created_at"))
    recomputed = recompute_pr_review_fields(
        source_reviews,
        author=str(row.get("author") or ""),
        created_at=created_naive,
        state=row.get("state"),
        ci_status=row.get("ci_status"),
    )

    new_reviewers: list[dict[str, Any]] = recomputed["reviewers"]
    new_first_review = _to_naive_utc(recomputed["first_review_at"])
    new_first_approved = _to_naive_utc(recomputed["first_approved_at"])
    new_review_status: str = recomputed["review_status"]
    new_pipeline_stage: str = recomputed["pipeline_stage"]

    existing_first_review = _to_naive_utc(row.get("first_review_at"))
    existing_first_approved = _to_naive_utc(row.get("first_approved_at"))

    # Legacy rows that fell back to ``reviewers`` without per-review timestamps
    # keep their existing timestamps only when every source review stayed valid.
    source_has_timestamps = any(
        isinstance(item, dict) and item.get("submitted_at")
        for item in source_reviews
    )
    if (
        new_reviewers
        and not source_has_timestamps
        and len(new_reviewers) == len(source_reviews)
    ):
        if (
            new_first_review is None
            and existing_first_review is not None
            and (created_naive is None or existing_first_review >= created_naive)
        ):
            new_first_review = existing_first_review
        has_approved = any(item.get("state") == "APPROVED" for item in new_reviewers)
        if (
            has_approved
            and new_first_approved is None
            and existing_first_approved is not None
            and (created_naive is None or existing_first_approved >= created_naive)
        ):
            new_first_approved = existing_first_approved

    existing_reviewers = stored_reviewers if stored_reviewers is not None else []
    existing_review_status = row.get("review_status")
    existing_pipeline_stage = row.get("pipeline_stage")

    changed = (
        existing_reviewers != new_reviewers
        or existing_first_review != new_first_review
        or existing_first_approved != new_first_approved
        or existing_review_status != new_review_status
        or existing_pipeline_stage != new_pipeline_stage
    )
    if not changed:
        return None

    return {
        "id": row["id"],
        "reviewers": json.dumps(new_reviewers, ensure_ascii=False),
        "first_review_at": new_first_review,
        "first_approved_at": new_first_approved,
        "review_status": new_review_status,
        "pipeline_stage": new_pipeline_stage,
    }


def backfill_pr_reviews_sync(sync_conn, *, batch_size: int = 200) -> dict[str, int]:
    """Scan ``pull_requests`` in batches and clean bot/self-review pollution in place."""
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
            author,
            state,
            ci_status,
            created_at,
            reviewers,
            first_review_at,
            first_approved_at,
            review_status,
            pipeline_stage,
            JSON_EXTRACT(data, '$.reviews') AS raw_reviews
        FROM pull_requests
        WHERE id > :last_id
        ORDER BY id ASC
        LIMIT :limit
        """
    )
    update_sql = text(
        """
        UPDATE pull_requests
        SET
            reviewers = :reviewers,
            first_review_at = :first_review_at,
            first_approved_at = :first_approved_at,
            review_status = :review_status,
            pipeline_stage = :pipeline_stage,
            updated_at = updated_at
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
            payload = _compute_row_update(dict(row))
            if payload is not None:
                sync_conn.execute(update_sql, payload)
                updated += 1

    return {"scanned": scanned, "updated": updated}


def _migrate_sync(sync_conn, *, batch_size: int = 200) -> dict[str, int]:
    inspector = inspect(sync_conn)
    table_names = set(inspector.get_table_names())
    if "pull_requests" not in table_names:
        return {"scanned": 0, "updated": 0, "skipped": 1}
    if _marker_exists(sync_conn, table_names):
        return {"scanned": 0, "updated": 0, "skipped": 1}

    stats = backfill_pr_reviews_sync(sync_conn, batch_size=batch_size)
    _record_marker(sync_conn, table_names)
    return {**stats, "skipped": 0}


async def run() -> dict[str, int]:
    async with engine.begin() as conn:
        stats = await conn.run_sync(_migrate_sync)
    logger.info("Applied %s migration: %s", MIGRATION_VERSION, stats)
    return stats
