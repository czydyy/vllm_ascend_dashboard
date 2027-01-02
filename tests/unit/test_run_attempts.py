from datetime import datetime

from infrastructure.persistence.run_attempts import (
    extract_run_attempt,
    filter_current_run_attempt,
    is_current_run_attempt,
    resolve_effective_jobs_by_run,
    resolve_effective_run_jobs,
)


def test_extract_run_attempt_accepts_stored_json():
    assert extract_run_attempt('{"run_attempt": 2}') == 2
    assert extract_run_attempt('{"run_attempt": "3"}') == 3
    assert extract_run_attempt("not-json") is None


def test_unknown_attempt_is_kept_for_legacy_rows():
    assert is_current_run_attempt('{"run_attempt": 1}', 2) is False
    assert is_current_run_attempt('{"run_attempt": 2}', 2) is True
    assert is_current_run_attempt('{"job_id": 123}', 2) is True
    assert is_current_run_attempt('{"run_attempt": 1}', None) is True


def test_filter_current_attempt_removes_superseded_jobs():
    jobs = [
        {"data": '{"run_attempt": 1}', "name": "old"},
        {"data": '{"run_attempt": 2}', "name": "current"},
        {"data": '{"run_attempt": 2}', "name": "current-2"},
    ]
    assert [job["name"] for job in filter_current_run_attempt(jobs, 2)] == [
        "current",
        "current-2",
    ]


def test_filter_falls_back_when_attempt_is_not_persisted():
    jobs = [{"data": "{}", "name": "legacy"}]
    assert filter_current_run_attempt(jobs, 2) == jobs


