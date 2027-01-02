import json
import logging
import re
from bisect import bisect_right
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, timezone
from math import ceil
from typing import Any

from sqlalchemy import and_, case, desc, extract, func, literal_column, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.types import Unicode

from contracts.schemas.pr_pipeline import (
    PRActivity,
    PRDateBasis,
    PRPipelineContributor,
    PRPipelineContributorsResponse,
    PRPipelineKanban,
    PRPipelineListResponse,
    PRPipelineMetrics,
    PRPipelineOverview,
    PRPipelinePercentileMetric,
    PRPipelineStageDistribution,
    PRPipelineTrendPoint,
    PRPipelineTrendsResponse,
    PullRequestResponse,
)
from infrastructure.persistence.models import CIJob, CIResult, PullRequest, ResourceNpuMetrics
from pr_pipeline.rules import CI_RUNNING_STATUSES, PR_CI_EVENTS, reviewer_login
from tooling.company_detector import COMPANY_DOMAIN_MAP, detect_company

logger = logging.getLogger(__name__)
BEIJING = timezone(timedelta(hours=8))

ACTIVE_CI_JOB_STATUSES = set(CI_RUNNING_STATUSES)
PR_CI_EVENTS_SET = set(PR_CI_EVENTS)
NPU_CARD_PATTERNS = (
    re.compile(r"\b(\d+)\s*cards?\b", re.IGNORECASE),
    # Match runner labels such as ``linux-aarch64-a3-4``.  The lookahead is
    # intentional: ``a3-560t`` is a hardware/cluster name, not 560 cards.
    re.compile(
        r"(?:^|[-_ ])(?:a2b3|a2|a3|310p|npu-static)[-_ ](\d+)(?=$|[-_ ])",
        re.IGNORECASE,
    ),
)


def _stage():
    # Older PRs can be missing the classification. Count and filter them alike.
    return func.coalesce(func.nullif(PullRequest.pipeline_stage, ""), "submitted")


@dataclass(frozen=True)
class _Volume:
    opened: int
    merged: int
    closed: int
    drafts: int
    recent_opened: int
    recent_merged: int
    last_update: datetime | None
    days: int

    @property
    def merge_rate(self) -> float:
        return round(self.merged / max(self.merged + self.closed, 1), 2)

    @property
    def backlog_index(self) -> float:
        pending = self.opened - self.drafts
        return round(pending * self.days / self.recent_merged, 1) if self.recent_merged else float(pending)


