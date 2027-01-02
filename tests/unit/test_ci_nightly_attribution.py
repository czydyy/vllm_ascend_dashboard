"""Regressions for the CI/Nightly evidence boundary, without model or GitHub calls."""

from typing import Any

import pytest

from failure_analysis.dsh.analyzer import (
    DEFAULT_AI_CATEGORY_OPTIONS,
    AICategoryOption,
    CIStructuredAnalysis,
    build_ci_dsh_prompt,
    build_storage_payload,
    category_to_zh,
    parse_ci_dsh_output,
)
from failure_analysis.dsh.runtime import CIAnalysisContext

REPO = "vllm-project/vllm-ascend"
GOOD, BAD = "a" * 40, "b" * 40
JOB = f"https://github.com/{REPO}/actions/runs/3/job/11"
PR = f"https://github.com/{REPO}/pull/27832"
PATH = "vllm_ascend/worker/v2/model_runner.py"


def _context(*, baseline: bool = True) -> CIAnalysisContext:
    ctx = CIAnalysisContext(
        repository=REPO, failure_job_id=11, failure_url=JOB, branch="main",
        success_job_id=10 if baseline else None,
        success_url=f"https://github.com/{REPO}/actions/runs/2/job/10" if baseline else "",
    )
    for target, job, sha, conclusion in (("failure", 11, BAD, "failure"), ("success", 10, GOOD, "success")):
        if target == "success" and not baseline:
            continue
        ctx.receipts.extend([
            {"operation": "get_ci_job_context", "job_id": job, "target": target, "repository": REPO,
                 "head_sha": sha, "conclusion": conclusion, "head_branch": "main"},
            {"operation": "search_ci_job_log", "job_id": job, "target": target, "passed": target == "success", "has_lines": True},
        ])
    if baseline:
        ctx.receipts.append({
            "operation": "compare", "repository": REPO, "base": GOOD, "ref": BAD, "page": 1, "status": "ahead",
            "total_commits": 68, "complete": True, "has_more": False, "pr_numbers": [27832],
            "shas": [f"{n:040x}" for n in range(67)] + [BAD],
        })
    ctx.receipts.extend([
        {"operation": "pr_files", "repository": REPO, "ref": "27832", "files": [PATH], "has_patch": True},
        {"operation": "file", "repository": REPO, "ref": BAD, "path": PATH, "has_content": True},
    ])
    return ctx


def _result() -> CIStructuredAnalysis:
    return CIStructuredAnalysis.model_validate({
        "headline": "图捕获时申请的显存超出设备容量", "category": "code",
        "pr_verdict": "confirmed", "culprit_pr_url": PR,
        "comparisons": [{"repository": REPO, "successful_sha": GOOD, "failed_sha": BAD, "commit_count": 30}],
        "candidate_prs": [{
            "confidence": "high", "url": PR, "reason": "输入长度导致分配溢出",
            "evidence": [
                {"kind": "log", "url": JOB, "detail": "OutOfMemoryError"},
                {"kind": "pr", "url": PR, "detail": f"{PATH} 修改了长度计算"},
                {"kind": "code", "url": f"https://github.com/{REPO}/blob/{BAD}/{PATH}#L42",
                 "detail": "输入长度相乘时溢出，错误的申请大小传入算子"},
            ],
        }],
    })


def _report(result: CIStructuredAnalysis, ctx: CIAnalysisContext) -> dict[str, Any]:
    parsed, ok = parse_ci_dsh_output(result.model_dump_json())
    assert ok
    return build_storage_payload(parsed, context=ctx)


def test_confirmed_requires_receipts_and_uses_actual_comparison_count() -> None:
    payload = _report(_result(), _context())
    assert payload["classification"]["culprit_pr_url"] == PR
    assert payload["classification"]["pr_verdict"] == "confirmed"
    assert payload["localization"]["comparisons"][0]["commit_count"] == 68
    assert payload["localization"]["attribution_checked"] is True
    assert "receipts" not in _context().to_json()


@pytest.mark.parametrize(("operation", "changes"), [
    ("compare", {"complete": False}),
    ("compare", {"shas": [BAD]}),
    ("compare", {"status": "diverged"}),
    ("compare", {"pr_numbers": []}),
    ("compare", {"ref": GOOD}),
    ("pr_files", {"files": ["unrelated.py"]}),
    ("pr_files", {"has_patch": False}),
    ("pr_files", {"repository": "vllm-project/vllm"}),
    ("search_ci_job_log", {"passed": False}),
    ("get_ci_job_context", {"head_branch": "releases/v0.34.0"}),
])
def test_unverified_claim_does_not_hide_fault_or_name_a_pr(operation: str, changes: dict[str, Any]) -> None:
    ctx = _context()
    for record in ctx.receipts:
        if record["operation"] == operation:
            record.update(changes)
    report = _report(_result(), ctx)
    assert report["classification"]["headline"] == _result().headline
    assert report["classification"]["pr_verdict"] == "inconclusive"
    assert report["classification"]["culprit_pr_url"] == ""
    assert not (report["localization"] or {}).get("candidate_prs")


