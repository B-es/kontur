"""HTTP adapters for GitHub, GitLab and Gitea (S1).

Only read-only endpoints needed by the prototype are implemented.  The
adapters share a small pagination helper; authentication is a bearer token.
"""

from __future__ import annotations

from datetime import datetime, timezone
import time
from typing import Any, Iterable
from urllib.parse import quote

from ..ports.platform import (
    PlatformComment,
    PlatformIssue,
    PlatformPullRequest,
    PlatformReview,
    PlatformRun,
    PlatformSourceError,
)

try:  # httpx is an optional dependency; importing the module stays cheap
    import httpx
except Exception:  # pragma: no cover - exercised only without httpx
    httpx = None  # type: ignore[assignment]


def _iso(value: str | None) -> str:
    if not value:
        return ""
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class HttpPlatformSource:
    name = "http"
    page_size = 100
    max_pages = 100

    def __init__(
        self,
        repo: str,
        *,
        token: str = "",
        base_url: str,
        client: Any | None = None,
        timeout: float = 30.0,
    ) -> None:
        if httpx is None:
            raise PlatformSourceError("httpx is required for platform adapters")
        self.repo = repo
        self.token = token
        self.base_url = base_url.rstrip("/")
        self._client = client or httpx.Client(timeout=timeout)
        self._headers = {
            "Accept": "application/json",
            "User-Agent": "kontur-prototype/0.1",
        }
        if token:
            self._headers["Authorization"] = f"Bearer {token}"

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        url = path if path.startswith("http") else f"{self.base_url}{path}"
        last_error = ""
        for attempt in range(4):
            try:
                response = self._client.get(url, headers=self._headers, params=params)
            except Exception as exc:  # httpx transport and timeout errors
                raise PlatformSourceError(f"{self.name} request failed: {exc}") from exc
            if response.status_code < 400:
                return response.json()
            last_error = f"{response.status_code}: {response.text[:300]}"
            if response.status_code == 429 or response.status_code >= 500:
                retry_after = response.headers.get("Retry-After", "")
                try:
                    delay = float(retry_after)
                except (TypeError, ValueError):
                    delay = min(2.0 ** attempt, 8.0)
                time.sleep(max(0.0, min(delay, 10.0)))
                continue
            raise PlatformSourceError(f"{self.name} {url} returned {last_error}")
        raise PlatformSourceError(f"{self.name} {url} rate limit exhausted: {last_error}")

    def _paginate(self, path: str, params: dict[str, Any] | None = None) -> Iterable[dict[str, Any]]:
        page = 1
        params = dict(params or {})
        params.setdefault("per_page", self.page_size)
        while page <= self.max_pages:
            params["page"] = page
            data = self._get(path, params)
            if not isinstance(data, list) or not data:
                return
            yield from data
            if len(data) < int(params["per_page"]):
                return
            page += 1


