import asyncio
from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace

from sqlalchemy.exc import OperationalError

from collector.nightly_data import NightlyDataCollector
from infrastructure.persistence.models import DailyFailureRecord
from tooling.parsers.nightly_config_parser import NightlyConfigParser


def _snapshot(*, branch: str = "main", hardware: str = "A3", section: str = "single_node", job_name: str, test_model: str):
    return SimpleNamespace(
        source_branch=branch,
        hardware=hardware,
        section=section,
        workflow_name=f"Nightly-{hardware}",
        job_name=job_name,
        test_model=test_model,
    )


class _FakeResult:
    def __init__(self, rows, rowcount=0):
        self.rows = rows
        self.rowcount = rowcount

    def all(self):
        return self.rows

    def scalars(self):
        return self


class _FakeSession:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.added = []
        self.commit_count = 0

    async def execute(self, _statement):
        response = next(self.responses)
        if isinstance(response, tuple) and len(response) == 2 and response[0] == "rowcount":
            return _FakeResult([], rowcount=response[1])
        return _FakeResult(response)

    def add(self, value):
        self.added.append(value)

    async def commit(self):
        self.commit_count += 1


class _LockResult:
    def __init__(self, value):
        self.value = value

    def scalar_one(self):
        return self.value


class _LockConnection:
    def __init__(self, acquired: int):
        self.acquired = acquired
        self.operations = []

    async def execute(self, statement, _params):
        sql = str(statement)
        self.operations.append(sql)
        return _LockResult(self.acquired if "GET_LOCK" in sql else 1)


class _LockConnectionContext:
    def __init__(self, connection):
        self.connection = connection

    async def __aenter__(self):
        return self.connection

    async def __aexit__(self, *_args):
        return False


class _LockEngine:
    def __init__(self, acquired: int):
        self.connection = _LockConnection(acquired)

    def connect(self):
        return _LockConnectionContext(self.connection)


class _BoundFakeSession:
    def __init__(self, acquired: int):
        self.bind = _LockEngine(acquired)
        self.rollback_count = 0

    async def rollback(self):
        self.rollback_count += 1


def test_snapshot_sync_backfills_only_empty_model_fo_values():
    missing = SimpleNamespace(
        test_model="configs/DeepSeek_V31_Terminus_w4a8_w8a8_A5.yaml",
        model_fo=None,
    )
    unmatched = SimpleNamespace(test_model="configs/unknown.yaml", model_fo="")
    db = _FakeSession([[missing, unmatched]])

    count = asyncio.run(
        NightlyDataCollector(db)._backfill_missing_snapshot_model_fo(
            {"deepseek_v31_terminus_w4a8_w8a8_a5.yaml": "李镕凡"}
        )
    )

    assert count == 1
    assert missing.model_fo == "李镕凡"
    assert unmatched.model_fo == ""


def test_sync_skips_when_another_worker_holds_the_materialization_lock():
    collector = NightlyDataCollector(_BoundFakeSession(acquired=0))

    async def should_not_run():
        raise AssertionError("locked synchronization must not write data")

    collector.snapshot_configs = should_not_run
    collector.populate_daily_failure_records = should_not_run

    assert asyncio.run(collector.sync()) == {
        "nightly_test_cases": 0,
        "daily_failure_records": 0,
    }
    assert len(collector.db.bind.connection.operations) == 1
    assert "GET_LOCK" in collector.db.bind.connection.operations[0]


def test_sync_releases_materialization_lock_after_writes():
    collector = NightlyDataCollector(_BoundFakeSession(acquired=1))

    async def snapshot_configs():
        return 4

    async def populate_daily_failure_records():
        return 2

    collector.snapshot_configs = snapshot_configs
    collector.populate_daily_failure_records = populate_daily_failure_records

    assert asyncio.run(collector.sync()) == {
        "nightly_test_cases": 4,
        "daily_failure_records": 2,
    }
    operations = collector.db.bind.connection.operations
    assert "GET_LOCK" in operations[0]
    assert "RELEASE_LOCK" in operations[-1]


def test_sync_retries_transient_mysql_lock_timeout():
    collector = NightlyDataCollector(_BoundFakeSession(acquired=1))
    attempts = 0

    async def snapshot_configs():
        return 4

    async def populate_daily_failure_records():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OperationalError(
                "UPDATE daily_failure_records",
                {},
                Exception(1205, "Lock wait timeout exceeded"),
            )
        return 2

    collector.snapshot_configs = snapshot_configs
    collector.populate_daily_failure_records = populate_daily_failure_records

    assert asyncio.run(collector.sync()) == {
        "nightly_test_cases": 4,
        "daily_failure_records": 2,
    }
    assert attempts == 2
    assert collector.db.rollback_count == 1


def test_match_snapshot_prefers_exact_report_date():
    old = _snapshot(
        job_name="old-model",
        test_model="old-model.yaml",
    )
    exact = _snapshot(
        job_name="new-model",
        test_model="new-model.yaml",
    )

    result = NightlyDataCollector._match_snapshot(
        {("main", "A3"): [exact, old]},
        source_branch="main",
        workflow_name="Nightly-A3",
        job_name="single-node (main, new-model.yaml) / new-model",
    )

    assert result is exact


