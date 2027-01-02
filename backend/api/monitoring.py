"""Live monitoring API, one monitor per project.

  GET  /api/monitoring/projects                          every project with its current status
  GET  /api/monitoring/projects/{project_id}             one project: parts, uptime, outages
  GET  /api/monitoring/projects/{project_id}/metrics     charts (?range=1h|6h|24h|7d)
  GET  /api/monitoring/projects/{project_id}/logs        recent log lines (?q=&errors=&before=)
  PUT  /api/monitoring/projects/{project_id}/parts/{part}  choose the health address

The checks themselves are made by monitor.py; this only reads what it stored,
plus CloudWatch in the client's account for charts and logs.
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from api.discovery import _require_user
from aws.connection import AWSConnectionError, aws_connection_service
from core.models import (
    AuditLog, CloudAccount, CloudAccountStatus, Membership, Project, User, get_db, serialize_utc_datetime,
)
from monitoring import checker, cloudwatch
from monitoring.models import MonitorOutage, ProjectMonitor
from monitoring.targets import find_parts, live_deployments

router = APIRouter(prefix="/api/monitoring", tags=["monitoring"])

STALE_AFTER = timedelta(seconds=checker.CHECK_INTERVAL_SECONDS * 4)
TIMELINE_BUCKETS, TIMELINE_BUCKET_SECONDS = 48, 1800
_NOT_RUNNING = "The monitoring service is not running, so the current status is not known."

_sessions = cloudwatch.Cache(10 * 60)   # AWS sessions are valid for 15 minutes
_resources = cloudwatch.Cache(10 * 60)
_charts = cloudwatch.Cache(60)


class PathBody(BaseModel):
    path: Optional[str] = Field(default=None, max_length=300)  # None: back to automatic
    force: bool = False  # save although the address does not answer properly


# ── Helpers ───────────────────────────────────────────────────────────────────

async def _project(db: AsyncSession, user: User, project_id: uuid.UUID) -> Project:
    from main import resolve_current_org
    org = await resolve_current_org(user, db)
    project = (await db.execute(select(Project).where(
        Project.id == project_id, Project.org_id == org.id))).scalar_one_or_none()
    if project is None:
        raise HTTPException(404, "Project not found")
    return project


async def _can_manage(db: AsyncSession, user: User, project: Project) -> bool:
    """Owner, admin and developer; viewers see status and charts only."""
    role = (await db.execute(select(Membership.role).where(
        Membership.user_id == user.id, Membership.org_id == project.org_id))).scalar_one_or_none()
    return role in ("owner", "admin", "developer")


def _status(live: Any, monitor: Optional[ProjectMonitor], now: datetime) -> dict[str, Any]:
    """The project's status and that of each part. The worst part decides."""
    if live is None:
        return {"status": "not_deployed", "since": None, "reason": None, "parts": []}
    found = find_parts(live, monitor.paths if monitor else None)
    current = monitor if monitor and monitor.deployment_id == live.id else None
    seen = current.last_checked_at if current else None
    stale = now - (seen or live.completed_at or now) > STALE_AFTER
    parts = []
    for part in found:
        state = ((current.parts or {}) if current else {}).get(part.key) or {}
        status = state.get("status") or "pending"
        reason = state.get("error")
        if stale:
            status, reason = "unknown", _NOT_RUNNING
        parts.append({
            "key": part.key, "label": part.label, "url": part.base_url, "path": part.path,
            "custom_path": part.custom, "strict": part.strict, "status": status, "reason": reason,
            "since": None if stale else state.get("since"), "checked_at": state.get("checked_at"),
            "status_code": None if stale else state.get("status_code"),
            "response_ms": None if stale else state.get("response_ms"),
        })
    if not parts:
        return {"status": "unknown", "since": None, "parts": [],
                "reason": "This deployment has no public web address to check."}
    for status in ("down", "unknown", "pending", "up"):
        group = [p for p in parts if p["status"] == status]
        if group:
            since = [p["since"] for p in group if p["since"]]
            # Down: since the first part failed. Up: since the last part came back.
            pick = (max if status == "up" else min)(since) if since else None
            return {"status": status, "since": pick, "reason": group[0]["reason"], "parts": parts}
    raise AssertionError("every part has one of the statuses above")