class GitHubSource(HttpPlatformSource):
    name = "github"

    def __init__(self, repo: str, *, token: str = "", base_url: str = "https://api.github.com", client=None):
        super().__init__(repo, token=token, base_url=base_url, client=client)

    @property
    def _repo(self) -> str:
        return self.repo

    def pull_requests(self, since: str | None = None) -> Iterable[PlatformPullRequest]:
        for item in self._paginate(
            f"/repos/{self._repo}/pulls",
            {"state": "all", "sort": "updated", "direction": "asc"},
        ):
            updated = _iso(item.get("updated_at"))
            if since and updated and updated < since:
                continue
            yield PlatformPullRequest(
                number=int(item["number"]),
                title=str(item.get("title", "")),
                state=str(item.get("state", "")),
                author=str((item.get("user") or {}).get("login", "")),
                created_at=_iso(item.get("created_at")),
                updated_at=updated,
                merged_at=_iso(item.get("merged_at")) or None,
                closed_at=_iso(item.get("closed_at")) or None,
                head_sha=str((item.get("head") or {}).get("sha", "")),
                base_ref=str((item.get("base") or {}).get("ref", "")),
                url=str(item.get("html_url", "")),
                body=str(item.get("body") or ""),
            )

    def reviews(self, pr_number: int) -> Iterable[PlatformReview]:
        for item in self._paginate(f"/repos/{self._repo}/pulls/{pr_number}/reviews"):
            yield PlatformReview(
                id=str(item.get("id", "")),
                pr_number=pr_number,
                author=str((item.get("user") or {}).get("login", "")),
                state=str(item.get("state", "")).lower(),
                submitted_at=_iso(item.get("submitted_at")) or None,
                body=str(item.get("body") or ""),
            )

    def comments(self, pr_number: int) -> Iterable[PlatformComment]:
        for item in self._paginate(f"/repos/{self._repo}/issues/{pr_number}/comments"):
            yield PlatformComment(
                id=str(item.get("id", "")),
                pr_number=pr_number,
                author=str((item.get("user") or {}).get("login", "")),
                created_at=_iso(item.get("created_at")),
                body=str(item.get("body") or ""),
            )

    def issues(self, since: str | None = None) -> Iterable[PlatformIssue]:
        for item in self._paginate(
            f"/repos/{self._repo}/issues",
            {"state": "all", "sort": "updated", "direction": "asc"},
        ):
            if "pull_request" in item:
                continue
            updated = _iso(item.get("updated_at"))
            if since and updated and updated < since:
                continue
            yield PlatformIssue(
                number=int(item["number"]),
                title=str(item.get("title", "")),
                state=str(item.get("state", "")),
                author=str((item.get("user") or {}).get("login", "")),
                created_at=_iso(item.get("created_at")),
                updated_at=updated,
                closed_at=_iso(item.get("closed_at")) or None,
                body=str(item.get("body") or ""),
            )

    def workflow_runs(self, pr_number: int) -> Iterable[PlatformRun]:
        # GitHub runs are attached to commits, not PRs; query by head SHA.
        pull = self._get(f"/repos/{self._repo}/pulls/{pr_number}")
        if not isinstance(pull, dict):
            return
        sha = str((pull.get("head") or {}).get("sha", ""))
        if not sha:
            return
        data = self._get(f"/repos/{self._repo}/actions/runs", {"head_sha": sha})
        runs = data.get("workflow_runs", []) if isinstance(data, dict) else []
        for item in runs:
            yield PlatformRun(
                id=str(item.get("id", "")),
                pr_number=pr_number,
                name=str(item.get("name", "")),
                status=str(item.get("status", "")),
                conclusion=item.get("conclusion"),
                created_at=_iso(item.get("created_at")),
                head_sha=sha,
            )


class GiteaSource(HttpPlatformSource):
    name = "gitea"

    def __init__(self, repo: str, *, token: str = "", base_url: str = "", client=None):
        super().__init__(repo, token=token, base_url=base_url or "https://gitea.com/api/v1", client=client)

    def pull_requests(self, since: str | None = None) -> Iterable[PlatformPullRequest]:
        for item in self._paginate(f"/repos/{self.repo}/pulls", {"state": "all"}):
            updated = _iso(item.get("updated_at"))
            if since and updated and updated < since:
                continue
            yield PlatformPullRequest(
                number=int(item["number"]),
                title=str(item.get("title", "")),
                state=str(item.get("state", "")),
                author=str((item.get("user") or {}).get("login", "")),
                created_at=_iso(item.get("created_at")),
                updated_at=updated,
                merged_at=_iso(item.get("merged_at")) or None,
                closed_at=_iso(item.get("closed_at")) or None,
                head_sha=str((item.get("head") or {}).get("sha", "")),
                base_ref=str((item.get("base") or {}).get("ref", "")),
                url=str(item.get("html_url", "")),
                body=str(item.get("body") or ""),
            )

    def reviews(self, pr_number: int) -> Iterable[PlatformReview]:
        for item in self._paginate(f"/repos/{self.repo}/pulls/{pr_number}/reviews"):
            yield PlatformReview(
                id=str(item.get("id", "")),
                pr_number=pr_number,
                author=str((item.get("user") or {}).get("login", "")),
                state=str(item.get("state", "")).lower(),
                submitted_at=_iso(item.get("submitted_at")) or None,
                body=str(item.get("body") or ""),
            )

    def comments(self, pr_number: int) -> Iterable[PlatformComment]:
        for item in self._paginate(f"/repos/{self.repo}/issues/{pr_number}/comments"):
            yield PlatformComment(
                id=str(item.get("id", "")),
                pr_number=pr_number,
                author=str((item.get("user") or {}).get("login", "")),
                created_at=_iso(item.get("created_at")),
                body=str(item.get("body") or ""),
            )

    def issues(self, since: str | None = None) -> Iterable[PlatformIssue]:
        for item in self._paginate(f"/repos/{self.repo}/issues", {"state": "all"}):
            updated = _iso(item.get("updated_at"))
            if since and updated and updated < since:
                continue
            yield PlatformIssue(
                number=int(item["number"]),
                title=str(item.get("title", "")),
                state=str(item.get("state", "")),
                author=str((item.get("user") or {}).get("login", "")),
                created_at=_iso(item.get("created_at")),
                updated_at=updated,
                closed_at=_iso(item.get("closed_at")) or None,
                body=str(item.get("body") or ""),
            )

    def workflow_runs(self, pr_number: int) -> Iterable[PlatformRun]:
        return ()