def test_match_snapshot_falls_back_for_historical_job_without_exact_snapshot():
    current = _snapshot(
        job_name="MiniMax-M3-W8A8-A3",
        test_model="MiniMax-M3-W8A8-A3.yaml",
    )

    result = NightlyDataCollector._match_snapshot(
        {("main", "A3"): [current]},
        source_branch="main",
        workflow_name="Nightly-A3",
        job_name="single-node (main, MiniMax-M3-W8A8-A3.yaml) / MiniMax-M3-W8A8-A3",
    )

    assert result is current


def test_report_date_uses_job_completion_date_when_nightly_crosses_midnight():
    job = SimpleNamespace(
        started_at=datetime(2026, 8, 17, 15, 45, tzinfo=UTC),  # 23:45 Beijing
        completed_at=datetime(2026, 8, 17, 16, 10, tzinfo=UTC),  # 00:10 next day
    )

    assert NightlyDataCollector._report_date_for_job(job) == "2026-08-18"


def test_report_date_uses_workflow_completion_for_the_whole_nightly_batch():
    job = SimpleNamespace(
        started_at=datetime(2026, 8, 17, 15, 30, tzinfo=UTC),  # 23:30 Beijing
        completed_at=datetime(2026, 8, 17, 15, 50, tzinfo=UTC),  # 23:50 Beijing
    )
    workflow_completed_at = datetime(2026, 8, 17, 16, 10, tzinfo=UTC)  # next day

    assert (
        NightlyDataCollector._report_date_for_job(job, workflow_completed_at)
        == "2026-08-18"
    )


def test_report_date_uses_workflow_completion_when_job_completion_is_missing():
    job = SimpleNamespace(
        started_at=datetime(2026, 8, 17, 15, 45, tzinfo=UTC),
        completed_at=None,
    )
    workflow_completed_at = datetime(2026, 8, 17, 16, 5, tzinfo=UTC)

    assert (
        NightlyDataCollector._report_date_for_job(job, workflow_completed_at)
        == "2026-08-18"
    )


def test_report_date_treats_naive_database_timestamps_as_utc():
    job = SimpleNamespace(
        started_at=datetime(2026, 8, 17, 15, 45),
        completed_at=datetime(2026, 8, 17, 16, 10),
    )

    assert NightlyDataCollector._report_date_for_job(job) == "2026-08-18"


def test_materialization_excludes_job_without_matching_persisted_workflow():
    now = datetime.now(UTC).replace(microsecond=0)
    job = SimpleNamespace(
        job_id=123,
        run_id=456,
        workflow_name="Nightly-A3",
        job_name="single-node (main, model.yaml) / model",
        conclusion="failure",
        started_at=now,
        completed_at=now,
        duration_seconds=60,
        hardware="A3",
        data={"run_attempt": 1, "head_branch": "main"},
    )
    for workflow_rows in (
        [],
        [(456, "Nightly-A2", now, now, "main", {"run_attempt": 1}, "schedule")],
    ):
        db = _FakeSession([[job], workflow_rows, [], []])
        count = asyncio.run(NightlyDataCollector(db).populate_daily_failure_records())
        assert count == 0
        assert db.added == []


def test_source_branch_prefers_workflow_branch_over_display_name():
    job = SimpleNamespace(
        job_name="single-node (releases-v0.26.0rc, glm-4.7-w8a8) / glm-4.7-w8a8",
        data='{"head_branch": "main"}',
    )

    assert (
        NightlyDataCollector._source_branch_for_job(job, "releases/v0.26.0rc")
        == "releases/v0.26.0rc"
    )


def test_nightly_yaml_parses_from_explicit_ref_content_without_checkout():
    cases = NightlyConfigParser.parse_content(
        """
a3:
  single_node:
    test_config:
      - name: single-node-main
        config_file_path: Qwen.yaml
        os: linux
""",
        report_date="2026-08-19",
        source_branch="releases/v1",
    )

    assert [(case.workflow, case.name, case.model_path) for case in cases] == [
        ("Nightly-A3", "single-node-main", "Qwen.yaml")
    ]

def test_source_branch_uses_job_payload_when_workflow_is_missing():
    job = SimpleNamespace(
        job_name="single-node (releases-v0.26.0rc, glm-4.7-w8a8) / glm-4.7-w8a8",
        data={"head_branch": "releases/v0.26.0rc"},
    )

    assert (
        NightlyDataCollector._source_branch_for_job(job)
        == "releases/v0.26.0rc"
    )


def test_source_branch_parses_display_name_only_for_legacy_data():
    job = SimpleNamespace(
        job_name="single-node (main, glm-4.7-w8a8) / glm-4.7-w8a8",
        data="not-json",
    )

    assert NightlyDataCollector._source_branch_for_job(job) == "main"


