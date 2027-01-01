"""ModelFoMaster（模型-FO 映射主库）单元测试。

覆盖：
1. 纯函数 _parse_model_and_yaml（test_model 拆分）
2. 报告 builder 静态方法 _lookup_model_fo（yaml 优先 → model 小写）
3. 报告 builder 实例方法 _query_model_fo_master

DB 相关用例需要可用 MySQL（tests/mysql_test_db.py 的 TEST_DATABASE_URL），
无数据库时 pytest 阶段会因 fixture 连接失败而报错，属预期（CI 已具备）。
"""
from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from infrastructure.persistence.models import ModelFoMaster
from reporting.ci_daily_report_builder import (
    CIDailyReportBuilder,
    _parse_model_and_yaml,
)


def _master(
    suite: str = "A2",
    node_type: str = "单机",
    test_yaml: str = "Qwen3-30B-A3B-BF16-A2.yaml",
    model_name: str = "qwen3-30b-a3b-bf16-a2-performance",
    coverage_hardware: str | None = "A2单机",
    model_fo: str = "张三 12345678",
    enabled: bool = True,
) -> ModelFoMaster:
    return ModelFoMaster(
        suite=suite,
        node_type=node_type,
        test_yaml=test_yaml,
        model_name=model_name,
        coverage_hardware=coverage_hardware,
        model_fo=model_fo,
        enabled=enabled,
    )


# ---------------------------------------------------------------------------
# 纯函数：test_model 拆分
# ---------------------------------------------------------------------------


def test_parse_model_and_yaml_yaml_suffix():
    assert _parse_model_and_yaml("Foo.yaml") == ("Foo", "Foo.yaml")
    assert _parse_model_and_yaml("Bar.yml") == ("Bar", "Bar.yml")


def test_parse_model_and_yaml_no_suffix():
    assert _parse_model_and_yaml("plain-model") == ("plain-model", None)


def test_parse_model_and_yaml_none():
    assert _parse_model_and_yaml(None) == (None, None)
    assert _parse_model_and_yaml("   ") == (None, None)


# ---------------------------------------------------------------------------
# 纯函数：fallback 查询
# ---------------------------------------------------------------------------


def test_builder_lookup_model_fo_same_semantics():
    m = {"yaml:m1.yaml": "FO-yaml", "model:model-1": "FO-model"}
    lk = CIDailyReportBuilder._lookup_model_fo
    assert lk(m, "m1.yaml", "model-1") == "FO-yaml"
    assert lk(m, None, "MODEL-1") == "FO-model"
    assert lk(m, None, None) is None


# ---------------------------------------------------------------------------
# DB：报告 builder 实例方法 master 查询
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_builder_query_model_fo_master(master_session):
    db: AsyncSession = master_session
    db.add(_master(
        suite="A2", node_type="单机",
        test_yaml="m1.yaml", model_name="model-1",
        model_fo="FO-1",
    ))
    db.add(_master(
        suite="A3", node_type="单机",
        test_yaml="m2.yaml", model_name="Model-2",
        model_fo="FO-2",
    ))
    # disabled 记录不应命中
    db.add(_master(
        suite="A4", node_type="单机",
        test_yaml="m3.yaml", model_name="model-3",
        model_fo="FO-3", enabled=False,
    ))
    await db.commit()

    builder = CIDailyReportBuilder(db)
    mapping = await builder._query_model_fo_master({"m1.yaml", "m2.yaml", "m3.yaml"}, {"MODEL-2"})
    assert mapping.get("yaml:m1.yaml") == "FO-1"
    assert mapping.get("model:model-2") == "FO-2"
    assert "yaml:m3.yaml" not in mapping
    assert "model:model-3" not in mapping
