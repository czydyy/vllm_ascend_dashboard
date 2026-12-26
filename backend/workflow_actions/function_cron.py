from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update

from infrastructure.db.base import SessionLocal
from infrastructure.persistence.models import WorkflowActionLog
from workflow_actions.function_models import FunctionRun, PythonFunction
from workflow_actions.permissions import require_function_user
from workflow_actions.schedule_schemas import cron_trigger


def next_occurrence(expression: str | None, now: datetime) -> datetime | None:
    if not expression:
        return None
    fire = cron_trigger(expression).get_next_fire_time(None, now + timedelta(microseconds=1))
    if fire is None:
        raise ValueError("Cron 表达式没有未来的触发时间")
    return fire.astimezone(UTC).replace(tzinfo=None)


async def enqueue_due_functions() -> None:
    now = datetime.now(UTC)
    async with SessionLocal() as db:
        due = await db.scalars(select(PythonFunction)
                               .where(PythonFunction.enabled.is_(True), PythonFunction.next_run_at <= now.replace(tzinfo=None))
                               .order_by(PythonFunction.next_run_at, PythonFunction.id)
                               .limit(100).with_for_update(skip_locked=True))
        for item in due:
            try:
                owner = await require_function_user(db, item.setter_user_id, scheduled=True)
            except PermissionError as exc:
                # Pause persistently, rather than queue the same unowned invocation every minute.
                reason = f"定时函数已暂停：{exc}"
                item.enabled, item.next_run_at = False, None
                run = FunctionRun(user_id=item.setter_user_id, username=item.updated_by, source="",
                                  event={}, status="failed", output=reason, is_scheduled=True)
                db.add(run)
                await db.flush()
                db.add(WorkflowActionLog(username=item.updated_by, action="定时函数暂停", workflow_path="",
                                         command_text=f"{item.name} (#{run.id}) {reason}"))
                continue
            run = FunctionRun(user_id=owner.id, username=owner.username, source=item.source,
                              event={}, status="queued", is_scheduled=True)
            db.add(run)
            await db.flush()
            db.add(WorkflowActionLog(username=owner.username, action="定时运行函数", workflow_path="",
                                     command_text=f"定时运行函数 {item.name} (#{run.id})"))
            await db.execute(update(PythonFunction).where(PythonFunction.id == item.id).values(
                next_run_at=next_occurrence(item.cron, now), updated_at=PythonFunction.updated_at,
            ))
        await db.commit()