def test_populate_daily_failure_records_uses_persisted_workflow_not_job_raw_name():
    now = datetime.now(UTC).replace(microsecond=0)
    report_date = (now.astimezone(timezone(timedelta(hours=8)))).date().isoformat()
    job_name = "single-node (main, MiniMax-M3-W8A8-A3.yaml) / MiniMax-M3-W8A8-A3"
    job = SimpleNamespace(
        job_id=123,
        run_id=456,
        workflow_name="Nightly-A3",
        job_name=job_name,
        conclusion="failure",
        started_at=now,
        completed_at=now,
        duration_seconds=60,
        hardware="A3",
        data={
            "run_attempt": 1,
            "head_branch": "main",
            "workflow_name": "Nightly-A3 (manual)",
        },
    )
    snapshot = SimpleNamespace(
        report_date=report_date,
        source_branch="main",
        hardware="A3",
        section="single_node",
        workflow_name="Nightly-A3",
        job_name="MiniMax-M3-W8A8-A3",
        test_model="MiniMax-M3-W8A8-A3.yaml",
        display_name="MiniMax-M3-W8A8-A3",
        model_fo="MiniMax-M3",
        owner=None,
        deployment_type="single-node",
    )
    db = _FakeSession(
        [
            [job],
            [(456, "Nightly-A3", now, now, "main", {"run_attempt": 1}, "workflow_dispatch")],
            [snapshot],
            [],
            [],
        ]
    )

    collector = NightlyDataCollector(db)
    count = asyncio.run(collector.populate_daily_failure_records())

    assert count == 1
    assert db.commit_count == 1
    assert len(db.added) == 1
    assert isinstance(db.added[0], DailyFailureRecord)
    assert db.added[0].job_id == 123
    assert db.added[0].problem_category is None
    assert collector.last_materialized_job_ids == {123}


def test_populate_daily_failure_records_skips_existing_jobs_from_auto_analysis():
    now = datetime.now(UTC).replace(microsecond=0)
    report_date = now.astimezone(timezone(timedelta(hours=8))).date().isoformat()
    job = SimpleNamespace(
        job_id=123,
        run_id=456,
        workflow_name="Nightly-A3",
        job_name="single-node (main, MiniMax-M3-W8A8-A3.yaml) / MiniMax-M3-W8A8-A3",
        conclusion="failure",
        started_at=now,
        completed_at=now,
        duration_seconds=60,
        hardware="A3",
        data={"run_attempt": 1, "head_branch": "main"},
    )
    snapshot = SimpleNamespace(
        report_date=report_date,
        source_branch="main",
        hardware="A3",
        section="single_node",
        workflow_name="Nightly-A3",
        job_name="MiniMax-M3-W8A8-A3",
        test_model="MiniMax-M3-W8A8-A3.yaml",
        display_name="MiniMax-M3-W8A8-A3",
        model_fo="MiniMax-M3",
        owner=None,
        deployment_type="single-node",
    )
    existing = SimpleNamespace(
        report_date=report_date,
        source_branch="main",
        workflow_name="Nightly-A3",
        job_name=job.job_name,
        job_id=123,
        run_id=456,
        conclusion="failure",
        problem_category=None,
    )
    db = _FakeSession([
        [job],
        [(456, "Nightly-A3", now, now, "main", {"run_attempt": 1}, "workflow_dispatch")],
        [snapshot],
        [existing],
        [],
    ])

    collector = NightlyDataCollector(db)
    count = asyncio.run(collector.populate_daily_failure_records())

    assert count == 0
    assert collector.last_materialized_job_ids == set()


def test_populate_daily_failure_records_replaces_cancelled_with_failure():
    now = datetime.now(UTC).replace(microsecond=0)
    report_date = now.astimezone(timezone(timedelta(hours=8))).date().isoformat()
    job_name = "single-node (main, MiniMax-M3-W8A8-A3.yaml) / MiniMax-M3-W8A8-A3"
    cancelled_job = SimpleNamespace(
        job_id=123,
        run_id=456,
        workflow_name="Nightly-A3",
        job_name=job_name,
        status="completed",
        conclusion="cancelled",
        started_at=now - timedelta(hours=1),
        completed_at=now - timedelta(hours=1),
        duration_seconds=30,
        hardware="A3",
        data={"run_attempt": 1, "head_branch": "main"},
    )
    job = SimpleNamespace(
        job_id=124,
        run_id=456,
        workflow_name="Nightly-A3",
        job_name=job_name,
        status="completed",
        conclusion="failure",
        started_at=now,
        completed_at=now,
        duration_seconds=60,
        hardware="A3",
        data={"run_attempt": 2, "head_branch": "main"},
    )
    snapshot = SimpleNamespace(
        report_date=report_date,
        source_branch="main",
        hardware="A3",
        section="single_node",
        workflow_name="Nightly-A3",
        job_name="MiniMax-M3-W8A8-A3",
        test_model="MiniMax-M3-W8A8-A3.yaml",
        display_name="MiniMax-M3-W8A8-A3",
        model_fo="MiniMax-M3",
        owner=None,
        deployment_type="single-node",
    )
    existing = SimpleNamespace(
        report_date=report_date,
        source_branch="main",
        workflow_name="Nightly-A3",
        job_name=job_name,
        job_id=123,
        run_id=456,
        conclusion="cancelled",
        started_at=None,
        completed_at=None,
        duration_seconds=None,
        hardware="A3",
        is_ci_issue=True,
        problem_category="workflow执行问题",
        notes="用例被cancel",
        updated_by=None,
        github_job_url=None,
    )
    db = _FakeSession([
        [cancelled_job, job],
        [(456, "Nightly-A3", now, now, "main", {"run_attempt": 2}, "workflow_dispatch")],
        [cancelled_job, job],  # multi-attempt load of all jobs for run 456
        [snapshot],
        [existing],
        [],
    ])

    collector = NightlyDataCollector(db)
    count = asyncio.run(collector.populate_daily_failure_records())

    assert count == 0
    assert db.commit_count == 1
    assert existing.job_id == 124
    assert existing.run_id == 456
    assert existing.conclusion == "failure"
    assert existing.is_ci_issue is None
    assert existing.problem_category is None
    assert existing.notes is None
    assert collector.last_materialized_job_ids == {124}


