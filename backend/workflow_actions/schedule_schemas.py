"""Workflow Actions 定时任务 Cron 解析工具。"""

from apscheduler.triggers.cron import CronTrigger  # type: ignore[import-untyped]

SCHEDULE_TIMEZONE = "Asia/Shanghai"


def cron_trigger(expression: str, timezone: str = SCHEDULE_TIMEZONE) -> CronTrigger:
    try:
        return CronTrigger.from_crontab(expression, timezone=timezone)
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Cron 表达式无效：{exc}") from exc
