"""Regression tests for production CI migration safety and idempotency."""

from __future__ import annotations

import json
from datetime import datetime

from database.migrations.add_nightly_case_pl import (
    _migrate_sync as migrate_nightly_case_pl_sync,
)
from database.migrations.ci_analysis_evaluations import (
    MIGRATION_VERSION,
)
from database.migrations.ci_analysis_evaluations import (
    _migrate_sync as migrate_ci_evals_sync,
)
from database.migrations.simplify_nightly_test_cases import (
    _derive_hardware,
    _derive_section_and_size,
)
from database.migrations.simplify_nightly_test_cases import (
    _migrate_sync as migrate_nightly_cases_sync,
)
from sqlalchemy import create_engine, text


def test_simplify_nightly_helpers() -> None:
    assert _derive_hardware("Nightly-A3-560T") == "A3-560T"
    assert _derive_hardware("nightly-310P") == "310P"
    assert _derive_hardware("A2") == "A2"
    assert _derive_section_and_size("single-node") == ("single_node", 1)
    assert _derive_section_and_size("multi-node-2") == ("double_node", 2)
    assert _derive_section_and_size("multi-node-4") == ("multi_node", 4)
    assert _derive_section_and_size("multi-node") == ("multi_node", 2)


def test_ci_analysis_evaluations_backfills_once_when_table_precreated() -> None:
    """create_tables_with_latest_schema() pre-creates empty ci_analysis_evaluations;
    the migration must still backfill historical completed analyses once and never
    re-backfill after a user deletes rows.
    """
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE migration_history (
                    version VARCHAR(100) PRIMARY KEY
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE job_failure_analysis (
                    id INTEGER PRIMARY KEY,
                    job_id INTEGER NOT NULL,
                    run_id INTEGER NOT NULL,
                    workflow_name VARCHAR(100) NOT NULL,
                    job_name VARCHAR(500) NOT NULL,
                    failure_date TIMESTAMP NOT NULL,
                    analysis_status VARCHAR(20) NOT NULL,
                    problem_category VARCHAR(50),
                    root_cause_summary TEXT,
                    llm_model VARCHAR(100),
                    evidence_ledger TEXT,
                    created_at TIMESTAMP,
                    updated_at TIMESTAMP
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE ci_analysis_evaluations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    analysis_id INTEGER,
                    job_id INTEGER NOT NULL,
                    run_id INTEGER NOT NULL,
                    workflow_name VARCHAR(100) NOT NULL,
                    job_name VARCHAR(500) NOT NULL,
                    case_name VARCHAR(255) NOT NULL,
                    branch VARCHAR(100),
                    hardware VARCHAR(50),
                    job_url VARCHAR(500),
                    failure_date TIMESTAMP NOT NULL,
                    analyzed_at TIMESTAMP NOT NULL,
                    llm_model VARCHAR(100),
                    problem_category VARCHAR(50),
                    secondary_categories TEXT,
                    headline VARCHAR(500),
                    pr_verdict VARCHAR(32),
                    culprit_pr_url VARCHAR(500),
                    candidate_prs TEXT,
                    has_classification INTEGER NOT NULL DEFAULT 0,
                    has_localization INTEGER NOT NULL DEFAULT 0,
                    classification VARCHAR(16),
                    localization VARCHAR(16),
                    reason TEXT,
                    reviewer VARCHAR(255),
                    evaluated_at TIMESTAMP,
                    created_at TIMESTAMP NOT NULL
                )
                """
            )
        )
        now = datetime(2026, 12, 20, 8, 0, 0)
        conn.execute(
            text(
                """
                INSERT INTO job_failure_analysis (
                    id, job_id, run_id, workflow_name, job_name, failure_date,
                    analysis_status, problem_category, root_cause_summary,
                    llm_model, evidence_ledger, created_at, updated_at
                ) VALUES
                (1, 101, 201, 'Nightly-A3', 'E2E (A3, DeepSeek-R1)', :now,
                 'completed', '代码问题', 'broken import', 'gpt-5', :ledger, :now, :now),
                (2, 102, 202, 'Nightly-A3', 'E2E (A3, Qwen3)', :now,
                 'failed', NULL, NULL, 'gpt-5', NULL, :now, :now)
                """
            ),
            {
                "now": now,
                "ledger": json.dumps(
                    {
                        "case_name": "DeepSeek-R1",
                        "branch": "main",
                        "hardware": "A3",
                        "classification": {"category": "代码问题", "headline": "broken import"},
                        "localization": {},
                    },
                    ensure_ascii=False,
                ),
            },
        )

        first = migrate_ci_evals_sync(conn)
        assert first == {"tables_created": 0, "upgraded": 0, "backfilled": 1}

        count_after_first = conn.execute(
            text("SELECT COUNT(*) FROM ci_analysis_evaluations")
        ).scalar_one()
        assert count_after_first == 1

        marker = conn.execute(
            text("SELECT version FROM migration_history WHERE version = :v"),
            {"v": MIGRATION_VERSION},
        ).scalar_one()
        assert marker == MIGRATION_VERSION

        # Simulate user deleting all evaluation rows, then re-running migration.
        conn.execute(text("DELETE FROM ci_analysis_evaluations"))
        second = migrate_ci_evals_sync(conn)
        assert second == {"tables_created": 0, "upgraded": 0, "backfilled": 0}
        count_after_second = conn.execute(
            text("SELECT COUNT(*) FROM ci_analysis_evaluations")
        ).scalar_one()
        assert count_after_second == 0


def test_nightly_recipe_migration_preserves_existing_rows_on_repeat() -> None:
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(text("""
            CREATE TABLE nightly_test_cases (
                id INTEGER PRIMARY KEY, source_branch TEXT, job_name TEXT, hardware TEXT,
                section TEXT, node_size INTEGER, runner_os TEXT,
                CONSTRAINT uq_nightly_test_case_branch_hw_job UNIQUE (source_branch, hardware, job_name)
            )
        """))
        conn.execute(text("CREATE INDEX ix_nightly_test_cases_hardware ON nightly_test_cases (hardware)"))
        conn.execute(text("INSERT INTO nightly_test_cases (job_name) VALUES ('demo')"))
        assert migrate_nightly_cases_sync(conn)["columns_added"] == 1
        query = text("SELECT run_on_recipe FROM nightly_test_cases WHERE job_name = 'demo'")
        assert conn.scalar(query) == 0
        conn.execute(text("UPDATE nightly_test_cases SET run_on_recipe = 1"))
        assert migrate_nightly_cases_sync(conn)["columns_added"] == 0
        assert conn.scalar(query) == 1


def test_add_nightly_case_pl_migration_is_idempotent() -> None:
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE model_fo_mappings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    model_key VARCHAR(255) NOT NULL UNIQUE,
                    model_fo VARCHAR(100) NOT NULL DEFAULT ''
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE nightly_test_cases (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_branch VARCHAR(100) NOT NULL,
                    job_name VARCHAR(500) NOT NULL,
                    model_fo VARCHAR(100)
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE daily_failure_records (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_name VARCHAR(500) NOT NULL,
                    model_fo VARCHAR(100)
                )
                """
            )
        )

        first = migrate_nightly_case_pl_sync(conn)
        assert first == {"columns_added": 3}

        second = migrate_nightly_case_pl_sync(conn)
        assert second == {"columns_added": 0}


