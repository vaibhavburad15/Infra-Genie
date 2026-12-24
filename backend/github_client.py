"""Minimal GitHub REST client for the CI/CD pipeline.

Synchronous (httpx) so it runs in RQ jobs as is and in async routes through
asyncio.to_thread. Covers only what Infra Genie needs:

  * who a token belongs to and which scopes it has
  * repository metadata (default branch, push permission, visibility)
  * reading workflow files, creating a branch, committing files, opening a PR
  * pull request state and Actions workflow runs (with failed job/step)

Calls without a token work for public repositories (60 requests/hour/IP).
"""
from __future__ import annotations

import base64
import re
from typing import Any, Optional

import httpx

API = "https://api.github.com"
_TIMEOUT = httpx.Timeout(20.0, connect=10.0)
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")


class GitHubError(RuntimeError):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


def parse_repo(value: Optional[str]) -> Optional[str]:
    """'owner/name' from a GitHub URL, git remote or 'owner/name'; None if not GitHub."""
    text = (value or "").strip()
    if not text:
        return None
    match = re.match(r"^(?:https?://(?:www\.)?github\.com/|git@github\.com:|ssh://git@github\.com/)"
                     r"([^/\s]+)/([^/\s#?]+?)(?:\.git)?/?(?:[#?].*)?$", text)
    if match:
        text = f"{match.group(1)}/{match.group(2)}"
    elif "://" in text or text.startswith("git@"):
        return None
    return text if _REPO_RE.match(text) and ".." not in text else None


