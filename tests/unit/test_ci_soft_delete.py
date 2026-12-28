"""Unit tests for soft-delete & restore of DailyFailureRecord and CIResult."""

from __future__ import annotations

import json
import os
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

os.environ.setdefault("JWT_SECRET", "test-secret-key-for-ci-soft-delete-32chars")
os.environ.setdefault("DATABASE_URL", "mysql+aiomysql://root:test@127.0.0.1:3306/vllm_test")

import pytest
from database.migrations.ci_soft_delete import _migrate_sync
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker

from api.v1.ci import (
    DailyFailureDeleteRequest,
    delete_daily_failure_records,
    delete_workflow_status_runs,
    list_daily_failures,
    list_daily_failures_paginated,
    list_deleted_daily_failure_records,
    list_deleted_workflow_status_runs,
    list_workflow_status_runs,
    restore_daily_failure_records,
    restore_workflow_status_runs,
)
from collector.ci import CICollector
from contracts.schemas import (
    DailyFailureRestoreRequest,
    WorkflowStatusDeleteRequest,
    WorkflowStatusRestoreRequest,
)
from infrastructure.persistence.models import (
    CIAnalysisEvaluation,
    CIJob,
    CIResult,
    CIRunInputsCache,
    CIWorkflowWatchConfig,
    DailyFailureRecord,
    JobFailureAnalysis,
    JobOwner,
    ModelFoMapping,
    ModelFoMaster,
    NightlyTestCase,
    WorkflowConfig,
)
from infrastructure.persistence.models import (
    TestCase as BoardTestCase,
)
from infrastructure.persistence.models import (
    TestRun as BoardTestRun,
)
from reporting.ci_daily_report_builder import CIDailyReportBuilder, ReportRequest
from services.ci_run_sync import sync_run_failure_records


class _AsyncSessionAdapter:
    def __init__(self, sync_session):
        self._session = sync_session

    def add(self, obj) -> None:
        self._session.add(obj)

    async def get(self, model, ident):
        return self._session.get(model, ident)

    async def execute(self, stmt, *args, **kwargs):
        return self._session.execute(stmt, *args, **kwargs)

    async def flush(self) -> None:
        self._session.flush()

    async def commit(self) -> None:
        self._session.commit()

    async def rollback(self) -> None:
        self._session.rollback()

    async def refresh(self, obj) -> None:
        self._session.refresh(obj)

    async def close(self) -> None:
        self._session.close()


def _create_sqlite_session():
    engine = create_engine("sqlite:///:memory:", future=True)
    for model in (
        WorkflowConfig,
        CIWorkflowWatchConfig,
        CIRunInputsCache,
        CIResult,
        CIJob,
        DailyFailureRecord,
        JobFailureAnalysis,
        JobOwner,
        ModelFoMapping,
        ModelFoMaster,
        NightlyTestCase,
        BoardTestCase,
        BoardTestRun,
        CIAnalysisEvaluation,
    ):
        model.__table__.create(bind=engine, checkfirst=True)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    return engine, _AsyncSessionAdapter(Session())


def _admin_user(username: str = "admin"):
    return SimpleNamespace(id=1, username=username, role="super_admin")