class PRPipelineService:

    def __init__(
        self,
        base_branches: Sequence[str] | None = None,
        *,
        start_date: date | None = None,
        end_date: date | None = None,
        all_time: bool = False,
    ):
        # Each request gets its own immutable selection. Scheduled reports use all branches.
        self.base_branches = tuple(dict.fromkeys(b.strip() for b in base_branches or () if b.strip()))
        self.start_date = start_date
        self.end_date = end_date
        self.by_creation = all_time or start_date is not None

    def _repository(self, owner: str, repo: str) -> list[Any]:
        filters = [PullRequest.owner == owner, PullRequest.repo == repo]
        if self.base_branches:
            filters.append(PullRequest.base_branch.in_(self.base_branches))
        return filters

    def _event_filters(self, basis: PRDateBasis, days: int | None = None) -> list[Any]:
        column = {"created": PullRequest.created_at, "merged": PullRequest.merged_at, "closed": PullRequest.closed_at}[basis]
        filters: list[Any] = []
        if basis != "created":
            # GitHub sets closed_at on a merge too. Keep the two outcomes disjoint.
            filters.extend([PullRequest.state == basis, column.is_not(None)])
            if basis == "closed":
                filters.append(PullRequest.merged_at.is_(None))
        if self.start_date and self.end_date:
            # The picker includes the whole last Beijing day. DB timestamps are UTC.
            start = datetime.combine(self.start_date, time.min, BEIJING)
            end = datetime.combine(self.end_date + timedelta(days=1), time.min, BEIJING)
            filters.extend([column >= start.astimezone(UTC), column < end.astimezone(UTC)])
        elif not self.by_creation and days is not None:
            # Scheduled reports and older API clients still use a rolling window.
            filters.append(column >= datetime.now(UTC) - timedelta(days=days))
        return filters

    def _scope(
        self, owner: str, repo: str, days: int | None = None, *, basis: PRDateBasis = "created",
    ) -> list[Any]:
        return self._repository(owner, repo) + self._event_filters(basis, days)

    async def get_activity(self, db: AsyncSession, owner: str, repo: str) -> PRActivity:
        """Each event has its own clock. Use the same predicates for the drill-down."""
        def count_events(basis: PRDateBasis):
            conditions = self._event_filters(basis)
            return func.count(case((and_(*conditions), 1))) if conditions else func.count()

        statement = select(
            count_events("created").label("created"),
            count_events("merged").label("merged"),
            count_events("closed").label("closed"),
        ).where(*self._repository(owner, repo))
        return PRActivity.model_validate((await db.execute(statement)).mappings().one())

    async def get_branches(self, db: AsyncSession, owner: str, repo: str) -> list[str]:
        """All target branches present in this repository's PR records."""
        branch = PullRequest.base_branch
        stmt = select(branch).where(
            PullRequest.owner == owner, PullRequest.repo == repo,
            branch.isnot(None), branch != "",
        ).distinct().order_by(branch)
        return list((await db.execute(stmt)).scalars())

    async def get_overview(
        self,
        db: AsyncSession,
        owner: str,
        repo: str,
        days: int = 30,
    ) -> PRPipelineOverview:
        volume = await self._volume(db, owner, repo, days)

        stage = _stage()
        stmt = select(stage, func.count(PullRequest.id)).where(
            *self._scope(owner, repo),
            PullRequest.state == "open",
        ).group_by(stage)
        result = await db.execute(stmt)
        stage_counts = dict(result.all())

        distribution = PRPipelineStageDistribution(
            submitted=stage_counts.get("submitted", 0),
            reviewing=stage_counts.get("reviewing", 0),
            approved=stage_counts.get("approved", 0),
            ci_running=stage_counts.get("ci_running", 0),
            ci_passed=stage_counts.get("ci_passed", 0),
            ci_failed=stage_counts.get("ci_failed", 0),
            merging=stage_counts.get("merging", 0),
            merged=volume.merged,
            closed=volume.closed,
        )

        backlog_index = volume.backlog_index
        backlog_level = "green" if backlog_index < 1.5 else ("yellow" if backlog_index < 3 else "red")
        avg_first_review = await self._avg_hours(db, owner, repo, "first_review_at", "created_at", days)
        avg_merge = await self._avg_hours(db, owner, repo, "merged_at", "created_at", days)

        return PRPipelineOverview(
            open_count=volume.opened,
            merged_count=volume.merged,
            closed_count=volume.closed,
            draft_count=volume.drafts,
            backlog_index=backlog_index,
            backlog_level=backlog_level,
            merge_rate=volume.merge_rate,
            avg_time_to_first_review_hours=avg_first_review,
            avg_time_to_merge_hours=avg_merge,
            pipeline_stage_distribution=distribution,
            recent_opened_count=volume.recent_opened,
            recent_merged_count=volume.recent_merged,
            last_sync_at=volume.last_update,
        )

    async def get_kanban(
        self,
        db: AsyncSession,
        owner: str,
        repo: str,
        state: str | None = "open",
        include_draft: bool = False,
        limit_per_stage: int = 20,
    ) -> PRPipelineKanban:
        conditions = self._scope(owner, repo)
        if state and state != "all":
            conditions.append(PullRequest.state == state)
        if not include_draft:
            conditions.append(PullRequest.is_draft.is_(False))

        # Limit before loading full PRs and looking up their CI jobs and NPU demand.
        order = (PullRequest.updated_at.desc(), PullRequest.id.desc())
        ranked = select(
            PullRequest.id,
            func.row_number().over(partition_by=_stage(), order_by=order).label("position"),
        ).where(*conditions).subquery()
        stmt = (
            select(PullRequest)
            .join(ranked, ranked.c.id == PullRequest.id)
            .where(ranked.c.position <= limit_per_stage)
            .order_by(*order)
        )
        result = await db.execute(stmt)
        all_prs = result.scalars().all()
        npu_stats = await self._get_npu_stats(db, all_prs)

        stages: dict[str, list[PullRequestResponse]] = {
            "submitted": [], "reviewing": [], "approved": [],
            "ci_running": [], "ci_passed": [], "ci_failed": [],
            "merging": [], "merged": [], "closed": [],
        }

        for pr in all_prs:
            stage = pr.pipeline_stage or "submitted"
            stages.setdefault(stage, []).append(self._pr_response_with_npu(pr, npu_stats))

        return PRPipelineKanban(**stages)

    async def get_list(
        self,
        db: AsyncSession,
        owner: str,
        repo: str,
        state: str | None = None,
        author: str | None = None,
        pipeline_stage: str | None = None,
        review_status: str | None = None,
        ci_status: str | None = None,
        is_draft: bool | None = None,
        base_branch: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        label: str | None = None,
        search: str | None = None,
        sort_by: str = "updated_at",
        sort_order: str = "desc",
        page: int = 1,
        page_size: int = 20,
        date_basis: PRDateBasis = "created",
    ) -> PRPipelineListResponse:
        conditions = self._scope(owner, repo, basis=date_basis)
        if state and state != "all":
            conditions.append(PullRequest.state == state)
        if author:
            conditions.append(PullRequest.author == author)
        if pipeline_stage:
            conditions.append(_stage() == pipeline_stage)
        if review_status:
            conditions.append(PullRequest.review_status == review_status)
        if ci_status:
            conditions.append(PullRequest.ci_status == ci_status)
        if is_draft is not None:
            conditions.append(PullRequest.is_draft == is_draft)
        if base_branch:
            conditions.append(PullRequest.base_branch == base_branch)
        if label:
            labels_text = PullRequest.labels.cast(Unicode)
            utf8_token = json.dumps(label, ensure_ascii=False)
            ascii_token = json.dumps(label, ensure_ascii=True)
            if utf8_token == ascii_token:
                conditions.append(labels_text.contains(utf8_token, autoescape=True))
            else:
                conditions.append(
                    or_(
                        labels_text.contains(utf8_token, autoescape=True),
                        labels_text.contains(ascii_token, autoescape=True),
                    )
                )
        if search:
            term = search.strip()
            if re.fullmatch(r"#?[0-9]{1,18}", term):
                conditions.append(PullRequest.pr_number == int(term.removeprefix("#")))
            else:
                conditions.append(PullRequest.title.icontains(term, autoescape=True))
        if date_from:
            try:
                df = datetime.fromisoformat(date_from).replace(tzinfo=UTC)
                conditions.append(PullRequest.created_at >= df)
            except ValueError:
                pass
        if date_to:
            try:
                dt = datetime.fromisoformat(date_to).replace(tzinfo=UTC)
                conditions.append(PullRequest.created_at <= dt)
            except ValueError:
                pass

        count_stmt = select(func.count(PullRequest.id)).where(*conditions)
        total_result = await db.execute(count_stmt)
        total = total_result.scalar() or 0

        list_columns = [
            PullRequest.id, PullRequest.owner, PullRequest.repo, PullRequest.pr_number,
            PullRequest.title, PullRequest.author, PullRequest.author_avatar_url, PullRequest.html_url,
            PullRequest.state, PullRequest.is_draft, PullRequest.labels, PullRequest.head_sha,
            PullRequest.head_branch, PullRequest.base_branch, PullRequest.pipeline_stage,
            PullRequest.additions, PullRequest.deletions, PullRequest.changed_files,
            PullRequest.review_status, PullRequest.ci_status, PullRequest.ci_workflow_run_id,
            PullRequest.created_at, PullRequest.updated_at, PullRequest.first_review_at,
            PullRequest.first_approved_at, PullRequest.ci_started_at, PullRequest.ci_completed_at,
            PullRequest.closed_at, PullRequest.merged_at,
        ]
        sort_col = {col.key: col for col in list_columns}.get(sort_by, PullRequest.updated_at)
        if sort_order == "desc":
            sort_col = desc(sort_col)

        stmt = (
            select(*list_columns).where(*conditions)
            .order_by(sort_col, PullRequest.id.desc()).offset((page - 1) * page_size).limit(page_size)
        )
        result = await db.execute(stmt)
        # Detail payloads, raw commits, reviewer identities and avatar blobs stay out of list queries.
        prs = [PullRequestResponse.model_validate(row) for row in result.mappings()]
        npu_stats = await self._get_npu_stats(db, prs)
        items = [pr.model_copy(update=npu_stats.get(pr.pr_number, {})) for pr in prs]

        return PRPipelineListResponse(
            total=total,
            items=items,
            page=page,
            page_size=page_size,
        )

    async def get_metrics(
        self,
        db: AsyncSession,
        owner: str,
        repo: str,
        days: int = 30,
    ) -> PRPipelineMetrics:
        conditions = self._scope(owner, repo, days)
        # Use one set of timestamps for the four metrics, the distribution and
        # the slowest PRs. Fetch display fields only for the ten selected IDs.
        stmt = select(
            PullRequest.id,
            PullRequest.created_at,
            PullRequest.first_review_at,
            PullRequest.first_approved_at,
            PullRequest.ci_started_at,
            PullRequest.ci_completed_at,
            case((PullRequest.state == "merged", PullRequest.merged_at)).label("merged_at"),
        ).where(*conditions)
        responses: list[float] = []
        approvals: list[float] = []
        ci_durations: list[float] = []
        merged: list[tuple[float, int]] = []
        for row in await db.execute(stmt):
            if row.first_review_at is not None and row.first_review_at >= row.created_at:
                responses.append((row.first_review_at - row.created_at).total_seconds() / 3600)
                if row.first_approved_at is not None and row.first_approved_at >= row.first_review_at:
                    approvals.append((row.first_approved_at - row.first_review_at).total_seconds() / 3600)
            if (
                row.ci_started_at is not None and row.ci_completed_at is not None
                and row.ci_completed_at >= row.ci_started_at
            ):
                ci_durations.append((row.ci_completed_at - row.ci_started_at).total_seconds() / 3600)
            if row.merged_at is not None and row.merged_at >= row.created_at:
                merged.append(((row.merged_at - row.created_at).total_seconds() / 3600, row.id))

        merged.sort()
        cycle_hours = [hours for hours, _ in merged]
        total_cycle = self._percentile(cycle_hours)
        volume = await self._volume(db, owner, repo, days)
        slowest = await self._slowest_prs(db, conditions, merged[-10:])

        return PRPipelineMetrics(
            first_response_hours=self._percentile(sorted(responses)),
            review_to_approval_hours=self._percentile(sorted(approvals)),
            ci_duration_hours=self._percentile(sorted(ci_durations)),
            merge_hours=total_cycle,
            total_cycle_hours=total_cycle,
            merge_rate=volume.merge_rate,
            backlog_index=volume.backlog_index,
            survival_distribution=self._survival_distribution(cycle_hours),
            slowest_prs=slowest,
        )

    async def get_contributors(
        self,
        db: AsyncSession,
        owner: str,
        repo: str,
        days: int = 30,
        type: str | None = None,
        skip: int = 0,
        limit: int = 20,
        company: str | None = None,
        sort_by: str = "pr_count",
        *,
        include_emails: bool = True,
    ) -> PRPipelineContributorsResponse:
        contributors: list[PRPipelineContributor] = []
        author_total = 0
        reviewer_total = 0

        if type is None or type == "author":
            sortable = {"pr_count", "merged_count", "open_count", "lines_added", "lines_removed"}
            sort_label = sort_by if sort_by in sortable else "pr_count"
            base_stmt = select(
                PullRequest.author,
                func.max(PullRequest.author_avatar_url).label("author_avatar_url"),
                func.max(PullRequest.author_avatar_base64).label("author_avatar_base64"),
                func.max(PullRequest.author_email).label("author_email"),
            ).where(
                *self._scope(owner, repo, days),
            )

            # Company filter at SQL level matching detect_company() exact & subdomain rules.
            email_lower = func.lower(PullRequest.author_email)
            if company == "none":
                all_domain_checks = [
                    expr
                    for domain in COMPANY_DOMAIN_MAP
                    for expr in (
                        email_lower.like(f"%@{domain}"),
                        email_lower.like(f"%@%.{domain}"),
                    )
                ]
                if all_domain_checks:
                    base_stmt = base_stmt.where(
                        PullRequest.author_email.is_(None) | ~or_(*all_domain_checks)
                    )
            elif company:
                matched_domains = [
                    domain for domain, name in COMPANY_DOMAIN_MAP.items() if name == company
                ]
                if matched_domains:
                    base_stmt = base_stmt.where(
                        or_(
                            *(
                                expr
                                for domain in matched_domains
                                for expr in (
                                    email_lower.like(f"%@{domain}"),
                                    email_lower.like(f"%@%.{domain}"),
                                )
                            )
                        )
                    )
                else:
                    base_stmt = base_stmt.where(literal_column("1 = 0"))

            base_stmt = base_stmt.group_by(PullRequest.author)

            # COUNT query for total (wrap GROUP BY in subquery to count groups)
            count_subq = base_stmt.with_only_columns(literal_column("1")).order_by(None).subquery()
            count_stmt = select(func.count()).select_from(count_subq)
            author_total = (await db.execute(count_stmt)).scalar() or 0

            # Data query with aggregates + sort + offset + limit
            data_stmt = base_stmt.add_columns(
                func.count(PullRequest.id).label("pr_count"),
                func.sum(case((PullRequest.state == "merged", 1), else_=0)).label("merged_count"),
                func.sum(PullRequest.additions).label("lines_added"),
                func.sum(PullRequest.deletions).label("lines_removed"),
                func.count(case((PullRequest.state == "open", 1))).label("open_count"),
            ).order_by(desc(sort_label), PullRequest.author.asc())

            if type == "author":
                data_stmt = data_stmt.offset(skip).limit(limit)
            else:
                data_stmt = data_stmt.limit(limit * 5)  # both types: reasonable cap

            result = await db.execute(data_stmt)
            author_rows = result.all()
            # Only internal enrichment needs the full commit payloads and addresses.
            author_emails = {}
            if include_emails:
                author_emails = await self._get_authors_emails(
                    db, owner, repo, [row.author for row in author_rows], days,
                    {row.author: row.author_email for row in author_rows},
                )

            for row in author_rows:
                emails = author_emails.get(row.author, [])
                primary_email = emails[0] if emails else None
                contributors.append(PRPipelineContributor(
                    username=row.author,
                    avatar_url=row.author_avatar_url,
                    emails=emails,
                    primary_email=primary_email,
                    avatar_base64=row.author_avatar_base64,
                    type="author",
                    company=detect_company(primary_email or row.author_email),
                    pr_count=row.pr_count,
                    merged_count=row.merged_count or 0,
                    open_count=row.open_count,
                    lines_added=row.lines_added or 0,
                    lines_removed=row.lines_removed or 0,
                ))

        if type is None or type == "reviewer":
            # Project only the reviews from the source payload. The smaller
            # reviewers snapshot has names/states but often no individual times.
            stmt = select(
                PullRequest.author,
                PullRequest.created_at,
                PullRequest.reviewers,
                PullRequest.data["reviews"].label("reviews"),
            ).where(*self._scope(owner, repo, days))
            review_counts: Counter[str] = Counter()
            response_totals: dict[str, float] = defaultdict(float)
            response_counts: Counter[str] = Counter()
            for row in await db.execute(stmt):
                reviews = row.reviews if isinstance(row.reviews, list) and row.reviews else row.reviewers
                if not isinstance(reviews, list):
                    continue
                counts, first_hours = self._review_activity(row.author, row.created_at, reviews)
                review_counts.update(counts)
                for login, hours in first_hours.items():
                    response_totals[login] += hours
                    response_counts[login] += 1

            companies: dict[str, str | None] = {}
            if review_counts:
                email_stmt = select(
                    PullRequest.author, func.max(PullRequest.author_email),
                ).where(
                    *self._scope(owner, repo, days),
                    PullRequest.author.in_(list(review_counts)),
                    PullRequest.author_email.isnot(None),
                ).group_by(PullRequest.author)
                companies = {login: detect_company(email) for login, email in await db.execute(email_stmt)}

            reviewers = []
            for login, count in review_counts.items():
                affiliation = companies.get(login)
                if company == "华为" and affiliation != company:
                    continue
                if company == "none" and affiliation is not None:
                    continue
                samples = response_counts[login]
                average = round(response_totals[login] / samples, 1) if samples else None
                reviewers.append((login, count, average))

            if sort_by == "avg_first_response_hours":
                reviewers.sort(key=lambda r: (r[2] is None, r[2], -r[1], r[0]))
            else:
                reviewers.sort(key=lambda r: (-r[1], r[0]))
            reviewer_total = len(reviewers)
            start = skip if type == "reviewer" else 0
            for login, count, average in reviewers[start:start + limit]:
                contributors.append(PRPipelineContributor(
                    username=login,
                    type="reviewer",
                    company=companies.get(login),
                    review_count=count,
                    avg_first_response_hours=average,
                ))

        if type is None:
            # Both types: cap each list independently
            author_items = [c for c in contributors if c.type == "author"][:limit]
            reviewer_items = [c for c in contributors if c.type == "reviewer"][:limit]
            contributors = author_items + reviewer_items

        return PRPipelineContributorsResponse(
            total=author_total + reviewer_total,
            items=contributors,
        )

    @staticmethod
    def _review_activity(
        author: str, created_at: datetime, reviews: list[Any],
    ) -> tuple[Counter[str], dict[str, float]]:
        """Count submitted reviews, but give each reviewer only one time sample per PR."""
        created = created_at if created_at.tzinfo else created_at.replace(tzinfo=UTC)
        seen_ids: set[str] = set()
        counts: Counter[str] = Counter()
        first_hours: dict[str, float] = {}
        for review in reviews:
            login = reviewer_login(review, author)
            if login is None:
                continue
            review_id = review.get("id")
            if review_id is not None:
                if str(review_id) in seen_ids:
                    continue
                seen_ids.add(str(review_id))
            counts[login] += 1

            # Missing timestamps stay unknown. The PR's first_review_at can
            # belong to a completely different reviewer.
            timestamp = review.get("submitted_at")
            if not isinstance(timestamp, str):
                continue
            try:
                submitted = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
            except ValueError:
                continue
            if submitted.tzinfo is None:
                submitted = submitted.replace(tzinfo=UTC)
            hours = (submitted - created).total_seconds() / 3600
            if hours >= 0:
                first_hours[login] = min(first_hours.get(login, hours), hours)
        return counts, first_hours

    async def _get_authors_emails(
        self,
        db: AsyncSession,
        owner: str,
        repo: str,
        authors: list[str],
        days: int,
        fallback_emails: dict[str, str | None],
    ) -> dict[str, list[str]]:
        if not authors:
            return {}

        stmt = select(PullRequest.author, PullRequest.data).where(
            *self._scope(owner, repo, days),
            PullRequest.author.in_(authors),
        )
        result = await db.execute(stmt)
        counts_by_author = {author: Counter() for author in authors}

        for author, fallback_email in fallback_emails.items():
            if fallback_email:
                counts_by_author[author][fallback_email] += 1

        for author, data in result.all():
            commits = (data or {}).get("commits") or []
            if not isinstance(commits, list):
                continue
            for commit in commits:
                if not isinstance(commit, dict):
                    continue
                commit_author = commit.get("author") or {}
                login = commit_author.get("login") if isinstance(commit_author, dict) else None
                if login and login != author:
                    continue

                commit_data = commit.get("commit") or {}
                author_data = commit_data.get("author") if isinstance(commit_data, dict) else {}
                email = author_data.get("email") if isinstance(author_data, dict) else None
                if email:
                    counts_by_author[author][email] += 1

        return {
            author: [email for email, _ in counts.most_common()]
            for author, counts in counts_by_author.items()
        }

    async def _creation_trends(self, db: AsyncSession, owner: str, repo: str) -> PRPipelineTrendsResponse:
        """Group outcomes by PR creation date, matching the overview and its drill-downs."""
        # Split UTC dates at 16:00 to get Beijing days on both SQLite and MySQL.
        utc_day = func.date(PullRequest.created_at)
        next_day = case((extract("hour", PullRequest.created_at) >= 16, 1), else_=0)
        stmt = select(utc_day, next_day, PullRequest.state, func.count(PullRequest.id)).where(
            *self._scope(owner, repo),
        ).group_by(utc_day, next_day, PullRequest.state)
        counts: dict[date, Counter[str]] = defaultdict(Counter)
        for day, offset, state, count in (await db.execute(stmt)).all():
            local_day = date.fromisoformat(str(day)) + timedelta(days=offset)
            counts[local_day][state] += count

        start = self.start_date or min(counts, default=None)
        end = self.end_date or datetime.now(BEIJING).date()
        trends = []
        open_total = 0
        while start and start <= end:
            states = counts[start]
            open_total += states["open"]
            trends.append(PRPipelineTrendPoint(
                date=start.isoformat(), opened=sum(states.values()), merged=states["merged"],
                closed=states["closed"], open_total=open_total,
            ))
            start += timedelta(days=1)
        return PRPipelineTrendsResponse(trends=trends, period_days=len(trends))

    async def get_trends(
        self,
        db: AsyncSession,
        owner: str,
        repo: str,
        days: int = 30,
    ) -> PRPipelineTrendsResponse:
        if self.by_creation:
            return await self._creation_trends(db, owner, repo)
        # Keep the existing series of complete UTC days. A PR merged later
        # was still open at preceding day ends. GitHub also sets closed_at on
        # merge, so split the two terminal events before accumulating balances.
        end = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        start = end - timedelta(days=days)
        scope = self._scope(owner, repo)
        opening = select(func.count(PullRequest.id)).where(
            *scope,
            PullRequest.created_at < start,
            (PullRequest.state == "open") | (PullRequest.merged_at >= start) | (PullRequest.closed_at >= start),
        )
        open_total = (await db.execute(opening)).scalar() or 0

        async def daily_counts(column: Any, *conditions: Any) -> dict[str, int]:
            day = func.date(column)
            stmt = select(day, func.count(PullRequest.id)).where(
                *scope, column >= start, column < end, *conditions,
            ).group_by(day)
            return {str(date): count for date, count in (await db.execute(stmt)).all()}

        opened = await daily_counts(PullRequest.created_at)
        merged = await daily_counts(PullRequest.merged_at)
        closed = await daily_counts(PullRequest.closed_at, PullRequest.state == "closed")
        trends: list[PRPipelineTrendPoint] = []
        for i in range(days):
            date = (start + timedelta(days=i)).date().isoformat()
            new, done, declined = opened.get(date, 0), merged.get(date, 0), closed.get(date, 0)
            open_total += new - done - declined
            trends.append(PRPipelineTrendPoint(
                date=date,
                opened=new,
                merged=done,
                closed=declined,
                open_total=open_total,
            ))

        return PRPipelineTrendsResponse(trends=trends, period_days=days)

    async def get_pr_detail(
        self,
        db: AsyncSession,
        owner: str,
        repo: str,
        pr_number: int,
    ) -> PullRequestResponse | None:
        stmt = select(PullRequest).where(
            PullRequest.pr_number == pr_number,
            PullRequest.owner == owner,
            PullRequest.repo == repo,
        )
        result = await db.execute(stmt)
        pr = result.scalar_one_or_none()
        if not pr:
            return None
        npu_stats = await self._get_npu_stats(db, [pr])
        return self._pr_response_with_npu(pr, npu_stats)

    @staticmethod
    def _npu_cards_for_job(job: CIJob) -> float:
        """Extract the requested NPU count from CI job metadata."""
        candidates: list[str] = []
        raw_labels = job.runner_labels
        if raw_labels:
            try:
                labels = json.loads(raw_labels) if isinstance(raw_labels, str) else raw_labels
                if isinstance(labels, list):
                    candidates.extend(str(label) for label in labels)
            except (TypeError, ValueError):
                candidates.append(str(raw_labels))
        candidates.extend(filter(None, [job.job_name, job.runner_name]))

        for candidate in candidates:
            for pattern in NPU_CARD_PATTERNS:
                match = pattern.search(candidate)
                if match:
                    return float(match.group(1))
        return 0.0

    @staticmethod
    def _job_has_pending_npu(job: CIJob) -> bool:
        """Return whether a CI job can still hold or request NPU capacity."""
        conclusion = str(job.conclusion or "").strip().lower()
        if conclusion:
            return False
        status = str(job.status or "").strip().lower()
        return status in ACTIVE_CI_JOB_STATUSES or status in {"", "unknown", "completed"}

    async def _get_npu_stats(
        self,
        db: AsyncSession,
        prs: Sequence[PullRequest | PullRequestResponse],
    ) -> dict[int, dict[str, float | int]]:
        """Return planned, allocated and still-needed NPU cards per PR.

        The latest associated workflow run is the unit of accounting. Only
        unfinished NPU jobs are planned demand; currently running PR pods are
        subtracted from that demand.
        """
        stats = {
            int(pr.pr_number): {
                "planned_npu": 0.0,
                "allocated_npu": 0.0,
                "npu_demand": 0.0,
                "pending_npu_jobs": 0,
            }
            for pr in prs
        }
        if not stats:
            return stats

        sha_to_pr_numbers: dict[str, list[int]] = defaultdict(list)
        explicit_run_by_pr: dict[int, int] = {}
        for pr in prs:
            if pr.head_sha:
                sha_to_pr_numbers[pr.head_sha].append(int(pr.pr_number))
            if pr.ci_workflow_run_id:
                explicit_run_by_pr[int(pr.pr_number)] = int(pr.ci_workflow_run_id)

        run_to_pr_numbers: dict[int, list[int]] = defaultdict(list)
        if sha_to_pr_numbers:
            run_rows = (
                await db.execute(
                    select(CIResult)
                    .where(
                        CIResult.head_sha.in_(list(sha_to_pr_numbers)),
                        CIResult.deleted_at.is_(None),
                    )
                    .order_by(desc(CIResult.created_at), desc(CIResult.started_at))
                )
            ).scalars().all()
            runs_by_sha: dict[str, list[CIResult]] = defaultdict(list)
            for run in run_rows:
                if run.head_sha:
                    runs_by_sha[run.head_sha].append(run)

            for pr in prs:
                pr_number = int(pr.pr_number)
                if not pr.head_sha:
                    continue
                run_id = explicit_run_by_pr.get(pr_number)
                if run_id is None:
                    candidates = runs_by_sha.get(pr.head_sha, [])
                    preferred = [run for run in candidates if run.event in PR_CI_EVENTS_SET]
                    selected = preferred or candidates
                    run_id = selected[0].run_id if selected else None
                if run_id is not None:
                    run_to_pr_numbers[int(run_id)].append(pr_number)

        mapped_pr_numbers = {
            pr_number
            for values in run_to_pr_numbers.values()
            for pr_number in values
        }
        for pr_number, run_id in explicit_run_by_pr.items():
            if pr_number in stats and pr_number not in mapped_pr_numbers:
                run_to_pr_numbers[run_id].append(pr_number)

        if run_to_pr_numbers:
            job_rows = (
                await db.execute(
                    select(CIJob).where(CIJob.run_id.in_(list(run_to_pr_numbers)))
                )
            ).scalars().all()
            for job in job_rows:
                cards = self._npu_cards_for_job(job)
                if cards <= 0 or not self._job_has_pending_npu(job):
                    continue
                for pr_number in run_to_pr_numbers.get(int(job.run_id), []):
                    stats[pr_number]["planned_npu"] += cards
                    stats[pr_number]["pending_npu_jobs"] += 1

        latest_metrics = (
            select(
                ResourceNpuMetrics.cluster_id,
                func.max(ResourceNpuMetrics.collected_at).label("latest_at"),
            )
            .group_by(ResourceNpuMetrics.cluster_id)
            .subquery()
        )
        metric_rows = (
            await db.execute(
                select(ResourceNpuMetrics).join(
                    latest_metrics,
                    and_(
                        ResourceNpuMetrics.cluster_id == latest_metrics.c.cluster_id,
                        ResourceNpuMetrics.collected_at == latest_metrics.c.latest_at,
                    ),
                )
            )
        ).scalars().all()

        seen_pods: set[tuple[int, str, str]] = set()
        for metric in metric_rows:
            pods = metric.top_pods_json or []
            if isinstance(pods, str):
                try:
                    pods = json.loads(pods)
                except (TypeError, ValueError):
                    pods = []
            for pod in pods if isinstance(pods, list) else []:
                if not isinstance(pod, dict) or pod.get("phase") != "Running":
                    continue
                try:
                    pr_number = int(pod.get("pr_number"))
                except (TypeError, ValueError):
                    continue
                if pr_number not in stats:
                    continue
                pod_key = (
                    int(metric.cluster_id),
                    str(pod.get("namespace") or ""),
                    str(pod.get("name") or ""),
                )
                if pod_key in seen_pods:
                    continue
                seen_pods.add(pod_key)
                try:
                    stats[pr_number]["allocated_npu"] += float(pod.get("npu") or 0)
                except (TypeError, ValueError):
                    continue

        for values in stats.values():
            values["planned_npu"] = round(values["planned_npu"], 2)
            values["allocated_npu"] = round(values["allocated_npu"], 2)
            values["pending_npu_jobs"] = int(values["pending_npu_jobs"])
            values["npu_demand"] = round(
                max(values["planned_npu"] - values["allocated_npu"], 0),
                2,
            )
        return stats

    @staticmethod
    def _pr_response_with_npu(
        pr: PullRequest,
        npu_stats: dict[int, dict[str, float | int]],
    ) -> PullRequestResponse:
        response = PullRequestResponse.model_validate(pr)
        return response.model_copy(update=npu_stats.get(int(pr.pr_number), {}))

    async def _volume(self, db: AsyncSession, owner: str, repo: str, days: int) -> _Volume:
        # One snapshot for the cards, draft subset, merge rate and freshness label.
        since = datetime.now(UTC) - timedelta(days=days)
        is_open = PullRequest.state == "open"
        stmt = select(
            func.count(case((is_open, 1))),
            func.count(case((PullRequest.state == "merged", 1))),
            func.count(case((PullRequest.state == "closed", 1))),
            func.count(case((and_(is_open, PullRequest.is_draft.is_(True)), 1))),
            func.count(case((PullRequest.created_at >= since, 1))),
            func.count(case((PullRequest.merged_at >= since, 1))),
            func.min(PullRequest.created_at),
            func.max(PullRequest.updated_at),
        ).where(*self._scope(owner, repo))
        opened, merged, closed, drafts, created, done, first, last = (await db.execute(stmt)).one()
        if self.by_creation:
            created, done = opened + merged + closed, merged
            if self.start_date and self.end_date:
                days = (self.end_date - self.start_date).days + 1
            elif first:
                oldest = first.replace(tzinfo=UTC) if first.tzinfo is None else first
                days = max(1, (datetime.now(BEIJING).date() - oldest.astimezone(BEIJING).date()).days + 1)
        return _Volume(opened, merged, closed, drafts, created, done, last, days)

    async def _avg_hours(
        self,
        db: AsyncSession,
        owner: str,
        repo: str,
        end_col: str,
        start_col: str,
        days: int,
    ) -> float | None:
        end = getattr(PullRequest, end_col)
        start = getattr(PullRequest, start_col)
        stmt = select(end, start).where(
            *self._scope(owner, repo, days),
            end >= start,
        )
        if end_col == "merged_at":
            stmt = stmt.where(PullRequest.state == "merged")
        total_hours = 0.0
        count = 0
        for finished, started in await db.execute(stmt):
            total_hours += (finished - started).total_seconds() / 3600
            count += 1
        return round(total_hours / count, 1) if count else None

    @staticmethod
    def _percentile(values: Sequence[float]) -> PRPipelinePercentileMetric:
        """Summarize sorted hours without rounding individual samples."""
        if not values:
            return PRPipelinePercentileMetric(p50=None, p90=None, avg=None, count=0)

        n = len(values)
        avg = round(sum(values) / n, 1)
        p50 = round((values[(n - 1) // 2] + values[n // 2]) / 2, 1)
        # Nearest-rank P90 is one-based, e.g. the ninth of ten observations.
        p90 = round(values[ceil(n * 0.9) - 1], 1)
        return PRPipelinePercentileMetric(p50=p50, p90=p90, avg=avg, count=n)

    @staticmethod
    async def _slowest_prs(
        db: AsyncSession,
        conditions: Sequence[Any],
        slowest: list[tuple[float, int]],
    ) -> list[dict]:
        if not slowest:
            return []
        stmt = select(
            PullRequest.id,
            PullRequest.pr_number,
            PullRequest.title,
            PullRequest.author,
            PullRequest.author_avatar_url,
            PullRequest.html_url,
        ).where(*conditions, PullRequest.id.in_([pr_id for _, pr_id in slowest]))
        by_id = {row.id: row for row in await db.execute(stmt)}
        return [
            {
                "pr_number": row.pr_number,
                "title": row.title,
                "author": row.author,
                "author_avatar_url": row.author_avatar_url,
                "html_url": row.html_url,
                "hours": round(hours, 1),
            }
            for hours, pr_id in reversed(slowest)
            if (row := by_id.get(pr_id)) is not None
        ]

    @staticmethod
    def _survival_distribution(hours_list: Sequence[float]) -> list[dict[str, Any]]:
        if not hours_list:
            return []

        n = len(hours_list)
        distribution = []
        for day in range(0, 31):
            threshold_hours = day * 24
            count_merged_by_day = bisect_right(hours_list, threshold_hours)
            cumulative_percent = round(count_merged_by_day / n * 100, 1)
            distribution.append({
                "day": day,
                "hours_threshold": threshold_hours,
                "cumulative_percent": cumulative_percent,
                "count": count_merged_by_day,
            })

        return distribution
