"""Unit tests covering all 7 Contributor Board backend bug fixes."""
from __future__ import annotations

import io
import json
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from api.deps import get_current_active_super_admin_user
from api.v1.contributor_board import router as contributor_board_router
from api.v1.contributor_scoring import router as contributor_scoring_router
from collector.contributor_sync import ContributorSyncCollector
from contracts.schemas.contributor_board import (
    ContributorSyncScheduleUpdateRequest,
    UpdateScoringWeightsRequest,
)
from contributor_board.ai_report_service import export_comprehensive_pdf
from contributor_board.report_exporter import export_excel
from contributor_board.scoring_engine import (
    DEFAULT_WEIGHTS,
    calculate_score,
    classify_changed_files,
    is_doc_file,
    normalize_weights,
)
from contributor_board.scoring_version_schemas import ScoringVersionCreateRequest
from contributor_board.scoring_version_service import ScoringVersionService
from contributor_board.service import (
    ContributorBoardService,
    load_contributor_sync_schedule_dict,
)
from infrastructure.db.base import get_db
from infrastructure.persistence.models import (
    Base,
    Contributor,
    ContributorBoardSettings,
    ContributorProfile,
    ContributorReviewEvent,
    ContributorScoreSnapshot,
    ContributorScoringVersion,
    DailyCommit,
    DailyPR,
    ProjectDashboardConfig,
)
from scheduler.service import DataSyncScheduler


class _AsyncSessionAdapter:
    """Thin async wrapper around a sync SQLite Session for unit tests."""

    def __init__(self, session: Session):
        self._session = session

    async def execute(self, statement, params=None):
        return self._session.execute(statement, params or {})

    async def get(self, entity, ident):
        return self._session.get(entity, ident)

    def add(self, instance):
        self._session.add(instance)

    def add_all(self, instances):
        self._session.add_all(instances)

    async def flush(self):
        self._session.flush()

    async def commit(self):
        self._session.commit()

    async def rollback(self):
        self._session.rollback()

    async def refresh(self, instance):
        self._session.refresh(instance)

    async def close(self):
        self._session.close()

    @asynccontextmanager
    async def begin_nested(self):
        nested = self._session.begin_nested()
        try:
            yield nested
            nested.commit()
        except Exception:
            nested.rollback()
            raise


def _make_sqlite_session() -> tuple[_AsyncSessionAdapter, object]:
    """Create an isolated in-memory SQLite DB with contributor-board tables."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    from infrastructure.persistence.models import ContributorScoreUpdateAudit

    tables = [
        Contributor.__table__,
        ContributorProfile.__table__,
        ContributorBoardSettings.__table__,
        ContributorReviewEvent.__table__,
        ContributorScoringVersion.__table__,
        ContributorScoreSnapshot.__table__,
        ContributorScoreUpdateAudit.__table__,
        DailyCommit.__table__,
        DailyPR.__table__,
        ProjectDashboardConfig.__table__,
    ]
    Base.metadata.create_all(engine, tables=tables)
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE control_outbox (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id VARCHAR(64) NOT NULL,
                    aggregate_type VARCHAR(64) NOT NULL,
                    aggregate_id VARCHAR(64) NOT NULL,
                    event_type VARCHAR(64) NOT NULL,
                    aggregate_version INTEGER NOT NULL,
                    payload TEXT
                )
                """
            )
        )
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    return _AsyncSessionAdapter(factory()), engine


def _build_test_app(db_session: _AsyncSessionAdapter) -> FastAPI:
    app = FastAPI()
    app.include_router(contributor_board_router, prefix="/api/v1/contributor-board")
    app.include_router(contributor_scoring_router, prefix="/api/v1/contributor-board/scoring")

    async def _override_db():
        yield db_session

    async def _override_admin():
        return SimpleNamespace(username="test-admin", role="super_admin")

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_active_super_admin_user] = _override_admin
    return app


# ── Bug 1: Weight scale normalization (0-100 canonical + legacy 0-1) ──────────