def test_populate_daily_failure_records_cancelled_to_failure_commits_when_human_edited():
    now = datetime.now(UTC).replace(microsecond=0)
    prev_day = (now.astimezone(timezone(timedelta(hours=8))).date() - timedelta(days=1)).isoformat()
    job_name = "single-node (main, MiniMax-M3-W8A8-A3.yaml) / MiniMax-M3-W8A8-A3"
    cancelled_job = SimpleNamespace(
        job_id=123,
        run_id=456,
        workflow_name="Nightly-A3",
        job_name=job_name,
        status="completed",
        conclusion="cancelled",
        started_at=now - timedelta(hours=3),
        completed_at=now - timedelta(hours=3),
        duration_seconds=30,
        hardware="A3",
        data={"run_attempt": 1, "head_branch": "main"},
    )
    failed_job = SimpleNamespace(
        job_id=124,
        run_id=456,
        workflow_name="Nightly-A3",
        job_name=job_name,
        status="completed",
        conclusion="failure",
        started_at=now,
        completed_at=now,
        duration_seconds=60,
        hardware="A3",
        data={"run_attempt": 2, "head_branch": "main"},
    )
    snapshot = SimpleNamespace(
        report_date=prev_day,
        source_branch="main",
        hardware="A3",
        section="single_node",
        workflow_name="Nightly-A3",
        job_name="MiniMax-M3-W8A8-A3",
        test_model="MiniMax-M3-W8A8-A3.yaml",
        display_name="MiniMax-M3-W8A8-A3",
        model_fo="MiniMax-M3",
        owner=None,
        deployment_type="single-node",
    )
    existing = SimpleNamespace(
        report_date=prev_day,
        source_branch="main",
        workflow_name="Nightly-A3",
        job_name=job_name,
        job_id=123,
        run_id=456,
        conclusion="cancelled",
        started_at=None,
        completed_at=None,
        duration_seconds=None,
        hardware="A3",
        is_ci_issue=False,
        problem_category="环境问题",
        notes="人工备注：等待节点恢复",
        updated_by="alice",
        github_job_url=None,
    )
    db = _FakeSession([
        [cancelled_job, failed_job],
        [(456, "Nightly-A3", now, now, "main", {"run_attempt": 2}, "schedule")],
        [cancelled_job, failed_job],
        [snapshot],
        [existing],
        [],
    ])

    collector = NightlyDataCollector(db)
    count = asyncio.run(collector.populate_daily_failure_records())

    assert count == 0
    assert db.commit_count == 1
    assert existing.job_id == 124
    assert existing.conclusion == "failure"
    assert str(existing.report_date) == prev_day  # rerun keeps Attempt 1 report_date locked
    assert existing.is_ci_issue is False
    assert existing.problem_category == "环境问题"
    assert existing.notes == "人工备注：等待节点恢复"
    assert collector.last_materialized_job_ids == {124}


def test_populate_daily_failure_records_keeps_distinct_runs_same_day_independent():
    now = datetime.now(UTC).replace(microsecond=0)
    report_date = now.astimezone(timezone(timedelta(hours=8))).date().isoformat()
    job_name = "single-node (main, MiniMax-M3-W8A8-A3.yaml) / MiniMax-M3-W8A8-A3"
    second_run_job = SimpleNamespace(
        job_id=124,
        run_id=457,
        workflow_name="Nightly-A3",
        job_name=job_name,
        conclusion="failure",
        started_at=now,
        completed_at=now,
        duration_seconds=60,
        hardware="A3",
        data={"run_attempt": 1, "head_branch": "main"},
    )
    snapshot = SimpleNamespace(
        report_date=report_date,
        source_branch="main",
        hardware="A3",
        section="single_node",
        workflow_name="Nightly-A3",
        job_name="MiniMax-M3-W8A8-A3",
        test_model="MiniMax-M3-W8A8-A3.yaml",
        display_name="MiniMax-M3-W8A8-A3",
        model_fo="MiniMax-M3",
        owner=None,
        deployment_type="single-node",
    )
    existing_first_run = SimpleNamespace(
        report_date=report_date,
        source_branch="main",
        workflow_name="Nightly-A3",
        job_name=job_name,
        job_id=123,
        run_id=456,
        conclusion="cancelled",
        is_ci_issue=True,
        problem_category="workflow执行问题",
        notes="用例被cancel",
        updated_by=None,
    )
    db = _FakeSession([
        [second_run_job],
        [(457, "Nightly-A3", now, now, "main", {"run_attempt": 1}, "workflow_dispatch")],
        [snapshot],
        [existing_first_run],
        [],
    ])

    collector = NightlyDataCollector(db)
    count = asyncio.run(collector.populate_daily_failure_records())

    assert count == 1
    assert db.commit_count == 1
    assert len(db.added) == 1
    assert db.added[0].run_id == 457
    assert db.added[0].job_id == 124
    assert db.added[0].conclusion == "failure"
    # Earlier run 456 row stays completely untouched
    assert existing_first_run.run_id == 456
    assert existing_first_run.job_id == 123
    assert existing_first_run.conclusion == "cancelled"
    assert collector.last_materialized_job_ids == {124}


