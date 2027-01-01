from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException, Query

from api.deps import CurrentUser, DbSession
from npu_queue.replay import load_dashboard_replay
from npu_queue.service import build_dashboard
from npu_queue.snapshots import physical_queue_detail, physical_queue_trend

router = APIRouter()


@router.get("/dashboard")
async def get_npu_queue_dashboard(
    db: DbSession,
    current_user: CurrentUser,
    consumption_pool: str | None = Query(None),
    consumption_days: int = Query(7, ge=1, le=7),
):
    """Real CI queue read model; unknown mappings are excluded, never zeroed."""
    replay = load_dashboard_replay()
    if replay:
        return replay["queueDashboard"]
    return await build_dashboard(
        db,
        consumption_pool=consumption_pool,
        consumption_days=consumption_days,
    )


@router.get("/trend")
async def get_npu_queue_trend(
    db: DbSession,
    current_user: CurrentUser,
    pool: str | None = None,
    hours: int = Query(24, ge=1, le=168),
):
    now = datetime.now(UTC)
    trend = await physical_queue_trend(db, now=now, hours=hours, pool=pool)
    points = []
    for captured_at, counts in trend:
        timestamp = (
            captured_at.replace(tzinfo=UTC)
            if captured_at.tzinfo is None
            else captured_at.astimezone(UTC)
        )
        points.append({"capturedAt": timestamp.isoformat(), **counts})
    return {
        "pool": pool,
        "hours": hours,
        "points": points,
        "latestCapturedAt": points[-1]["capturedAt"] if points else None,
    }


@router.get("/trend/detail")
async def get_npu_queue_trend_detail(
    db: DbSession,
    current_user: CurrentUser,
    captured_at: datetime = Query(...),
    pool: str | None = None,
):
    if captured_at.tzinfo is None:
        raise HTTPException(status_code=422, detail="captured_at must include a timezone")
    detail = await physical_queue_detail(db, captured_at=captured_at, pool=pool)
    if detail is None:
        raise HTTPException(status_code=404, detail="no resource snapshot is available at this time")
    actual_time, counts, pods = detail
    return {
        "pool": pool,
        "capturedAt": actual_time.isoformat(),
        **counts,
        "pods": pods,
    }