def test_resource_dashboard_inventory_alias_handles_view_backed_table() -> None:
    import asyncio
    from types import SimpleNamespace

    from database.migrations.resource_dashboard_inventory_alias import _ensure_column

    executed_sql: list[str] = []
    responses = [
        SimpleNamespace(scalar_one_or_none=lambda: "VIEW"),
        SimpleNamespace(all=lambda: [("collection_db", "kubernetes_cluster_configs")]),
        SimpleNamespace(scalar_one_or_none=lambda: None),
        SimpleNamespace(),
        SimpleNamespace(scalar_one_or_none=lambda: None),
        SimpleNamespace(),
    ]

    class _FakeDB:
        async def execute(self, stmt, _params=None):
            executed_sql.append(str(stmt))
            return responses.pop(0)

    asyncio.run(_ensure_column(_FakeDB()))

    assert any(
        "ALTER TABLE `collection_db`.`kubernetes_cluster_configs` "
        "ADD COLUMN `inventory_cluster_names` VARCHAR(500) NULL" in sql
        for sql in executed_sql
    )
    assert any(
        "CREATE OR REPLACE VIEW `kubernetes_cluster_configs` AS "
        "SELECT * FROM `collection_db`.`kubernetes_cluster_configs`" in sql
        for sql in executed_sql
    )


