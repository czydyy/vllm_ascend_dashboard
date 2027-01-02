"""Shared problem-category registry & atomic rename cascade across Daily Failures and AI Analysis."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import String, cast, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from contracts.schemas import (
    DailyFailureProblemCategoriesResponse,
    DailyFailureProblemCategoryItem,
)
from failure_analysis.dsh.analyzer import (
    DEFAULT_AI_CATEGORY_BY_CODE,
    DEFAULT_AI_CATEGORY_OPTIONS,
    AICategoryOption,
)
from infrastructure.persistence.models import (
    CIAnalysisEvaluation,
    DailyFailureRecord,
    JobFailureAnalysis,
    ProjectDashboardConfig,
)

DAILY_FAILURE_PROBLEM_CATEGORIES_CONFIG_KEY = "daily_failure_problem_categories"

DEFAULT_CATEGORY_DESCRIPTION_BY_ID: dict[str, str] = {
    opt.category_id: opt.description for opt in DEFAULT_AI_CATEGORY_OPTIONS if opt.category_id
}

DEFAULT_DAILY_FAILURE_PROBLEM_CATEGORIES: tuple[dict[str, Any], ...] = (
    {
        "id": "cat_code",
        "name": "代码问题",
        "color": "blue",
        "enabled": True,
        "description": DEFAULT_CATEGORY_DESCRIPTION_BY_ID["cat_code"],
    },
    {
        "id": "cat_version",
        "name": "版本配套问题",
        "color": "purple",
        "enabled": True,
        "description": DEFAULT_CATEGORY_DESCRIPTION_BY_ID["cat_version"],
    },
    {
        "id": "cat_environment",
        "name": "环境问题",
        "color": "orange",
        "enabled": True,
        "description": DEFAULT_CATEGORY_DESCRIPTION_BY_ID["cat_environment"],
    },
    {
        "id": "cat_test_case",
        "name": "用例问题",
        "color": "cyan",
        "enabled": True,
        "description": DEFAULT_CATEGORY_DESCRIPTION_BY_ID["cat_test_case"],
    },
    {
        "id": "cat_workflow",
        "name": "workflow执行问题",
        "color": "magenta",
        "enabled": True,
        "description": DEFAULT_CATEGORY_DESCRIPTION_BY_ID["cat_workflow"],
    },
    {
        "id": "cat_unclassified",
        "name": "未能分类",
        "color": "default",
        "enabled": True,
        "description": DEFAULT_CATEGORY_DESCRIPTION_BY_ID["cat_unclassified"],
    },
)

DEFAULT_CATEGORY_ID_BY_NAME: dict[str, str] = {
    item["name"]: item["id"] for item in DEFAULT_DAILY_FAILURE_PROBLEM_CATEGORIES
}
DEFAULT_CATEGORY_NAME_BY_ID: dict[str, str] = {
    item["id"]: item["name"] for item in DEFAULT_DAILY_FAILURE_PROBLEM_CATEGORIES
}

AI_CATEGORY_CODE_TO_ID: dict[str, str] = {
    "code": "cat_code",
    "version_compatibility": "cat_version",
    "environment": "cat_environment",
    "test_case": "cat_test_case",
    "workflow_execution": "cat_workflow",
    "unclassified": "cat_unclassified",
    "insufficient_evidence": "cat_unclassified",
}

BUILTIN_CATEGORY_ID_TO_AI_CODE: dict[str, str] = {
    "cat_code": "code",
    "cat_version": "version_compatibility",
    "cat_environment": "environment",
    "cat_test_case": "test_case",
    "cat_workflow": "workflow_execution",
    "cat_unclassified": "unclassified",
}

_CANN_DEFAULT_AI_DESCRIPTION = (
    "CANN 算子库/算子包（如 cann-*-ops-*）、ACLNN（aclnn*）、AscendCL、GE、TBE、HCCL、"
    "底层错误码（如 EZxxxx/EHxxxx/ELxxxx、Execution_Error）或镜像/Dockerfile 中 CANN 算子包版本缺陷/回退导致的失败。"
)

WELL_KNOWN_CUSTOM_CATEGORY_DESCRIPTIONS: dict[str, str] = {
    "cann": _CANN_DEFAULT_AI_DESCRIPTION,
    "cann问题": _CANN_DEFAULT_AI_DESCRIPTION,
    "cann算子": _CANN_DEFAULT_AI_DESCRIPTION,
    "cann算子问题": _CANN_DEFAULT_AI_DESCRIPTION,
}


def default_category_description(cat_id: str | None, name: str) -> str:
    """Return built-in or well-known domain guidance when a tag has no explicit description."""
    if cat_id and cat_id in DEFAULT_CATEGORY_DESCRIPTION_BY_ID:
        return DEFAULT_CATEGORY_DESCRIPTION_BY_ID[cat_id]
    folded = (name or "").strip().casefold()
    if folded in WELL_KNOWN_CUSTOM_CATEGORY_DESCRIPTIONS:
        return WELL_KNOWN_CUSTOM_CATEGORY_DESCRIPTIONS[folded]
    return ""

ALLOWED_PROBLEM_CATEGORY_COLORS: frozenset[str] = frozenset({
    "blue",
    "purple",
    "orange",
    "cyan",
    "magenta",
    "green",
    "red",
    "geekblue",
    "gold",
    "volcano",
    "lime",
    "default",
})

_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_CATEGORY_SEPARATOR_RE = re.compile(r"[,，;；]")


def split_problem_categories(raw: str | None) -> list[str]:
    """Split comma/semicolon-separated multi-select categories preserving order."""
    if not raw:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for part in re.split(r"[,，;；]+", str(raw)):
        item = part.strip()
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def normalize_problem_categories_str(raw: str | None) -> str | None:
    cats = split_problem_categories(raw)
    if not cats:
        return None
    joined = ",".join(cats)
    if len(joined) > 255:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="实际问题分类总长度不能超过 255 个字符",
        )
    return joined


def derive_legacy_problem_category_id(name: str, used_ids: set[str]) -> str:
    """Derive a deterministic stable ID for pre-existing entries without one."""
    base = DEFAULT_CATEGORY_ID_BY_NAME.get(name) or (
        f"cat_{hashlib.sha1(name.encode('utf-8')).hexdigest()[:12]}"
    )
    candidate = base
    suffix = 2
    while candidate in used_ids:
        candidate = f"{base}_{suffix}"
        suffix += 1
    used_ids.add(candidate)
    return candidate


def generate_problem_category_id(used_ids: set[str]) -> str:
    while True:
        candidate = f"cat_{uuid.uuid4().hex[:12]}"
        if candidate not in used_ids:
            used_ids.add(candidate)
            return candidate


def sanitize_problem_category_color(color: str | None) -> str:
    cleaned = (color or "").strip()
    if cleaned in ALLOWED_PROBLEM_CATEGORY_COLORS or _HEX_COLOR_RE.fullmatch(cleaned):
        return cleaned
    return "default"


def validate_problem_category_items(
    raw_items: list[DailyFailureProblemCategoryItem],
) -> list[DailyFailureProblemCategoryItem]:
    normalized: list[DailyFailureProblemCategoryItem] = []
    seen_names: set[str] = set()
    used_ids: set[str] = set()
    for item in raw_items:
        raw_id = (item.id or "").strip()
        if raw_id:
            if raw_id in used_ids:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"分类 ID「{raw_id}」重复",
                )
            used_ids.add(raw_id)

    for item in raw_items:
        name = item.name.strip()
        if not name:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="分类名称不能为空",
            )
        if name == "__unset__":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="分类名称不能使用系统保留值",
            )
        if _CATEGORY_SEPARATOR_RE.search(name):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"分类名称「{name}」不能包含逗号或分号",
            )
        if name in seen_names:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"分类名称「{name}」重复",
            )
        seen_names.add(name)
        item_id = (item.id or "").strip() or generate_problem_category_id(used_ids)
        description = (item.description or "").strip()[:300]
        normalized.append(
            DailyFailureProblemCategoryItem(
                id=item_id,
                name=name,
                color=sanitize_problem_category_color(item.color),
                enabled=bool(item.enabled),
                description=description,
            )
        )
    return normalized


async def load_daily_failure_problem_categories(
    db: AsyncSession,
) -> DailyFailureProblemCategoriesResponse:
    row = (
        await db.execute(
            select(ProjectDashboardConfig).where(
                ProjectDashboardConfig.config_key == DAILY_FAILURE_PROBLEM_CATEGORIES_CONFIG_KEY
            )
        )
    ).scalar_one_or_none()
    if row is not None and isinstance(row.config_value, dict):
        raw_list = row.config_value.get("items")
        if isinstance(raw_list, list):
            parsed: list[DailyFailureProblemCategoryItem] = []
            seen_names: set[str] = set()
            used_ids: set[str] = set()
            for entry in raw_list:
                if not isinstance(entry, dict):
                    continue
                name = str(entry.get("name") or "").strip()
                if (
                    not name
                    or name == "__unset__"
                    or _CATEGORY_SEPARATOR_RE.search(name)
                    or name in seen_names
                ):
                    continue
                seen_names.add(name)
                raw_id = str(entry.get("id") or "").strip()
                if raw_id and raw_id not in used_ids:
                    item_id = raw_id[:64]
                    used_ids.add(item_id)
                else:
                    item_id = derive_legacy_problem_category_id(name[:40], used_ids)
                if "description" in entry:
                    description = str(entry.get("description") or "").strip()[:300]
                else:
                    description = default_category_description(item_id, name[:40])
                parsed.append(
                    DailyFailureProblemCategoryItem(
                        id=item_id,
                        name=name[:40],
                        color=sanitize_problem_category_color(str(entry.get("color") or "default")),
                        enabled=bool(entry.get("enabled", True)),
                        description=description,
                    )
                )
            return DailyFailureProblemCategoriesResponse(
                items=parsed,
                updated_at=getattr(row, "updated_at", None),
            )
    return DailyFailureProblemCategoriesResponse(
        items=[DailyFailureProblemCategoryItem(**item) for item in DEFAULT_DAILY_FAILURE_PROBLEM_CATEGORIES],
        updated_at=None,
    )


def build_ai_category_options(
    items: list[DailyFailureProblemCategoryItem],
) -> list[AICategoryOption]:
    """Convert configured problem category items into active AI prompt/parser options."""
    options: list[AICategoryOption] = []
    seen_codes: set[str] = set()
    unclassified_item: DailyFailureProblemCategoryItem | None = None

    for item in items:
        if item.id == "cat_unclassified":
            unclassified_item = item
        if not item.enabled:
            continue
        name = item.name.strip()
        if not name:
            continue
        cat_id = (item.id or "").strip()
        builtin_code = BUILTIN_CATEGORY_ID_TO_AI_CODE.get(cat_id)
        code = builtin_code or name
        if code in seen_codes:
            continue
        seen_codes.add(code)
        description = (item.description or "").strip() or default_category_description(cat_id, name)
        options.append(
            AICategoryOption(
                code=code,
                label=name,
                description=description,
                category_id=cat_id,
                is_builtin=builtin_code is not None,
            )
        )

    if "unclassified" not in seen_codes:
        fallback_opt = DEFAULT_AI_CATEGORY_BY_CODE["unclassified"]
        fallback_label = (
            unclassified_item.name.strip()
            if unclassified_item and unclassified_item.name.strip()
            else fallback_opt.label
        )
        fallback_desc = (
            (unclassified_item.description or "").strip()
            if unclassified_item
            else ""
        ) or fallback_opt.description
        options.append(
            AICategoryOption(
                code="unclassified",
                label=fallback_label,
                description=fallback_desc,
                category_id="cat_unclassified",
                is_builtin=True,
            )
        )
    return options


async def load_ai_category_options(db: AsyncSession) -> list[AICategoryOption]:
    """Load enabled problem categories from DB for the CI DSH analysis agent."""
    try:
        configured = await load_daily_failure_problem_categories(db)
        return build_ai_category_options(configured.items)
    except Exception:
        return list(DEFAULT_AI_CATEGORY_OPTIONS)


async def resolve_ai_category_label(
    db: AsyncSession,
    ai_code: str | None,
    *,
    fallback: str | None = None,
) -> str:
    """Resolve an AI classification code or custom category token to the live configured label."""
    cleaned = (ai_code or "").strip()
    cat_id = AI_CATEGORY_CODE_TO_ID.get(cleaned) or DEFAULT_CATEGORY_ID_BY_NAME.get(cleaned)
    try:
        configured = await load_daily_failure_problem_categories(db)
    except Exception:
        configured = None

    if configured is not None:
        if cat_id:
            for item in configured.items:
                if item.id == cat_id and item.name.strip():
                    return item.name.strip()
        if cleaned:
            for item in configured.items:
                if item.name.strip() == cleaned or (item.id and item.id == cleaned):
                    return item.name.strip()
            folded = cleaned.casefold()
            for item in configured.items:
                if item.name.strip().casefold() == folded:
                    return item.name.strip()

    if cat_id and cat_id in DEFAULT_CATEGORY_NAME_BY_ID:
        return DEFAULT_CATEGORY_NAME_BY_ID[cat_id]
    return fallback or cleaned or DEFAULT_CATEGORY_NAME_BY_ID["cat_unclassified"]


async def resolve_special_category_names(
    db: AsyncSession,
) -> tuple[frozenset[str], frozenset[str]]:
    """Return (code_category_names, unclassified_category_names) including live renamed labels."""
    code_names = {"代码问题", "code"}
    unclassified_names = {"", "未能分类", "证据不足", "unclassified", "insufficient_evidence"}
    try:
        configured = await load_daily_failure_problem_categories(db)
    except Exception:
        return frozenset(code_names), frozenset(unclassified_names)
    for item in configured.items:
        if item.id == "cat_code" and item.name.strip():
            code_names.add(item.name.strip())
        elif item.id == "cat_unclassified" and item.name.strip():
            unclassified_names.add(item.name.strip())
    return frozenset(code_names), frozenset(unclassified_names)


def _extract_ledger_ai_category_code(analysis: JobFailureAnalysis) -> str | None:
    ledger = getattr(analysis, "evidence_ledger", None)
    if not isinstance(ledger, dict):
        return None
    cls = ledger.get("classification")
    if not isinstance(cls, dict):
        return None
    raw = str(cls.get("category") or "").strip()
    return raw or None


async def cascade_rename_problem_categories(
    db: AsyncSession,
    rename_map: dict[str, str],
    current_items: list[DailyFailureProblemCategoryItem],
) -> int:
    """Atomically rewrite renamed labels across DailyFailureRecord, JobFailureAnalysis, and CIAnalysisEvaluation."""
    current_name_by_id = {item.id: item.name for item in current_items if item.id}
    active_names = {item.name for item in current_items}
    # Legacy default Chinese names whose built-in ID has been renamed (and not reused by another tag).
    legacy_default_remap: dict[str, str] = {}
    for cat_id, default_name in DEFAULT_CATEGORY_NAME_BY_ID.items():
        live_name = current_name_by_id.get(cat_id)
        if live_name and live_name != default_name and default_name not in active_names:
            legacy_default_remap[default_name] = live_name

    effective_ai_remap = {**legacy_default_remap, **rename_map}
    total_updated = 0

    # 1) DailyFailureRecord (comma-separated multi-select)
    if rename_map:
        prefilter = or_(
            *(
                DailyFailureRecord.problem_category.contains(old_name, autoescape=True)
                for old_name in rename_map
            )
        )
        records = list(
            (
                await db.execute(
                    select(DailyFailureRecord).where(
                        DailyFailureRecord.problem_category.isnot(None),
                        prefilter,
                    )
                )
            )
            .scalars()
            .all()
        )
        for rec in records:
            tokens = split_problem_categories(rec.problem_category)
            if not tokens:
                continue
            new_tokens: list[str] = []
            seen_tokens: set[str] = set()
            changed = False
            for tok in tokens:
                mapped = rename_map.get(tok, tok)
                if mapped != tok:
                    changed = True
                if mapped and mapped not in seen_tokens:
                    seen_tokens.add(mapped)
                    new_tokens.append(mapped)
            if not changed:
                continue
            joined = ",".join(new_tokens)
            if len(joined) > 255:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="重命名后部分历史记录的实际问题分类总长度超过 255 个字符，请缩短标签名称",
                )
            rec.problem_category = joined
            total_updated += 1

    # 2) JobFailureAnalysis (AI analysis reports share the exact same category tags)
    if effective_ai_remap:
        ledger_needles: set[str] = set()
        for old_name in effective_ai_remap:
            ledger_needles.add(old_name)
            escaped = json.dumps(old_name, ensure_ascii=True)[1:-1]
            if escaped != old_name:
                ledger_needles.add(escaped)
        analysis_predicates = [
            JobFailureAnalysis.problem_category.in_(list(effective_ai_remap.keys())),
            *(
                cast(JobFailureAnalysis.evidence_ledger, String).contains(needle, autoescape=True)
                for needle in sorted(ledger_needles)
            ),
        ]
        analyses = list(
            (
                await db.execute(
                    select(JobFailureAnalysis).where(or_(*analysis_predicates))
                )
            )
            .scalars()
            .all()
        )
        for analysis in analyses:
            row_changed = False
            old_val = (analysis.problem_category or "").strip()
            ai_code = _extract_ledger_ai_category_code(analysis)
            cat_id = AI_CATEGORY_CODE_TO_ID.get(ai_code or "")
            if cat_id and cat_id in current_name_by_id:
                new_val = current_name_by_id[cat_id]
            else:
                new_val = effective_ai_remap.get(old_val, old_val)
            if new_val and new_val != old_val:
                analysis.problem_category = new_val[:64]
                row_changed = True

            ledger = getattr(analysis, "evidence_ledger", None)
            if isinstance(ledger, dict) and isinstance(ledger.get("classification"), dict):
                cls = ledger["classification"]
                cls_changed = False
                new_cls = dict(cls)
                raw_cat = str(cls.get("category") or "").strip()
                if raw_cat and raw_cat not in AI_CATEGORY_CODE_TO_ID and raw_cat in effective_ai_remap:
                    mapped_cat = effective_ai_remap[raw_cat]
                    if mapped_cat != raw_cat:
                        new_cls["category"] = mapped_cat
                        cls_changed = True
                raw_sec = cls.get("secondary_categories")
                if isinstance(raw_sec, list) and raw_sec:
                    new_sec: list[str] = []
                    sec_changed = False
                    for entry in raw_sec:
                        token = str(entry).strip()
                        if token and token not in AI_CATEGORY_CODE_TO_ID and token in effective_ai_remap:
                            mapped_sec = effective_ai_remap[token]
                            if mapped_sec != token:
                                sec_changed = True
                            token = mapped_sec
                        if token and token not in new_sec:
                            new_sec.append(token)
                    if sec_changed:
                        new_cls["secondary_categories"] = new_sec
                        cls_changed = True
                if cls_changed:
                    analysis.evidence_ledger = {**ledger, "classification": new_cls}
                    row_changed = True

            if row_changed:
                total_updated += 1

    # 3) CIAnalysisEvaluation (standalone Agent evaluation records)
    if effective_ai_remap:
        eval_rows = list(
            (
                await db.execute(
                    select(CIAnalysisEvaluation).where(
                        or_(
                            CIAnalysisEvaluation.problem_category.in_(list(effective_ai_remap.keys())),
                            CIAnalysisEvaluation.secondary_categories.isnot(None),
                        )
                    )
                )
            )
            .scalars()
            .all()
        )
        for row in eval_rows:
            row_changed = False
            old_val = (row.problem_category or "").strip()
            if old_val in effective_ai_remap:
                new_val = effective_ai_remap[old_val]
                if new_val != old_val:
                    row.problem_category = new_val[:50]
                    row_changed = True
            if isinstance(row.secondary_categories, list) and row.secondary_categories:
                new_sec: list[str] = []
                sec_changed = False
                for entry in row.secondary_categories:
                    s = str(entry).strip()
                    mapped = effective_ai_remap.get(s, s)
                    if mapped != s:
                        sec_changed = True
                    if mapped and mapped not in new_sec:
                        new_sec.append(mapped)
                if sec_changed:
                    row.secondary_categories = new_sec
                    row_changed = True
            if row_changed:
                total_updated += 1

    return total_updated


async def save_daily_failure_problem_categories(
    db: AsyncSession,
    *,
    raw_items: list[DailyFailureProblemCategoryItem],
    updated_by: str,
) -> DailyFailureProblemCategoriesResponse:
    """Persist updated category config and cascade any ID-preserving renames across all tables."""
    previous = await load_daily_failure_problem_categories(db)
    old_name_by_id = {item.id: item.name for item in previous.items if item.id}

    normalized = validate_problem_category_items(raw_items)
    rename_map: dict[str, str] = {}
    for item in normalized:
        if item.id and item.id in old_name_by_id:
            prev_name = old_name_by_id[item.id]
            if prev_name != item.name:
                rename_map[prev_name] = item.name

    now = datetime.now(UTC)
    row = (
        await db.execute(
            select(ProjectDashboardConfig).where(
                ProjectDashboardConfig.config_key == DAILY_FAILURE_PROBLEM_CATEGORIES_CONFIG_KEY
            )
        )
    ).scalar_one_or_none()
    config_payload = {
        "items": [item.model_dump() for item in normalized],
        "updated_by": updated_by,
    }
    if row is None:
        row = ProjectDashboardConfig(
            config_key=DAILY_FAILURE_PROBLEM_CATEGORIES_CONFIG_KEY,
            config_value=config_payload,
            description="每日失败追踪与 AI 分析共享问题分类标签配置",
            updated_at=now,
        )
        db.add(row)
    else:
        row.config_value = config_payload
        row.updated_at = now

    renamed_records = await cascade_rename_problem_categories(db, rename_map, normalized)
    await db.commit()
    await db.refresh(row)
    return DailyFailureProblemCategoriesResponse(
        items=normalized,
        updated_at=getattr(row, "updated_at", now),
        renamed_records=renamed_records,
    )
