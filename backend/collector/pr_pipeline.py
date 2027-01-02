import asyncio
import base64
import inspect
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from infrastructure.clients.github_client import GitHubAPIError, GitHubClient, GitHubRateLimitError
from infrastructure.persistence.models import CIResult, ProjectDashboardConfig, PullRequest
from pr_pipeline.rules import (
    CI_FAILED_STATUSES,
    CI_RUNNING_STATUSES,
    PR_CI_EVENTS,
    aggregate_ci_result_rows,
    aggregate_github_checks,
    calculate_pipeline_stage_from_fields,
    calculate_review_status,
    parse_pr_datetime,
    recompute_pr_review_fields,
)

logger = logging.getLogger(__name__)

# MySQL TEXT stores at most 65,535 bytes.  Base64 is ASCII, but the data URI
# prefix and future schema changes need headroom; oversized avatars fall back
# to ``author_avatar_url`` so one large image cannot roll back the whole PR
# batch.
MAX_AVATAR_BASE64_LENGTH = 60_000
PR_BATCH_COMMIT_SIZE = 25
PR_SYNC_STATE_KEY = "pr_pipeline_sync_state"
MAX_PR_CONSECUTIVE_FAILURES = 3
PR_OPEN_REFRESH_DEFAULT_LIMIT = 30
PR_OPEN_REFRESH_RECENT_DAYS = 14
PR_OPEN_RECONCILE_DEFAULT_LIMIT = 100