def test_populate_daily_failure_records_auto_marks_cancelled_job():
    now = datetime.now(UTC).replace(microsecond=0)
    report_date = now.astimezone(timezone(timedelta(hours=8))).date().isoformat()
    job_name = "single-node (main, MiniMax-M3-W8A8-A3.yaml) / MiniMax-M3-W8A8-A3"
    job = SimpleNamespace(
        job_id=200,
        run_id=500,
        workflow_name="Nightly-A3",
        job_name=job_name,
        conclusion="cancelled",
        started_at=now,
        completed_at=now,
        duration_seconds=30,
        hardware="A3",
        data={"run_attempt": 1, "head_branch": "main"},
    )
    snapshot = SimpleNamespace(
        report_date=report_date,
        source_branch="main",
        hardware="A3",
        section="single_node",
        workflow_name="Nightly-A3",
        job_name="MiniMax-M3-W8A8-A3",
        test_model="MiniMax-M3-W8A8-A3.yaml",
        display_name="MiniMax-M3-W8A8-A3",
        model_fo="MiniMax-M3",
        owner=None,
        deployment_type="single-node",
    )
    db = _FakeSession([
        [job],
        [(500, "Nightly-A3", now, now, "main", {"run_attempt": 1}, "schedule")],
        [snapshot],
        [],
        [],
    ])

    collector = NightlyDataCollector(db)
    count = asyncio.run(collector.populate_daily_failure_records())

    assert count == 1
    assert db.commit_count == 1
    assert len(db.added) == 1
    rec = db.added[0]
    assert isinstance(rec, DailyFailureRecord)
    assert rec.conclusion == "cancelled"
    assert rec.is_ci_issue is True
    assert rec.problem_category == "workflow执行问题"
    assert rec.notes == "用例被cancel"


def test_populate_daily_failure_records_backfills_existing_cancelled_job():
    now = datetime.now(UTC).replace(microsecond=0)
    report_date = now.astimezone(timezone(timedelta(hours=8))).date().isoformat()
    job_name = "single-node (main, MiniMax-M3-W8A8-A3.yaml) / MiniMax-M3-W8A8-A3"
    job = SimpleNamespace(
        job_id=201,
        run_id=501,
        workflow_name="Nightly-A3",
        job_name=job_name,
        conclusion="cancelled",
        started_at=now,
        completed_at=now,
        duration_seconds=30,
        hardware="A3",
        data={"run_attempt": 1, "head_branch": "main"},
    )
    snapshot = SimpleNamespace(
        report_date=report_date,
        source_branch="main",
        hardware="A3",
        section="single_node",
        workflow_name="Nightly-A3",
        job_name="MiniMax-M3-W8A8-A3",
        test_model="MiniMax-M3-W8A8-A3.yaml",
        display_name="MiniMax-M3-W8A8-A3",
        model_fo="MiniMax-M3",
        owner=None,
        deployment_type="single-node",
    )
    existing = SimpleNamespace(
        report_date=report_date,
        source_branch="main",
        workflow_name="Nightly-A3",
        job_name=job_name,
        job_id=201,
        run_id=501,
        conclusion="cancelled",
        is_ci_issue=None,
        problem_category=None,
        notes=None,
        updated_by=None,
    )
    db = _FakeSession([
        [job],
        [(501, "Nightly-A3", now, now, "main", {"run_attempt": 1}, "schedule")],
        [snapshot],
        [existing],
        [],
    ])

    collector = NightlyDataCollector(db)
    count = asyncio.run(collector.populate_daily_failure_records())

    assert count == 0
    assert db.commit_count == 1
    assert existing.is_ci_issue is True
    assert existing.problem_category == "workflow执行问题"
    assert existing.notes == "用例被cancel"


def test_populate_daily_failure_records_deduplicates_pending_records_by_key():
    now = datetime.now(UTC).replace(microsecond=0)
    report_date = (now.astimezone(timezone(timedelta(hours=8)))).date().isoformat()
    job_name = "single-node (main, MiniMax-M3-W8A8-A3.yaml) / MiniMax-M3-W8A8-A3"
    job = SimpleNamespace(
        job_id=123,
        run_id=456,
        workflow_name="Nightly-A3",
        job_name=job_name,
        conclusion="failure",
        started_at=now,
        completed_at=now,
        duration_seconds=60,
        hardware="A3",
        data={"run_attempt": 1, "head_branch": "main"},
    )
    duplicate_job = SimpleNamespace(**{**vars(job), "job_id": 124})
    snapshot = SimpleNamespace(
        report_date=report_date,
        source_branch="main",
        hardware="A3",
        section="single_node",
        workflow_name="Nightly-A3",
        job_name="MiniMax-M3-W8A8-A3",
        test_model="MiniMax-M3-W8A8-A3.yaml",
        display_name="MiniMax-M3-W8A8-A3",
        model_fo="MiniMax-M3",
        owner=None,
        deployment_type="single-node",
    )
    db = _FakeSession(
        [
            [job, duplicate_job],
            [(456, "Nightly-A3", now, now, "main", {"run_attempt": 1}, "workflow_dispatch")],
            [snapshot],
            [],
            [],
        ]
    )

    count = asyncio.run(NightlyDataCollector(db).populate_daily_failure_records())

    assert count == 1
    assert db.commit_count == 1
    assert len(db.added) == 1
    assert db.added[0].job_id == 123