def test_resource_dashboard_inventory_alias_handles_base_table() -> None:
    import asyncio
    from types import SimpleNamespace

    from database.migrations.resource_dashboard_inventory_alias import _ensure_column

    executed_sql: list[str] = []
    responses = [
        SimpleNamespace(scalar_one_or_none=lambda: "BASE TABLE"),
        SimpleNamespace(scalar_one_or_none=lambda: None),
        SimpleNamespace(),
    ]

    class _FakeDB:
        async def execute(self, stmt, _params=None):
            executed_sql.append(str(stmt))
            return responses.pop(0)

    asyncio.run(_ensure_column(_FakeDB()))

    assert any(
        "ALTER TABLE `kubernetes_cluster_configs` "
        "ADD COLUMN `inventory_cluster_names` VARCHAR(500) NULL" in sql
        for sql in executed_sql
    )


def test_runner_collection_snapshots_avoids_fk_to_view_backed_cluster_configs(monkeypatch) -> None:
    import asyncio
    from types import SimpleNamespace

    from database.migrations import runner_collection_snapshots

    from infrastructure.persistence.models import RunnerCollectionSnapshot

    assert RunnerCollectionSnapshot.__table__.foreign_keys == set()

    executed_sql: list[str] = []
    responses = [
        SimpleNamespace(scalar_one_or_none=lambda: None),  # table check
        SimpleNamespace(),  # CREATE TABLE
        SimpleNamespace(scalar_one_or_none=lambda: None),  # pending col check
        SimpleNamespace(),  # ALTER pending
        SimpleNamespace(scalar_one_or_none=lambda: None),  # completed col check
        SimpleNamespace(),  # ALTER completed
        SimpleNamespace(),  # INSERT migration_history
    ]

    class _FakeDB:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def execute(self, stmt, _params=None):
            executed_sql.append(str(stmt))
            return responses.pop(0)

        async def commit(self):
            return None

    monkeypatch.setattr(runner_collection_snapshots, "SessionLocal", lambda: _FakeDB())

    version = asyncio.run(runner_collection_snapshots.run())
    assert version == runner_collection_snapshots.MIGRATION_VERSION
    create_stmts = [sql for sql in executed_sql if "CREATE TABLE runner_collection_snapshots" in sql]
    assert len(create_stmts) == 1
    assert "FOREIGN KEY" not in create_stmts[0].upper()
    assert "REFERENCES" not in create_stmts[0].upper()


