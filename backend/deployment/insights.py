"""Why deployments failed, and what to do next.

Pure functions over saved data, so the page works without the AI model server.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Optional

from deployment.errors import GENERIC_TITLES, classify_failure

# Failed status -> (stage, how far a later deployment must get to be past it)
_PLANNING = ("failed", "strategy_failed", "artifact_failed", "plan_failed")
_FAILED = {
    **dict.fromkeys(_PLANNING, ("planning", 1)),
    "apply_failed": ("apply", 2),
    "application_deploy_failed": ("app_deploy", 3),
    "verification_failed": ("verification", 3),
    "rollback_failed": ("rollback", 4),  # another deployment never settles this one
}
_STALE_SCAN = timedelta(days=30)
_STUCK_ANALYSIS = timedelta(hours=3)
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_BAD_TERRAFORM = re.compile(
    r"Invalid character|no recognisable HCL|Terraform validation failed|artifact generation failed", re.IGNORECASE)


def progress(deployment: Any) -> int:
    """0 nothing, 1 planned, 2 infrastructure created, 3 running."""
    status = deployment.status.value if deployment.status else ""
    if status in ("deployed", "success"):
        return 3
    if deployment.app_deploy_status or deployment.infra_status in ("ready", "destroyed"):
        return 2
    return 1 if deployment.plan_created_at else 0


def explain_failure(status: str, message: Optional[str], saved: Optional[dict[str, Any]]) -> dict[str, str]:
    """Title, reason and fix for one failed deployment."""
    text = _ANSI.sub("", str((saved or {}).get("raw") or message or ""))
    failure = classify_failure(text, stage=_FAILED[status][0])
    if failure["title"] in GENERIC_TITLES:
        if status == "rollback_failed":
            return {"title": "Rollback failed", "reason": _short(failure["detail"]),
                    "fix": "Open the deployment and choose Retry rollback. Its resources may still be billed."}
        if status in _PLANNING and _BAD_TERRAFORM.search(text):
            return {"title": "The AI did not write valid Terraform",
                    "reason": "The generated configuration could not be used, so nothing was created in AWS.",
                    "fix": "Create a new plan. Common setups now use built-in templates instead of AI-written Terraform."}
        if saved and saved.get("title"):
            failure = saved
    return {"title": failure["title"], "reason": _short(failure.get("detail") or ""),
            "fix": failure.get("suggestion") or "Open the deployment to see the full error."}


def _short(detail: str) -> str:
    """The first paragraph of an error, without account numbers or request ids."""
    line = next((part.strip() for part in detail.split("\n") if part.strip()), "")
    line = re.sub(r"^Error: ", "", line)
    line = re.sub(r"\s*RequestID: [\w-]+,?", "", line)
    line = re.sub(r"\b\d{12}\b", "****", line)
    return line if len(line) <= 320 else line[:320].rstrip() + "…"


def failure_causes(deployments: list[Any], names: dict[Any, str]) -> list[dict[str, Any]]:
    """Failed deployments grouped by cause: open causes first, then newest."""
    causes: dict[tuple[str, str], dict[str, Any]] = {}
    for d in sorted(deployments, key=lambda d: d.created_at or datetime.min, reverse=True):
        status = d.status.value if d.status else ""
        if status not in _FAILED:
            continue
        if status == "rollback_failed":  # failure_details still describes the deployment itself
            why = explain_failure(status, (d.rollback_details or {}).get("error") or d.error_message, None)
        else:
            why = explain_failure(status, d.error_message, d.failure_details)
        # Generic titles cover unrelated errors: keep those apart by reason.
        key = (why["title"], why["reason"] if why["title"] in GENERIC_TITLES else "")
        needed = _FAILED[status][1]
        cause = causes.setdefault(key, {
            **why, "count": 0, "projects": [], "deployment_ids": [],
            "last_seen": d.created_at,
            "passed": any(progress(o) >= needed and (o.created_at or datetime.min) > (d.created_at or datetime.min)
                          for o in deployments),
        })
        cause["count"] += 1
        cause["deployment_ids"].append(str(d.id))
        if names[d.project_id] not in cause["projects"]:
            cause["projects"].append(names[d.project_id])
    # sorted() is stable, so each half stays newest first.
    return sorted(causes.values(), key=lambda c: c["passed"])


def next_steps(*, causes: list[dict[str, Any]], latest: dict[str, tuple[str, str]],
               security: dict[str, Any], cost: dict[str, Any], projects: list[Any],
               cloudfront_blocked: list[str], now: datetime) -> list[dict[str, Any]]:
    """What to do first. `latest` maps a project name to its newest deployment (id, status)."""
    steps: list[dict[str, Any]] = []

    def add(priority: str, title: str, detail: str, action: str, page: str, deployment_id: Optional[str] = None) -> None:
        steps.append({"priority": priority, "title": title, "detail": detail, "action": action,
                      "page": page, "deployment_id": deployment_id})

    cause_of = {i: c for c in causes for i in c["deployment_ids"]}
    listed = {r["id"] for r in cost["deployments"] if r["state"] in ("leftover", "gone")}
    retry = []
    for name, (deployment_id, _) in latest.items():
        cause = cause_of.get(deployment_id)
        if cause and cause["passed"]:
            retry.append(name)
        elif cause:
            first = (" Roll back the failed deployment first, or the new plan will be refused."
                     if deployment_id in listed and "ollback" not in cause["fix"] else "")
            add("now", f"Fix {name}: {cause['title']}", cause["fix"] + first, "Open deployment", "deployments", deployment_id)

    for severity, priority in (("critical", "now"), ("high", "now"), ("medium", "soon")):
        found = [f for f in security["findings"] if f["severity"] == severity]
        if len(found) == 1:
            add(priority, found[0]["title"], f"{found[0]['resource_type']} {found[0]['resource']}. {found[0]['fix']}",
                "See the problem", "security")
        elif found:
            add(priority, f"{len(found)} {severity} security problems",
                "Including: " + "; ".join(dict.fromkeys(f["title"] for f in found[:3])) + ".",
                "See the problems", "security")

    for row in cost["deployments"]:
        if row["state"] == "leftover":
            amounts = dict.fromkeys(f"${round(x or 0)}" for x in (row["monthly_usd_low"], row["monthly_usd_high"]))
            price = f", about {'–'.join(amounts)} a month" if row["monthly_usd_high"] is not None else ""
            add("now", f"Remove what {row['project_name']} left in AWS",
                f"Deployment {row['id'][:8]} did not finish, but its resources may still be billed{price}.",
                "Open deployment", "deployments", row["id"])
    orphans = [r for a in cost["accounts"] for r in a["resources"]
               if r["leftover"] and not any(d["id"] == r["deployment_id"] and d["state"] == "leftover"
                                            for d in cost["deployments"])]
    if orphans:
        add("soon", f"{_count(len(orphans), 'AWS resource')} left over from old deployments",
            ", ".join(r["name"] for r in orphans[:3]) + ("…" if len(orphans) > 3 else ""), "See the list", "cost")
    gone = [r for r in cost["deployments"] if r["state"] == "gone"]
    if gone:
        add("soon", f"Clear {_count(len(gone), 'old deployment record')}",
            "The last AWS scan no longer sees their main resources, but InfraGenie still lists them, which "
            "blocks new deployments of the same project. Open each one and use Rollback.", "See the list", "cost")
    for account in cloudfront_blocked:
        add("soon", "Ask AWS to turn on CloudFront",
            f"AWS must verify account {account} first. Until then, sites use S3 hosting without HTTPS.",
            "Request access", "cloud-accounts")

    if retry:
        add("later", f"Try {_names(retry)} again",
            "The last deployment failed, but newer deployments of other projects got past that step.",
            "Go to deployments", "deployments")
    broken = {p["name"] for p in security["projects"] if p["error"]}
    stuck = [p.name for p in projects if (p.status.value if p.status else "") == "failed" or p.name in broken
             or ((p.status.value if p.status else "") == "analyzing"
                 and now - (p.updated_at or p.created_at or now) > _STUCK_ANALYSIS)]
    if stuck:
        add("later", f"Analyze {_names(stuck)} again",
            "The last analysis failed, never finished, or is missing its AI results.", "Go to projects", "projects")
    for account in security["accounts"]:
        scanned = _time(account["discovered_at"])
        if scanned is None or now - scanned > _STALE_SCAN:
            add("later", f"Scan AWS account {account['account_id']}",
                "It has not been scanned yet." if scanned is None
                else f"The last scan is {(now - scanned).days} days old, so its results may be out of date.",
                "Scan", "security")
    order = ("now", "soon", "later")
    return sorted(steps, key=lambda s: order.index(s["priority"]))


def _time(value: Optional[str]) -> Optional[datetime]:
    from deployment.cost_overview import parse_time
    return parse_time(value) if value else None


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}{'' if n == 1 else 's'}"


def _names(names: list[str]) -> str:
    if len(names) > 3:
        return f"{', '.join(names[:3])} and {len(names) - 3} more"
    return " and ".join(filter(None, [", ".join(names[:-1]), names[-1]]))