# A round counts as failed when any part failed; checks without an answer about
# the app ("unknown") are left out.
_UPTIME = text("""
    SELECT project_id, count(*) AS total, count(*) FILTER (WHERE failed) AS failed, min(checked_at) AS first
    FROM (SELECT project_id, checked_at, bool_or(result = 'down') AS failed FROM monitor_checks
          WHERE project_id = ANY(:ids) AND checked_at >= :since AND result <> 'unknown'
          GROUP BY project_id, checked_at) rounds
    GROUP BY project_id""")
_RESPONSE = text("""
    SELECT project_id, avg(response_ms) AS ms FROM monitor_checks
    WHERE project_id = ANY(:ids) AND checked_at >= :since AND result = 'up' GROUP BY project_id""")
_PART_UPTIME = text("""
    SELECT part, count(*) AS total, count(*) FILTER (WHERE result = 'down') AS failed,
           avg(response_ms) FILTER (WHERE result = 'up') AS ms FROM monitor_checks
    WHERE project_id = :id AND checked_at >= :since AND result <> 'unknown' GROUP BY part""")
_TIMELINE = text("""
    SELECT part, floor(extract(epoch FROM checked_at) / :size)::bigint * :size AS slot,
           count(*) FILTER (WHERE result <> 'unknown') AS total, count(*) FILTER (WHERE result = 'down') AS failed
    FROM monitor_checks WHERE project_id = :id AND checked_at >= :since GROUP BY part, slot""")
_RESPONSE_SERIES = text("""
    SELECT part, floor(extract(epoch FROM checked_at) / :size)::bigint * :size AS slot, avg(response_ms) AS ms
    FROM monitor_checks WHERE project_id = :id AND checked_at >= :since AND result = 'up' GROUP BY part, slot""")


def _percent(total: int, failed: int) -> Optional[float]:
    if not total:
        return None
    # Never round a failure away: 99.996 must not be shown as 100.
    return 100.0 if not failed else min(99.99, round(100 * (total - failed) / total, 2))


async def _uptime(db: AsyncSession, ids: list[uuid.UUID], since: datetime) -> dict[uuid.UUID, dict[str, Any]]:
    rows = (await db.execute(_UPTIME, {"ids": ids, "since": since})).all()
    return {r.project_id: {"percent": _percent(r.total, r.failed), "since": serialize_utc_datetime(r.first)} for r in rows}


# ── Status ────────────────────────────────────────────────────────────────────

@router.get("/projects")
async def list_monitored(db: AsyncSession = Depends(get_db), user: User = Depends(_require_user)):
    from main import resolve_current_org
    org = await resolve_current_org(user, db)
    now = datetime.utcnow()
    projects = (await db.execute(select(Project.id, Project.name, Project.created_at).where(
        Project.org_id == org.id).order_by(Project.created_at.desc()))).all()
    ids = [p.id for p in projects]
    if not ids:
        return []
    live = await live_deployments(db, ids)
    monitors = {m.project_id: m for m in (await db.execute(select(ProjectMonitor).where(
        ProjectMonitor.project_id.in_(ids)))).scalars()}
    day = now - timedelta(hours=24)
    uptime = await _uptime(db, list(live), day)
    response = {r.project_id: round(r.ms) for r in (await db.execute(
        _RESPONSE, {"ids": list(live), "since": day})).all()}
    return [{
        "id": str(p.id), "name": p.name,
        "environment": live[p.id].environment if p.id in live else None,
        "region": live[p.id].region if p.id in live else None,
        "uptime_24h": (uptime.get(p.id) or {}).get("percent"), "response_ms": response.get(p.id),
        **_status(live.get(p.id), monitors.get(p.id), now),
    } for p in projects]