def test_daily_failure_unique_by_run_migration_dedups_coalesces_and_is_idempotent() -> None:
    import pytest
    from database.migrations.daily_failure_unique_by_run import (
        LEGACY_UNIQUE_INDEXES,
        TARGET_UNIQUE_INDEX,
    )
    from database.migrations.daily_failure_unique_by_run import (
        _migrate_sync as migrate_daily_failure_unique_sync,
    )
    from sqlalchemy import inspect as sa_inspect
    from sqlalchemy.exc import IntegrityError

    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE daily_failure_records (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    report_date DATE NOT NULL,
                    source_branch VARCHAR(100) NOT NULL DEFAULT 'main',
                    workflow_name VARCHAR(100) NOT NULL,
                    job_name VARCHAR(500) NOT NULL,
                    run_id BIGINT NOT NULL,
                    job_id BIGINT,
                    conclusion VARCHAR(50),
                    started_at TIMESTAMP,
                    completed_at TIMESTAMP,
                    owner VARCHAR(100),
                    problem_category VARCHAR(255),
                    problem_description TEXT,
                    is_ci_issue BOOLEAN,
                    dts_ticket VARCHAR(255),
                    introduced_pr VARCHAR(255),
                    fixed_pr VARCHAR(255),
                    related_pr VARCHAR(20),
                    processing_status VARCHAR(20) DEFAULT '未处理',
                    notes TEXT,
                    updated_by VARCHAR(50),
                    status_updated_at TIMESTAMP,
                    processing_time TIMESTAMP,
                    closure_time TIMESTAMP,
                    deleted_at TIMESTAMP
                )
                """
            )
        )
        conn.execute(
            text(
                "CREATE UNIQUE INDEX uq_daily_failure_date_branch_wf_job "
                "ON daily_failure_records (report_date, source_branch, workflow_name, job_name)"
            )
        )
        conn.execute(
            text(
                "CREATE UNIQUE INDEX uq_daily_failure_date_wf_job "
                "ON daily_failure_records (report_date, workflow_name, job_name)"
            )
        )

        # Group 1: duplicate (run_id=1001, Nightly-A3, case-coalesce) across two report_dates
        # Row 1 (winner: active + manually edited with owner/problem_category)
        # Row 2 (loser: holds dts_ticket, fixed_pr, problem_description, processing_status)
        conn.execute(
            text(
                """
                INSERT INTO daily_failure_records (
                    id, report_date, source_branch, workflow_name, job_name, run_id, job_id,
                    conclusion, completed_at, owner, problem_category, processing_status,
                    updated_by, notes, deleted_at
                ) VALUES
                (1, '2026-12-29', 'main', 'Nightly-A3', 'case-coalesce', 1001, 5001,
                 'failure', '2026-12-29 02:00:00', 'alice', '代码问题', '未处理',
                 'alice', '人工分析中', NULL),
                (2, '2026-12-30', 'main', 'Nightly-A3', 'case-coalesce', 1001, 5002,
                 'failure', '2026-12-30 02:00:00', NULL, NULL, '处理中',
                 NULL, NULL, NULL)
                """
            )
        )
        conn.execute(
            text(
                "UPDATE daily_failure_records "
                "SET dts_ticket = 'DTS20261230001', fixed_pr = '#29100', "
                "    problem_description = 'OOM in prefill', processing_time = '2026-12-30 03:00:00' "
                "WHERE id = 2"
            )
        )

        # Group 2: active failure (unedited) + unedited cancelled loser with auto defaults
        # Must NOT pollute failure winner with '用例被cancel' / 'workflow执行问题' / is_ci_issue=True
        conn.execute(
            text(
                """
                INSERT INTO daily_failure_records (
                    id, report_date, source_branch, workflow_name, job_name, run_id, job_id,
                    conclusion, completed_at, is_ci_issue, problem_category, notes, updated_by, deleted_at
                ) VALUES
                (3, '2026-12-29', 'main', 'Nightly-A3', 'case-no-cancel-pollute', 1002, 5003,
                 'cancelled', '2026-12-29 01:00:00', 1, 'workflow执行问题', '用例被cancel', NULL, NULL),
                (4, '2026-12-30', 'main', 'Nightly-A3', 'case-no-cancel-pollute', 1002, 5004,
                 'failure', '2026-12-30 01:00:00', NULL, NULL, NULL, NULL, NULL)
                """
            )
        )

        # Group 3: active row + soft-deleted row with edits -> active wins, still coalesces missing fields
        conn.execute(
            text(
                """
                INSERT INTO daily_failure_records (
                    id, report_date, source_branch, workflow_name, job_name, run_id, job_id,
                    conclusion, completed_at, owner, deleted_at
                ) VALUES
                (5, '2026-12-29', 'main', 'Nightly-A3', 'case-soft-del', 1003, 5005,
                 'failure', '2026-12-29 01:00:00', 'bob', '2026-12-29 05:00:00'),
                (6, '2026-12-30', 'main', 'Nightly-A3', 'case-soft-del', 1003, 5006,
                 'failure', '2026-12-30 01:00:00', NULL, NULL)
                """
            )
        )

        # Group 4: two unedited actionable failure rows -> earliest Attempt-1 baseline wins
        conn.execute(
            text(
                """
                INSERT INTO daily_failure_records (
                    id, report_date, source_branch, workflow_name, job_name, run_id, job_id,
                    conclusion, completed_at, deleted_at
                ) VALUES
                (7, '2026-12-29', 'main', 'Nightly-A3', 'case-earliest-wins', 1004, 5007,
                 'failure', '2026-12-29 01:00:00', NULL),
                (8, '2026-12-30', 'main', 'Nightly-A3', 'case-earliest-wins', 1004, 5008,
                 'failure', '2026-12-30 03:00:00', NULL)
                """
            )
        )

        first = migrate_daily_failure_unique_sync(conn)
        assert first == {"deduplicated": 4, "indexes_dropped": 2, "indexes_added": 1}

        index_names = {idx["name"] for idx in sa_inspect(conn).get_indexes("daily_failure_records")}
        assert TARGET_UNIQUE_INDEX in index_names
        for legacy in LEGACY_UNIQUE_INDEXES:
            assert legacy not in index_names

        # Verify Group 1 coalescing
        g1 = conn.execute(
            text("SELECT * FROM daily_failure_records WHERE job_name = 'case-coalesce'")
        ).mappings().all()
        assert len(g1) == 1
        assert g1[0]["id"] == 1
        assert g1[0]["owner"] == "alice"
        assert g1[0]["problem_category"] == "代码问题"
        assert g1[0]["dts_ticket"] == "DTS20261230001"
        assert g1[0]["fixed_pr"] == "#29100"
        assert g1[0]["problem_description"] == "OOM in prefill"
        assert g1[0]["processing_status"] == "处理中"
        assert g1[0]["processing_time"] is not None

        # Verify Group 2 winner is NOT polluted by unedited cancelled defaults
        g2 = conn.execute(
            text("SELECT * FROM daily_failure_records WHERE job_name = 'case-no-cancel-pollute'")
        ).mappings().all()
        assert len(g2) == 1
        assert g2[0]["id"] == 4
        assert g2[0]["conclusion"] == "failure"
        assert g2[0]["is_ci_issue"] is None
        assert g2[0]["problem_category"] is None
        assert g2[0]["notes"] is None

        # Verify Group 3 active beats soft-deleted and preserves owner
        g3 = conn.execute(
            text("SELECT * FROM daily_failure_records WHERE job_name = 'case-soft-del'")
        ).mappings().all()
        assert len(g3) == 1
        assert g3[0]["id"] == 6
        assert g3[0]["deleted_at"] is None
        assert g3[0]["owner"] == "bob"

        # Verify Group 4 earliest Attempt-1 baseline wins over later attempt
        g4 = conn.execute(
            text("SELECT * FROM daily_failure_records WHERE job_name = 'case-earliest-wins'")
        ).mappings().all()
        assert len(g4) == 1
        assert g4[0]["id"] == 7
        assert g4[0]["job_id"] == 5007

        # Two distinct run_ids on the same Beijing day/branch/workflow/job_name are now allowed!
        conn.execute(
            text(
                """
                INSERT INTO daily_failure_records (
                    report_date, source_branch, workflow_name, job_name, run_id, job_id, conclusion
                ) VALUES
                ('2026-12-30', 'main', 'Nightly-A3', 'same-day-case', 2001, 9001, 'failure'),
                ('2026-12-30', 'main', 'Nightly-A3', 'same-day-case', 2002, 9002, 'failure')
                """
            )
        )
        same_day_count = conn.execute(
            text("SELECT COUNT(*) FROM daily_failure_records WHERE job_name = 'same-day-case'")
        ).scalar_one()
        assert same_day_count == 2

        # Duplicate (run_id, workflow_name, job_name) is rejected by uq_daily_failure_run_wf_job
        with pytest.raises(IntegrityError):
            with conn.begin_nested():
                conn.execute(
                    text(
                        """
                        INSERT INTO daily_failure_records (
                            report_date, source_branch, workflow_name, job_name, run_id, job_id, conclusion
                        ) VALUES
                        ('2026-12-31', 'main', 'Nightly-A3', 'same-day-case', 2001, 9003, 'failure')
                        """
                    )
                )

        # Idempotent re-run performs zero changes
        second = migrate_daily_failure_unique_sync(conn)
        assert second == {"deduplicated": 0, "indexes_dropped": 0, "indexes_added": 0}


def test_daily_failure_unique_by_run_migration_works_without_deleted_at_column() -> None:
    """mysql_schema.py runs before ci_soft_delete.py; dedup must succeed without deleted_at."""
    from database.migrations.daily_failure_unique_by_run import (
        _migrate_sync as migrate_daily_failure_unique_sync,
    )

    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE daily_failure_records (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    report_date DATE NOT NULL,
                    source_branch VARCHAR(100) NOT NULL DEFAULT 'main',
                    workflow_name VARCHAR(100) NOT NULL,
                    job_name VARCHAR(500) NOT NULL,
                    run_id BIGINT NOT NULL,
                    job_id BIGINT,
                    conclusion VARCHAR(50),
                    owner VARCHAR(100)
                )
                """
            )
        )
        conn.execute(
            text(
                """
                INSERT INTO daily_failure_records (
                    id, report_date, source_branch, workflow_name, job_name, run_id, job_id, conclusion, owner
                ) VALUES
                (1, '2026-12-29', 'main', 'Nightly-A3', 'legacy-case', 3001, 7001, 'failure', NULL),
                (2, '2026-12-30', 'main', 'Nightly-A3', 'legacy-case', 3001, 7002, 'failure', 'carol')
                """
            )
        )

        stats = migrate_daily_failure_unique_sync(conn)
        assert stats == {"deduplicated": 1, "indexes_dropped": 0, "indexes_added": 1}
        rows = conn.execute(text("SELECT id, owner FROM daily_failure_records")).all()
        assert rows == [(2, "carol")]