def test_populate_daily_failure_records_purges_legacy_pr_nightly_rows():
    now = datetime.now(UTC).replace(microsecond=0)
    job = SimpleNamespace(
        job_id=94951079187,
        run_id=31858609426,
        workflow_name="Nightly-A3",
        job_name="single-node (main, qwen3-30b-acc) / qwen3-30b-acc",
        conclusion="failure",
        started_at=now,
        completed_at=now,
        duration_seconds=60,
        hardware="A3",
        data={"run_attempt": 1, "head_branch": "main"},
        steps_data=[
            {
                "name": "uninstall vlm vllm-ascend and remove code (if pr test)",
                "conclusion": "success",
            }
        ],
    )
    db = _FakeSession(
        [
            [job],
            [(31858609426, "Nightly-A3", now, now, "main", {"run_attempt": 1}, "workflow_dispatch")],
            ("rowcount", 7),
            [],
            [],
            [],
            [],
        ]
    )

    count = asyncio.run(NightlyDataCollector(db).populate_daily_failure_records())

    assert count == 0
    assert db.commit_count == 1
    assert db.added == []


def test_populate_daily_failure_records_sqlite_two_runs_and_cancelled_upgrade_production_scenario():
    """End-to-end SQLite ORM regression exercising NightlyDataCollector.populate_daily_failure_records
    directly with the new uq_daily_failure_run_wf_job constraint."""
    import json

    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import sessionmaker

    from infrastructure.persistence.models import (
        CIJob,
        CIResult,
        NightlyTestCase,
        ProjectDashboardConfig,
    )

    class _AsyncSessionAdapter:
        def __init__(self, inner):
            self._inner = inner

        async def execute(self, stmt, *args, **kwargs):
            return self._inner.execute(stmt, *args, **kwargs)

        def add(self, obj):
            self._inner.add(obj)

        def add_all(self, objs):
            self._inner.add_all(objs)

        async def commit(self):
            self._inner.commit()

        async def close(self):
            self._inner.close()

    engine = create_engine("sqlite:///:memory:", future=True)
    for tbl in (
        CIResult.__table__,
        CIJob.__table__,
        DailyFailureRecord.__table__,
        NightlyTestCase.__table__,
        ProjectDashboardConfig.__table__,
    ):
        tbl.create(engine)
    session = _AsyncSessionAdapter(sessionmaker(bind=engine, expire_on_commit=False)())
    try:
        base_day = datetime.now(UTC).replace(tzinfo=None, hour=0, minute=0, second=0, microsecond=0)
        t_m1 = base_day.replace(hour=1, minute=0)
        t_m2 = base_day.replace(hour=2, minute=0)
        t_e1 = base_day.replace(hour=12, minute=0)
        t_e2 = base_day.replace(hour=14, minute=0)
        t_e3 = base_day.replace(hour=15, minute=0)
        job_name = (
            "single-node (main, DeepSeek-V4.1-Flash-w4a8-PD-memcache, linux-a3-8, "
            "DeepSeek-V4.1-Flash-w4a8-PD-memcache.yaml) / DeepSeek-V4.1-Flash-w4a8-PD-memcache"
        )
        session.add(
            NightlyTestCase(
                source_branch="main",
                hardware="A3",
                section="single_node",
                node_size=1,
                job_name="DeepSeek-V4.1-Flash-w4a8-PD-memcache",
                test_model="DeepSeek-V4.1-Flash-w4a8-PD-memcache.yaml",
            )
        )
        morning_run = CIResult(
            workflow_name="Nightly-A3",
            run_id=53100000001,
            branch="main",
            hardware="A3",
            status="completed",
            conclusion="failure",
            event="schedule",
            started_at=t_m1,
            completed_at=t_m1,
            data=json.dumps({"run_attempt": 1}),
        )
        morning_fail = CIJob(
            job_id=164000000001,
            run_id=53100000001,
            workflow_name="Nightly-A3",
            job_name=job_name,
            status="completed",
            conclusion="failure",
            started_at=t_m1,
            completed_at=t_m1,
            hardware="A3",
            data=json.dumps({"run_attempt": 1, "head_branch": "main"}),
        )
        session.add_all([morning_run, morning_fail])
        asyncio.run(session.commit())

        collector = NightlyDataCollector(session)  # type: ignore[arg-type]
        assert asyncio.run(collector.populate_daily_failure_records()) == 1
        assert collector.last_materialized_job_ids == {164000000001}

        # Morning run Attempt 2 succeeds; Evening run Attempt 1 cancels
        morning_run.conclusion = "success"
        morning_run.completed_at = t_m2
        morning_run.data = json.dumps({
            "run_attempt": 2,
            "dashboard_evidence": {"initial_completed_at": t_m1.strftime("%Y-%m-%dT%H:%M:%SZ")},
        })
        morning_pass = CIJob(
            job_id=164000000002,
            run_id=53100000001,
            workflow_name="Nightly-A3",
            job_name=job_name,
            status="completed",
            conclusion="success",
            started_at=t_m2,
            completed_at=t_m2,
            hardware="A3",
            data=json.dumps({"run_attempt": 2, "head_branch": "main"}),
        )
        evening_run = CIResult(
            workflow_name="Nightly-A3",
            run_id=53155895341,
            branch="main",
            hardware="A3",
            status="completed",
            conclusion="cancelled",
            event="schedule",
            started_at=t_e1,
            completed_at=t_e1,
            data=json.dumps({
                "run_attempt": 1,
                "dashboard_evidence": {"initial_completed_at": t_e1.strftime("%Y-%m-%dT%H:%M:%SZ")},
            }),
        )
        evening_cancel = CIJob(
            job_id=164600000001,
            run_id=53155895341,
            workflow_name="Nightly-A3",
            job_name=job_name,
            status="completed",
            conclusion="cancelled",
            started_at=t_e1,
            completed_at=t_e1,
            hardware="A3",
            data=json.dumps({"run_attempt": 1, "head_branch": "main"}),
        )
        session.add_all([morning_pass, evening_run, evening_cancel])
        asyncio.run(session.commit())

        assert asyncio.run(collector.populate_daily_failure_records()) == 1
        assert collector.last_materialized_job_ids == set()

        # Evening run Attempt 2 fails -> upgrades evening row & queues 164605832263
        evening_run.conclusion = "failure"
        evening_run.completed_at = t_e2
        evening_run.data = json.dumps({
            "run_attempt": 2,
            "dashboard_evidence": {"initial_completed_at": t_e1.strftime("%Y-%m-%dT%H:%M:%SZ")},
        })
        evening_fail_a2 = CIJob(
            job_id=164605832263,
            run_id=53155895341,
            workflow_name="Nightly-A3",
            job_name=job_name,
            status="completed",
            conclusion="failure",
            started_at=t_e2,
            completed_at=t_e2,
            hardware="A3",
            data=json.dumps({"run_attempt": 2, "head_branch": "main"}),
        )
        session.add(evening_fail_a2)
        asyncio.run(session.commit())

        assert asyncio.run(collector.populate_daily_failure_records()) == 0
        assert collector.last_materialized_job_ids == {164605832263}

        # Evening run Attempt 3 fails -> must NOT overwrite Attempt 2 or re-queue
        evening_run.completed_at = t_e3
        evening_run.data = json.dumps({
            "run_attempt": 3,
            "dashboard_evidence": {"initial_completed_at": t_e1.strftime("%Y-%m-%dT%H:%M:%SZ")},
        })
        evening_fail_a3 = CIJob(
            job_id=164609999999,
            run_id=53155895341,
            workflow_name="Nightly-A3",
            job_name=job_name,
            status="completed",
            conclusion="failure",
            started_at=t_e3,
            completed_at=t_e3,
            hardware="A3",
            data=json.dumps({"run_attempt": 3, "head_branch": "main"}),
        )
        session.add(evening_fail_a3)
        asyncio.run(session.commit())

        assert asyncio.run(collector.populate_daily_failure_records()) == 0
        assert collector.last_materialized_job_ids == set()

        rows = {
            r.run_id: r
            for r in session._inner.execute(select(DailyFailureRecord)).scalars().all()
        }
        assert set(rows.keys()) == {53100000001, 53155895341}
        assert rows[53100000001].job_id == 164000000001
        assert rows[53100000001].notes == "重跑成功"
        assert rows[53155895341].job_id == 164605832263
        assert rows[53155895341].conclusion == "failure"
        assert rows[53155895341].is_ci_issue is None
        assert rows[53155895341].problem_category is None
        assert rows[53155895341].notes is None
    finally:
        asyncio.run(session.close())
        engine.dispose()


