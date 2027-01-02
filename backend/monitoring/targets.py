"""What to monitor: a project's live deployment and its public addresses."""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from typing import Any, Iterable, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.models import Deployment, DeploymentStatus

# verification_failed: everything was deployed and is running, only the health
# check at the end did not pass (often an app without a /health page).
LIVE_STATUSES = (DeploymentStatus.deployed, DeploymentStatus.verification_failed, DeploymentStatus.success)

_FRONTEND_KEYS = ("frontend_url", "website_url", "cloudfront_url", "cloudfront_domain_name")
_BACKEND_KEYS = ("api_url", "alb_dns_name", "load_balancer_dns", "alb_dns",
                 "instance_public_ip", "public_ip", "app_public_ip", "instance_ip")
_SERVER_TARGETS = ("ecs_fargate", "ec2")


@dataclass(frozen=True)
class Part:
    """One publicly reachable part of an app."""
    key: str        # frontend | backend
    label: str
    base_url: str
    path: str
    strict: bool    # True: errors such as 404 also mean "down"
    custom: bool    # the client chose the path

    @property
    def url(self) -> str:
        return self.base_url + self.path


def flat_outputs(outputs: Optional[dict[str, Any]]) -> dict[str, Any]:
    """Outputs with per-component groups merged in; top-level values win."""
    merged: dict[str, Any] = {}
    for value in (outputs or {}).values():
        if isinstance(value, dict):
            merged.update({k: v for k, v in value.items() if v})
    merged.update({k: v for k, v in (outputs or {}).items() if v and not isinstance(v, dict)})
    return merged


def _first_url(outputs: dict[str, Any], keys: Iterable[str]) -> Optional[str]:
    for key in keys:
        value = str(outputs.get(key) or "").strip().rstrip("/")
        if value:
            scheme = "https" if "cloudfront" in key else "http"
            return value if re.match(r"https?://", value) else f"{scheme}://{value}"
    return None


def _verified_path(strategy: Optional[dict[str, Any]], results: Optional[dict[str, Any]]) -> Optional[str]:
    """The backend health page, when the deployment proved that it works."""
    for comp in (strategy or {}).get("components") or []:
        check = (results or {}).get(comp.get("name"))
        path = (comp.get("health_check") or {}).get("path")
        if (comp.get("target") in _SERVER_TARGETS and isinstance(check, dict)
                and check.get("status") == "passed" and (check.get("http_status") or 200) < 400
                and str(path or "").startswith("/")):
            return path
    return None


def find_parts(deployment: Any, paths: Optional[dict[str, Any]] = None) -> list[Part]:
    """The addresses to check.

    Without a chosen or proven health page a backend counts as up when it
    answers at all: many APIs answer "/" with 404 while working normally. A
    crashed app still shows, because the load balancer then answers 502/503.
    """
    outputs = flat_outputs(deployment.deployment_outputs)
    frontend = _first_url(outputs, _FRONTEND_KEYS)
    backend = _first_url(outputs, _BACKEND_KEYS)
    if not frontend and not backend:
        backend = _first_url(outputs, ("endpoint",))
    paths = paths or {}
    parts = []
    if frontend:
        chosen = paths.get("frontend")
        parts.append(Part("frontend", "Frontend", frontend, chosen or "/", True, bool(chosen)))
    if backend:
        chosen = paths.get("backend")
        proven = _verified_path(deployment.strategy_json, deployment.verification_results)
        parts.append(Part("backend", "Backend" if frontend else "App", backend,
                          chosen or proven or "/", bool(chosen or proven), bool(chosen)))
    return parts


async def live_deployments(db: AsyncSession, project_ids: Optional[Iterable[uuid.UUID]] = None) -> dict[uuid.UUID, Any]:
    """Each project's newest live deployment (only the columns monitoring needs)."""
    query = select(
        Deployment.id, Deployment.project_id, Deployment.cloud_account_id, Deployment.status,
        Deployment.environment, Deployment.region, Deployment.completed_at, Deployment.deployment_outputs,
        Deployment.strategy_json, Deployment.verification_results,
    ).where(Deployment.status.in_(LIVE_STATUSES))
    if project_ids is not None:
        query = query.where(Deployment.project_id.in_(list(project_ids)))
    query = query.distinct(Deployment.project_id).order_by(
        Deployment.project_id, Deployment.completed_at.desc().nulls_last(), Deployment.created_at.desc())
    return {row.project_id: row for row in (await db.execute(query)).all()}
