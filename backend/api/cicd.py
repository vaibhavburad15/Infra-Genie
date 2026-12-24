"""CI/CD API (continuous deployment through GitHub Actions).

  GET    /api/cicd/github                          the user's GitHub connection
  PUT    /api/cicd/github                          connect with a personal access token
  DELETE /api/cicd/github                          disconnect
  GET    /api/cicd/pipelines                       pipelines in the current organization
  GET    /api/cicd/runs                            recent workflow runs across them (releases
                                                   made outside Infra Genie)
  GET    /api/cicd/deployments/{deployment_id}     the pipeline of a deployment (or why none yet)
  POST   /api/cicd/deployments/{deployment_id}/generate   (re)generate, optionally for another repo/branch
  POST   /api/cicd/pipelines/{pipeline_id}/setup   create the AWS role and/or open the PR (confirmed)
  GET    /api/cicd/pipelines/{pipeline_id}/runs    recent runs of its workflow
  GET    /api/cicd/pipelines/{pipeline_id}/download  workflow files as a zip (uploaded projects)
"""
from __future__ import annotations

import asyncio
import io
import uuid as _uuid
import zipfile
from datetime import datetime
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cicd import pipeline as cp
from cicd import service as svc
from core import secret_box
from api.discovery import _require_user
from cicd.github_client import GitHubClient, GitHubError, parse_repo
from core.models import (
    CIPipeline, Deployment, DeploymentStatus, GitHubConnection, Membership, Project, User, get_db,
    serialize_utc_datetime,
)

router = APIRouter(prefix="/api/cicd", tags=["cicd"])


class TokenBody(BaseModel):
    token: str = Field(min_length=20, max_length=300)


class GenerateBody(BaseModel):
    repo: Optional[str] = Field(default=None, max_length=300)
    branch: Optional[str] = Field(default=None, max_length=200)


class SetupBody(BaseModel):
    create_role: bool = True
    open_pr: bool = True


# ── Helpers ───────────────────────────────────────────────────────────────────

async def _org_id(user: User, db: AsyncSession) -> _uuid.UUID:
    from main import resolve_current_org
    return (await resolve_current_org(user, db)).id


async def _token(db: AsyncSession, user: User) -> Optional[str]:
    conn = (await db.execute(select(GitHubConnection).where(
        GitHubConnection.user_id == user.id))).scalar_one_or_none()
    if conn is None:
        return None
    try:
        return secret_box.decrypt(conn.token_encrypted)
    except ValueError:
        return None


async def _deployment(db: AsyncSession, user: User, deployment_id: _uuid.UUID) -> Deployment:
    org_id = await _org_id(user, db)
    deployment = (await db.execute(select(Deployment).where(
        Deployment.id == deployment_id, Deployment.org_id == org_id))).scalar_one_or_none()
    if deployment is None:
        raise HTTPException(404, "Deployment not found")
    return deployment


async def _pipeline(db: AsyncSession, user: User, pipeline_id: _uuid.UUID) -> CIPipeline:
    org_id = await _org_id(user, db)
    pipe = (await db.execute(select(CIPipeline).where(
        CIPipeline.id == pipeline_id, CIPipeline.org_id == org_id))).scalar_one_or_none()
    if pipe is None:
        raise HTTPException(404, "Pipeline not found")
    return pipe


async def _require_admin(db: AsyncSession, user: User, deployment: Deployment) -> None:
    """Changing the user's AWS account / repository: deployment owner or org owner/admin."""
    if deployment.user_id and deployment.user_id == user.id:
        return
    membership = (await db.execute(select(Membership).where(
        Membership.user_id == user.id, Membership.org_id == deployment.org_id))).scalar_one_or_none()
    if membership is None or membership.role not in ("owner", "admin"):
        raise HTTPException(403, "Only the deployment owner or an organization admin can set up CI/CD.")


def _target_summary(t: dict[str, Any]) -> dict[str, Any]:
    kind = t.get("kind")
    details: dict[str, Any] = {}
    if kind == "ecs_fargate":
        details = {"Cluster": t.get("cluster"), "Service": t.get("service"),
                   "Image": t.get("repository_url"),
                   "Dockerfile": t.get("dockerfile") or ".infragenie/Dockerfile (added by the PR)",
                   "Build context": t.get("context") or "."}
    elif kind == "s3_cloudfront":
        details = {"Bucket": t.get("bucket"), "CloudFront": t.get("distribution_id") or "—",
                   "Build folder": t.get("app_dir") or "."}
    elif kind == "ec2":
        s = t.get("settings") or {}
        details = {"Instance": t.get("instance_id"), "Service": s.get("app_name"),
                   "Runtime": s.get("app_runtime")}
    return {"component": t.get("component"), "kind": kind, "details": details,
            "llm": "steps" in t, "deployable": kind in cp.TEMPLATE_KINDS or bool(t.get("steps")),
            "error": t.get("error")}