def test_populate_daily_failure_records_legacy_missing_attempt_dedups_and_rerun_locks_date_for_new_row():
    """Verify two NightlyDataCollector edge cases:
    1) Legacy CIResult.data lacking `run_attempt` with duplicate `(run_id, workflow_name, job_name)`
       rows in `ci_jobs` (cancelled + failure in reverse scan order) still resolves via
       `resolve_effective_run_jobs` and materializes the actionable failure.
    2) A rerun (`run_attempt=2`) crossing midnight that newly inserts a previously-skipped job
       locks `report_date` to the run's existing Attempt-1 `report_date` instead of splitting the run.
    """
    import json

    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import sessionmaker

    from infrastructure.persistence.models import (
        CIJob,
        CIResult,
        NightlyTestCase,
        ProjectDashboardConfig,
    )

    class _AsyncSessionAdapter:
        def __init__(self, inner):
            self._inner = inner

        async def execute(self, stmt, *args, **kwargs):
            return self._inner.execute(stmt, *args, **kwargs)

        def add(self, obj):
            self._inner.add(obj)

        def add_all(self, objs):
            self._inner.add_all(objs)

        async def commit(self):
            self._inner.commit()

        async def close(self):
            self._inner.close()

    engine = create_engine("sqlite:///:memory:", future=True)
    for tbl in (
        CIResult.__table__,
        CIJob.__table__,
        DailyFailureRecord.__table__,
        NightlyTestCase.__table__,
        ProjectDashboardConfig.__table__,
    ):
        tbl.create(engine)
    session = _AsyncSessionAdapter(sessionmaker(bind=engine, expire_on_commit=False)())
    try:
        now_utc = datetime.now(UTC).replace(tzinfo=None, microsecond=0)
        day1_utc = (now_utc - timedelta(days=1)).replace(hour=14, minute=0, second=0)  # 22:00 Beijing Day 1
        day2_utc = day1_utc + timedelta(hours=3)  # 01:00 Beijing Day 2
        day1_bj = day1_utc.replace(tzinfo=UTC).astimezone(timezone(timedelta(hours=8))).date()

        case_a = "single-node (main, LegacyModelA.yaml) / LegacyModelA"
        case_b = "single-node (main, RerunNewCaseB.yaml) / RerunNewCaseB"
        case_c = "single-node (main, RerunBaseCaseC.yaml) / RerunBaseCaseC"
        for name in ("LegacyModelA", "RerunNewCaseB", "RerunBaseCaseC"):
            session.add(
                NightlyTestCase(
                    source_branch="main",
                    hardware="A3",
                    section="single_node",
                    node_size=1,
                    job_name=name,
                    test_model=f"{name}.yaml",
                )
            )

        # Run 1: legacy CIResult.data without run_attempt, but two CIJobs for the same job_name
        # (inserted with cancelled second to prove DB scan order does not matter).
        legacy_run = CIResult(
            workflow_name="Nightly-A3",
            run_id=610001,
            branch="main",
            hardware="A3",
            status="completed",
            conclusion="failure",
            event="schedule",
            started_at=day1_utc,
            completed_at=day1_utc,
            data="{}",
        )
        legacy_fail = CIJob(
            job_id=610102,
            run_id=610001,
            workflow_name="Nightly-A3",
            job_name=case_a,
            status="completed",
            conclusion="failure",
            started_at=day1_utc + timedelta(minutes=30),
            completed_at=day1_utc + timedelta(minutes=30),
            hardware="A3",
            data=json.dumps({"run_attempt": 2}),
        )
        legacy_cancel = CIJob(
            job_id=610101,
            run_id=610001,
            workflow_name="Nightly-A3",
            job_name=case_a,
            status="completed",
            conclusion="cancelled",
            started_at=day1_utc,
            completed_at=day1_utc,
            hardware="A3",
            data=json.dumps({"run_attempt": 1}),
        )

        # Run 2: Attempt 2 crosses midnight without initial_completed_at in data;
        # case_c already exists on Day 1; case_b was skipped in Attempt 1 and fails in Attempt 2.
        rerun = CIResult(
            workflow_name="Nightly-A3",
            run_id=610002,
            branch="main",
            hardware="A3",
            status="completed",
            conclusion="failure",
            event="schedule",
            started_at=day1_utc,
            completed_at=day2_utc,
            data=json.dumps({"run_attempt": 2}),
        )
        rerun_existing_row = DailyFailureRecord(
            report_date=day1_bj,
            source_branch="main",
            workflow_name="Nightly-A3",
            job_name=case_c,
            run_id=610002,
            job_id=610201,
            conclusion="failure",
            started_at=day1_utc,
            completed_at=day1_utc,
            hardware="A3",
        )
        rerun_base_job = CIJob(
            job_id=610201,
            run_id=610002,
            workflow_name="Nightly-A3",
            job_name=case_c,
            status="completed",
            conclusion="failure",
            started_at=day1_utc,
            completed_at=day1_utc,
            hardware="A3",
            data=json.dumps({"run_attempt": 1}),
        )
        rerun_skipped_a1 = CIJob(
            job_id=610202,
            run_id=610002,
            workflow_name="Nightly-A3",
            job_name=case_b,
            status="completed",
            conclusion="skipped",
            started_at=day1_utc,
            completed_at=day1_utc,
            hardware="A3",
            data=json.dumps({"run_attempt": 1}),
        )
        rerun_new_fail_a2 = CIJob(
            job_id=610203,
            run_id=610002,
            workflow_name="Nightly-A3",
            job_name=case_b,
            status="completed",
            conclusion="failure",
            started_at=day2_utc,
            completed_at=day2_utc,
            hardware="A3",
            data=json.dumps({"run_attempt": 2}),
        )
        session.add_all([
            legacy_run,
            legacy_cancel,
            legacy_fail,
            rerun,
            rerun_existing_row,
            rerun_base_job,
            rerun_skipped_a1,
            rerun_new_fail_a2,
        ])
        asyncio.run(session.commit())

        collector = NightlyDataCollector(session)  # type: ignore[arg-type]
        new_count = asyncio.run(collector.populate_daily_failure_records())
        assert new_count == 2

        by_job = {
            r.job_name: r
            for r in session._inner.execute(select(DailyFailureRecord)).scalars().all()
        }
        assert by_job[case_a].job_id == 610102
        assert by_job[case_a].conclusion == "failure"
        assert by_job[case_b].job_id == 610203
        assert by_job[case_b].report_date == day1_bj  # locked to Run 2's Attempt-1 date!
        assert by_job[case_c].report_date == day1_bj
    finally:
        asyncio.run(session.close())
        engine.dispose()
