"""Deployment reports.

  GET /api/reports                    every report of the organization, newest first
  GET /api/reports/{report_id}        one report, with the monitoring numbers up to now
  GET /api/reports/{report_id}/pdf    the same as a PDF (?utc_offset=330 minutes)
"""
from __future__ import annotations

import asyncio
import re
import uuid
from datetime import datetime
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from api.discovery import _require_user
from api.monitoring import _percent
from core.models import Deployment, DeploymentStatus, Project, Report, User, get_db, serialize_utc_datetime
from deployment import reports
from deployment.cost_overview import parse_time
from monitoring.models import MonitorOutage
from monitoring.targets import LIVE_STATUSES

router = APIRouter(prefix="/api/reports", tags=["reports"])

_ENDED = [s for s in DeploymentStatus if s.value in reports.OUTCOMES]
_LIVE_OUTCOMES = ("deployed", "checks_failed")

# One round of checks failed when any part of the app failed.
_CHECKS = text("""
    SELECT count(*) AS total, count(*) FILTER (WHERE failed) AS failed, min(checked_at) AS first, max(checked_at) AS last
    FROM (SELECT checked_at, bool_or(result = 'down') AS failed FROM monitor_checks
          WHERE project_id = :id AND checked_at >= :since AND checked_at < :until AND result <> 'unknown'
          GROUP BY checked_at) rounds""")
_RESPONSE = text("""
    SELECT part, percentile_cont(0.5) WITHIN GROUP (ORDER BY response_ms) AS ms FROM monitor_checks
    WHERE project_id = :id AND checked_at >= :since AND checked_at < :until AND result = 'up' GROUP BY part ORDER BY part DESC""")


async def _org_id(db: AsyncSession, user: User) -> uuid.UUID:
    from main import resolve_current_org
    return (await resolve_current_org(user, db)).id


async def _create_missing(db: AsyncSession, org_id: uuid.UUID) -> None:
    """Reports for deployments that ended before this feature, or whose worker stopped too early."""
    ended = (await db.execute(
        select(Deployment.id, Deployment.status, Deployment.completed_at, Deployment.updated_at, Deployment.rollback_details)
        .join(Project, Project.id == Deployment.project_id)
        .where(Project.org_id == org_id, Deployment.status.in_(_ENDED)))).all()
    wanted = {key: d.id for d in ended if (key := reports.report_id(d))}
    have = set((await db.execute(select(Report.id).where(Report.id.in_(list(wanted))))).scalars())
    await db.commit()  # no open transaction while the reports are written
    for key, deployment_id in wanted.items():
        if key not in have:
            await asyncio.to_thread(reports.save_report, deployment_id)


@router.get("")
async def list_reports(db: AsyncSession = Depends(get_db), user: User = Depends(_require_user)):
    org_id = await _org_id(db, user)
    await _create_missing(db, org_id)
    rows = (await db.execute(
        select(Report, Project.name).join(Project, Project.id == Report.project_id)
        .where(Project.org_id == org_id, Report.report_type.in_(set(reports.OUTCOMES.values())))
        .order_by(Report.created_at.desc()))).all()
    return [{
        "id": str(r.id), "project_id": str(r.project_id), "project": name, "outcome": r.report_type,
        "created_at": serialize_utc_datetime(r.created_at), "environment": c.get("environment"), "region": c.get("region"),
        "duration_seconds": c.get("duration_seconds"), "person": c.get("person"),
        "resources": (c.get("removed") or c.get("resources") or {}).get("count"),
        "cost_low": (c.get("cost") or {}).get("low"), "cost_high": (c.get("cost") or {}).get("high"),
    } for r, name in rows if (c := r.content or {}) is not None]