def test_resolve_effective_run_jobs_attempt1_baseline_only_success_overwrites():
    t1 = datetime(2026, 12, 29, 1, 0, 0)
    t2 = datetime(2026, 12, 29, 2, 0, 0)
    t3 = datetime(2026, 12, 29, 3, 0, 0)

    def _job(jid: int, name: str, attempt: int, conclusion: str | None, *, status: str = "completed", ts: datetime = t1):
        return {
            "job_id": jid,
            "run_id": 9001,
            "job_name": name,
            "status": status,
            "conclusion": conclusion,
            "completed_at": ts if status == "completed" else None,
            "started_at": ts,
            "data": f'{{"run_attempt": {attempt}}}',
        }

    jobs = [
        # Pass -> Cancel (re-run all & cancel): Attempt 1 success MUST remain
        _job(101, "pass_then_cancel", 1, "success", ts=t1),
        _job(201, "pass_then_cancel", 2, "cancelled", ts=t2),
        # Pass -> Failure: Attempt 1 success MUST remain
        _job(102, "pass_then_fail", 1, "success", ts=t1),
        _job(202, "pass_then_fail", 2, "failure", ts=t2),
        # Failure -> Success -> Cancel: Success overwrites failure and survives later cancel
        _job(103, "fail_then_pass_then_cancel", 1, "failure", ts=t1),
        _job(203, "fail_then_pass_then_cancel", 2, "success", ts=t2),
        _job(303, "fail_then_pass_then_cancel", 3, "cancelled", ts=t3),
        # Failure -> Cancel: Attempt 1 failure baseline MUST remain
        _job(104, "fail_then_cancel", 1, "failure", ts=t1),
        _job(204, "fail_then_cancel", 2, "cancelled", ts=t2),
        # Failure -> Failure: Attempt 1 failure baseline MUST remain
        _job(105, "fail_then_fail", 1, "failure", ts=t1),
        _job(205, "fail_then_fail", 2, "failure", ts=t2),
        # Cancelled (6h timeout) -> Cancelled (1m): Attempt 1 baseline MUST remain
        _job(106, "cancel_then_cancel", 1, "cancelled", ts=t1),
        _job(206, "cancel_then_cancel", 2, "cancelled", ts=t2),
        # Cancelled -> Failure: actionable failure upgrades earlier cancelled attempt
        _job(107, "cancel_then_fail", 1, "cancelled", ts=t1),
        _job(207, "cancel_then_fail", 2, "failure", ts=t2),
        # Cancelled -> Failure -> Failure: Attempt 2 failure upgrades cancel; Attempt 3 must NOT overwrite Attempt 2
        _job(111, "cancel_then_fail_then_fail", 1, "cancelled", ts=t1),
        _job(211, "cancel_then_fail_then_fail", 2, "failure", ts=t2),
        _job(311, "cancel_then_fail_then_fail", 3, "failure", ts=t3),
        # Cancelled -> Failure -> Cancel: Attempt 2 actionable failure survives later cancel
        _job(112, "cancel_then_fail_then_cancel", 1, "cancelled", ts=t1),
        _job(212, "cancel_then_fail_then_cancel", 2, "failure", ts=t2),
        _job(312, "cancel_then_fail_then_cancel", 3, "cancelled", ts=t3),
        # Cancelled -> Timed out / Startup failure: actionable failures upgrade earlier cancel
        _job(113, "cancel_then_timed_out", 1, "cancelled", ts=t1),
        _job(213, "cancel_then_timed_out", 2, "timed_out", ts=t2),
        _job(114, "cancel_then_startup_failure", 1, "cancelled", ts=t1),
        _job(214, "cancel_then_startup_failure", 2, "startup_failure", ts=t2),
        # Cancelled -> Success: Success overwrites cancelled
        _job(108, "cancel_then_pass", 1, "cancelled", ts=t1),
        _job(208, "cancel_then_pass", 2, "success", ts=t2),
        # Skipped (upstream build failed) -> Failure -> Cancel: first executed attempt (Attempt 2) is baseline
        _job(109, "skip_then_fail_then_cancel", 1, "skipped", ts=t1),
        _job(209, "skip_then_fail_then_cancel", 2, "failure", ts=t2),
        _job(309, "skip_then_fail_then_cancel", 3, "cancelled", ts=t3),
        # Skipped -> Cancelled -> Failure -> Failure: Attempt 3 actionable failure wins over Attempt 2 cancel and Attempt 4 failure
        _job(115, "skip_then_cancel_then_fail_then_fail", 1, "skipped", ts=t1),
        _job(215, "skip_then_cancel_then_fail_then_fail", 2, "cancelled", ts=t2),
        _job(315, "skip_then_cancel_then_fail_then_fail", 3, "failure", ts=t3),
        _job(415, "skip_then_cancel_then_fail_then_fail", 4, "failure", ts=t3),
        # Failure -> In-progress rerun
        _job(110, "fail_then_running", 1, "failure", ts=t1),
        _job(210, "fail_then_running", 2, None, status="in_progress", ts=t2),
        # Cancelled -> In-progress rerun
        _job(116, "cancel_then_running", 1, "cancelled", ts=t1),
        _job(216, "cancel_then_running", 2, None, status="in_progress", ts=t2),
    ]

    completed_view = {j["job_name"]: (j["job_id"], j["conclusion"]) for j in resolve_effective_run_jobs(jobs)}
    assert completed_view == {
        "pass_then_cancel": (101, "success"),
        "pass_then_fail": (102, "success"),
        "fail_then_pass_then_cancel": (203, "success"),
        "fail_then_cancel": (104, "failure"),
        "fail_then_fail": (105, "failure"),
        "cancel_then_cancel": (106, "cancelled"),
        "cancel_then_fail": (207, "failure"),
        "cancel_then_fail_then_fail": (211, "failure"),
        "cancel_then_fail_then_cancel": (212, "failure"),
        "cancel_then_timed_out": (213, "timed_out"),
        "cancel_then_startup_failure": (214, "startup_failure"),
        "cancel_then_pass": (208, "success"),
        "skip_then_fail_then_cancel": (209, "failure"),
        "skip_then_cancel_then_fail_then_fail": (315, "failure"),
        "fail_then_running": (110, "failure"),
        "cancel_then_running": (116, "cancelled"),
    }

    # Live view surfaces actively running rerun for failed/cancelled jobs, while keeping baseline successes
    live_view = {
        j["job_name"]: (j["job_id"], j["status"], j["conclusion"])
        for j in resolve_effective_run_jobs(jobs, prefer_in_progress=True)
    }
    assert live_view["fail_then_running"] == (210, "in_progress", None)
    assert live_view["cancel_then_running"] == (216, "in_progress", None)
    assert live_view["pass_then_cancel"] == (101, "completed", "success")

    # Multi-run helper skips grouping for single-attempt runs and applies live status selectively
    by_run = resolve_effective_jobs_by_run(
        jobs,
        attempt_by_run={9001: 3},
        run_status_by_id={9001: "completed"},
    )
    assert {j["job_name"]: j["job_id"] for j in by_run} == {
        name: jid for name, (jid, _) in completed_view.items()
    }


def test_github_client_get_job_list_supports_optional_filter_mode():
    import asyncio
    from unittest.mock import AsyncMock

    from infrastructure.clients.github_client import GitHubClient

    client = GitHubClient(token="dummy", owner="vllm-project", repo="vllm-ascend")
    recorded_params: list[dict] = []

    async def _fake_request(method, url, params=None, data=None):
        recorded_params.append(dict(params or {}))
        return {"jobs": [{"id": 1}]}

    client._request = AsyncMock(side_effect=_fake_request)  # type: ignore[method-assign]
    try:
        asyncio.run(client.get_job_list(12345))
        asyncio.run(client.get_job_list(12345, filter_mode="all"))
    finally:
        asyncio.run(client.close())

    assert recorded_params[0] == {"per_page": 100, "page": 1}
    assert recorded_params[1] == {"per_page": 100, "page": 1, "filter": "all"}