class GitHubClient:
    def __init__(self, token: Optional[str] = None):
        self.token = token

    # ── transport ─────────────────────────────────────────────────────────────

    def _request(self, method: str, path: str, *, json: Any = None,
                 params: Optional[dict] = None, ok_404: bool = False) -> Any:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "InfraGenie",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        try:
            response = httpx.request(method, API + path, headers=headers, json=json,
                                     params=params, timeout=_TIMEOUT)
        except httpx.HTTPError as exc:
            raise GitHubError(f"Could not reach GitHub: {exc}") from exc
        if response.status_code == 404 and ok_404:
            return None
        if response.status_code >= 400:
            raise GitHubError(self._message(response), response.status_code)
        self.last_headers = response.headers
        if response.status_code == 204 or not response.content:
            return {}
        return response.json()

    def _message(self, response: httpx.Response) -> str:
        try:
            body = response.json()
        except ValueError:
            body = {}
        detail = body.get("message") or response.text[:200] or f"HTTP {response.status_code}"
        errors = body.get("errors")
        if isinstance(errors, list) and errors:
            detail += " — " + "; ".join(
                str(e.get("message") or e.get("code") or e) if isinstance(e, dict) else str(e)
                for e in errors[:3]
            )
        status = response.status_code
        if status == 401:
            return "GitHub rejected the token (expired or revoked). Reconnect GitHub."
        if status == 403 and response.headers.get("x-ratelimit-remaining") == "0":
            return "GitHub API rate limit reached. Connect GitHub (or wait an hour) and try again."
        if status in (403, 404) and self.token:
            return (f"GitHub refused the request ({detail}). The token needs access to this "
                    "repository with Contents, Pull requests and Workflows read/write.")
        if status == 404:
            return "Repository not found, or it is private. Connect GitHub to use a private repository."
        return f"GitHub error {status}: {detail}"

    # ── identity ──────────────────────────────────────────────────────────────

    def whoami(self) -> dict[str, Any]:
        user = self._request("GET", "/user")
        scopes = getattr(self, "last_headers", {}).get("x-oauth-scopes")
        return {"login": user.get("login"), "scopes": scopes}

    # ── repository ────────────────────────────────────────────────────────────

    def repo(self, full_name: str) -> dict[str, Any]:
        data = self._request("GET", f"/repos/{full_name}")
        return {
            "full_name": data.get("full_name") or full_name,
            "default_branch": data.get("default_branch") or "main",
            "private": bool(data.get("private")),
            "can_push": bool((data.get("permissions") or {}).get("push")),
            "html_url": data.get("html_url"),
        }

    def branch_sha(self, full_name: str, branch: str) -> Optional[str]:
        ref = self._request("GET", f"/repos/{full_name}/git/ref/heads/{branch}", ok_404=True)
        return ((ref or {}).get("object") or {}).get("sha")

    def file(self, full_name: str, path: str, ref: Optional[str] = None) -> Optional[dict[str, Any]]:
        data = self._request("GET", f"/repos/{full_name}/contents/{path}",
                             params={"ref": ref} if ref else None, ok_404=True)
        if not isinstance(data, dict) or data.get("type") != "file":
            return None
        content = base64.b64decode(data.get("content") or "").decode("utf-8", errors="replace")
        return {"sha": data.get("sha"), "content": content}

    def create_branch(self, full_name: str, branch: str, from_sha: str) -> None:
        self._request("POST", f"/repos/{full_name}/git/refs",
                      json={"ref": f"refs/heads/{branch}", "sha": from_sha})

    def put_file(self, full_name: str, path: str, content: str, *, branch: str,
                 message: str) -> None:
        existing = self.file(full_name, path, ref=branch)
        if existing and existing["content"] == content:
            return
        body: dict[str, Any] = {
            "message": message,
            "content": base64.b64encode(content.encode()).decode(),
            "branch": branch,
        }
        if existing:
            body["sha"] = existing["sha"]
        self._request("PUT", f"/repos/{full_name}/contents/{path}", json=body)

    # ── pull requests ─────────────────────────────────────────────────────────

    def find_open_pr(self, full_name: str, head_branch: str) -> Optional[dict[str, Any]]:
        owner = full_name.split("/", 1)[0]
        pulls = self._request("GET", f"/repos/{full_name}/pulls",
                              params={"state": "open", "head": f"{owner}:{head_branch}"})
        return _pr(pulls[0]) if pulls else None

    def create_pr(self, full_name: str, *, head: str, base: str, title: str, body: str) -> dict[str, Any]:
        return _pr(self._request("POST", f"/repos/{full_name}/pulls",
                                 json={"title": title, "head": head, "base": base, "body": body}))

    def pr(self, full_name: str, number: int) -> dict[str, Any]:
        return _pr(self._request("GET", f"/repos/{full_name}/pulls/{number}"))

    # ── actions ───────────────────────────────────────────────────────────────

    def workflow_runs(self, full_name: str, workflow_file: str, limit: int = 10) -> list[dict[str, Any]]:
        data = self._request("GET", f"/repos/{full_name}/actions/workflows/{workflow_file}/runs",
                             params={"per_page": limit}, ok_404=True)
        return [_run(r) for r in (data or {}).get("workflow_runs") or []]

    def failed_steps(self, full_name: str, run_id: int) -> list[dict[str, Any]]:
        data = self._request("GET", f"/repos/{full_name}/actions/runs/{run_id}/jobs",
                             params={"filter": "latest", "per_page": 30}, ok_404=True)
        failed = []
        for job in (data or {}).get("jobs") or []:
            if job.get("conclusion") not in ("failure", "timed_out", "cancelled"):
                continue
            step = next((s.get("name") for s in job.get("steps") or []
                         if s.get("conclusion") in ("failure", "timed_out", "cancelled")), None)
            failed.append({"job": job.get("name"), "step": step, "url": job.get("html_url")})
        return failed


def _pr(data: dict[str, Any]) -> dict[str, Any]:
    state = data.get("state")
    if data.get("merged") or data.get("merged_at"):
        state = "merged"
    return {"number": data.get("number"), "url": data.get("html_url"), "state": state,
            "head": (data.get("head") or {}).get("ref")}


def _run(data: dict[str, Any]) -> dict[str, Any]:
    commit = data.get("head_commit") or {}
    return {
        "id": data.get("id"),
        "run_number": data.get("run_number"),
        "status": data.get("status"),
        "conclusion": data.get("conclusion"),
        "event": data.get("event"),
        "branch": data.get("head_branch"),
        "sha": data.get("head_sha"),
        "commit_message": (commit.get("message") or "").split("\n", 1)[0][:200],
        "author": ((commit.get("author") or {}).get("name")
                   or (data.get("actor") or {}).get("login")),
        "started_at": data.get("run_started_at") or data.get("created_at"),
        "updated_at": data.get("updated_at"),
        "url": data.get("html_url"),
    }