def test_normalize_weights_handles_canonical_legacy_and_edge_cases():
    # Canonical 0-100 preserved cleanly
    canonical = dict(DEFAULT_WEIGHTS)
    assert normalize_weights(canonical) == DEFAULT_WEIGHTS
    assert sum(normalize_weights(canonical).values()) == pytest.approx(100.0)

    # Legacy 0-1 fractional weights (sum == 1.0) scaled x100 -> canonical 100.0
    legacy = {k: v / 100.0 for k, v in DEFAULT_WEIGHTS.items()}
    assert normalize_weights(legacy) == DEFAULT_WEIGHTS

    # Slightly drifted legacy fractional weights (sum == 1.0003 <= 1.05)
    drifted_legacy = dict.fromkeys(DEFAULT_WEIGHTS, 0.1429)
    normalized_drifted = normalize_weights(drifted_legacy)
    assert sum(normalized_drifted.values()) == pytest.approx(100.0)
    assert all(14.0 <= v <= 15.0 for v in normalized_drifted.values())

    # Arbitrary positive weights summing != 100 normalized cleanly to 100.0
    unnormalized = {
        "commit_count": 40.0,
        "code_files": 40.0,
        "doc_files": 0.0,
        "pr_merged_rate": 0.0,
        "pr_total": 0.0,
        "active_days_90": 0.0,
        "span_days": 0.0,
    }
    res = normalize_weights(unnormalized)
    assert res["commit_count"] == 50.0
    assert res["code_files"] == 50.0
    assert sum(res.values()) == pytest.approx(100.0)

    # Empty / all-zero / None fall back to DEFAULT_WEIGHTS
    assert normalize_weights(None) == DEFAULT_WEIGHTS
    assert normalize_weights({}) == DEFAULT_WEIGHTS
    assert normalize_weights(dict.fromkeys(DEFAULT_WEIGHTS, 0.0)) == DEFAULT_WEIGHTS


def test_calculate_score_matches_between_legacy_and_canonical_weights():
    metrics = {
        "commit_count": 50,
        "code_files": 25,
        "doc_files": 6,
        "pr_merged": 12,
        "pr_open": 2,
        "pr_closed": 1,
        "active_days_90": 45,
        "span_days": 240,
    }
    canonical = dict(DEFAULT_WEIGHTS)
    legacy = {k: v / 100.0 for k, v in DEFAULT_WEIGHTS.items()}

    score_canonical = calculate_score(metrics, canonical)
    score_legacy = calculate_score(metrics, legacy)
    assert score_legacy == score_canonical
    assert 0.0 <= score_canonical <= 100.0
    assert score_canonical > 50.0


@pytest.mark.asyncio
async def test_update_scoring_weights_and_version_service_normalize_legacy_weights():
    db, engine = _make_sqlite_session()
    try:
        db.add(
            ContributorProfile(
                repo_name="org/repo",
                login="alice",
                commit_count=40,
                code_files=20,
                doc_files=5,
                pr_merged=10,
                pr_open=1,
                pr_closed=0,
                active_days_90=30,
                span_days=180,
                total_score=0.0,
            )
        )
        await db.commit()

        # 1) Service update_scoring_weights normalizes legacy 0-1 input
        svc = ContributorBoardService()
        req = UpdateScoringWeightsRequest(
            commit_count=0.25,
            code_files=0.15,
            doc_files=0.10,
            pr_merged_rate=0.15,
            pr_total=0.10,
            active_days_90=0.15,
            span_days=0.10,
        )
        saved = await svc.update_scoring_weights(db, req)
        assert saved.setting_value == DEFAULT_WEIGHTS

        # 2) ScoringVersionService.create_version normalizes legacy weights
        v1 = await ScoringVersionService.create_version(
            db,
            ScoringVersionCreateRequest(
                method="manual",
                weights={k: v / 100.0 for k, v in DEFAULT_WEIGHTS.items()},
                apply_immediately=True,
                description="legacy input",
            ),
            created_by="admin",
        )
        assert v1.weights == DEFAULT_WEIGHTS

        # 3) Applying a version with a 5-point shift computes max_weight_shift == 5.0 (not 500.0)
        shifted = dict(DEFAULT_WEIGHTS)
        shifted["commit_count"] = 30.0
        shifted["code_files"] = 10.0
        v2 = await ScoringVersionService.create_version(
            db,
            ScoringVersionCreateRequest(
                method="manual",
                weights=shifted,
                apply_immediately=False,
                description="shifted",
            ),
            created_by="admin",
        )
        applied = await ScoringVersionService.apply_version(db, v2.id, created_by="admin")
        assert applied.weights["commit_count"] == 30.0
        assert sum(applied.weights.values()) == pytest.approx(100.0)

        diff = ScoringVersionService._compute_weight_diff(
            {k: v / 100.0 for k, v in DEFAULT_WEIGHTS.items()},
            shifted,
        )
        assert diff["commit_count"]["from"] == 25.0
        assert diff["commit_count"]["to"] == 30.0
        assert diff["commit_count"]["change"] == 5.0
        assert ScoringVersionService._max_weight_shift(diff) == 5.0

        # Profile score recalculated accurately in [0, 100]
        profile = (
            await db.execute(select(ContributorProfile).where(ContributorProfile.login == "alice"))
        ).scalar_one()
        assert 50.0 < profile.total_score <= 100.0

        # 4) Collector _load_scoring_weights normalizes legacy DB rows too
        row = (
            await db.execute(
                select(ContributorBoardSettings).where(
                    ContributorBoardSettings.setting_key == "scoring_weights"
                )
            )
        ).scalar_one()
        row.setting_value = {k: v / 100.0 for k, v in DEFAULT_WEIGHTS.items()}
        await db.commit()
        collector = ContributorSyncCollector(
            SimpleNamespace(owner="org", repo="repo"),  # type: ignore[arg-type]
            db,
        )
        loaded = await collector._load_scoring_weights()
        assert loaded == DEFAULT_WEIGHTS
    finally:
        await db.close()
        engine.dispose()