class PRPipelineCollector:

    def __init__(self, github_client: GitHubClient, db_session: AsyncSession):
        self.github = github_client
        self.db = db_session
        self._avatar_cache: dict[str, str | None] = {}
        self._avatar_client: httpx.AsyncClient | None = None
        self.last_sync_has_more: bool = False

    async def close(self) -> None:
        if self._avatar_client is not None:
            try:
                await self._avatar_client.aclose()
            except Exception:
                pass
            self._avatar_client = None

    async def _download_avatar_base64(
        self,
        avatar_url: str,
        pr_number: int,
        author: str,
    ) -> tuple[bool, str | None]:
        """Download author avatar using a shared AsyncClient and in-memory cache.

        Returns ``(fetched_ok, data_uri_or_none)`` so transient network errors do
        not overwrite an existing cached avatar on update.
        """
        if avatar_url in self._avatar_cache:
            return (True, self._avatar_cache[avatar_url])
        if self._avatar_client is None:
            self._avatar_client = httpx.AsyncClient(
                timeout=10,
                limits=httpx.Limits(max_keepalive_connections=10, max_connections=20),
            )
        try:
            resp = await self._avatar_client.get(avatar_url)
            if resp.status_code == 200:
                content_type = resp.headers.get("content-type", "image/png")
                b64 = base64.b64encode(resp.content).decode("ascii")
                encoded_avatar = f"data:{content_type};base64,{b64}"
                if len(encoded_avatar) <= MAX_AVATAR_BASE64_LENGTH:
                    self._avatar_cache[avatar_url] = encoded_avatar
                    return (True, encoded_avatar)
                logger.debug(
                    "Skipping oversized avatar cache for PR #%s (%d chars)",
                    pr_number,
                    len(encoded_avatar),
                )
                self._avatar_cache[avatar_url] = None
                return (True, None)
            logger.debug(
                "Avatar download returned HTTP %s for PR #%s (%s)",
                resp.status_code,
                pr_number,
                author,
            )
        except Exception as e:
            logger.warning(f"Failed to download avatar for PR #{pr_number} ({author}): {e}")
        return (False, None)

    async def collect_prs(
        self,
        owner: str,
        repo: str,
        since: datetime | None = None,
        days_back: int = 7,
        incremental: bool = False,
        max_items: int | None = None,
        lookback_minutes: int = 15,
    ) -> int:
        self.last_sync_has_more = False
        now = datetime.now(UTC)
        try:
            if not incremental:
                start = since or now - timedelta(days=days_back)
                prs = await self.github.get_pull_requests_by_date_range(owner, repo, start, now)
                return await self._collect_batch(owner, repo, prs)

            state_doc = await self._load_sync_state()
            key = f"{owner}/{repo}"
            previous = state_doc.get(key, {})
            overlap = timedelta(minutes=max(0, lookback_minutes))
            watermark = self._parse_datetime(previous.get("source_updated_at"))
            pending = previous.get("pending") or {}
            start = self._parse_datetime(pending.get("start"))
            end = self._parse_datetime(pending.get("end")) or now
            before = self._parse_datetime(pending.get("before"))
            if start is None:
                start = since or now - timedelta(days=days_back)
                if watermark:
                    # Legacy capped runs stored the oldest item as their watermark.
                    # Replay that range once rather than treating it as complete.
                    start = min(start, watermark - overlap) if previous.get("last_sync_limited") else watermark - overlap

            seen = {
                int(number): datetime.fromisoformat(stamp)
                for number, stamp in previous.get("seen_updates", {}).items()
            }
            failed_attempts: dict[str, int] = {
                str(number): int(attempts)
                for number, attempts in (previous.get("failed_attempts") or {}).items()
                if isinstance(attempts, (int, float)) and int(attempts) > 0
            }
            limit = max_items if max_items and max_items > 0 else None
            # One extra summary distinguishes a full but final page from a
            # truncated window. Only fetch details for the actual batch.
            prs = await self.github.get_pull_requests_by_updated_range(
                owner, repo, start, end,
                max_items=limit + 1 if limit else None,
                resume_before=before,
                seen_updates=seen,
            )
            more = bool(limit and len(prs) > limit)
            batch = prs[:limit]
            count = 0
            failed_at = None
            failure = None
            cursor = None
            try:
                for pr in batch:
                    # The detail call can return a newer version than the list.
                    # Only the list timestamp is a valid continuation boundary.
                    cursor = self._source_updated_at(pr)
                    if cursor is None:
                        raise ValueError("Missing PR update timestamp")
                    num_key = str(pr["number"])
                    try:
                        await self._collect_pr(owner, repo, pr)
                    except GitHubRateLimitError as exc:
                        failed_at = failed_at or cursor
                        failure = exc
                        break
                    except GitHubAPIError as exc:
                        attempts = failed_attempts.get(num_key, 0) + 1
                        if attempts >= MAX_PR_CONSECUTIVE_FAILURES:
                            logger.warning(
                                "Skipping poison-pill PR #%s (updated_at=%s) after %d consecutive GitHub API failures: %s",
                                pr["number"],
                                cursor.isoformat(),
                                attempts,
                                exc,
                            )
                            seen[pr["number"]] = cursor
                            failed_attempts.pop(num_key, None)
                            continue
                        failed_attempts[num_key] = attempts
                        failed_at = failed_at or cursor
                        failure = exc
                        continue
                    seen[pr["number"]] = cursor
                    failed_attempts.pop(num_key, None)
                    count += 1

                # Save the batch and its progress together. Keep the same upper
                # bound while draining: incoming updates belong to the next scan.
                resume = failed_at or (cursor if more else None)
                state: dict[str, Any] = {
                    "last_sync_count": count,
                    "last_sync_limited": resume is not None,
                    "source_updated_at": previous.get("source_updated_at") if resume else end.isoformat(),
                    "last_sync_completed_at": (
                        previous.get("last_sync_completed_at") if resume else datetime.now(UTC).isoformat()
                    ),
                    "seen_updates": {
                        str(number): stamp.isoformat()
                        for number, stamp in seen.items()
                        if stamp >= end - overlap or (resume and stamp <= resume)
                    },
                }
                if failed_attempts:
                    state["failed_attempts"] = failed_attempts
                if previous.get("open_refresh_last_pr") is not None:
                    state["open_refresh_last_pr"] = previous["open_refresh_last_pr"]
                if resume:
                    state["pending"] = {
                        "start": start.isoformat(), "end": end.isoformat(), "before": resume.isoformat(),
                    }
                await self._save_sync_state(key, previous, state)
                await self.db.commit()
            except Exception:
                await self.db.rollback()
                raise
            self.last_sync_has_more = bool(more and failure is None and resume is not None)
            if failure:
                # Durable worker retries the incomplete window. Successful PRs at
                # and below the failed timestamp are skipped on that retry.
                raise failure
            return count
        finally:
            await self.close()

    async def _collect_batch(
        self, owner: str, repo: str, prs: list[dict[str, Any]],
    ) -> int:
        """Process manual and historical batches without advancing the scheduled cursor."""
        try:
            for count, pr in enumerate(prs, 1):
                await self._collect_pr(owner, repo, pr)
                if count % PR_BATCH_COMMIT_SIZE == 0:
                    await self.db.commit()
            if len(prs) % PR_BATCH_COMMIT_SIZE:
                await self.db.commit()
        except Exception:
            await self.db.rollback()
            raise
        return len(prs)

    async def _collect_pr(self, owner: str, repo: str, pr: dict[str, Any]) -> None:
        number = pr["number"]
        need_detail = pr.get("additions") is None
        commits = pr.get("commits")
        need_commits = not isinstance(commits, list)

        tasks: list[tuple[str, Any]] = [("reviews", self.github.get_pr_reviews(owner, repo, number))]
        if need_detail:
            tasks.append(("detail", self.github.get_pr_detail(owner, repo, number)))
        if need_commits:
            tasks.append(("commits", self.github.get_pr_commits(owner, repo, number)))

        raw_results = await asyncio.gather(*(coro for _, coro in tasks), return_exceptions=True)
        rate_limit_exc: BaseException | None = None
        first_exc: BaseException | None = None
        fetched: dict[str, Any] = {}
        for (label, _), value in zip(tasks, raw_results, strict=True):
            if isinstance(value, BaseException):
                if isinstance(value, GitHubRateLimitError) and rate_limit_exc is None:
                    rate_limit_exc = value
                if first_exc is None:
                    first_exc = value
            else:
                fetched[label] = value
        if rate_limit_exc is not None:
            raise rate_limit_exc
        if first_exc is not None:
            raise first_exc

        reviews = fetched["reviews"]
        if need_detail:
            pr = {**pr, **fetched["detail"]}
        if need_commits:
            commits = fetched["commits"]
        pr["commits"] = commits
        # ``get_pr_detail`` already includes additions/deletions/changed_files;
        # avoid an extra paginated ``/files`` call whose payload is never stored.
        if await self._upsert_pr(pr, owner, repo, reviews, []) is None:
            raise ValueError("Invalid PR summary")

    async def _load_sync_state(self) -> dict[str, Any]:
        result = await self.db.execute(
            select(ProjectDashboardConfig).where(
                ProjectDashboardConfig.config_key == PR_SYNC_STATE_KEY
            )
        )
        row = result.scalar_one_or_none()
        value = row.config_value if row else {}
        return dict(value) if isinstance(value, dict) else {}

    async def _save_sync_state(
        self, key: str, previous: dict[str, Any], state: dict[str, Any],
    ) -> None:
        # Lock only for the final write, never while waiting on GitHub.
        # An older task must not roll back another collector's cursor.
        result = await self.db.execute(
            select(ProjectDashboardConfig).where(
                ProjectDashboardConfig.config_key == PR_SYNC_STATE_KEY
            ).with_for_update().execution_options(populate_existing=True)
        )
        row = result.scalar_one_or_none()
        value = row.config_value if row else None
        state_doc = dict(value) if isinstance(value, dict) else {}
        if state_doc.get(key, {}) != previous:
            raise RuntimeError("PR sync progress changed during collection")
        state_doc[key] = state
        if row is None:
            self.db.add(
                ProjectDashboardConfig(
                    config_key=PR_SYNC_STATE_KEY,
                    config_value=state_doc,
                    description="PR pipeline GitHub updated_at watermarks",
                )
            )
        else:
            row.config_value = state_doc

    def _source_updated_at(self, pr: dict[str, Any]) -> datetime | None:
        return self._parse_datetime(pr.get("updated_at") or pr.get("created_at"))

    async def collect_single_pr(
        self,
        owner: str,
        repo: str,
        pr_number: int,
    ) -> PullRequest | None:
        try:
            pr, commits, reviews = await asyncio.gather(
                self.github.get_pr_detail(owner, repo, pr_number),
                self.github.get_pr_commits(owner, repo, pr_number),
                self.github.get_pr_reviews(owner, repo, pr_number),
            )
            pr["commits"] = commits

            db_pr = await self._upsert_pr(pr, owner, repo, reviews, [])

            await self.db.commit()
            return db_pr
        except GitHubRateLimitError as e:
            logger.error(f"Rate limit exceeded for PR #{pr_number}: {e}")
            await self.db.rollback()
            return None
        except GitHubAPIError as e:
            logger.error(f"API error for PR #{pr_number}: {e}")
            await self.db.rollback()
            return None
        except Exception as e:
            logger.error(f"Unexpected error for PR #{pr_number}: {e}", exc_info=True)
            await self.db.rollback()
            return None
        finally:
            await self.close()

    async def _upsert_pr(
        self,
        pr: dict[str, Any],
        owner: str,
        repo: str,
        reviews: list[dict[str, Any]],
        files: list[dict[str, Any]] | None = None,
    ) -> PullRequest | None:
        pr_number = pr.get("number")
        if not pr_number:
            logger.warning("PR missing number, skipping")
            return None

        files = files or []
        user_info = pr.get("user") or {}
        author = user_info.get("login") or ""
        author_avatar_url = user_info.get("avatar_url", "")
        created_at = self._parse_datetime(pr.get("created_at"))
        source_updated_at = self._parse_datetime(pr.get("updated_at")) or created_at
        pr_state = pr.get("state", "open")
        merged_at = self._parse_datetime(pr.get("merged_at")) if pr.get("merged_at") else None
        closed_at = self._parse_datetime(pr.get("closed_at")) if pr.get("closed_at") else None

        if pr.get("merged") or merged_at:
            pr_state = "merged"

        ci_status, ci_workflow_run_id, ci_started_at, ci_completed_at = await self._get_ci_status_for_sha(
            pr.get("head_sha") or (pr.get("head", {}) or {}).get("sha"),
            owner,
            repo,
        )
        review_summary = recompute_pr_review_fields(
            reviews,
            author=author,
            created_at=created_at,
            state=pr_state,
            ci_status=ci_status,
        )
        reviewers_list = review_summary["reviewers"]
        first_review_at = review_summary["first_review_at"]
        first_approved_at = review_summary["first_approved_at"]
        review_status = review_summary["review_status"]
        pipeline_stage = review_summary["pipeline_stage"]

        # Fetch author email from PR commits (best-effort, non-fatal)
        author_email = None
        commit_items = pr.get("commits")
        commits = commit_items if isinstance(commit_items, list) else []
        try:
            if not isinstance(commit_items, list):
                commits = await self.github.get_pr_commits(owner, repo, pr_number)
            if commits:
                for commit in commits:
                    commit_author_login = (commit.get("author") or {}).get("login", "")
                    if not commit_author_login or commit_author_login == author:
                        author_email = (commit.get("commit", {}).get("author", {}).get("email", ""))
                        if author_email:
                            break
        except GitHubRateLimitError:
            raise
        except Exception as e:
            logger.warning(f"Failed to fetch author email for PR #{pr_number}: {e}")

        stmt = select(PullRequest).where(
            PullRequest.pr_number == pr_number,
            PullRequest.owner == owner,
            PullRequest.repo == repo,
        )
        result = await self.db.execute(stmt)
        existing = result.scalar_one_or_none()

        # Download author avatar only when missing or URL changed, and never
        # wipe an existing cached avatar on transient download failures.
        author_avatar_base64: str | None = None
        if author_avatar_url:
            if (
                existing is not None
                and existing.author_avatar_url == author_avatar_url
                and existing.author_avatar_base64
            ):
                author_avatar_base64 = existing.author_avatar_base64
            else:
                fetched_ok, downloaded = await self._download_avatar_base64(
                    author_avatar_url, pr_number, author
                )
                if fetched_ok:
                    author_avatar_base64 = downloaded
                elif existing is not None and existing.author_avatar_url == author_avatar_url:
                    author_avatar_base64 = existing.author_avatar_base64

        head_info = pr.get("head", {}) or {}
        base_info = pr.get("base", {}) or {}

        label_list = [label.get("name", "") for label in (pr.get("labels", []) or []) if isinstance(label, dict)]

        additions = pr.get("additions", 0) or 0
        deletions = pr.get("deletions", 0) or 0
        changed_files = pr.get("changed_files", 0) or 0

        total_additions = sum(f.get("additions", 0) for f in files) if files and additions == 0 else additions
        total_deletions = sum(f.get("deletions", 0) for f in files) if files and deletions == 0 else deletions
        total_changed = len(files) if files and changed_files == 0 else changed_files

        pr_data = {
            "number": pr_number,
            "title": pr.get("title", ""),
            "body": pr.get("body") or "",
            "state": pr.get("state", ""),
            "html_url": pr.get("html_url", ""),
            "created_at": pr.get("created_at", ""),
            "updated_at": pr.get("updated_at", ""),
            "head": head_info,
            "base": base_info,
            "user": user_info,
            "labels": pr.get("labels", []),
            "draft": pr.get("draft", False),
            "mergeable": pr.get("mergeable"),
            "mergeable_state": pr.get("mergeable_state"),
            "merged": pr.get("merged", False),
            "merged_at": pr.get("merged_at"),
            "closed_at": pr.get("closed_at"),
            "additions": total_additions,
            "deletions": total_deletions,
            "changed_files": total_changed,
            "reviews": reviews,
            "commits": commits,
            "files_count": len(files) if files else total_changed,
        }

        if existing:
            existing.title = pr.get("title", "")
            existing.author = author
            existing.author_avatar_url = author_avatar_url
            existing.author_email = author_email or existing.author_email
            existing.author_avatar_base64 = author_avatar_base64
            existing.html_url = pr.get("html_url", "")
            existing.state = pr_state
            existing.is_draft = pr.get("draft", False) or False
            existing.labels = label_list
            existing.head_branch = head_info.get("ref", "")
            existing.head_sha = head_info.get("sha", "")
            existing.base_branch = base_info.get("ref", "")
            existing.additions = total_additions
            existing.deletions = total_deletions
            existing.changed_files = total_changed
            existing.pipeline_stage = pipeline_stage
            existing.review_status = review_status
            existing.reviewers = reviewers_list
            existing.ci_status = ci_status
            existing.ci_workflow_run_id = ci_workflow_run_id
            existing.first_review_at = first_review_at
            existing.first_approved_at = first_approved_at
            existing.ci_started_at = ci_started_at
            existing.ci_completed_at = ci_completed_at
            existing.merged_at = merged_at
            existing.closed_at = closed_at
            if source_updated_at is not None:
                existing.updated_at = source_updated_at
            existing.data = pr_data
            logger.debug(f"Updated PR #{pr_number} for {owner}/{repo}")
            return existing
        else:
            new_pr = PullRequest(
                pr_number=pr_number,
                owner=owner,
                repo=repo,
                title=pr.get("title", ""),
                author=author,
                author_avatar_url=author_avatar_url,
                author_avatar_base64=author_avatar_base64,
                author_email=author_email,
                html_url=pr.get("html_url", ""),
                state=pr_state,
                is_draft=pr.get("draft", False) or False,
                labels=label_list,
                head_branch=head_info.get("ref", ""),
                head_sha=head_info.get("sha", "") or pr.get("head_sha", ""),
                base_branch=base_info.get("ref", ""),
                additions=total_additions,
                deletions=total_deletions,
                changed_files=total_changed,
                pipeline_stage=pipeline_stage,
                review_status=review_status,
                reviewers=reviewers_list,
                ci_status=ci_status,
                ci_workflow_run_id=ci_workflow_run_id,
                first_review_at=first_review_at,
                first_approved_at=first_approved_at,
                ci_started_at=ci_started_at,
                ci_completed_at=ci_completed_at,
                merged_at=merged_at,
                closed_at=closed_at,
                created_at=created_at or datetime.now(UTC),
                updated_at=source_updated_at or datetime.now(UTC),
                data=pr_data,
            )
            self.db.add(new_pr)
            logger.debug(f"Created PR #{pr_number} for {owner}/{repo}")
            return new_pr

    async def refresh_open_pr_states(
        self,
        owner: str,
        repo: str,
        *,
        max_items: int = PR_OPEN_REFRESH_DEFAULT_LIMIT,
        recent_days: int = PR_OPEN_REFRESH_RECENT_DAYS,
    ) -> dict[str, int]:
        """Refresh live CI status and mergeable state for open PRs.

        GitHub does not bump ``PR.updated_at`` when Actions runs finish/rerun
        or when asynchronous mergeability computation settles. This pass keeps
        open PRs accurate without rewriting ``PullRequest.updated_at``.
        """
        if max_items <= 0:
            return {"checked": 0, "updated": 0}

        now = datetime.now(UTC)
        recent_cutoff = now - timedelta(days=max(1, recent_days))
        state_doc = await self._load_sync_state()
        key = f"{owner}/{repo}"
        previous = state_doc.get(key, {})
        last_cursor_pr = int(previous.get("open_refresh_last_pr") or 0)

        # Lightweight projection keeps full commit/review JSON payloads out of memory.
        rows = (
            await self.db.execute(
                select(
                    PullRequest.id,
                    PullRequest.pr_number,
                    PullRequest.ci_status,
                    PullRequest.is_draft,
                    PullRequest.head_sha,
                    PullRequest.updated_at,
                    PullRequest.created_at,
                    PullRequest.data["mergeable"].label("mergeable"),
                    PullRequest.data["mergeable_state"].as_string().label("mergeable_state"),
                ).where(
                    PullRequest.owner == owner,
                    PullRequest.repo == repo,
                    PullRequest.state == "open",
                )
            )
        ).mappings().all()

        if not rows:
            return {"checked": 0, "updated": 0}

        settled_ci = {"success", *CI_FAILED_STATUSES}
        priority_1: list[tuple[float, int, int, bool]] = []
        priority_2: list[tuple[int, int, bool]] = []

        for row in rows:
            ci_val = str(row["ci_status"] or "").strip().lower()
            mergeable_raw = row["mergeable"]
            mergeable_state = str(row["mergeable_state"] or "").strip().lower()
            needs_detail = (
                not row["head_sha"]
                or mergeable_raw is None
                or mergeable_state in ("", "unknown")
            )
            stuck_ci = (not ci_val) or (ci_val in CI_RUNNING_STATUSES) or (ci_val not in settled_ci)
            activity = parse_pr_datetime(row["updated_at"]) or parse_pr_datetime(row["created_at"])
            activity_ts = activity.timestamp() if activity else float("-inf")

            if stuck_ci or needs_detail:
                priority_1.append((activity_ts, int(row["pr_number"]), int(row["id"]), needs_detail))
            elif row["is_draft"] is False and activity is not None and activity >= recent_cutoff:
                priority_2.append((int(row["pr_number"]), int(row["id"]), False))

        priority_1.sort(key=lambda item: (item[0], item[1]), reverse=True)
        selected: list[tuple[int, int, bool]] = [
            (pr_number, row_id, needs_detail)
            for _, pr_number, row_id, needs_detail in priority_1[:max_items]
        ]

        remaining = max_items - len(selected)
        next_cursor_pr = last_cursor_pr
        if remaining > 0 and priority_2:
            priority_2.sort(key=lambda item: item[0])
            after_cursor = [item for item in priority_2 if item[0] > last_cursor_pr]
            before_or_eq = [item for item in priority_2 if item[0] <= last_cursor_pr]
            rotated = (after_cursor + before_or_eq)[:remaining]
            selected.extend(rotated)
            if rotated:
                next_cursor_pr = rotated[-1][0]

        if not selected:
            return {"checked": 0, "updated": 0}

        selected_ids = [row_id for _, row_id, _ in selected]
        needs_detail_by_id = {row_id: needs_detail for _, row_id, needs_detail in selected}
        pr_rows = (
            await self.db.execute(select(PullRequest).where(PullRequest.id.in_(selected_ids)))
        ).scalars().all()
        pr_by_id = {pr.id: pr for pr in pr_rows}

        checked = 0
        updated = 0
        try:
            for idx, (_, row_id, _) in enumerate(selected, 1):
                pr = pr_by_id.get(row_id)
                if pr is None:
                    continue
                changed = False
                try:
                    if needs_detail_by_id.get(row_id):
                        detail = await self.github.get_pr_detail(owner, repo, int(pr.pr_number))
                        if isinstance(detail, dict):
                            changed = self._apply_pr_detail_refresh(pr, detail) or changed
                    if pr.state == "open" and pr.head_sha:
                        ci_status, ci_run_id, ci_started_at, ci_completed_at = (
                            await self._get_ci_status_for_sha(
                                pr.head_sha, owner, repo, prefer_github=True
                            )
                        )
                        if ci_status is not None or ci_run_id is not None:
                            if (
                                pr.ci_status != ci_status
                                or pr.ci_workflow_run_id != ci_run_id
                                or pr.ci_started_at != ci_started_at
                                or pr.ci_completed_at != ci_completed_at
                            ):
                                pr.ci_status = ci_status
                                pr.ci_workflow_run_id = ci_run_id
                                pr.ci_started_at = ci_started_at
                                pr.ci_completed_at = ci_completed_at
                                changed = True
                    new_stage = calculate_pipeline_stage_from_fields(
                        pr.state, pr.ci_status, pr.review_status
                    )
                    if pr.pipeline_stage != new_stage:
                        pr.pipeline_stage = new_stage
                        changed = True
                except GitHubRateLimitError:
                    logger.warning(
                        "Stopping open PR refresh early on rate limit after %d/%d PRs",
                        checked,
                        len(selected),
                    )
                    break
                except GitHubAPIError as exc:
                    logger.warning("Open PR refresh failed for PR #%s: %s", pr.pr_number, exc)
                    continue

                checked += 1
                if changed:
                    updated += 1
                if idx % 10 == 0:
                    await self.db.commit()

            if next_cursor_pr != last_cursor_pr:
                latest_doc = await self._load_sync_state()
                latest_prev = latest_doc.get(key, {})
                new_state = {**latest_prev, "open_refresh_last_pr": next_cursor_pr}
                try:
                    await self._save_sync_state(key, latest_prev, new_state)
                except RuntimeError:
                    # Another concurrent sync updated the cursor; keep refreshed PR rows.
                    pass
            await self.db.commit()
        except Exception:
            await self.db.rollback()
            raise
        finally:
            await self.close()

        return {"checked": checked, "updated": updated}

    def _apply_pr_detail_refresh(self, pr: PullRequest, detail: dict[str, Any]) -> bool:
        """Apply lightweight detail fields (mergeable, labels, head_sha, terminal state) to an ORM PR."""
        changed = False
        new_state = detail.get("state") or pr.state
        merged_at = self._parse_datetime(detail.get("merged_at")) if detail.get("merged_at") else None
        closed_at = self._parse_datetime(detail.get("closed_at")) if detail.get("closed_at") else None
        if detail.get("merged") or merged_at:
            new_state = "merged"

        head_info = detail.get("head") or {}
        base_info = detail.get("base") or {}
        new_head_sha = head_info.get("sha") or pr.head_sha
        new_base_branch = base_info.get("ref") or pr.base_branch
        new_draft = bool(detail.get("draft", pr.is_draft))
        raw_labels = detail.get("labels")
        new_labels = (
            [lbl.get("name", "") for lbl in raw_labels if isinstance(lbl, dict)]
            if isinstance(raw_labels, list)
            else pr.labels
        )
        source_updated = self._parse_datetime(detail.get("updated_at"))

        for attr, value in (
            ("state", new_state),
            ("is_draft", new_draft),
            ("head_sha", new_head_sha),
            ("base_branch", new_base_branch),
            ("labels", new_labels),
            ("merged_at", merged_at or pr.merged_at),
            ("closed_at", closed_at or pr.closed_at),
        ):
            if getattr(pr, attr) != value:
                setattr(pr, attr, value)
                changed = True
        if source_updated is not None and parse_pr_datetime(pr.updated_at) != source_updated:
            pr.updated_at = source_updated
            changed = True

        existing_data = dict(pr.data) if isinstance(pr.data, dict) else {}
        data_updates = {
            "state": detail.get("state", existing_data.get("state", "")),
            "draft": detail.get("draft", existing_data.get("draft", False)),
            "mergeable": detail.get("mergeable"),
            "mergeable_state": detail.get("mergeable_state"),
            "merged": bool(detail.get("merged", existing_data.get("merged", False))),
            "merged_at": detail.get("merged_at", existing_data.get("merged_at")),
            "closed_at": detail.get("closed_at", existing_data.get("closed_at")),
        }
        if isinstance(raw_labels, list):
            data_updates["labels"] = raw_labels
        if detail.get("updated_at"):
            data_updates["updated_at"] = detail["updated_at"]
        if head_info:
            data_updates["head"] = head_info
        if base_info:
            data_updates["base"] = base_info

        if any(existing_data.get(k) != v for k, v in data_updates.items()):
            existing_data.update(data_updates)
            pr.data = existing_data
            changed = True
        return changed

    async def reconcile_open_prs(
        self,
        owner: str,
        repo: str,
        *,
        max_reconcile: int = PR_OPEN_RECONCILE_DEFAULT_LIMIT,
    ) -> dict[str, int]:
        """Reconcile local open PR inventory against GitHub's live open PR list.

        Eliminates ghost open PRs (merged/closed remotely without being caught
        by the incremental window) and pulls in any missing or stale open PRs.
        """
        scan_started_at = datetime.now(UTC)
        remote_open: dict[int, dict[str, Any]] = {}
        try:
            async for page in self.github.iter_pull_request_pages(
                owner, repo, state="open", sort="updated"
            ):
                for pr in page:
                    number = pr.get("number")
                    if number is not None:
                        remote_open[int(number)] = pr

            local_rows = (
                await self.db.execute(
                    select(
                        PullRequest.pr_number,
                        PullRequest.updated_at,
                        PullRequest.head_sha,
                        PullRequest.created_at,
                    ).where(
                        PullRequest.owner == owner,
                        PullRequest.repo == repo,
                        PullRequest.state == "open",
                    )
                )
            ).mappings().all()
            local_open = {int(row["pr_number"]): row for row in local_rows}

            ghost_numbers: list[int] = []
            for number, row in sorted(local_open.items()):
                if number in remote_open:
                    continue
                created_utc = parse_pr_datetime(row["created_at"])
                if created_utc is not None and created_utc >= scan_started_at:
                    continue
                ghost_numbers.append(number)

            reconciled_ghosts = 0
            for idx, number in enumerate(ghost_numbers[:max_reconcile], 1):
                try:
                    detail = await self.github.get_pr_detail(owner, repo, number)
                    await self._collect_pr(owner, repo, detail)
                    reconciled_ghosts += 1
                except GitHubRateLimitError:
                    await self.db.commit()
                    raise
                except GitHubAPIError as exc:
                    logger.warning("Failed to reconcile ghost open PR #%s: %s", number, exc)
                    continue
                if idx % PR_BATCH_COMMIT_SIZE == 0:
                    await self.db.commit()
            if reconciled_ghosts:
                await self.db.commit()

            stale_or_missing: list[dict[str, Any]] = []
            for number, remote_pr in remote_open.items():
                local_row = local_open.get(number)
                if local_row is None:
                    stale_or_missing.append(remote_pr)
                    continue
                remote_sha = (remote_pr.get("head") or {}).get("sha") or ""
                remote_updated = self._source_updated_at(remote_pr)
                local_updated = parse_pr_datetime(local_row["updated_at"])
                if (remote_sha and remote_sha != (local_row["head_sha"] or "")) or (
                    remote_updated is not None
                    and (local_updated is None or remote_updated > local_updated)
                ):
                    stale_or_missing.append(remote_pr)

            synced_open = 0
            for idx, remote_pr in enumerate(stale_or_missing[:max_reconcile], 1):
                try:
                    await self._collect_pr(owner, repo, remote_pr)
                    synced_open += 1
                except GitHubRateLimitError:
                    await self.db.commit()
                    raise
                except GitHubAPIError as exc:
                    logger.warning("Failed to sync open PR #%s during reconcile: %s", remote_pr.get("number"), exc)
                    continue
                if idx % PR_BATCH_COMMIT_SIZE == 0:
                    await self.db.commit()
            if synced_open:
                await self.db.commit()

            return {
                "remote_open": len(remote_open),
                "ghosts_found": len(ghost_numbers),
                "reconciled_ghosts": reconciled_ghosts,
                "synced_open": synced_open,
            }
        except Exception:
            await self.db.rollback()
            raise
        finally:
            await self.close()

    @staticmethod
    def calculate_pipeline_stage(
        pr: dict[str, Any] | None = None,
        db_pr: PullRequest | None = None,
        ci_status: str | None = None,
        review_status: str | None = None,
    ) -> str:
        state = None
        if db_pr:
            state = db_pr.state
            if ci_status is None:
                ci_status = db_pr.ci_status
            if review_status is None:
                review_status = db_pr.review_status
        elif pr:
            state = pr.get("state", "open")
            if pr.get("merged") or pr.get("merged_at"):
                state = "merged"

        return calculate_pipeline_stage_from_fields(state, ci_status, review_status)

    @staticmethod
    def calculate_review_status(reviews: list[dict[str, Any]], author: str = "") -> str:
        return calculate_review_status(reviews, author)

    @classmethod
    def _aggregate_ci_results(
        cls, rows: list[CIResult],
    ) -> tuple[str | None, int | None, datetime | None, datetime | None]:
        return aggregate_ci_result_rows(rows)

    async def _get_ci_status_from_db(
        self,
        head_sha: str,
    ) -> tuple[str | None, int | None, datetime | None, datetime | None]:
        stmt = (
            select(CIResult)
            .where(
                CIResult.head_sha == head_sha,
                CIResult.deleted_at.is_(None),
                or_(CIResult.event.is_(None), CIResult.event.in_(PR_CI_EVENTS)),
            )
            .order_by(
                CIResult.created_at.desc(),
                CIResult.started_at.desc(),
                CIResult.run_id.desc(),
                CIResult.id.desc(),
            )
        )
        result = await self.db.execute(stmt)
        ci_results = list(result.scalars().all())
        if ci_results:
            return self._aggregate_ci_results(ci_results)
        return (None, None, None, None)

    async def _get_ci_status_for_sha(
        self,
        head_sha: str | None,
        owner: str | None = None,
        repo: str | None = None,
        *,
        prefer_github: bool = False,
    ) -> tuple[str | None, int | None, datetime | None, datetime | None]:
        if not head_sha:
            return (None, None, None, None)

        if prefer_github and owner and repo:
            try:
                gh_res = await self._get_ci_status_from_github(owner, repo, head_sha)
                if gh_res[0] is not None:
                    return gh_res
            except GitHubRateLimitError:
                raise
            except Exception as e:
                logger.warning(f"Failed to fetch check runs from GitHub API for SHA {head_sha[:8]}: {e}")

        aggregated = await self._get_ci_status_from_db(head_sha)
        if any(value is not None for value in aggregated):
            return aggregated

        if not prefer_github and owner and repo:
            try:
                ci_status, run_id, started_at, completed_at = await self._get_ci_status_from_github(
                    owner, repo, head_sha
                )
                if ci_status:
                    return (ci_status, run_id, started_at, completed_at)
            except GitHubRateLimitError:
                raise
            except Exception as e:
                logger.warning(f"Failed to fetch check runs from GitHub API for SHA {head_sha[:8]}: {e}")

        return (None, None, None, None)

    async def _get_ci_status_from_github(
        self,
        owner: str,
        repo: str,
        head_sha: str,
    ) -> tuple[str | None, int | None, datetime | None, datetime | None]:
        """Fetch CI status from GitHub Check Runs + Commit Statuses APIs with re-run deduplication."""
        check_runs = await self.github.get_check_runs_for_sha(owner, repo, head_sha)
        commit_statuses: list[dict[str, Any]] = []
        status_fn = getattr(self.github, "get_commit_status_for_sha", None)
        if inspect.iscoroutinefunction(status_fn):
            try:
                combined = await status_fn(owner, repo, head_sha)
                if isinstance(combined, dict) and isinstance(combined.get("statuses"), list):
                    commit_statuses = combined["statuses"]
            except GitHubRateLimitError:
                raise
            except Exception as e:
                logger.warning(f"Failed to fetch commit statuses from GitHub API for SHA {head_sha[:8]}: {e}")
        return aggregate_github_checks(check_runs, commit_statuses)

    def _parse_datetime(self, dt_string: str | None) -> datetime | None:
        if not isinstance(dt_string, str) or not dt_string:
            return None
        try:
            parsed = datetime.fromisoformat(dt_string.replace("Z", "+00:00"))
            return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        except ValueError:
            logger.warning("Invalid PR timestamp")
            return None
