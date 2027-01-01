"""数据库持久化的 Workflow 定时任务（保留 scheduler 运行时执行路径以兼容存量行）。"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, or_, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from infrastructure.db.base import SessionLocal
from infrastructure.persistence.models import (
    WorkflowActionLog,
    WorkflowActionSchedule,
)
from infrastructure.tasks.scheduler_config import emit_scheduler_reload
from workflow_actions.permissions import require_execution_user
from workflow_actions.schemas import WorkflowActionRequest
from workflow_actions.service import execute_workflow_action

logger = logging.getLogger(__name__)


def _schedule_available():
    return or_(
        WorkflowActionSchedule.running_at.is_(None),
        WorkflowActionSchedule.running_at < func.date_sub(func.utc_timestamp(), text("INTERVAL 15 MINUTE")),
    )


async def _acquire_schedule(db: AsyncSession, schedule_id: int) -> bool:
    result = await db.execute(
        update(WorkflowActionSchedule)
        .where(
            WorkflowActionSchedule.id == schedule_id,
            _schedule_available(),
        )
        .values(running_at=func.utc_timestamp())
    )
    await db.commit()
    return int(getattr(result, "rowcount", 0)) == 1


async def _record_result(
    db: AsyncSession,
    schedule: WorkflowActionSchedule,
    result: dict[str, Any],
) -> None:
    schedule.last_run_at = datetime.now(UTC)  # type: ignore[assignment]
    schedule.running_at = None  # type: ignore[assignment]
    schedule.last_output = result["output"]
    schedule.last_submission_status = result.get("submission_status") or (
        "submitted" if result.get("success") else "failed"
    )
    await db.commit()


async def run_scheduled_task(schedule_id: int) -> None:
    """Revalidate the actual setter after claiming the schedule, before any outgoing call."""
    async with SessionLocal() as db:
        schedule = await db.get(WorkflowActionSchedule, schedule_id)
        if schedule is None or not schedule.enabled:
            return
        if not await _acquire_schedule(db, schedule_id):
            return
        try:
            await db.refresh(schedule)
            if not schedule.enabled:
                schedule.running_at = None
                await db.commit()
                return
            user = await require_execution_user(
                db, schedule.setter_user_id, "actions.command.schedule", "actions.command.dispatch"
            )
            result = await execute_workflow_action(
                db,
                user,
                WorkflowActionRequest(
                    action="dispatch",
                    workflow_path=str(schedule.workflow_path),
                    ref=str(schedule.ref),
                    inputs_yaml=str(schedule.inputs_yaml),
                ),
                require_workflow_permission=False,
                log_source="（定时）",
                retry_delays=(2, 5, 10),
            )
        except PermissionError as exc:
            reason = f"定时计划已暂停：{exc}"
            schedule.enabled = False
            db.add(WorkflowActionLog(username=schedule.setter_username, action="定时计划暂停",
                                     workflow_path=schedule.workflow_path, command_text=reason))
            await emit_scheduler_reload(db)
            result = {"success": False, "output": reason}
        except Exception:
            logger.exception("Scheduled Workflow execution failed: %s", schedule_id)
            await db.rollback()
            result = {
                "success": False,
                "status_code": None,
                "output": "定时触发失败，请查看服务端日志",
                "run_url": None,
            }
        await _record_result(db, schedule, result)
