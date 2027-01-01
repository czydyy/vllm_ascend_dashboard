"""
Project Dashboard API 路由
提供项目看板配置、Main2Main 升级记录、强行合入历史与仓库缓存维护接口
"""
import logging
from typing import Annotated, Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import get_current_active_admin_user, get_current_user
from api.deps import get_db as get_db_session
from infrastructure.db.base import get_db
from infrastructure.persistence.models import User
from project_dashboard.main2main import read_upgrades

logger = logging.getLogger(__name__)

router = APIRouter()

# This table is shared with credentials, policies and other modules. The
# project board owns only this key; never expose new keys by default.
MODEL_MATRIX_KEY = "model_support_matrix"


@router.get("/main2main/upgrades")
async def get_main2main_upgrades(db: Annotated[AsyncSession, Depends(get_db)]):
    """查询已合入的升级历史与上次采集的上游进展。"""
    return await read_upgrades(db)


@router.put("/model-support-matrix")
async def update_model_support_matrix(
    data: dict[str, Any],
    db: Annotated[Any, Depends(get_db_session)],
    current_user: Annotated[User, Depends(get_current_active_admin_user)]
):
    """
    更新模型支持矩阵

    仅管理员可修改，配置保存在系统设置中
    """
    from sqlalchemy import select

    from infrastructure.persistence.models import ProjectDashboardConfig

    entries = data.get("entries", [])
    featureColumns = data.get("featureColumns")

    # Validate entries
    try:
        validated_entries = []
        for entry in entries:
            validated_entries.append({
                "model_name": entry.get("model_name", ""),
                "series": entry.get("series", "Other"),
                "support": entry.get("support", "supported"),
                "note": entry.get("note"),
                "doc_link": entry.get("doc_link"),
                "weight_format": entry.get("weight_format"),
                "kv_cache_type": entry.get("kv_cache_type"),
                "supported_hardware": entry.get("supported_hardware"),
                "chunked_prefill": entry.get("chunked_prefill"),
                "automatic_prefix_cache": entry.get("automatic_prefix_cache"),
                "lora": entry.get("lora"),
                "speculative_decoding": entry.get("speculative_decoding"),
                "async_scheduling": entry.get("async_scheduling"),
                "tensor_parallel": entry.get("tensor_parallel"),
                "pipeline_parallel": entry.get("pipeline_parallel"),
                "expert_parallel": entry.get("expert_parallel"),
                "data_parallel": entry.get("data_parallel"),
                "prefilled_decode_disaggregation": entry.get("prefilled_decode_disaggregation"),
                "piecewise_aclgraph": entry.get("piecewise_aclgraph"),
                "fullgraph_aclgraph": entry.get("fullgraph_aclgraph"),
                "max_model_len": entry.get("max_model_len"),
                "mlp_weight_prefetch": entry.get("mlp_weight_prefetch"),
            })
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid entry format: {str(e)}",
        )

    # Save to database
    try:
        stmt = select(ProjectDashboardConfig).where(
            ProjectDashboardConfig.config_key == MODEL_MATRIX_KEY
        )
        result = await db.execute(stmt)
        config = result.scalar_one_or_none()

        config_value = {"entries": validated_entries}
        if featureColumns is not None:
            config_value["featureColumns"] = featureColumns

        if config:
            config.config_value = config_value
            config.description = "模型支持矩阵配置"
        else:
            config = ProjectDashboardConfig(
                config_key=MODEL_MATRIX_KEY,
                config_value=config_value,
                description="模型支持矩阵配置",
            )
            db.add(config)

        await db.commit()

        return {"success": True, "message": "模型支持矩阵已更新"}
    except Exception as e:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to save configuration: {str(e)}",
        )


@router.get("/force-merge-records")
async def get_force_merge_records(
    db: Annotated[Any, Depends(get_db_session)],
    current_user: Annotated[User, Depends(get_current_user)]
):
    """
    获取强行合入 PR 的记录

    管理员可查看完整信息，普通用户只能查看记录列表
    """
    from sqlalchemy import select

    from infrastructure.persistence.models import ProjectDashboardConfig

    stmt = select(ProjectDashboardConfig).where(
        ProjectDashboardConfig.config_key == "force_merge_records"
    )
    result = await db.execute(stmt)
    config = result.scalar_one_or_none()

    if not config:
        return {"records": []}

    records = config.config_value.get("records", [])

    # 按时间倒序排列（最新的在前）
    records.sort(key=lambda x: x.get("merged_at", ""), reverse=True)

    return {"records": records}


@router.get("/config")
async def get_dashboard_config(
    db: Annotated[Any, Depends(get_db_session)],
    current_user: Annotated[User, Depends(get_current_active_admin_user)]
):
    """
    仅返回项目看板管理的模型支持矩阵

    仅管理员可访问
    """
    from sqlalchemy import select

    from infrastructure.persistence.models import ProjectDashboardConfig

    stmt = select(ProjectDashboardConfig).where(
        ProjectDashboardConfig.config_key == MODEL_MATRIX_KEY
    )
    result = await db.execute(stmt)
    configs = result.scalars().all()

    return {
        "configs": [
            {
                "id": c.id,
                "config_key": c.config_key,
                "config_value": c.config_value,
                "description": c.description,
                "created_at": c.created_at.isoformat(),
                "updated_at": c.updated_at.isoformat(),
            }
            for c in configs
        ]
    }


async def _queue_ascend_mirror_refresh(
    db: AsyncSession,
    *,
    reason: str,
    priority: int,
) -> list[int]:
    """Queue one refresh for every live Collector node."""
    from infrastructure.tasks.task_manager import TaskManager

    node_ids = (
        await db.execute(
            text(
                """
                SELECT node_id FROM collector_heartbeats
                WHERE running = 1 AND updated_at >= NOW() - INTERVAL 2 MINUTE
                """
            )
        )
    ).scalars().all()
    targets = sorted({str(node_id) for node_id in node_ids if node_id}) or [""]
    request_id = str(uuid4())
    task_ids: list[int] = []
    for node_id in targets:
        task_id = await TaskManager.create_task(
            db,
            "repo_cache_refresh",
            {"repo_type": "ascend", "target_node": node_id or None},
            f"repo_cache_refresh:{reason}:{request_id}:{node_id or 'fallback'}",
            required_capability=f"node:{node_id}" if node_id else "python",
            priority=priority,
        )
        if task_id:
            task_ids.append(task_id)
    await db.commit()
    return task_ids


@router.post("/cache/rebuild")
async def rebuild_local_cache(
    current_user: Annotated[User, Depends(get_current_active_admin_user)],
    db: AsyncSession = Depends(get_db),
):
    """Compatibility endpoint: queue a non-destructive mirror refresh."""
    task_ids = await _queue_ascend_mirror_refresh(db, reason="repair", priority=30)

    return {
        "success": True,
        "status": "queued",
        "task_id": task_ids[0] if task_ids else None,
        "task_ids": task_ids,
        "message": "Repository mirror refresh/verification queued",
    }


@router.post("/github-cache/fix")
async def fix_github_cache(
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Compatibility endpoint: queue a non-destructive mirror refresh."""
    task_ids = await _queue_ascend_mirror_refresh(db, reason="fix", priority=30)

    return {
        "success": True,
        "status": "queued",
        "task_id": task_ids[0] if task_ids else None,
        "task_ids": task_ids,
        "message": "Repository mirror refresh/verification queued",
    }