def serialize(pipe: CIPipeline, project: Optional[Project] = None) -> dict[str, Any]:
    facts = pipe.facts or {}
    workflows = (facts.get("existing_ci") or {}).get("workflows") or []
    chained = cp.chain_target(workflows, pipe.branch or "main") if facts else None
    permissions = (pipe.role_details or {}).get("permissions")
    if permissions is None and facts:
        permissions = cp.role_permissions(facts)[1]
    return {
        "id": str(pipe.id),
        "project_id": str(pipe.project_id),
        "project_name": project.name if project else facts.get("project_name"),
        "source_type": project.source_type if project else facts.get("source_type"),
        "deployment_id": str(pipe.deployment_id),
        "status": pipe.status,
        "error": pipe.error,
        "repo": pipe.repo_full_name,
        "branch": pipe.branch,
        "workflow_path": pipe.workflow_path,
        "workflow_yaml": pipe.workflow_yaml,
        "extra_files": pipe.extra_files or {},
        "warnings": pipe.warnings or [],
        "targets": [_target_summary(t) for t in [*(facts.get("targets") or []),
                                                 *(facts.get("extra_targets") or [])]],
        "tests": facts.get("tests") or [],
        "existing_workflows": [{"path": w["path"], "name": w["name"], "deploys_to_aws": w["deploys_to_aws"]}
                               for w in workflows if not w.get("ours")],
        "chained_to": chained["name"] if chained else None,
        "repo_can_push": facts.get("repo_can_push"),
        "role": {
            "status": pipe.role_status,
            "arn": pipe.role_arn,
            "subject": pipe.role_subject,
            "stale": svc.role_is_stale(pipe),
            "permissions": permissions or [],
            "terraform": pipe.role_terraform,
            "ssm": (pipe.role_details or {}).get("ssm"),
            "name": cp.role_names(facts)["deploy"] if facts else None,
        },
        "pr": {"url": pipe.pr_url, "number": pipe.pr_number, "state": pipe.pr_state,
               "branch": pipe.pr_branch} if pipe.pr_number else None,
        "events": pipe.events or [],
        "created_at": serialize_utc_datetime(pipe.created_at),
        "updated_at": serialize_utc_datetime(pipe.updated_at),
    }


async def _refresh_prs(db: AsyncSession, pipes: list[CIPipeline], token: Optional[str]) -> None:
    due = [p for p in pipes if p.pr_number and p.pr_state == "open"]
    if not due:
        return
    changed = await asyncio.gather(*(asyncio.to_thread(svc.refresh_pr, p, token) for p in due[:10]))
    if any(changed) or due:
        await db.commit()


# ── GitHub connection ─────────────────────────────────────────────────────────

@router.get("/github")
async def get_github(current_user: User = Depends(_require_user), db: AsyncSession = Depends(get_db)):
    conn = (await db.execute(select(GitHubConnection).where(
        GitHubConnection.user_id == current_user.id))).scalar_one_or_none()
    if conn is None:
        return {"connected": False}
    return {"connected": True, "login": conn.login, "token_hint": conn.token_hint,
            "scopes": conn.scopes, "connected_at": serialize_utc_datetime(conn.created_at)}


@router.put("/github")
async def connect_github(body: TokenBody, current_user: User = Depends(_require_user),
                         db: AsyncSession = Depends(get_db)):
    token = body.token.strip()
    try:
        who = await asyncio.to_thread(GitHubClient(token).whoami)
    except GitHubError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not who.get("login"):
        raise HTTPException(400, "GitHub did not return an account for this token.")
    conn = (await db.execute(select(GitHubConnection).where(
        GitHubConnection.user_id == current_user.id))).scalar_one_or_none()
    if conn is None:
        conn = GitHubConnection(user_id=current_user.id, login=who["login"], token_encrypted="", token_hint="")
        db.add(conn)
    conn.login = who["login"]
    conn.token_encrypted = secret_box.encrypt(token)
    conn.token_hint = token[-4:]
    conn.scopes = who.get("scopes")
    conn.updated_at = datetime.utcnow()
    await db.commit()
    return {"connected": True, "login": conn.login, "token_hint": conn.token_hint, "scopes": conn.scopes}