def _seed_nightly_run(
    db: _AsyncSessionAdapter,
    *,
    run_id: int,
    started_at: datetime,
    report_date: date,
    failed_jobs: list[tuple[int, str]],
    passed_jobs: list[tuple[int, str]] | None = None,
) -> tuple[CIResult, list[CIJob], list[DailyFailureRecord]]:
    run = CIResult(
        workflow_name="Nightly-A3",
        run_id=run_id,
        run_number=run_id % 1000,
        status="completed",
        conclusion="failure" if failed_jobs else "success",
        event="schedule",
        branch="main",
        hardware="A3",
        started_at=started_at,
        completed_at=started_at + timedelta(minutes=30),
        duration_seconds=1800,
        data=json.dumps({
            "id": run_id,
            "name": "Nightly-A3",
            "path": ".github/workflows/schedule_nightly_test_a3.yaml",
            "head_branch": "main",
            "event": "schedule",
            "run_attempt": 1,
            "created_at": started_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }),
    )
    db.add(run)

    jobs: list[CIJob] = []
    records: list[DailyFailureRecord] = []
    for job_id, job_name in passed_jobs or []:
        job = CIJob(
            job_id=job_id,
            run_id=run_id,
            workflow_name="Nightly-A3",
            job_name=job_name,
            status="completed",
            conclusion="success",
            started_at=started_at,
            completed_at=started_at + timedelta(minutes=10),
            duration_seconds=600,
            hardware="A3",
            data=json.dumps({"id": job_id, "run_attempt": 1}),
        )
        db.add(job)
        jobs.append(job)

    for job_id, job_name in failed_jobs:
        job = CIJob(
            job_id=job_id,
            run_id=run_id,
            workflow_name="Nightly-A3",
            job_name=job_name,
            status="completed",
            conclusion="failure",
            started_at=started_at,
            completed_at=started_at + timedelta(minutes=20),
            duration_seconds=1200,
            hardware="A3",
            data=json.dumps({"id": job_id, "run_attempt": 1}),
        )
        db.add(job)
        jobs.append(job)

        rec = DailyFailureRecord(
            report_date=report_date,
            source_branch="main",
            workflow_name="Nightly-A3",
            job_name=job_name,
            run_id=run_id,
            job_id=job_id,
            conclusion="failure",
            started_at=started_at,
            completed_at=started_at + timedelta(minutes=20),
            duration_seconds=1200,
            hardware="A3",
            display_name=job_name,
            test_model=job_name,
            processing_status="未处理",
            problem_category="workflow执行问题",
            is_ci_issue=True,
        )
        db.add(rec)
        records.append(rec)

    return run, jobs, records


def test_ci_soft_delete_migration_is_idempotent():
    engine = create_engine("sqlite:///:memory:", future=True)
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE ci_results (id INTEGER PRIMARY KEY, run_id INTEGER)"))
        conn.execute(
            text("CREATE TABLE daily_failure_records (id INTEGER PRIMARY KEY, run_id INTEGER)")
        )
        first = _migrate_sync(conn)
        second = _migrate_sync(conn)

    assert first == {"columns_added": 4, "indexes_added": 2}
    assert second == {"columns_added": 0, "indexes_added": 0}


