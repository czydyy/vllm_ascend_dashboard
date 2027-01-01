"""
Log Center API Routes — unified log query and source listing.
"""
import logging

from fastapi import APIRouter

from api.deps import CurrentAdminUser, DbSession
from contracts.schemas.logs import (
    LogQueryRequest,
    LogQueryResponse,
    LogSourcesResponse,
)
from log_center.service import LogService

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/sources", response_model=LogSourcesResponse)
async def list_log_sources(db: DbSession, _admin: CurrentAdminUser):
    """获取可用日志源列表及各源条目数"""
    service = LogService()
    return await service.get_sources(db)


@router.post("/query", response_model=LogQueryResponse)
async def query_logs(filters: LogQueryRequest, db: DbSession, _admin: CurrentAdminUser):
    """统一日志查询（分页 + 搜索 + 过滤）"""
    service = LogService()
    return await service.query(filters, db)