@router.delete("/github")
async def disconnect_github(current_user: User = Depends(_require_user), db: AsyncSession = Depends(get_db)):
    conn = (await db.execute(select(GitHubConnection).where(
        GitHubConnection.user_id == current_user.id))).scalar_one_or_none()
    if conn is not None:
        await db.delete(conn)
        await db.commit()
    return {"connected": False}


# ── Pipelines ─────────────────────────────────────────────────────────────────

@router.get("/pipelines")
async def list_pipelines(project_id: Optional[_uuid.UUID] = None,
                         current_user: User = Depends(_require_user), db: AsyncSession = Depends(get_db)):
    org_id = await _org_id(current_user, db)
    query = select(CIPipeline).where(CIPipeline.org_id == org_id).order_by(CIPipeline.created_at.desc())
    if project_id:
        query = query.where(CIPipeline.project_id == project_id)
    pipes = list((await db.execute(query)).scalars())
    await _refresh_prs(db, pipes, await _token(db, current_user))
    projects = {p.id: p for p in (await db.execute(select(Project).where(
        Project.id.in_([x.project_id for x in pipes])))).scalars()} if pipes else {}
    return [serialize(p, projects.get(p.project_id)) for p in pipes]


@router.get("/runs")
async def recent_runs(limit: int = 20, current_user: User = Depends(_require_user),
                      db: AsyncSession = Depends(get_db)):
    """Releases from GitHub Actions across the organization's pipelines."""
    org_id = await _org_id(current_user, db)
    pipes = [p for p in (await db.execute(select(CIPipeline).where(
        CIPipeline.org_id == org_id))).scalars() if p.repo_full_name and p.pr_state in ("merged", "open")]
    token = await _token(db, current_user)
    projects = {p.id: p.name for p in (await db.execute(select(Project).where(
        Project.id.in_([x.project_id for x in pipes])))).scalars()} if pipes else {}

    async def runs_for(pipe: CIPipeline) -> list[dict[str, Any]]:
        try:
            runs = await asyncio.to_thread(svc.list_runs, pipe, token, limit=10)
        except GitHubError:
            return []
        return [{**r, "pipeline_id": str(pipe.id), "project_name": projects.get(pipe.project_id),
                 "deployment_id": str(pipe.deployment_id), "repo": pipe.repo_full_name} for r in runs]

    grouped = await asyncio.gather(*(runs_for(p) for p in pipes[:15]))
    runs = sorted((r for group in grouped for r in group), key=lambda r: r.get("started_at") or "", reverse=True)
    return runs[:max(1, min(limit, 100))]


@router.get("/deployments/{deployment_id}")
async def deployment_pipeline(deployment_id: _uuid.UUID, current_user: User = Depends(_require_user),
                              db: AsyncSession = Depends(get_db)):
    deployment = await _deployment(db, current_user, deployment_id)
    project = (await db.execute(select(Project).where(Project.id == deployment.project_id))).scalar_one_or_none()
    pipe = (await db.execute(select(CIPipeline).where(
        CIPipeline.deployment_id == deployment.id))).scalar_one_or_none()
    token = await _token(db, current_user)
    if pipe is not None:
        await _refresh_prs(db, [pipe], token)
    conn = (await db.execute(select(GitHubConnection).where(
        GitHubConnection.user_id == current_user.id))).scalar_one_or_none()
    deployed = deployment.status == DeploymentStatus.deployed
    return {
        "deployment_status": deployment.status.value if deployment.status else None,
        "eligible": deployed,
        # Deployments that finished before CI/CD existed never queued generation.
        "needs_generation": deployed and pipe is None and (
            deployment.completed_at is None
            or (datetime.utcnow() - deployment.completed_at).total_seconds() > 180),
        "reason": None if deployed else "CI/CD is generated after the deployment succeeds.",
        "suggested_repo": parse_repo(project.github_url) if project else None,
        "source_type": project.source_type if project else None,
        "github": {"connected": conn is not None, "login": conn.login if conn else None},
        "pipeline": serialize(pipe, project) if pipe else None,
    }


