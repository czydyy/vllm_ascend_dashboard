import asyncio
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from collector.pr_pipeline import PR_BATCH_COMMIT_SIZE, PRPipelineCollector
from infrastructure.persistence.models import PullRequest

logger = logging.getLogger(__name__)


class PRPipelineHistoricalCollector(PRPipelineCollector):

    async def collect_phase_a(self, owner: str, repo: str) -> int:
        return (await self.collect_historical(owner, repo, ["A"]))["phase_a"]

    async def collect_phase_b(self, owner: str, repo: str, months_back: int = 3) -> int:
        return (await self.collect_historical(owner, repo, ["B"], months_back))["phase_b"]

    async def collect_phase_c(self, owner: str, repo: str, months_back: int = 12) -> int:
        return (await self.collect_historical(owner, repo, ["C"], months_back))["phase_c"]

    async def _collect_window(
        self,
        owner: str,
        repo: str,
        *,
        state: str,
        start: datetime | None,
        end: datetime,
        processed: set[int],
    ) -> int:
        # Updated time is an upper bound on closed/merged time. A PR created
        # years ago but closed in this window must still be considered.
        sort = "updated" if state == "closed" else "created"
        count = 0
        async for page in self.github.iter_pull_request_pages(owner, repo, state=state, sort=sort):
            batch = []
            reached_start = False
            for pr in page:
                stamp = self._parse_datetime(pr.get(f"{sort}_at"))
                if stamp is None:
                    raise ValueError("Missing PR timestamp in historical scan")
                if start and stamp < start:
                    reached_start = True
                    break
                if state == "closed":
                    stamp = self._parse_datetime(pr.get("merged_at") or pr.get("closed_at"))
                    if stamp is None:
                        raise ValueError("Missing PR close time")
                number = pr["number"]
                if number in processed or stamp >= end or (start and stamp < start):
                    continue
                processed.add(number)
                batch.append(pr)

            if batch:
                await self._check_rate_limit_and_wait()
                count += await self._collect_batch(owner, repo, batch)
            if reached_start:
                break
        return count

    async def _reconcile_open(
        self, owner: str, repo: str, end: datetime, processed: set[int],
    ) -> int:
        # Disappearing from a paginated list alone does not prove closure.
        # Verify locally open PRs that were absent from the remote inventory.
        stored = await self.db.scalars(select(PullRequest.pr_number).where(
            PullRequest.owner == owner, PullRequest.repo == repo,
            PullRequest.state == "open", PullRequest.created_at < end,
        ))
        missing = sorted(set(stored) - processed)
        for offset in range(0, len(missing), PR_BATCH_COMMIT_SIZE):
            numbers = missing[offset:offset + PR_BATCH_COMMIT_SIZE]
            await self._check_rate_limit_and_wait()
            rows = [await self.github.get_pr_detail(owner, repo, n) for n in numbers]
            await self._collect_batch(owner, repo, rows)
            processed.update(numbers)
        return len(missing)

    async def collect_historical(
        self,
        owner: str,
        repo: str,
        phases: list[str] | None = None,
        months_back: int = 3,
    ) -> dict[str, int]:
        selected = ["A", "B"] if phases is None else phases
        end = datetime.now(UTC)
        start = end - timedelta(days=months_back * 30)
        processed: set[int] = set()
        results = {}
        if "A" in selected:
            results["phase_a"] = await self._collect_window(
                owner, repo, state="open", start=None, end=end, processed=processed,
            )
            results["phase_a"] += await self._reconcile_open(owner, repo, end, processed)
        if "B" in selected:
            results["phase_b"] = await self._collect_window(
                owner, repo, state="closed", start=start, end=end, processed=processed,
            )
        if "C" in selected:
            # Walk the frozen creation window once, page by page.
            results["phase_c"] = await self._collect_window(
                owner, repo, state="all", start=start, end=end, processed=processed,
            )
        return results

    async def _check_rate_limit_and_wait(self):
        try:
            status = await self.github.get_rate_limit_status()
            core = status.get("core", {})
            remaining = core.get("remaining", 5000)

            if remaining < 500:
                reset_ts = core.get("reset")
                if reset_ts:
                    wait_time = max(0, reset_ts - int(datetime.now(UTC).timestamp()))
                    logger.info(f"Rate limit low ({remaining} remaining), waiting {wait_time}s")
                    await asyncio.sleep(min(wait_time + 10, 3600))
                else:
                    logger.info(f"Rate limit low ({remaining} remaining), waiting 60s")
                    await asyncio.sleep(60)
        except Exception as e:
            logger.warning(f"Failed to check rate limit: {e}")
