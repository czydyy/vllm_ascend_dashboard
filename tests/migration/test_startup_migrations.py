"""Schema compatibility changes must live in the explicit MySQL migration."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from database.migrations.mysql_schema import (
    CREATE_TABLE_MIGRATIONS,
    INDEX_MIGRATIONS,
    INDEX_REPLACEMENTS,
    TABLE_COLUMN_MIGRATIONS,
)


def test_explicit_migration_contains_all_compatibility_columns():
    assert set(TABLE_COLUMN_MIGRATIONS) == {
        "user_login_logs",
        "job_failure_analysis",
        "ci_jobs",
        "workflow_configs",
        "pull_requests",
        "test_cases",
        "daily_failure_records",
        "release_ai_evaluations",
    }
    assert "lifetime_runs" in TABLE_COLUMN_MIGRATIONS["test_cases"]
    assert "author_avatar_base64" in TABLE_COLUMN_MIGRATIONS["pull_requests"]
    assert "materialize_name_regex" in TABLE_COLUMN_MIGRATIONS["workflow_configs"]
    assert "auto_failure_analysis_enabled" in TABLE_COLUMN_MIGRATIONS["workflow_configs"]
    # daily_failure_records: source_branch 缺失会导致 _populate_daily_failure_records
    # 写入报 1054 被静默吞掉，失败跟踪数据停滞。
    assert "source_branch" in TABLE_COLUMN_MIGRATIONS["daily_failure_records"]
    for col in ("problem_description", "dts_ticket", "introduced_pr", "fixed_pr"):
        assert col in TABLE_COLUMN_MIGRATIONS["daily_failure_records"]
    assert "branch" in TABLE_COLUMN_MIGRATIONS["release_ai_evaluations"]
    assert INDEX_MIGRATIONS["release_ai_evaluations"]["ix_release_ai_evaluations_branch"] == "branch"
    assert INDEX_MIGRATIONS["ci_jobs"]["ix_ci_jobs_processing_status"] == "processing_status"
    # 唯一索引替换：daily_failure_records 按 run_id 维度去重，避免同日多场运行互相碰撞。
    df_repl = next(r for r in INDEX_REPLACEMENTS if r["table"] == "daily_failure_records")
    assert df_repl["add"] == "uq_daily_failure_run_wf_job"
    assert df_repl["columns"] == "(run_id, workflow_name, job_name)"
    assert set(df_repl["drop"]) == {
        "uq_daily_failure_date_wf_job",
        "uq_daily_failure_date_branch_wf_job",
    }
    # scheduler_heartbeat 表由独立调度器进程写入，需在显式建表迁移中补齐。
    assert any("scheduler_heartbeat" in stmt for stmt in CREATE_TABLE_MIGRATIONS)