# ── Bug 2: Version compare endpoint verification ──────────────────────────────


@pytest.mark.asyncio
async def test_version_compare_endpoint_post_query_params_and_legacy_diff():
    db, engine = _make_sqlite_session()
    try:
        # Insert a legacy 0-1 version directly (simulating pre-existing archived DB row)
        va = ContributorScoringVersion(
            version="v1.0.0",
            repo_name=None,
            weights={k: v / 100.0 for k, v in DEFAULT_WEIGHTS.items()},
            method="manual",
            status="archived",
        )
        vb_weights = dict(DEFAULT_WEIGHTS)
        vb_weights["commit_count"] = 35.0
        vb_weights["span_days"] = 0.0
        vb = ContributorScoringVersion(
            version="v1.1.0",
            repo_name=None,
            weights=vb_weights,
            method="manual",
            status="active",
        )
        db.add_all([va, vb])
        db.add(
            ContributorProfile(
                repo_name="org/repo",
                login="bob",
                commit_count=80,
                code_files=10,
                doc_files=2,
                pr_merged=5,
                pr_open=0,
                pr_closed=0,
                active_days_90=10,
                span_days=30,
                total_score=30.0,
            )
        )
        await db.commit()
        await db.refresh(va)
        await db.refresh(vb)

        client = TestClient(_build_test_app(db))
        resp = client.post(
            "/api/v1/contributor-board/settings/scoring/versions/compare",
            params={"version_id_a": va.id, "version_id_b": vb.id},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["version_a"]["id"] == va.id
        assert body["version_b"]["id"] == vb.id
        assert body["weight_diff"]["commit_count"]["from"] == 25.0
        assert body["weight_diff"]["commit_count"]["to"] == 35.0
        assert body["weight_diff"]["commit_count"]["change"] == 10.0
        assert body["score_impact"]["contributor_count"] == 1

        # Missing version returns 404
        not_found = client.post(
            "/api/v1/contributor-board/settings/scoring/versions/compare",
            params={"version_id_a": va.id, "version_id_b": 99999},
        )
        assert not_found.status_code == 404
    finally:
        await db.close()
        engine.dispose()


# ── Bug 3: Sync schedule config split-table unification ───────────────────────


@pytest.mark.asyncio
async def test_sync_schedule_unified_storage_fallback_and_outbox(monkeypatch):
    db, engine = _make_sqlite_session()
    try:
        svc = ContributorBoardService()

        # 1) Legacy fallback: only project_dashboard_config populated
        db.add(
            ProjectDashboardConfig(
                config_key="contributor_sync_schedule",
                config_value={
                    "full_cron": "30 3 * * *",
                    "incremental_interval_minutes": 180,
                    "enabled": True,
                },
            )
        )
        await db.commit()

        legacy_cfg = await svc.get_sync_schedule(db)
        assert legacy_cfg.full_cron == "30 3 * * *"
        assert legacy_cfg.incremental_interval_minutes == 180

        # 2) Updating via API writes contributor_board_settings('sync_schedule')
        #    and commits a control_outbox reload event
        client = TestClient(_build_test_app(db))
        resp = client.put(
            "/api/v1/contributor-board/settings/sync-schedule",
            json={
                "full_cron": "15 4 * * *",
                "incremental_interval_minutes": 90,
                "skip_when_in_progress": False,
                "enabled": True,
            },
        )
        assert resp.status_code == 200
        assert resp.json()["full_cron"] == "15 4 * * *"
        assert resp.json()["incremental_interval_minutes"] == 90

        # Primary table takes precedence over legacy table
        loaded_dict = await load_contributor_sync_schedule_dict(db)
        assert loaded_dict is not None
        assert loaded_dict["full_cron"] == "15 4 * * *"
        assert loaded_dict["incremental_interval_minutes"] == 90

        # Outbox reload event is durably committed
        outbox_rows = (
            await db.execute(
                text(
                    "SELECT event_type, payload FROM control_outbox "
                    "WHERE aggregate_type = 'scheduler'"
                )
            )
        ).fetchall()
        assert len(outbox_rows) == 1
        assert outbox_rows[0][0] == "scheduler.config.reload"
        assert json.loads(outbox_rows[0][1]) == {"changed": ["contributor_sync_schedule"]}

        # 3) Scheduler apply_db_config_overrides picks up contributor_board_settings value
        import scheduler.service as sched_mod

        sched = DataSyncScheduler()
        applied_configs: list[dict] = []

        async def _fake_read_other(_key: str):
            return None

        async def _fake_read_contrib_schedule():
            return await load_contributor_sync_schedule_dict(db)

        monkeypatch.setattr(sched_mod, "_read_config_async", _fake_read_other)
        monkeypatch.setattr(
            sched_mod,
            "_read_contributor_sync_schedule_async",
            _fake_read_contrib_schedule,
        )
        monkeypatch.setattr(
            sched,
            "update_contributor_sync_schedule",
            lambda cfg: applied_configs.append(dict(cfg)),
        )
        monkeypatch.setattr(
            sched,
            "_reload_workflow_action_schedules",
            AsyncMock(),
        )
        monkeypatch.setattr(
            "infrastructure.tasks.scheduler_config.load_scheduler_runtime_config",
            AsyncMock(return_value={}),
        )

        await sched.apply_db_config_overrides()
        assert len(applied_configs) == 1
        assert applied_configs[0]["full_cron"] == "15 4 * * *"
        assert applied_configs[0]["incremental_interval_minutes"] == 90

        # Direct service update also preserves partial fields cleanly
        updated = await svc.update_sync_schedule(
            db, ContributorSyncScheduleUpdateRequest(enabled=False)
        )
        assert updated.enabled is False
        assert updated.full_cron == "15 4 * * *"
    finally:
        await db.close()
        engine.dispose()


# ── Bug 4: get_extended_trend file classification & real review_trend ─────────


def test_shared_file_classification_helper():
    assert is_doc_file("README.md") is True
    assert is_doc_file("docs/design/overview.py") is True
    assert is_doc_file("releases/v1.0.yaml") is True
    assert is_doc_file("notes.txt") is True
    assert is_doc_file("vllm_ascend/ops/attention.py") is False
    assert is_doc_file("Makefile") is False
    code_count, doc_count = classify_changed_files(
        ["vllm_ascend/ops.py", "csrc/kernel.cpp", "docs/guide.md", "README.rst"]
    )
    assert (code_count, doc_count) == (2, 2)


@pytest.mark.asyncio
async def test_get_extended_trend_uses_classified_files_and_real_review_events():
    db, engine = _make_sqlite_session()
    try:
        d1 = date(2026, 12, 1)
        d2 = date(2026, 12, 2)
        db.add_all(
            [
                # Huge line counts (5000/3000) but only 1 code file + 1 doc file
                DailyCommit(
                    sha="sha1",
                    short_sha="sha1",
                    project="org/repo",
                    data_date=d1,
                    author="alice",
                    pr_number=101,
                    message="feat: add kernel",
                    html_url="https://example.invalid/org/repo/commit/sha1",
                    additions=5000,
                    deletions=3000,
                    files_changed=["vllm_ascend/ops.py", "docs/guide.md"],
                    committed_at=datetime(2026, 12, 1, 9, 0, tzinfo=UTC),
                ),
                # Second commit in same PR touches same file + 1 new code file
                DailyCommit(
                    sha="sha2",
                    short_sha="sha2",
                    project="org/repo",
                    data_date=d2,
                    author="alice",
                    pr_number=101,
                    message="fix: tweak kernel",
                    html_url="https://example.invalid/org/repo/commit/sha2",
                    additions=2000,
                    deletions=1000,
                    files_changed=["vllm_ascend/ops.py", "vllm_ascend/utils.py"],
                    committed_at=datetime(2026, 12, 2, 10, 0, tzinfo=UTC),
                ),
                DailyPR(
                    pr_number=101,
                    project="org/repo",
                    data_date=d2,
                    author="alice",
                    title="Add kernel",
                    state="merged",
                    html_url="https://example.invalid/org/repo/pull/101",
                    commits=["sha1", "sha2"],
                ),
                ContributorReviewEvent(
                    repo_name="org/repo",
                    pr_number=201,
                    reviewer="alice",
                    state="APPROVED",
                    submitted_at=datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
                ),
                ContributorReviewEvent(
                    repo_name="org/repo",
                    pr_number=202,
                    reviewer="alice",
                    state="COMMENTED",
                    submitted_at=datetime(2026, 12, 1, 15, 0, tzinfo=UTC),
                ),
                ContributorReviewEvent(
                    repo_name="org/repo",
                    pr_number=203,
                    reviewer="alice",
                    state="APPROVED",
                    submitted_at=datetime(2026, 12, 2, 14, 0, tzinfo=UTC),
                ),
            ]
        )
        await db.commit()

        svc = ContributorBoardService()
        trend = await svc.get_extended_trend(db, "alice", period_start=d1, period_end=d2)

        assert len(trend.review_trend) == 2
        assert trend.review_trend[0].review_count == 2
        assert trend.review_trend[0].approval_count == 1
        assert trend.review_trend[1].review_count == 1
        assert trend.review_trend[1].approval_count == 1

        # Score trend reflects real daily review counts and real classified file counts
        assert trend.score_trend[0].review_count == 2
        assert trend.score_trend[1].review_count == 1

        expected_day2_score = calculate_score(
            {
                "commit_count": 2,
                "code_files": 2,  # ops.py + utils.py (deduplicated within PR #101)
                "doc_files": 1,   # docs/guide.md
                "pr_merged": 1,
                "pr_open": 0,
                "pr_closed": 0,
                "active_days_90": 2,
                "span_days": 2,
                "review_count": 3,
                "approval_count": 2,
            },
            DEFAULT_WEIGHTS,
        )
        inflated_line_score = calculate_score(
            {
                "commit_count": 2,
                "code_files": 7000,
                "doc_files": 4000,
                "pr_merged": 1,
                "pr_open": 0,
                "pr_closed": 0,
                "active_days_90": 2,
                "span_days": 2,
            },
            DEFAULT_WEIGHTS,
        )
        assert trend.score_trend[1].contribution_score == expected_day2_score
        assert trend.score_trend[1].contribution_score < inflated_line_score
    finally:
        await db.close()
        engine.dispose()


# ── Bug 5: export_comprehensive_pdf real LLMClient import ─────────────────────


@pytest.mark.asyncio
async def test_export_comprehensive_pdf_calls_real_llm_client(monkeypatch):
    db, engine = _make_sqlite_session()
    try:
        db.add(
            ContributorProfile(
                repo_name="org/repo",
                login="alice",
                commit_count=30,
                code_files=15,
                doc_files=4,
                pr_merged=8,
                pr_open=1,
                pr_closed=0,
                active_days_90=25,
                span_days=120,
                review_count=10,
                approval_count=6,
                total_score=72.5,
                tier="INCENTIVE",
                role="developer",
            )
        )
        await db.commit()

        fake_llm_config = SimpleNamespace(
            provider="openai",
            default_model="gpt-test",
            decrypted_api_key="placeholder-key",
            api_base_url="https://example.invalid/v1",
        )
        llm_calls: list[dict] = []

        async def _fake_generate(self, **kwargs):
            llm_calls.append(kwargs)
            return SimpleNamespace(
                content=json.dumps(
                    {
                        "top_contributors": [
                            {"login": "alice", "score": 72.5, "evaluation": "核心代码贡献稳定。"}
                        ],
                        "recommendations": ["鼓励指导新贡献者"],
                        "risk_level": "low",
                        "confidence_overall": 0.88,
                    },
                    ensure_ascii=False,
                )
            )

        captured_export_kwargs: dict = {}

        async def _fake_do_export(**kwargs):
            captured_export_kwargs.update(kwargs)
            return b"%PDF-1.4-mock", "comprehensive_mock.pdf"

        monkeypatch.setattr(
            "contributor_board.llm_helpers.get_active_llm_config",
            AsyncMock(return_value=fake_llm_config),
        )
        monkeypatch.setattr(
            "infrastructure.clients.llm_client.LLMClient.generate",
            _fake_generate,
        )
        monkeypatch.setattr(
            "contributor_board.comprehensive_report_exporter.export_comprehensive_pdf",
            _fake_do_export,
        )

        pdf_bytes, filename = await export_comprehensive_pdf(
            db, repo_name="org/repo", top_n=5
        )
        assert pdf_bytes == b"%PDF-1.4-mock"
        assert filename == "comprehensive_mock.pdf"
        assert len(llm_calls) == 1
        assert llm_calls[0]["provider"] == "openai"
        assert llm_calls[0]["model"] == "gpt-test"
        assert captured_export_kwargs["ai_evaluations"] == {"alice": "核心代码贡献稳定。"}
        assert captured_export_kwargs["recommendations"] == ["鼓励指导新贡献者"]
        assert captured_export_kwargs["risk_level"] == "low"
        assert captured_export_kwargs["confidence_overall"] == pytest.approx(0.88)
    finally:
        await db.close()
        engine.dispose()


# ── Bug 6: Broken dead endpoints (/builds/evaluate & /scoring/export/excel) ───


@pytest.mark.asyncio
async def test_builds_evaluate_endpoint_works():
    db, engine = _make_sqlite_session()
    try:
        client = TestClient(_build_test_app(db))

        doc_resp = client.post(
            "/api/v1/contributor-board/builds/evaluate",
            json={
                "pr_number": 42,
                "commit_message": "[Doc] update installation guide",
                "files_changed": ["docs/install.md"],
            },
        )
        assert doc_resp.status_code == 200
        doc_body = doc_resp.json()
        assert doc_body["pr_number"] == 42
        assert doc_body["commit_type"] == "Doc"
        assert doc_body["build_type"] == "skip"
        assert doc_body["estimated_saving_percent"] == 100.0

        chip_resp = client.post(
            "/api/v1/contributor-board/builds/evaluate",
            json={
                "pr_number": 99,
                "commit_message": "[BugFix] fix A5 attention crash",
                "files_changed": ["vllm_ascend/attention/a5_ops.py"],
            },
        )
        assert chip_resp.status_code == 200
        chip_body = chip_resp.json()
        assert chip_body["commit_type"] == "BugFix"
        assert chip_body["build_type"] == "full_build"
        assert chip_body["chips"] == ["a5"]
        assert chip_body["estimated_saving_percent"] == 75.0
    finally:
        await db.close()
        engine.dispose()


@pytest.mark.asyncio
async def test_scoring_export_excel_unit_and_endpoint():
    scores = [
        {"login": "bob", "score": 32.5, "error_score": 0, "quadrant": "ENCOURAGE"},
        {"login": "alice", "score": 81.2, "error_score": 0, "quadrant": "INCENTIVE"},
    ]
    xlsx_bytes, filename = await export_excel(
        db=None,
        scores=scores,
        version_id=7,
        statistics={"score_mean": 56.85},
    )
    assert filename.startswith("contributor_scores_v7_")
    assert filename.endswith(".xlsx")
    assert xlsx_bytes[:2] == b"PK"  # valid ZIP/XLSX container

    wb = load_workbook(io.BytesIO(xlsx_bytes))
    assert "评分排行" in wb.sheetnames
    assert "统计摘要" in wb.sheetnames
    ws = wb["评分排行"]
    assert ws.cell(row=2, column=1).value == 1
    assert ws.cell(row=2, column=2).value == "alice"
    assert ws.cell(row=2, column=3).value == pytest.approx(81.2)
    assert ws.cell(row=3, column=2).value == "bob"

    # Full route test via GET /api/v1/contributor-board/scoring/export/excel
    db, engine = _make_sqlite_session()
    try:
        client = TestClient(_build_test_app(db))
        # No snapshot -> 404
        empty_resp = client.get("/api/v1/contributor-board/scoring/export/excel")
        assert empty_resp.status_code == 404

        snap = ContributorScoreSnapshot(
            version_id=7,
            repo_name="org/repo",
            snapshot_date=date(2026, 12, 15),
            contributor_count=2,
            statistics={"score_mean": 56.85},
            scores=scores,
        )
        db.add(snap)
        await db.commit()

        ok_resp = client.get("/api/v1/contributor-board/scoring/export/excel")
        assert ok_resp.status_code == 200
        assert (
            ok_resp.headers["content-type"]
            == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        assert ".xlsx" in ok_resp.headers["content-disposition"]
        wb_route = load_workbook(io.BytesIO(ok_resp.content))
        assert wb_route["评分排行"].cell(row=2, column=2).value == "alice"
    finally:
        await db.close()
        engine.dispose()


# ── Bug 7: Contributor.company populated via detect_company during sync ───────


@pytest.mark.asyncio
async def test_prepare_contributors_detects_company_on_create_and_empty_update():
    db, engine = _make_sqlite_session()
    try:
        # Existing contributor with empty company + existing contributor with custom company
        db.add_all(
            [
                Contributor(
                    github_id=1001,
                    login="existing_empty",
                    email="old@huawei.com",
                    company=None,
                    is_community=True,
                ),
                Contributor(
                    github_id=1002,
                    login="existing_filled",
                    email="dev@huawei.com",
                    company="CustomOrg",
                    is_community=True,
                ),
            ]
        )
        await db.commit()

        collector = ContributorSyncCollector(
            SimpleNamespace(owner="org", repo="repo"),  # type: ignore[arg-type]
            db,
        )
        profiles = {
            # New contributor: user_info has no company, email matches huawei.com subdomain
            "new_huawei": {
                "_github_id": 2001,
                "_name": "New Dev",
                "_avatar_url": None,
                "_email": "newdev@sz.huawei.com",
            },
            # New contributor: explicit company takes precedence over email domain
            "new_explicit": {
                "_github_id": 2002,
                "_name": "Explicit Dev",
                "_avatar_url": None,
                "_company": "ExplicitCorp",
                "_email": "explicit@huawei.com",
            },
            # Existing contributor with empty company: backfilled via detect_company
            "existing_empty": {
                "_github_id": 1001,
                "_name": "Existing Empty",
                "_avatar_url": None,
                "_email": "",
            },
            # Existing contributor with non-empty company: NOT overwritten when user_info.company empty
            "existing_filled": {
                "_github_id": 1002,
                "_name": "Existing Filled",
                "_avatar_url": None,
                "_email": "dev@huawei.com",
            },
        }

        result_map = await collector._prepare_contributors(profiles)
        await db.commit()

        assert result_map["new_huawei"].company == "华为"
        assert result_map["new_explicit"].company == "ExplicitCorp"
        assert result_map["existing_empty"].company == "华为"
        assert result_map["existing_filled"].company == "CustomOrg"
    finally:
        await db.close()
        engine.dispose()


@pytest.mark.asyncio
async def test_upsert_contributor_detects_company_on_create_and_empty_update(monkeypatch):
    db, engine = _make_sqlite_session()
    try:
        @asynccontextmanager
        async def _fake_session_local():
            yield db

        monkeypatch.setattr("collector.contributor_sync.AsyncSessionLocal", _fake_session_local)
        collector = ContributorSyncCollector(
            SimpleNamespace(owner="org", repo="repo"),  # type: ignore[arg-type]
            db,
        )

        # 1) Create with empty user_info.company -> detects from email
        created = await collector._upsert_contributor(
            "upsert_new",
            {"id": 3001, "name": "Upsert New", "company": ""},
            "dev@huawei.com",
        )
        assert created is not None
        assert created.company == "华为"

        # 2) Existing contributor with empty company -> backfills from email
        db.add(
            Contributor(
                github_id=3002,
                login="upsert_existing",
                email="member@sz.huawei.com",
                company=None,
                is_community=True,
            )
        )
        await db.commit()
        updated = await collector._upsert_contributor(
            "upsert_existing",
            {"id": 3002, "name": "Upsert Existing", "company": None},
            "",
        )
        assert updated is not None
        assert updated.company == "华为"
    finally:
        await db.close()
        engine.dispose()