@router.post("/deployments/{deployment_id}/generate")
async def generate_pipeline(deployment_id: _uuid.UUID, body: GenerateBody,
                            current_user: User = Depends(_require_user), db: AsyncSession = Depends(get_db)):
    deployment = await _deployment(db, current_user, deployment_id)
    if deployment.status != DeploymentStatus.deployed:
        raise HTTPException(409, "CI/CD is generated after the deployment succeeds.")
    repo = None
    if body.repo and body.repo.strip():
        repo = parse_repo(body.repo)
        if not repo:
            raise HTTPException(400, "Enter the repository as owner/name or a github.com URL.")
    branch = (body.branch or "").strip() or None
    if branch and not all(c.isalnum() or c in "-_./" for c in branch):
        raise HTTPException(400, "Invalid branch name.")
    pipe = (await db.execute(select(CIPipeline).where(
        CIPipeline.deployment_id == deployment.id))).scalar_one_or_none()
    if pipe is not None:
        if pipe.status in ("generating", "setting_up"):
            raise HTTPException(409, "The pipeline is already being updated.")
        if repo and repo.lower() != (pipe.repo_full_name or "").lower():
            pipe.repo_full_name = repo
            # The old pull request belongs to the other repository.
            pipe.pr_url = pipe.pr_number = pipe.pr_state = pipe.pr_branch = None
            if not branch:
                pipe.branch = None  # use the new repository's default branch
        if branch:
            pipe.branch = branch
        pipe.status = "generating"
        await db.commit()
    try:
        await asyncio.to_thread(svc.queue_generation, deployment.id, repo, branch, current_user.id)
    except Exception as exc:
        raise HTTPException(503, f"Could not queue the job (is the worker running?): {exc}") from exc
    return {"queued": True}


@router.post("/pipelines/{pipeline_id}/setup")
async def setup_pipeline(pipeline_id: _uuid.UUID, body: SetupBody,
                         current_user: User = Depends(_require_user), db: AsyncSession = Depends(get_db)):
    pipe = await _pipeline(db, current_user, pipeline_id)
    deployment = (await db.execute(select(Deployment).where(Deployment.id == pipe.deployment_id))).scalar_one()
    await _require_admin(db, current_user, deployment)
    if not (body.create_role or body.open_pr):
        raise HTTPException(400, "Nothing to do.")
    if pipe.status in ("generating", "setting_up"):
        raise HTTPException(409, "The pipeline is already being updated.")
    if not pipe.repo_full_name or not pipe.branch:
        raise HTTPException(400, "Set the GitHub repository and branch first.")
    if body.open_pr and await _token(db, current_user) is None:
        raise HTTPException(400, "Connect GitHub first so Infra Genie can open the pull request.")
    if body.open_pr and not body.create_role and (pipe.role_status != "ready" or svc.role_is_stale(pipe)):
        raise HTTPException(400, "Create the AWS role first: the workflow cannot deploy without it.")
    pipe.status = "setting_up"
    pipe.error = None
    await db.commit()
    try:
        await asyncio.to_thread(svc.queue_setup, pipe.id, current_user.id, body.create_role, body.open_pr)
    except Exception as exc:
        pipe.status = svc.derive_status(pipe)
        await db.commit()
        raise HTTPException(503, f"Could not queue the job (is the worker running?): {exc}") from exc
    return {"queued": True}


@router.get("/pipelines/{pipeline_id}/runs")
async def pipeline_runs(pipeline_id: _uuid.UUID, current_user: User = Depends(_require_user),
                        db: AsyncSession = Depends(get_db)):
    pipe = await _pipeline(db, current_user, pipeline_id)
    try:
        runs = await asyncio.to_thread(svc.list_runs, pipe, await _token(db, current_user))
    except GitHubError as exc:
        return {"runs": [], "error": str(exc)}
    return {"runs": runs, "error": None}


@router.get("/pipelines/{pipeline_id}/download")
async def download_pipeline(pipeline_id: _uuid.UUID, current_user: User = Depends(_require_user),
                            db: AsyncSession = Depends(get_db)):
    pipe = await _pipeline(db, current_user, pipeline_id)
    if not pipe.workflow_yaml:
        raise HTTPException(409, "The workflow has not been generated yet.")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(pipe.workflow_path or ".github/workflows/deploy.yml", pipe.workflow_yaml)
        for path, content in (pipe.extra_files or {}).items():
            archive.writestr(path, content)
    buffer.seek(0)
    name = cp.slug((pipe.facts or {}).get("project_name") or "app")
    return StreamingResponse(buffer, media_type="application/zip",
                             headers={"Content-Disposition": f'attachment; filename="{name}-cicd.zip"'})