@pytest.mark.asyncio
async def test_daily_failure_soft_delete_excludes_from_list_report_and_blocks_resurrection():
    _, db = _create_sqlite_session()
    started = datetime(2026, 12, 27, 13, 0, 0)  # 21:00 Beijing
    run, jobs, records = _seed_nightly_run(
        db,
        run_id=9001,
        started_at=started,
        report_date=date(2026, 12, 27),
        failed_jobs=[
            (900101, "single-node (main, Qwen3-A3, qwen3.yaml)"),
            (900102, "single-node (main, DeepSeek-A3, deepseek.yaml)"),
        ],
        passed_jobs=[
            (900103, "single-node (main, Llama-A3, llama.yaml)"),
        ],
    )
    await db.commit()
    target_id = records[0].id
    kept_id = records[1].id

    # Soft-delete the first failure record
    res = await delete_daily_failure_records(
        DailyFailureDeleteRequest(ids=[target_id]),
        db=db,
        current_user=_admin_user("alice"),
    )
    assert res["deleted"] == 1

    # Row remains in DB with deleted_at / deleted_by populated
    raw_row = await db.get(DailyFailureRecord, target_id)
    assert raw_row is not None
    await db.refresh(raw_row)
    assert raw_row.deleted_at is not None
    assert raw_row.deleted_by == "alice"

    # Excluded from paginated list, full list, and visible in recycle bin
    page = await list_daily_failures_paginated(
        db=db,
        start_date=None,
        end_date=None,
        branches=None,
        keyword=None,
        run_id=None,
        hardwares=None,
        model_fos=None,
        owners=None,
        is_ci_issue=None,
        problem_categories=None,
        page=1,
        page_size=30,
    )
    assert [item.id for item in page.items] == [kept_id]
    assert page.total == 1

    grouped = await list_daily_failures(
        db=db,
        start_date=None,
        end_date=None,
        workflow_name=None,
        processing_status=None,
        notes_search=None,
    )
    assert [j.id for day in grouped for j in day.jobs] == [kept_id]

    deleted_page = await list_deleted_daily_failure_records(
        db=db,
        _=_admin_user(),
        keyword=None,
        page=1,
        page_size=20,
    )
    assert deleted_page.total == 1
    assert deleted_page.items[0].id == target_id
    assert deleted_page.items[0].deleted_by == "alice"
    assert deleted_page.items[0].run_deleted is False

    # Excluded from comprehensive report (failures, case_stats, and trends — no CIJob fallback!)
    req = ReportRequest(
        start_utc=datetime(2026, 12, 27, 0, 0, 0),
        end_utc=datetime(2026, 12, 28, 12, 0, 0),
    )
    report = await CIDailyReportBuilder(db).build_report(req)
    assert [f["job_id"] for f in report["failures"]] == [900102]
    assert report["case_stats"]["passed"] == 1
    assert report["case_stats"]["failed"] == 1
    assert sum(day["failure_total"] for day in report["trends"]) == 1

    # Re-syncing the same run must NEVER resurrect the soft-deleted failure record
    sync_res = await sync_run_failure_records(
        db,
        run,
        jobs,
        track_failures=True,
        repository="vllm-project/vllm-ascend",
    )
    await db.commit()
    assert sync_res["inserted"] == 0
    refreshed = await db.get(DailyFailureRecord, target_id)
    assert refreshed is not None and refreshed.deleted_at is not None

    # Restoring brings it back into both the list and comprehensive report
    restore_res = await restore_daily_failure_records(
        DailyFailureRestoreRequest(ids=[target_id]),
        db=db,
        _=_admin_user(),
    )
    assert restore_res["restored"] == 1
    assert restore_res["skipped_deleted_run"] == 0

    report_after = await CIDailyReportBuilder(db).build_report(req)
    assert sorted(f["job_id"] for f in report_after["failures"]) == [900101, 900102]
    assert report_after["case_stats"]["failed"] == 2