@router.get("/projects/{project_id}")
async def get_monitored(project_id: uuid.UUID, db: AsyncSession = Depends(get_db), user: User = Depends(_require_user)):
    project = await _project(db, user, project_id)
    now = datetime.utcnow()
    live = (await live_deployments(db, [project.id])).get(project.id)
    monitor = await db.get(ProjectMonitor, project.id)
    data = _status(live, monitor, now)
    day, week = now - timedelta(hours=24), now - timedelta(days=7)

    totals = {}
    for name, since in (("24h", day), ("7d", week)):
        totals[name] = (await _uptime(db, [project.id], since)).get(project.id)
    per_part = {name: {r.part: r for r in (await db.execute(
        _PART_UPTIME, {"id": project.id, "since": since})).all()} for name, since in (("24h", day), ("7d", week))}

    size = TIMELINE_BUCKET_SECONDS
    last = int((now - datetime(1970, 1, 1)).total_seconds()) // size * size
    first = last - (TIMELINE_BUCKETS - 1) * size
    cells = {(r.part, int(r.slot)): r for r in (await db.execute(_TIMELINE, {
        "id": project.id, "size": size, "since": datetime(1970, 1, 1) + timedelta(seconds=first)})).all()}
    for part in data["parts"]:
        for name in ("24h", "7d"):
            row = per_part[name].get(part["key"])
            part[f"uptime_{name}"] = _percent(row.total, row.failed) if row else None
        row = per_part["24h"].get(part["key"])
        part["average_ms"] = round(row.ms) if row and row.ms is not None else None
        part["timeline"] = [{"t": t, "checks": c.total if (c := cells.get((part["key"], t))) else 0,
                             "failed": c.failed if c else 0} for t in range(first, last + size, size)]

    outages = (await db.execute(select(MonitorOutage).where(MonitorOutage.project_id == project.id)
                                .order_by(MonitorOutage.started_at.desc()).limit(50))).scalars().all()
    return {
        "id": str(project.id), "name": project.name,
        "environment": live.environment if live else None, "region": live.region if live else None,
        "deployed_at": serialize_utc_datetime(live.completed_at) if live else None,
        "check_interval_seconds": checker.CHECK_INTERVAL_SECONDS,
        "can_manage": await _can_manage(db, user, project),
        "uptime": totals,
        "outages": [{"id": str(o.id), "part": o.part, "label": o.label, "error": o.error,
                     "started_at": serialize_utc_datetime(o.started_at), "ended_at": serialize_utc_datetime(o.ended_at),
                     "end_reason": o.end_reason} for o in outages],
        **data,
    }


@router.put("/projects/{project_id}/parts/{part}")
async def set_health_path(project_id: uuid.UUID, part: str, body: PathBody,
                          db: AsyncSession = Depends(get_db), user: User = Depends(_require_user)):
    """Try the address first; one that fails is saved only when forced."""
    project = await _project(db, user, project_id)
    if not await _can_manage(db, user, project):
        raise HTTPException(403, "Viewers cannot change monitoring settings.")
    path = (body.path or "").strip() or None
    if path is not None and (not path.startswith("/") or any(c.isspace() or ord(c) < 32 or c in "\\#" for c in path)):
        raise HTTPException(422, "Enter only the path, starting with / and without spaces. Example: /health")
    live = (await live_deployments(db, [project.id])).get(project.id)
    if live is None:
        raise HTTPException(409, "This project is not deployed.")
    monitor = await db.get(ProjectMonitor, project.id)
    paths = {k: v for k, v in ((monitor.paths if monitor else None) or {}).items() if k != part}
    if path:
        paths[part] = path
    target = next((p for p in find_parts(live, paths) if p.key == part), None)
    if target is None:
        raise HTTPException(404, "This part is not in the deployed app.")
    await db.commit()  # no open transaction while the app is contacted
    async with checker.new_client() as client:
        result = await checker.check(client, target.url, target.strict)
    saved = result.result == checker.UP or body.force or path is None
    if saved:
        statement = insert(ProjectMonitor).values(project_id=project.id, paths=paths)
        await db.execute(statement.on_conflict_do_update(
            index_elements=[ProjectMonitor.project_id], set_={"paths": statement.excluded.paths}))
        db.add(AuditLog(org_id=project.org_id, actor_id=user.id, action="monitoring.health_path",
                        target_type="project", target_id=str(project.id), metadata_json={"part": part, "path": path}))
        await db.commit()
    return {"saved": saved, "path": target.path, "result": result.result, "status_code": result.status_code,
            "response_ms": result.response_ms, "error": result.error}


# ── Charts and logs ───────────────────────────────────────────────────────────