class GitLabSource(HttpPlatformSource):
    name = "gitlab"

    def __init__(self, repo: str, *, token: str = "", base_url: str = "https://gitlab.com/api/v4", client=None):
        super().__init__(repo, token=token, base_url=base_url, client=client)
        self.project = quote(repo, safe="")

    def pull_requests(self, since: str | None = None) -> Iterable[PlatformPullRequest]:
        for item in self._paginate(
            f"/projects/{self.project}/merge_requests",
            {"state": "all", "order_by": "updated_at", "sort": "asc"},
        ):
            updated = _iso(item.get("updated_at"))
            if since and updated and updated < since:
                continue
            yield PlatformPullRequest(
                number=int(item["iid"]),
                title=str(item.get("title", "")),
                state=str(item.get("state", "")),
                author=str((item.get("author") or {}).get("username", "")),
                created_at=_iso(item.get("created_at")),
                updated_at=updated,
                merged_at=_iso(item.get("merged_at")) or None,
                closed_at=_iso(item.get("closed_at")) or None,
                head_sha=str(item.get("sha", "")),
                base_ref=str(item.get("target_branch", "")),
                url=str(item.get("web_url", "")),
                body=str(item.get("description") or ""),
            )

    def reviews(self, pr_number: int) -> Iterable[PlatformReview]:
        try:
            data = self._get(f"/projects/{self.project}/merge_requests/{pr_number}/approvals")
        except PlatformSourceError:
            return ()
        approved_by = data.get("approved_by", []) if isinstance(data, dict) else []
        for index, item in enumerate(approved_by):
            user = item.get("user", {}) if isinstance(item, dict) else {}
            yield PlatformReview(
                id=f"approval-{pr_number}-{index}",
                pr_number=pr_number,
                author=str(user.get("username", "")),
                state="approved",
                submitted_at=None,
                body="",
            )

    def comments(self, pr_number: int) -> Iterable[PlatformComment]:
        for item in self._paginate(f"/projects/{self.project}/merge_requests/{pr_number}/notes"):
            if item.get("system"):
                continue
            yield PlatformComment(
                id=str(item.get("id", "")),
                pr_number=pr_number,
                author=str((item.get("author") or {}).get("username", "")),
                created_at=_iso(item.get("created_at")),
                body=str(item.get("body") or ""),
            )

    def issues(self, since: str | None = None) -> Iterable[PlatformIssue]:
        for item in self._paginate(f"/projects/{self.project}/issues", {"state": "all"}):
            updated = _iso(item.get("updated_at"))
            if since and updated and updated < since:
                continue
            yield PlatformIssue(
                number=int(item["iid"]),
                title=str(item.get("title", "")),
                state=str(item.get("state", "")),
                author=str((item.get("author") or {}).get("username", "")),
                created_at=_iso(item.get("created_at")),
                updated_at=updated,
                closed_at=_iso(item.get("closed_at")) or None,
                body=str(item.get("description") or ""),
            )

    def workflow_runs(self, pr_number: int) -> Iterable[PlatformRun]:
        return ()


def create_platform_source(
    name: str,
    repo: str,
    *,
    token: str = "",
    base_url: str = "",
    client=None,
):
    key = name.lower()
    if key == "github":
        return GitHubSource(repo, token=token, base_url=base_url or "https://api.github.com", client=client)
    if key == "gitlab":
        return GitLabSource(repo, token=token, base_url=base_url or "https://gitlab.com/api/v4", client=client)
    if key == "gitea":
        return GiteaSource(repo, token=token, base_url=base_url or "https://gitea.com/api/v1", client=client)
    raise ValueError(f"unknown platform: {name!r}")