@pytest.mark.asyncio
async def test_workflow_soft_delete_cascades_and_restores_without_touching_prior_individual_deletes():
    _, db = _create_sqlite_session()
    started = datetime(2026, 12, 27, 13, 0, 0)
    run, _, records = _seed_nightly_run(
        db,
        run_id=9002,
        started_at=started,
        report_date=date(2026, 12, 27),
        failed_jobs=[
            (900201, "single-node (main, EarlierDeleted-A3, a.yaml)"),
            (900202, "single-node (main, CascadeDeleted-A3, b.yaml)"),
        ],
    )
    await db.commit()
    earlier_id = records[0].id
    cascade_id = records[1].id

    # 1) Individually soft-delete record 1 five minutes earlier
    earlier_row = await db.get(DailyFailureRecord, earlier_id)
    assert earlier_row is not None
    earlier_row.deleted_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=5)
    earlier_row.deleted_by = "bob"
    await db.commit()

    # 2) Soft-delete the parent workflow run -> cascades to remaining active failure record 2
    del_res = await delete_workflow_status_runs(
        WorkflowStatusDeleteRequest(run_ids=[9002]),
        db=db,
        current_user=_admin_user("alice"),
    )
    assert del_res["deleted_runs"] == 1
    assert del_res["deleted_failures"] == 1

    # CIResult and CIJob are preserved in DB (not hard-deleted)
    persisted_run = (await db.execute(select(CIResult).where(CIResult.run_id == 9002))).scalar_one()
    assert persisted_run.deleted_at is not None
    assert persisted_run.deleted_by == "alice"
    persisted_jobs = (await db.execute(select(CIJob).where(CIJob.run_id == 9002))).scalars().all()
    assert len(persisted_jobs) == 2

    # Workflow Status list, Daily Failure list, and Comprehensive Report all exclude run 9002
    wf_page = await list_workflow_status_runs(db=db, _=_admin_user(), page=1, page_size=20)
    assert wf_page.total == 0
    assert wf_page.items == []

    df_page = await list_daily_failures_paginated(
        db=db,
        start_date=None,
        end_date=None,
        branches=None,
        keyword=None,
        run_id=None,
        hardwares=None,
        model_fos=None,
        owners=None,
        is_ci_issue=None,
        problem_categories=None,
        page=1,
        page_size=30,
    )
    assert df_page.total == 0

    req = ReportRequest(
        start_utc=datetime(2026, 12, 27, 0, 0, 0),
        end_utc=datetime(2026, 12, 28, 12, 0, 0),
    )
    report = await CIDailyReportBuilder(db).build_report(req)
    assert report["runs"] == []
    assert report["failures"] == []
    assert report["summary"]["total_runs"] == 0
    assert report["case_stats"]["total"] == 0

    # Deleted workflow appears in Workflow recycle bin
    wf_deleted = await list_deleted_workflow_status_runs(
        db=db,
        _=_admin_user(),
        keyword=None,
        page=1,
        page_size=20,
    )
    assert wf_deleted.total == 1
    assert wf_deleted.items[0].run_id == 9002
    assert wf_deleted.items[0].deleted_by == "alice"

    # Attempting to restore cascade_id while parent run is still deleted is safely skipped
    df_deleted = await list_deleted_daily_failure_records(
        db=db,
        _=_admin_user(),
        keyword=None,
        page=1,
        page_size=20,
    )
    assert df_deleted.total == 2
    assert all(item.run_deleted is True for item in df_deleted.items)

    blocked = await restore_daily_failure_records(
        DailyFailureRestoreRequest(ids=[cascade_id]),
        db=db,
        _=_admin_user(),
    )
    assert blocked["restored"] == 0
    assert blocked["skipped_deleted_run"] == 1

    # 3) Restoring the workflow run restores cascade_id, while keeping earlier_id soft-deleted!
    restored = await restore_workflow_status_runs(
        WorkflowStatusRestoreRequest(run_ids=[9002], restore_failures=True),
        db=db,
        _=_admin_user(),
    )
    assert restored["restored_runs"] == 1
    assert restored["restored_failures"] == 1

    wf_page_after = await list_workflow_status_runs(db=db, _=_admin_user(), page=1, page_size=20)
    assert [item.run_id for item in wf_page_after.items] == [9002]

    df_page_after = await list_daily_failures_paginated(
        db=db,
        start_date=None,
        end_date=None,
        branches=None,
        keyword=None,
        run_id=None,
        hardwares=None,
        model_fos=None,
        owners=None,
        is_ci_issue=None,
        problem_categories=None,
        page=1,
        page_size=30,
    )
    assert [item.id for item in df_page_after.items] == [cascade_id]

    earlier_still_deleted = await db.get(DailyFailureRecord, earlier_id)
    assert earlier_still_deleted is not None and earlier_still_deleted.deleted_at is not None


@pytest.mark.asyncio
async def test_collector_save_ci_result_skips_soft_deleted_run():
    _, db = _create_sqlite_session()
    started = datetime(2026, 12, 27, 13, 0, 0)
    run, _, _ = _seed_nightly_run(
        db,
        run_id=9003,
        started_at=started,
        report_date=date(2026, 12, 27),
        failed_jobs=[],
    )
    run.deleted_at = datetime.now(UTC).replace(tzinfo=None)
    run.deleted_by = "admin"
    await db.commit()

    collector = CICollector(github_client=SimpleNamespace(), db_session=db)
    saved = await collector._save_ci_result(
        {
            "id": 9003,
            "run_number": 3,
            "status": "completed",
            "conclusion": "failure",
            "head_branch": "main",
            "event": "schedule",
            "created_at": "2026-12-27T13:00:00Z",
            "updated_at": "2026-12-27T13:30:00Z",
        },
        workflow_file="schedule_nightly_test_a3.yaml",
        hardware="A3",
    )
    assert saved is False
    persisted = (await db.execute(select(CIResult).where(CIResult.run_id == 9003))).scalar_one()
    assert persisted.deleted_at is not None
    assert persisted.conclusion == "success"  # unchanged!