async def _state_now(db: AsyncSession, report: Report) -> tuple[dict[str, Any], Optional[datetime]]:
    """What became of the deployment since the report, and when it stopped being the live one."""
    d = await db.get(Deployment, report.deployment_id) if report.deployment_id else None
    if d is None:
        return {"state": "deleted", "at": None}, report.created_at
    status = d.status.value if d.status else ""
    details = d.rollback_details or {}
    if status in ("rolling_back", "rolled_back", "rollback_failed"):
        ended = parse_time(details.get("started_at")) or d.updated_at
        at = parse_time(details.get("finished_at")) if status == "rolled_back" else ended
        return {"state": status, "at": serialize_utc_datetime(at)}, ended
    newer = (await db.execute(select(Deployment.completed_at).where(
        Deployment.project_id == report.project_id, Deployment.id != d.id, Deployment.status.in_(LIVE_STATUSES),
        Deployment.completed_at > report.created_at).order_by(Deployment.completed_at).limit(1))).scalar_one_or_none()
    if newer:
        return {"state": "replaced", "at": serialize_utc_datetime(newer)}, newer
    if d.status not in LIVE_STATUSES or d.completed_at != report.created_at:
        # A later attempt of the same deployment is under way or ended differently.
        return {"state": "changed", "at": None}, d.updated_at
    return {"state": "live", "at": None}, None


async def _monitoring(db: AsyncSession, report: Report, until: Optional[datetime]) -> Optional[dict[str, Any]]:
    """Outside checks while this deployment was live. None: nothing was measured (or it is no longer kept)."""
    window = {"id": report.project_id, "since": report.created_at, "until": until or datetime.utcnow()}
    row = (await db.execute(_CHECKS, window)).one()
    if not row.total:
        return None
    response = (await db.execute(_RESPONSE, window)).all()
    outages = (await db.execute(select(MonitorOutage).where(
        MonitorOutage.project_id == report.project_id, MonitorOutage.started_at >= window["since"],
        MonitorOutage.started_at < window["until"]).order_by(MonitorOutage.started_at.desc()))).scalars().all()
    return {
        "since": serialize_utc_datetime(row.first), "until": serialize_utc_datetime(row.last),
        "uptime": _percent(row.total, row.failed), "checks": row.total, "failed_checks": row.failed,
        "response": [{"part": r.part.capitalize(), "ms": round(r.ms)} for r in response if r.ms is not None],
        "outages": [{"label": o.label, "error": o.error, "started_at": serialize_utc_datetime(o.started_at),
                     "ended_at": serialize_utc_datetime(o.ended_at)} for o in outages[:20]],
        "outage_count": len(outages),
    }


async def _detail(report_id: uuid.UUID, db: AsyncSession, user: User) -> dict[str, Any]:
    org_id = await _org_id(db, user)
    row = (await db.execute(select(Report, Project.name).join(Project, Project.id == Report.project_id).where(
        Report.id == report_id, Project.org_id == org_id,
        Report.report_type.in_(set(reports.OUTCOMES.values()))))).one_or_none()
    if row is None:
        raise HTTPException(404, "Report not found")
    report, name = row
    now, until = await _state_now(db, report)
    live = report.report_type in _LIVE_OUTCOMES
    return {
        **(report.content or {}), "id": str(report.id), "project_id": str(report.project_id), "project": name,
        "deployment_id": str(report.deployment_id) if report.deployment_id else None,
        "created_at": serialize_utc_datetime(report.created_at),
        "now": now if live else None, "monitoring": await _monitoring(db, report, until) if live else None,
    }


@router.get("/{report_id}")
async def get_report(report_id: uuid.UUID, db: AsyncSession = Depends(get_db), user: User = Depends(_require_user)):
    return await _detail(report_id, db, user)


@router.get("/{report_id}/pdf")
async def get_report_pdf(report_id: uuid.UUID, utc_offset: int = Query(0, ge=-720, le=840),
                         db: AsyncSession = Depends(get_db), user: User = Depends(_require_user)):
    from deployment.report_pdf import render
    data = await _detail(report_id, db, user)
    pdf = await asyncio.to_thread(render, data, utc_offset)
    name = re.sub(r"[^A-Za-z0-9]+", "-", data["project"]).strip("-").lower() or "project"
    return Response(pdf, media_type="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="{name}-report-{str(data["created_at"])[:10]}.pdf"'})