def test_inconclusive_does_not_force_candidates_or_promote_a_lead() -> None:
    result = _result()
    result.pr_verdict = "inconclusive"
    lead = result.candidate_prs[0]
    lead.confidence = "medium"
    lead.caveat = "未确定该条件在失败参数下成立"
    result.candidate_prs.extend([lead, lead.model_copy(update={"confidence": "low"})])
    report = _report(result, _context())
    assert report["classification"]["culprit_pr_url"] == ""
    assert len(report["localization"]["candidate_prs"]) == 1
    lead.evidence = []
    assert _report(result, _context())["localization"]["candidate_prs"] == []
    result.candidate_prs = []
    assert _report(result, _context())["classification"]["pr_verdict"] == "inconclusive"


def test_missing_source_file_permits_lead_but_not_confirmation() -> None:
    ctx = _context()
    ctx.receipts.pop()
    report = _report(_result(), ctx)
    assert report["classification"]["pr_verdict"] == "suspected"
    assert report["classification"]["culprit_pr_url"] == ""


def test_unverified_baseline_and_pr_do_not_leak_into_the_conclusion() -> None:
    ctx = _context()
    assert _report(_result(), ctx)["success_url"] == ctx.success_url
    ctx.receipts[:] = [r for r in ctx.receipts if not r.get("passed")]
    result = _result()
    result.headline = "PR #27832 引入回归"
    result.summary = "图捕获时显存不足。由 PR #27832 引入。"
    result.direct_cause = "NPU #5 分配显存失败"
    result.suggestions = ["回退 #27832", f"核对 {PR}", "检查输入长度"]
    result.error_signal = "raw PR #27832 OOM"
    payload = _report(result, ctx)
    assert payload["success_url"] is None
    assert payload["classification"]["headline"] == result.direct_cause
    assert payload["classification"]["summary"] == "图捕获时显存不足。"
    assert payload["classification"]["error_signal"] == result.error_signal
    assert payload["suggestions"] == ["检查输入长度"]
    assert "27832" not in payload["suggestion"]


def test_no_baseline_still_allows_direct_evidence_but_not_head_alone() -> None:
    ctx = _context(baseline=False)
    assert _report(_result(), ctx)["classification"]["pr_verdict"] == "inconclusive"
    ctx.receipts.append({"operation": "associated_prs", "repository": REPO, "ref": BAD, "pr_numbers": [27832]})
    report = _report(_result(), ctx)
    assert report["classification"]["culprit_pr_url"] == PR
    assert not report["localization"]["comparisons"]


def test_dynamic_custom_category_cann_injected_into_prompt_schema_and_parsed() -> None:
    cann_option = AICategoryOption(
        code="CANN",
        label="CANN",
        category_id="cat_cann_001",
        description="CANN 算子包（cann-*-ops-*）、ACLNN（aclnn*）与 EZxxxx 错误码缺陷",
        is_builtin=False,
    )
    options = [*DEFAULT_AI_CATEGORY_OPTIONS, cann_option]
    ctx = CIAnalysisContext(
        repository=REPO,
        failure_job_id=22,
        failure_url=JOB,
        branch="main",
        hardware="A5",
        case_name="qwen3.6-27B-w8a8c8-A5",
    )

    prompt = build_ci_dsh_prompt(
        ctx,
        workflow_name="Nightly-A5",
        job_name="single-node (main, qwen3.6-27B-w8a8c8-A5)",
        categories=options,
    )
    assert "`CANN`" in prompt
    assert "Dockerfile.a5" in prompt
    assert "aclnn" in prompt
    assert '"CANN"' in prompt  # included in JSON schema enum

    raw_output = """```json
{
  "category": "cann",
  "secondary_categories": ["version_compatibility", "CANN", "nonexistent_tag"],
  "reached_test_step": true,
  "headline": "Dockerfile.a5 锁定旧版 CANN 算子包导致 QuantFlashAttn 报 EZ1009",
  "pr_verdict": "not_applicable",
  "direct_cause": "调用 aclnnQuantFlashAttn 报 Execution_Error(EZ1009)",
  "summary": "20261214 版 cann-950-ops-transformer 缺少 Ascend950 QuantFlashAttn 配置。",
  "suggestions": ["升级 Dockerfile.a5 中的 cann-950-ops-transformer 算子包版本"]
}
```"""
    parsed, ok = parse_ci_dsh_output(raw_output, categories=options)
    assert ok is True
    assert parsed.category == "CANN"
    assert parsed.secondary_categories == ["version_compatibility"]
    assert parsed.is_ci_issue is False
    assert category_to_zh(parsed.category, options) == "CANN"

    payload = build_storage_payload(parsed, context=ctx)
    assert payload["classification"]["category"] == "CANN"
    assert payload["classification"]["secondary_categories"] == ["version_compatibility"]


def test_unknown_primary_category_falls_back_to_unclassified_without_losing_structure() -> None:
    raw_output = """{
  "category": "unknown_invented_label",
  "reached_test_step": true,
  "headline": "出现未知错误",
  "summary": "日志中仅见非标准异常。"
}"""
    parsed, ok = parse_ci_dsh_output(raw_output)
    assert ok is True
    assert parsed.category == "unclassified"
    assert parsed.headline == "出现未知错误"