def test_daily_failure_unique_by_run_resolves_split_schema_forwarding_view(monkeypatch) -> None:
    import asyncio
    from types import SimpleNamespace

    from database.migrations import daily_failure_unique_by_run, mysql_schema

    resolved_target = mysql_schema._TableTarget(
        logical_table="daily_failure_records",
        physical_schema="collection_db",
        physical_table="daily_failure_records",
        is_view=True,
    )
    captured: dict[str, object] = {}

    async def _fake_resolve(_db, table: str):
        captured["resolved_for"] = table
        return resolved_target

    def _fake_migrate_sync(_conn, *, table_name: str, schema: str | None):
        captured["table_name"] = table_name
        captured["schema"] = schema
        return {"deduplicated": 0, "indexes_dropped": 1, "indexes_added": 1}

    class _FakeSessionCtx:
        async def __aenter__(self):
            return SimpleNamespace()

        async def __aexit__(self, *_args):
            return False

    class _FakeConnCtx:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def run_sync(self, fn):
            return fn(SimpleNamespace())

    fake_engine = SimpleNamespace(
        dialect=SimpleNamespace(name="mysql"),
        begin=lambda: _FakeConnCtx(),
    )

    monkeypatch.setattr(mysql_schema, "_resolve_table_target", _fake_resolve)
    monkeypatch.setattr(daily_failure_unique_by_run, "_migrate_sync", _fake_migrate_sync)
    monkeypatch.setattr("infrastructure.db.base.SessionLocal", lambda: _FakeSessionCtx())
    monkeypatch.setattr("infrastructure.db.base.engine", fake_engine)

    stats = asyncio.run(daily_failure_unique_by_run.run())
    assert stats == {"deduplicated": 0, "indexes_dropped": 1, "indexes_added": 1}
    assert captured == {
        "resolved_for": "daily_failure_records",
        "table_name": "daily_failure_records",
        "schema": "collection_db",
    }