async def _aws(db: AsyncSession, live: Any) -> tuple[Any, cloudwatch.Resources]:
    """A session for the client's account and the deployment's resources in it."""
    account = await db.get(CloudAccount, live.cloud_account_id) if live.cloud_account_id else None
    if account is None or account.status != CloudAccountStatus.connected or not account.role_arn:
        raise cloudwatch.AWSReadError("The AWS account of this deployment is no longer connected.")
    region = live.region or account.region
    await db.commit()  # no open transaction while AWS is queried
    key = (account.id, account.role_arn, account.external_id)
    session = _sessions.get(key)
    try:
        if session is None:
            session = _sessions.put(key, await asyncio.to_thread(
                aws_connection_service._sts.assume_role, role_arn=account.role_arn, external_id=account.external_id,
                session_name=f"InfraGenieMonitoring-{str(account.id)[:8]}"))
        found = _resources.get(live.id)
        if found is None:
            found = _resources.put(live.id, await asyncio.to_thread(cloudwatch.find_resources, session, live, region))
    except AWSConnectionError as exc:
        raise cloudwatch.AWSReadError(f"The AWS account could not be accessed: {exc.message}") from exc
    except cloudwatch.AWS_ERRORS as exc:
        raise cloudwatch.explain(exc) from exc
    return session, found


async def _response_chart(db: AsyncSession, project_id: uuid.UUID, parts: list[dict[str, Any]], range_name: str) -> dict[str, Any]:
    seconds, size = cloudwatch.RANGES[range_name]
    now = int((datetime.utcnow() - datetime(1970, 1, 1)).total_seconds())
    end = (now // size + 1) * size
    start = end - seconds
    values = {(r.part, int(r.slot)): round(r.ms) for r in (await db.execute(_RESPONSE_SERIES, {
        "id": project_id, "size": size, "since": datetime(1970, 1, 1) + timedelta(seconds=start)})).all()}
    return {"id": "outside_response", "part": None, "title": "Response time from outside",
            "about": "How long our 30-second checks waited for an answer.", "unit": "ms", "kind": "line",
            "series": [{"part": p["key"], "label": p["label"],
                        "points": [[t, values.get((p["key"], t))] for t in range(start, end, size)]} for p in parts]}


@router.get("/projects/{project_id}/metrics")
async def get_metrics(project_id: uuid.UUID, range: str = Query("24h", pattern="^(1h|6h|24h|7d)$"),
                      db: AsyncSession = Depends(get_db), user: User = Depends(_require_user)):
    project = await _project(db, user, project_id)
    live = (await live_deployments(db, [project.id])).get(project.id)
    if live is None:
        raise HTTPException(409, "This project is not deployed.")
    parts = [{"key": p.key, "label": p.label} for p in find_parts(live)]
    own = await _response_chart(db, project.id, parts, range)
    period = cloudwatch.RANGES[range][1]
    cached = _charts.get((live.id, range))
    error = None
    if cached is None:
        try:
            session, found = await _aws(db, live)
            cached = _charts.put((live.id, range), (await asyncio.to_thread(
                cloudwatch.read_charts, session, found, range, live.completed_at), found.notes))
        except cloudwatch.AWSReadError as exc:
            error = str(exc)
        except cloudwatch.AWS_ERRORS as exc:
            error = str(cloudwatch.explain(exc))
    charts, notes = cached or ([], [])
    return {"range": range, "period_seconds": period, "charts": [own, *charts], "notes": notes, "aws_error": error}


@router.get("/projects/{project_id}/logs")
async def get_logs(project_id: uuid.UUID, q: str = Query("", max_length=200), errors: bool = False,
                   before: Optional[int] = Query(None, ge=0),
                   db: AsyncSession = Depends(get_db), user: User = Depends(_require_user)):
    project = await _project(db, user, project_id)
    if not await _can_manage(db, user, project):
        raise HTTPException(403, "Logs can contain private data, so viewers cannot open them.")
    live = (await live_deployments(db, [project.id])).get(project.id)
    if live is None:
        raise HTTPException(409, "This project is not deployed.")
    try:
        session, found = await _aws(db, live)
        if not found.log_groups:
            reason = ("Logs of apps on an EC2 server are not collected in AWS yet." if found.instance
                      else "This app has no server part, so it does not write logs.")
            return {"available": False, "reason": reason, "lines": [], "next_before": None, "searched_to": None}
        result = await asyncio.to_thread(
            cloudwatch.read_logs, session, found, search=q, errors_only=errors, before_ms=before)
    except cloudwatch.AWSReadError as exc:
        raise HTTPException(502, str(exc))
    except cloudwatch.AWS_ERRORS as exc:
        raise HTTPException(502, str(cloudwatch.explain(exc)))
    return {"available": True, "reason": None, **result}
