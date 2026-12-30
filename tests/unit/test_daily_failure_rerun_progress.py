"""Unit tests for preserving DailyFailureRecord and filling '重跑成功' in notes on rerun success."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from infrastructure.persistence.models import (
    CIJob,
    CIResult,
    DailyFailureRecord,
    ModelFoMapping,
    NightlyTestCase,
)
from reporting.ci_daily_report_builder import CIDailyReportBuilder, ReportRequest
from services.ci_run_sync import (
    CANCELLED_JOB_CATEGORY,
    CANCELLED_JOB_NOTE,
    RERUN_SUCCESS_NOTE,
    mark_rerun_succeeded_note,
    sync_run_failure_records,
)


class _AsyncSessionAdapter:
    """Thin async wrapper over an in-memory sync SQLAlchemy Session for unit tests."""

    def __init__(self, session: Session):
        self._session = session

    async def execute(self, stmt, *args, **kwargs):
        return self._session.execute(stmt, *args, **kwargs)

    def add(self, obj) -> None:
        self._session.add(obj)

    def add_all(self, objs) -> None:
        self._session.add_all(objs)

    async def delete(self, obj) -> None:
        self._session.delete(obj)

    async def flush(self) -> None:
        self._session.flush()

    async def commit(self) -> None:
        self._session.commit()

    async def close(self) -> None:
        self._session.close()


def _create_sqlite_session():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        ModelFoMapping.__table__.create(conn, checkfirst=True)
        NightlyTestCase.__table__.create(conn, checkfirst=True)
        DailyFailureRecord.__table__.create(conn, checkfirst=True)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    return engine, _AsyncSessionAdapter(factory())


def test_mark_rerun_succeeded_note_idempotent_and_preserves_manual_notes() -> None:
    assert mark_rerun_succeeded_note(None) == RERUN_SUCCESS_NOTE
    assert mark_rerun_succeeded_note("") == RERUN_SUCCESS_NOTE
    assert mark_rerun_succeeded_note("   ") == RERUN_SUCCESS_NOTE
    assert mark_rerun_succeeded_note(CANCELLED_JOB_NOTE) == RERUN_SUCCESS_NOTE
    assert mark_rerun_succeeded_note(f"  {CANCELLED_JOB_NOTE}  ") == RERUN_SUCCESS_NOTE
    assert mark_rerun_succeeded_note("重跑成功") == "重跑成功"
    assert mark_rerun_succeeded_note("环境偶现，正在重跑") == "环境偶现，正在重跑；重跑成功"
    assert mark_rerun_succeeded_note("环境偶现，重跑成功") == "环境偶现，重跑成功"
    assert mark_rerun_succeeded_note("环境偶现，正在重跑；重跑成功") == "环境偶现，正在重跑；重跑成功"


@pytest.mark.asyncio
async def test_sync_whole_run_rerun_success_fills_notes_instead_of_deleting() -> None:
    engine, db = _create_sqlite_session()
    try:
        # 2026-12-22 10:00 Beijing == 2026-12-22 02:00 UTC
        attempt1_ts = datetime(2026, 12, 22, 2, 0, 0)
        run_attempt1 = CIResult(
            workflow_name="Nightly-A3",
            run_id=50850048429,
            run_number=101,
            status="completed",
            conclusion="failure",
            event="schedule",
            branch="main",
            hardware="A3",
            started_at=attempt1_ts,
            completed_at=attempt1_ts,
            data=json.dumps({"run_attempt": 1, "updated_at": "2026-12-22T02:00:00Z"}),
        )
        job_a_fail = CIJob(
            job_id=1001,
            run_id=50850048429,
            workflow_name="Nightly-A3",
            job_name="single-node (main, Qwen3-A3.yaml) / Qwen3-A3",
            status="completed",
            conclusion="failure",
            started_at=attempt1_ts,
            completed_at=attempt1_ts,
            duration_seconds=120,
            hardware="A3",
            data=json.dumps({"run_attempt": 1, "head_branch": "main"}),
        )
        job_b_fail = CIJob(
            job_id=1002,
            run_id=50850048429,
            workflow_name="Nightly-A3",
            job_name="single-node (main, DeepSeek-A3.yaml) / DeepSeek-A3",
            status="completed",
            conclusion="failure",
            started_at=attempt1_ts,
            completed_at=attempt1_ts,
            duration_seconds=150,
            hardware="A3",
            data=json.dumps({"run_attempt": 1, "head_branch": "main"}),
        )

        res1 = await sync_run_failure_records(
            db,  # type: ignore[arg-type]
            run_attempt1,
            [job_a_fail, job_b_fail],
            track_failures=True,
            repository="vllm-project/vllm-ascend",
        )
        await db.commit()
        assert res1 == {"inserted": 2, "updated": 0, "deleted": 0}

        # Annotate job_b manually before rerun finishes
        rows = (
            await db.execute(
                select(DailyFailureRecord).order_by(DailyFailureRecord.job_id.asc())
            )
        ).scalars().all()
        assert len(rows) == 2
        rows[1].notes = "环境抖动已触发重跑"
        rows[1].problem_category = "环境问题"
        await db.commit()

        # Attempt 2 succeeds on the next day (2026-12-23 Beijing)
        attempt2_ts = datetime(2026, 12, 23, 3, 0, 0)
        run_attempt2 = CIResult(
            workflow_name="Nightly-A3",
            run_id=50850048429,
            run_number=101,
            status="completed",
            conclusion="success",
            event="schedule",
            branch="main",
            hardware="A3",
            started_at=attempt1_ts,
            completed_at=attempt2_ts,
            data=json.dumps({"run_attempt": 2, "updated_at": "2026-12-23T03:00:00Z"}),
        )
        res2 = await sync_run_failure_records(
            db,  # type: ignore[arg-type]
            run_attempt2,
            [job_a_fail, job_b_fail],
            track_failures=True,
            repository="vllm-project/vllm-ascend",
        )
        await db.commit()
        assert res2 == {"inserted": 0, "updated": 2, "deleted": 0}

        rows_after = (
            await db.execute(
                select(DailyFailureRecord).order_by(DailyFailureRecord.job_id.asc())
            )
        ).scalars().all()
        assert len(rows_after) == 2
        assert rows_after[0].notes == "重跑成功"
        assert rows_after[0].report_date == date(2026, 12, 22)
        assert rows_after[1].notes == "环境抖动已触发重跑；重跑成功"
        assert rows_after[1].problem_category == "环境问题"
        assert rows_after[1].report_date == date(2026, 12, 22)

        # Idempotent on repeated sync
        res3 = await sync_run_failure_records(
            db,  # type: ignore[arg-type]
            run_attempt2,
            [job_a_fail, job_b_fail],
            track_failures=True,
            repository="vllm-project/vllm-ascend",
        )
        assert res3 == {"inserted": 0, "updated": 0, "deleted": 0}
        assert rows_after[0].notes == "重跑成功"
        assert rows_after[1].notes == "环境抖动已触发重跑；重跑成功"
    finally:
        await db.close()
        engine.dispose()


@pytest.mark.asyncio
async def test_sync_partial_job_rerun_success_marks_only_succeeded_job_and_locks_date() -> None:
    engine, db = _create_sqlite_session()
    try:
        day1_ts = datetime(2026, 12, 22, 14, 0, 0)  # 2026-12-22 22:00 Beijing
        run_a1 = CIResult(
            workflow_name="Nightly-A3",
            run_id=600001,
            run_number=1,
            status="completed",
            conclusion="failure",
            event="schedule",
            branch="main",
            hardware="A3",
            started_at=day1_ts,
            completed_at=day1_ts,
            data=json.dumps({"run_attempt": 1, "updated_at": "2026-12-22T14:00:00Z"}),
        )
        job_a_1 = CIJob(
            job_id=2001,
            run_id=600001,
            workflow_name="Nightly-A3",
            job_name="single-node (main, ModelA.yaml) / ModelA",
            status="completed",
            conclusion="failure",
            started_at=day1_ts,
            completed_at=day1_ts,
            hardware="A3",
            data=json.dumps({"run_attempt": 1, "head_branch": "main"}),
        )
        job_b_1 = CIJob(
            job_id=2002,
            run_id=600001,
            workflow_name="Nightly-A3",
            job_name="single-node (main, ModelB.yaml) / ModelB",
            status="completed",
            conclusion="failure",
            started_at=day1_ts,
            completed_at=day1_ts,
            hardware="A3",
            data=json.dumps({"run_attempt": 1, "head_branch": "main"}),
        )
        await sync_run_failure_records(
            db,  # type: ignore[arg-type]
            run_a1,
            [job_a_1, job_b_1],
            track_failures=True,
            repository="vllm-project/vllm-ascend",
        )
        await db.commit()

        # Attempt 2 crosses midnight (2026-12-23 01:00 Beijing): ModelA succeeds, ModelB fails again
        day2_ts = datetime(2026, 12, 22, 17, 0, 0)
        run_a2 = CIResult(
            workflow_name="Nightly-A3",
            run_id=600001,
            run_number=1,
            status="completed",
            conclusion="failure",
            event="schedule",
            branch="main",
            hardware="A3",
            started_at=day1_ts,
            completed_at=day2_ts,
            data=json.dumps({"run_attempt": 2, "updated_at": "2026-12-22T17:00:00Z"}),
        )
        job_a_2 = CIJob(
            job_id=2003,
            run_id=600001,
            workflow_name="Nightly-A3",
            job_name="single-node (main, ModelA.yaml) / ModelA",
            status="completed",
            conclusion="success",
            started_at=day2_ts,
            completed_at=day2_ts,
            hardware="A3",
            data=json.dumps({"run_attempt": 2, "head_branch": "main"}),
        )
        job_b_2 = CIJob(
            job_id=2004,
            run_id=600001,
            workflow_name="Nightly-A3",
            job_name="single-node (main, ModelB.yaml) / ModelB",
            status="completed",
            conclusion="failure",
            started_at=day2_ts,
            completed_at=day2_ts,
            hardware="A3",
            data=json.dumps({"run_attempt": 2, "head_branch": "main"}),
        )
        res2 = await sync_run_failure_records(
            db,  # type: ignore[arg-type]
            run_a2,
            [job_a_1, job_b_1, job_a_2, job_b_2],
            track_failures=True,
            repository="vllm-project/vllm-ascend",
        )
        await db.commit()
        assert res2["deleted"] == 0
        assert res2["updated"] == 1  # only ModelA succeeded note update; ModelB keeps Attempt 1 baseline

        by_name = {
            r.job_name: r
            for r in (await db.execute(select(DailyFailureRecord))).scalars().all()
        }
        assert len(by_name) == 2
        row_a = by_name["single-node (main, ModelA.yaml) / ModelA"]
        row_b = by_name["single-node (main, ModelB.yaml) / ModelB"]
        assert row_a.notes == "重跑成功"
        assert row_a.report_date == date(2026, 12, 22)
        assert row_b.notes is None
        assert row_b.job_id == 2002
        assert row_b.report_date == date(2026, 12, 22)
    finally:
        await db.close()
        engine.dispose()


@pytest.mark.asyncio
async def test_sync_multi_attempt_partial_rerun_marks_earlier_attempt_succeeded_job() -> None:
    engine, db = _create_sqlite_session()
    try:
        t1 = datetime(2026, 12, 22, 2, 0, 0)
        t2 = datetime(2026, 12, 22, 4, 0, 0)
        t3 = datetime(2026, 12, 22, 6, 0, 0)
        run_a1 = CIResult(
            workflow_name="Nightly-A3",
            run_id=600002,
            run_number=2,
            status="completed",
            conclusion="failure",
            event="schedule",
            branch="main",
            hardware="A3",
            started_at=t1,
            completed_at=t1,
            data=json.dumps({"run_attempt": 1}),
        )
        job_a_1 = CIJob(
            job_id=3001,
            run_id=600002,
            workflow_name="Nightly-A3",
            job_name="single-node (main, CaseA.yaml) / CaseA",
            status="completed",
            conclusion="failure",
            started_at=t1,
            completed_at=t1,
            hardware="A3",
            data=json.dumps({"run_attempt": 1, "head_branch": "main"}),
        )
        job_b_1 = CIJob(
            job_id=3002,
            run_id=600002,
            workflow_name="Nightly-A3",
            job_name="single-node (main, CaseB.yaml) / CaseB",
            status="completed",
            conclusion="failure",
            started_at=t1,
            completed_at=t1,
            hardware="A3",
            data=json.dumps({"run_attempt": 1, "head_branch": "main"}),
        )
        await sync_run_failure_records(
            db,  # type: ignore[arg-type]
            run_a1,
            [job_a_1, job_b_1],
            track_failures=True,
            repository="vllm-project/vllm-ascend",
        )
        await db.commit()

        # Polling jumped straight to attempt 3: CaseA succeeded in attempt 2, CaseB failed again in attempt 3
        run_a3 = CIResult(
            workflow_name="Nightly-A3",
            run_id=600002,
            run_number=2,
            status="completed",
            conclusion="failure",
            event="schedule",
            branch="main",
            hardware="A3",
            started_at=t1,
            completed_at=t3,
            data=json.dumps({"run_attempt": 3}),
        )
        job_a_2 = CIJob(
            job_id=3003,
            run_id=600002,
            workflow_name="Nightly-A3",
            job_name="single-node (main, CaseA.yaml) / CaseA",
            status="completed",
            conclusion="success",
            started_at=t2,
            completed_at=t2,
            hardware="A3",
            data=json.dumps({"run_attempt": 2, "head_branch": "main"}),
        )
        job_b_3 = CIJob(
            job_id=3004,
            run_id=600002,
            workflow_name="Nightly-A3",
            job_name="single-node (main, CaseB.yaml) / CaseB",
            status="completed",
            conclusion="failure",
            started_at=t3,
            completed_at=t3,
            hardware="A3",
            data=json.dumps({"run_attempt": 3, "head_branch": "main"}),
        )
        await sync_run_failure_records(
            db,  # type: ignore[arg-type]
            run_a3,
            [job_a_1, job_b_1, job_a_2, job_b_3],
            track_failures=True,
            repository="vllm-project/vllm-ascend",
        )
        await db.commit()

        by_name = {
            r.job_name: r
            for r in (await db.execute(select(DailyFailureRecord))).scalars().all()
        }
        assert by_name["single-node (main, CaseA.yaml) / CaseA"].notes == "重跑成功"
        assert by_name["single-node (main, CaseB.yaml) / CaseB"].notes is None
    finally:
        await db.close()
        engine.dispose()


@pytest.mark.asyncio
async def test_daily_report_builder_keeps_same_run_rerun_succeeded_failure(monkeypatch) -> None:
    builder = CIDailyReportBuilder(SimpleNamespace())  # type: ignore[arg-type]

    async def _fake_live_fo():
        return {}, {}, set()

    async def _fake_master(_yamls, _models):
        return {}

    monkeypatch.setattr(builder, "_load_live_fo_lookup", _fake_live_fo)
    monkeypatch.setattr(builder, "_query_model_fo_master", _fake_master)

    t1 = datetime(2026, 12, 22, 2, 0, 0, tzinfo=UTC)
    t2 = datetime(2026, 12, 22, 4, 0, 0, tzinfo=UTC)
    rec = DailyFailureRecord(
        id=1,
        report_date=date(2026, 12, 22),
        source_branch="main",
        workflow_name="Nightly-A3",
        job_name="single-node (main, Qwen3-A3.yaml) / Qwen3-A3",
        run_id=700001,
        job_id=4001,
        conclusion="failure",
        started_at=t1.replace(tzinfo=None),
        completed_at=t1.replace(tzinfo=None),
        hardware="A3",
        display_name="Qwen3-A3",
        test_model="Qwen3-A3.yaml",
        notes="重跑成功",
        processing_status="未处理",
    )
    run = CIResult(
        workflow_name="Nightly-A3",
        run_id=700001,
        branch="main",
        hardware="A3",
        status="completed",
        conclusion="success",
        started_at=t1.replace(tzinfo=None),
        completed_at=t2.replace(tzinfo=None),
    )
    rerun_ok_job = CIJob(
        job_id=4002,
        run_id=700001,
        workflow_name="Nightly-A3",
        job_name="single-node (main, Qwen3-A3.yaml) / Qwen3-A3",
        status="completed",
        conclusion="success",
        started_at=t2.replace(tzinfo=None),
        completed_at=t2.replace(tzinfo=None),
        hardware="A3",
    )
    req = ReportRequest(
        start_utc=datetime(2026, 12, 21, 16, 0, 0),
        end_utc=datetime(2026, 12, 22, 16, 0, 0),
    )
    items = await builder._build_failures(
        [rec],
        [run],
        [rerun_ok_job],
        {},
        {},
        req,
        rerun_map={("Nightly-A3", rec.job_name, "main"): [rerun_ok_job]},
    )
    assert len(items) == 1
    assert items[0]["run_id"] == 700001
    assert items[0]["notes"] == "重跑成功"
    assert items[0]["recovered_by_run_id"] == 700001


@pytest.mark.asyncio
async def test_sync_cancelled_job_auto_marks_ci_issue_category_and_transitions_on_rerun() -> None:
    engine, db = _create_sqlite_session()
    try:
        t1 = datetime(2026, 12, 22, 2, 0, 0)
        run_a1 = CIResult(
            workflow_name="Nightly-A3",
            run_id=800001,
            run_number=10,
            status="completed",
            conclusion="cancelled",
            event="schedule",
            branch="main",
            hardware="A3",
            started_at=t1,
            completed_at=t1,
            data=json.dumps({"run_attempt": 1, "updated_at": "2026-12-22T02:00:00Z"}),
        )
        job_ok_after_rerun = CIJob(
            job_id=8101,
            run_id=800001,
            workflow_name="Nightly-A3",
            job_name="single-node (main, ModelCancelPass.yaml) / ModelCancelPass",
            status="completed",
            conclusion="cancelled",
            started_at=t1,
            completed_at=t1,
            hardware="A3",
            data=json.dumps({"run_attempt": 1, "head_branch": "main"}),
        )
        job_fail_after_rerun = CIJob(
            job_id=8102,
            run_id=800001,
            workflow_name="Nightly-A3",
            job_name="single-node (main, ModelCancelFail.yaml) / ModelCancelFail",
            status="completed",
            conclusion="cancelled",
            started_at=t1,
            completed_at=t1,
            hardware="A3",
            data=json.dumps({"run_attempt": 1, "head_branch": "main"}),
        )
        job_manual_edited = CIJob(
            job_id=8103,
            run_id=800001,
            workflow_name="Nightly-A3",
            job_name="single-node (main, ModelCancelManual.yaml) / ModelCancelManual",
            status="completed",
            conclusion="cancelled",
            started_at=t1,
            completed_at=t1,
            hardware="A3",
            data=json.dumps({"run_attempt": 1, "head_branch": "main"}),
        )

        res1 = await sync_run_failure_records(
            db,  # type: ignore[arg-type]
            run_a1,
            [job_ok_after_rerun, job_fail_after_rerun, job_manual_edited],
            track_failures=True,
            repository="vllm-project/vllm-ascend",
        )
        await db.commit()
        assert res1 == {"inserted": 3, "updated": 0, "deleted": 0}

        rows = {
            r.job_name: r
            for r in (await db.execute(select(DailyFailureRecord))).scalars().all()
        }
        for rec in rows.values():
            assert rec.conclusion == "cancelled"
            assert rec.is_ci_issue is True
            assert rec.problem_category == CANCELLED_JOB_CATEGORY
            assert rec.notes == CANCELLED_JOB_NOTE

        # Simulate manual override on the third job before Attempt 2
        manual_row = rows[job_manual_edited.job_name]
        manual_row.is_ci_issue = False
        manual_row.problem_category = "环境问题"
        manual_row.notes = "人工备注：节点异常"
        manual_row.updated_by = "admin"
        await db.commit()

        # Attempt 2: job 1 succeeds, job 2 fails for real, job 3 fails for real
        t2 = datetime(2026, 12, 22, 5, 0, 0)
        run_a2 = CIResult(
            workflow_name="Nightly-A3",
            run_id=800001,
            run_number=10,
            status="completed",
            conclusion="failure",
            event="schedule",
            branch="main",
            hardware="A3",
            started_at=t1,
            completed_at=t2,
            data=json.dumps({"run_attempt": 2, "updated_at": "2026-12-22T05:00:00Z"}),
        )
        job1_a2 = CIJob(
            job_id=8201,
            run_id=800001,
            workflow_name="Nightly-A3",
            job_name=job_ok_after_rerun.job_name,
            status="completed",
            conclusion="success",
            started_at=t2,
            completed_at=t2,
            hardware="A3",
            data=json.dumps({"run_attempt": 2, "head_branch": "main"}),
        )
        job2_a2 = CIJob(
            job_id=8202,
            run_id=800001,
            workflow_name="Nightly-A3",
            job_name=job_fail_after_rerun.job_name,
            status="completed",
            conclusion="failure",
            started_at=t2,
            completed_at=t2,
            hardware="A3",
            data=json.dumps({"run_attempt": 2, "head_branch": "main"}),
        )
        job3_a2 = CIJob(
            job_id=8203,
            run_id=800001,
            workflow_name="Nightly-A3",
            job_name=job_manual_edited.job_name,
            status="completed",
            conclusion="failure",
            started_at=t2,
            completed_at=t2,
            hardware="A3",
            data=json.dumps({"run_attempt": 2, "head_branch": "main"}),
        )

        await sync_run_failure_records(
            db,  # type: ignore[arg-type]
            run_a2,
            [job_ok_after_rerun, job_fail_after_rerun, job_manual_edited, job1_a2, job2_a2, job3_a2],
            track_failures=True,
            repository="vllm-project/vllm-ascend",
        )
        await db.commit()

        rows_after = {
            r.job_name: r
            for r in (await db.execute(select(DailyFailureRecord))).scalars().all()
        }
        # Job 1: cancelled -> rerun succeeded => progress cleanly becomes '重跑成功', keeps CI flag + category
        r1 = rows_after[job_ok_after_rerun.job_name]
        assert r1.notes == RERUN_SUCCESS_NOTE
        assert r1.is_ci_issue is True
        assert r1.problem_category == CANCELLED_JOB_CATEGORY

        # Job 2: cancelled (Attempt 1 baseline) -> rerun failure => Attempt 1 baseline preserved (only success overwrites)
        r2 = rows_after[job_fail_after_rerun.job_name]
        assert r2.job_id == 8102
        assert r2.conclusion == "cancelled"
        assert r2.is_ci_issue is True
        assert r2.problem_category == CANCELLED_JOB_CATEGORY
        assert r2.notes == CANCELLED_JOB_NOTE

        # Job 3: cancelled (Attempt 1 baseline, manually edited) -> rerun failure => baseline & human fields preserved
        r3 = rows_after[job_manual_edited.job_name]
        assert r3.job_id == 8103
        assert r3.conclusion == "cancelled"
        assert r3.is_ci_issue is False
        assert r3.problem_category == "环境问题"
        assert r3.notes == "人工备注：节点异常"

        # Attempt 3: entire run succeeds => manual note appends '；重跑成功', job 1 stays '重跑成功'
        t3 = datetime(2026, 12, 22, 7, 0, 0)
        run_a3 = CIResult(
            workflow_name="Nightly-A3",
            run_id=800001,
            run_number=10,
            status="completed",
            conclusion="success",
            event="schedule",
            branch="main",
            hardware="A3",
            started_at=t1,
            completed_at=t3,
            data=json.dumps({"run_attempt": 3, "updated_at": "2026-12-22T07:00:00Z"}),
        )
        await sync_run_failure_records(
            db,  # type: ignore[arg-type]
            run_a3,
            [],
            track_failures=True,
            repository="vllm-project/vllm-ascend",
        )
        await db.commit()
        rows_final = {
            r.job_name: r
            for r in (await db.execute(select(DailyFailureRecord))).scalars().all()
        }
        assert rows_final[job_ok_after_rerun.job_name].notes == RERUN_SUCCESS_NOTE
        assert rows_final[job_fail_after_rerun.job_name].notes == RERUN_SUCCESS_NOTE
        assert rows_final[job_manual_edited.job_name].notes == "人工备注：节点异常；重跑成功"
    finally:
        await db.close()
        engine.dispose()


@pytest.mark.asyncio
async def test_failure_analysis_sync_does_not_overwrite_cancelled_record() -> None:
    from failure_analysis.failure_analysis import FailureAnalysisService

    engine, db = _create_sqlite_session()
    try:
        rec = DailyFailureRecord(
            report_date=date(2026, 12, 22),
            source_branch="main",
            workflow_name="Nightly-A3",
            job_name="single-node (main, Qwen3-A3.yaml) / Qwen3-A3",
            run_id=800002,
            job_id=8301,
            conclusion="cancelled",
            is_ci_issue=True,
            problem_category=CANCELLED_JOB_CATEGORY,
            notes=CANCELLED_JOB_NOTE,
        )
        db.add(rec)
        await db.commit()

        changed = await FailureAnalysisService._sync_problem_category_to_daily_failure(
            db,  # type: ignore[arg-type]
            job_id=8301,
            run_id=800002,
            workflow_name="Nightly-A3",
            job_name=rec.job_name,
            problem_category="未能分类",
            is_ci_issue=False,
        )
        assert changed == 0
        assert rec.is_ci_issue is True
        assert rec.problem_category == CANCELLED_JOB_CATEGORY
        assert rec.notes == CANCELLED_JOB_NOTE
    finally:
        await db.close()
        engine.dispose()


@pytest.mark.asyncio
async def test_daily_report_builder_fallback_cancelled_job_sets_ci_defaults(monkeypatch) -> None:
    builder = CIDailyReportBuilder(SimpleNamespace())  # type: ignore[arg-type]

    async def _fake_live_fo():
        return {}, {}, set()

    async def _fake_master(_yamls, _models):
        return {}

    monkeypatch.setattr(builder, "_load_live_fo_lookup", _fake_live_fo)
    monkeypatch.setattr(builder, "_query_model_fo_master", _fake_master)

    t1 = datetime(2026, 12, 22, 2, 0, 0)
    run = CIResult(
        workflow_name="Nightly-A3",
        run_id=800003,
        branch="main",
        hardware="A3",
        status="completed",
        conclusion="cancelled",
        event="schedule",
        started_at=t1,
        completed_at=t1,
        data=json.dumps({"run_attempt": 1}),
    )
    cancelled_job = CIJob(
        job_id=8401,
        run_id=800003,
        workflow_name="Nightly-A3",
        job_name="single-node (main, Qwen3-A3.yaml) / Qwen3-A3",
        status="completed",
        conclusion="cancelled",
        started_at=t1,
        completed_at=t1,
        hardware="A3",
        data=json.dumps({"run_attempt": 1}),
    )
    req = ReportRequest(
        start_utc=datetime(2026, 12, 21, 16, 0, 0),
        end_utc=datetime(2026, 12, 22, 16, 0, 0),
    )
    items = await builder._build_failures(
        [],
        [run],
        [cancelled_job],
        {},
        {},
        req,
    )
    assert len(items) == 1
    assert items[0]["is_ci_issue"] == "yes"
    assert items[0]["problem_category"] == CANCELLED_JOB_CATEGORY
    assert items[0]["problem_categories"] == [CANCELLED_JOB_CATEGORY]
    assert items[0]["notes"] == CANCELLED_JOB_NOTE


@pytest.mark.asyncio
async def test_attempt1_baseline_protects_failures_and_successes_in_sync_and_nightly_materialize() -> None:
    from collector.nightly_data import NightlyDataCollector
    from infrastructure.persistence.models import ProjectDashboardConfig

    engine, db = _create_sqlite_session()
    with engine.begin() as conn:
        CIResult.__table__.create(conn, checkfirst=True)
        CIJob.__table__.create(conn, checkfirst=True)
        ProjectDashboardConfig.__table__.create(conn, checkfirst=True)
    try:
        t1 = datetime(2026, 12, 29, 1, 18, 0)
        t2 = datetime(2026, 12, 29, 6, 2, 0)
        job_name_pass = "single-node (releases-v0.34.0, DeepSeek-Pass.yaml) / DeepSeek-Pass"
        job_name_fail = "single-node (releases-v0.34.0, qwen3.6-27B-w8a8c8-A5.yaml) / qwen3.6-27B-w8a8c8-A5"
        job_name_cancel = "single-node (releases-v0.34.0, GLM-5.3.yaml) / GLM-5.3"
        job_name_recover = "single-node (releases-v0.34.0, Step3.yaml) / Step3"

        for name in ("DeepSeek-Pass", "qwen3.6-27B-w8a8c8-A5", "GLM-5.3", "Step3"):
            db.add(
                NightlyTestCase(
                    source_branch="releases/v0.34.0",
                    hardware="A5",
                    section="single_node",
                    node_size=1,
                    job_name=name,
                    test_model=f"{name}.yaml",
                )
            )
        run1 = CIResult(
            workflow_name="Nightly-A5",
            run_id=52374269817,
            branch="releases/v0.34.0",
            hardware="A5",
            status="completed",
            conclusion="failure",
            event="schedule",
            started_at=t1,
            completed_at=t1,
            data=json.dumps({"run_attempt": 1, "head_branch": "releases/v0.34.0"}),
        )
        job1_pass = CIJob(
            job_id=162165936000,
            run_id=52374269817,
            workflow_name="Nightly-A5",
            job_name=job_name_pass,
            status="completed",
            conclusion="success",
            started_at=t1,
            completed_at=t1,
            duration_seconds=500,
            hardware="A5",
            data=json.dumps({"run_attempt": 1, "head_branch": "releases/v0.34.0"}),
        )
        job1_fail = CIJob(
            job_id=162165936294,
            run_id=52374269817,
            workflow_name="Nightly-A5",
            job_name=job_name_fail,
            status="completed",
            conclusion="failure",
            started_at=t1,
            completed_at=t1,
            duration_seconds=801,
            hardware="A5",
            data=json.dumps({"run_attempt": 1, "head_branch": "releases/v0.34.0"}),
        )
        job1_cancel = CIJob(
            job_id=161999030760,
            run_id=52374269817,
            workflow_name="Nightly-A5",
            job_name=job_name_cancel,
            status="completed",
            conclusion="cancelled",
            started_at=t1,
            completed_at=t1,
            duration_seconds=21721,
            hardware="A5",
            data=json.dumps({"run_attempt": 1, "head_branch": "releases/v0.34.0"}),
        )
        job1_recover = CIJob(
            job_id=162165936300,
            run_id=52374269817,
            workflow_name="Nightly-A5",
            job_name=job_name_recover,
            status="completed",
            conclusion="failure",
            started_at=t1,
            completed_at=t1,
            duration_seconds=700,
            hardware="A5",
            data=json.dumps({"run_attempt": 1, "head_branch": "releases/v0.34.0"}),
        )
        db.add_all([run1, job1_pass, job1_fail, job1_cancel, job1_recover])
        await db.commit()

        await sync_run_failure_records(
            db,  # type: ignore[arg-type]
            run1,
            [job1_pass, job1_fail, job1_cancel, job1_recover],
            track_failures=True,
            repository="vllm-project/vllm-ascend",
            track_branch="releases/v0.34.0",
        )
        await db.commit()

        # Attempt 2: Step3 succeeds; DeepSeek-Pass/qwen3.6/GLM-5.3 are manually cancelled.
        run1.conclusion = "cancelled"
        run1.completed_at = t2
        run1.data = json.dumps({"run_attempt": 2, "head_branch": "releases/v0.34.0"})
        job2_pass_cancelled = CIJob(
            job_id=162289747500,
            run_id=52374269817,
            workflow_name="Nightly-A5",
            job_name=job_name_pass,
            status="completed",
            conclusion="cancelled",
            started_at=t2,
            completed_at=t2,
            duration_seconds=60,
            hardware="A5",
            data=json.dumps({"run_attempt": 2, "head_branch": "releases/v0.34.0"}),
        )
        job2_fail_cancelled = CIJob(
            job_id=162289747587,
            run_id=52374269817,
            workflow_name="Nightly-A5",
            job_name=job_name_fail,
            status="completed",
            conclusion="cancelled",
            started_at=t2,
            completed_at=t2,
            duration_seconds=110,
            hardware="A5",
            data=json.dumps({"run_attempt": 2, "head_branch": "releases/v0.34.0"}),
        )
        job2_cancel_cancelled = CIJob(
            job_id=162289724711,
            run_id=52374269817,
            workflow_name="Nightly-A5",
            job_name=job_name_cancel,
            status="completed",
            conclusion="cancelled",
            started_at=t2,
            completed_at=t2,
            duration_seconds=90,
            hardware="A5",
            data=json.dumps({"run_attempt": 2, "head_branch": "releases/v0.34.0"}),
        )
        job2_recover_pass = CIJob(
            job_id=162289747999,
            run_id=52374269817,
            workflow_name="Nightly-A5",
            job_name=job_name_recover,
            status="completed",
            conclusion="success",
            started_at=t2,
            completed_at=t2,
            duration_seconds=500,
            hardware="A5",
            data=json.dumps({"run_attempt": 2, "head_branch": "releases/v0.34.0"}),
        )
        db.add_all([job2_pass_cancelled, job2_fail_cancelled, job2_cancel_cancelled, job2_recover_pass])
        await db.commit()

        await sync_run_failure_records(
            db,  # type: ignore[arg-type]
            run1,
            [
                job1_pass,
                job1_fail,
                job1_cancel,
                job1_recover,
                job2_pass_cancelled,
                job2_fail_cancelled,
                job2_cancel_cancelled,
                job2_recover_pass,
            ],
            track_failures=True,
            repository="vllm-project/vllm-ascend",
            track_branch="releases/v0.34.0",
        )
        await db.commit()

        # Also verify periodic NightlyDataCollector.populate_daily_failure_records respects Attempt-1 baseline.
        await NightlyDataCollector(db).populate_daily_failure_records()  # type: ignore[arg-type]

        by_name = {
            r.job_name: r
            for r in (await db.execute(select(DailyFailureRecord))).scalars().all()
        }
        # Baseline-passing job must NEVER be inserted into DailyFailureRecord due to Attempt 2 cancel
        assert job_name_pass not in by_name

        # Baseline failure stays intact (no cancel overwrite)
        fail_row = by_name[job_name_fail]
        assert fail_row.job_id == 162165936294
        assert fail_row.conclusion == "failure"
        assert fail_row.notes is None
        assert fail_row.problem_category is None
        assert fail_row.is_ci_issue is None
        assert fail_row.github_job_url.endswith("/job/162165936294")

        # Baseline 6h-timeout cancelled row keeps Attempt 1 job_id
        cancel_row = by_name[job_name_cancel]
        assert cancel_row.job_id == 161999030760
        assert cancel_row.conclusion == "cancelled"
        assert cancel_row.notes == CANCELLED_JOB_NOTE

        # Recovered job marks '重跑成功' while preserving Attempt 1 failure job_id
        recover_row = by_name[job_name_recover]
        assert recover_row.job_id == 162165936300
        assert recover_row.notes == RERUN_SUCCESS_NOTE
    finally:
        await db.close()
        engine.dispose()


@pytest.mark.asyncio
async def test_daily_report_builder_uses_attempt1_baseline_and_dedups_by_job_name(monkeypatch) -> None:
    builder = CIDailyReportBuilder(SimpleNamespace())  # type: ignore[arg-type]

    async def _fake_live_fo():
        return {}, {}, set()

    async def _fake_master(_yamls, _models):
        return {}

    monkeypatch.setattr(builder, "_load_live_fo_lookup", _fake_live_fo)
    monkeypatch.setattr(builder, "_query_model_fo_master", _fake_master)

    t1 = datetime(2026, 12, 29, 1, 0, 0)
    t2 = datetime(2026, 12, 29, 5, 0, 0)
    run = CIResult(
        workflow_name="Nightly-A5",
        run_id=920001,
        branch="releases/v0.34.0",
        hardware="A5",
        status="completed",
        conclusion="cancelled",
        event="schedule",
        started_at=t1,
        completed_at=t2,
        data=json.dumps({"run_attempt": 2}),
    )
    pass_a1 = CIJob(
        job_id=921001,
        run_id=920001,
        workflow_name="Nightly-A5",
        job_name="single-node (releases-v0.34.0, PassA.yaml) / PassA",
        status="completed",
        conclusion="success",
        started_at=t1,
        completed_at=t1,
        hardware="A5",
        data=json.dumps({"run_attempt": 1}),
    )
    pass_a2_cancel = CIJob(
        job_id=922001,
        run_id=920001,
        workflow_name="Nightly-A5",
        job_name=pass_a1.job_name,
        status="completed",
        conclusion="cancelled",
        started_at=t2,
        completed_at=t2,
        hardware="A5",
        data=json.dumps({"run_attempt": 2}),
    )
    fail_a1 = CIJob(
        job_id=921002,
        run_id=920001,
        workflow_name="Nightly-A5",
        job_name="single-node (releases-v0.34.0, FailB.yaml) / FailB",
        status="completed",
        conclusion="failure",
        started_at=t1,
        completed_at=t1,
        hardware="A5",
        data=json.dumps({"run_attempt": 1}),
    )
    fail_a2_cancel = CIJob(
        job_id=922002,
        run_id=920001,
        workflow_name="Nightly-A5",
        job_name=fail_a1.job_name,
        status="completed",
        conclusion="cancelled",
        started_at=t2,
        completed_at=t2,
        hardware="A5",
        data=json.dumps({"run_attempt": 2}),
    )
    rec = DailyFailureRecord(
        id=9901,
        report_date=date(2026, 12, 29),
        source_branch="releases/v0.34.0",
        workflow_name="Nightly-A5",
        job_name=fail_a1.job_name,
        run_id=920001,
        job_id=921002,
        conclusion="failure",
        started_at=t1,
        completed_at=t1,
        hardware="A5",
    )
    all_jobs = [pass_a1, pass_a2_cancel, fail_a1, fail_a2_cancel]
    req = ReportRequest(
        start_utc=datetime(2026, 12, 28, 16, 0, 0),
        end_utc=datetime(2026, 12, 29, 16, 0, 0),
    )

    items = await builder._build_failures([rec], [run], all_jobs, {}, {}, req)
    assert len(items) == 1
    assert items[0]["job_id"] == 921002
    assert items[0]["conclusion"] == "failure"

    case_stats = builder._compute_case_stats([run], all_jobs, [], {920001})
    assert case_stats["passed"] == 1
    assert case_stats["failed"] == 1
    assert case_stats["pass_rate"] == 50.0
