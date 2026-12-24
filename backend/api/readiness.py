"""Production readiness + AWS service requests API.

  GET  /api/cloud/aws/{connection_id}/readiness/targets            projects that can be checked
  GET  /api/cloud/aws/{connection_id}/readiness?project_id=…       a project's Terraform vs. stored facts
                                              (?profile=basic|scalable without project_id: baseline)
  POST /api/cloud/aws/{connection_id}/readiness?project_id=…       fetch what it needs from AWS now
  GET  /api/cloud/aws/{connection_id}/requests                     requests filed for this account
  POST /api/cloud/aws/{connection_id}/requests                     file a fix the user confirmed
  POST /api/cloud/aws/{connection_id}/requests/refresh             poll AWS for open requests now
  GET  /api/cloud/aws/requests/attention                           requests waiting on the user
  POST /api/cloud/aws/requests/{request_id}/reply                  reply to AWS on the case
  POST /api/cloud/aws/requests/{request_id}/case                   record a case filed in the console
  POST /api/cloud/aws/requests/{request_id}/close                  stop tracking a request

Open requests are also re-checked in the background (track_open_requests_forever,
started from main.py) so status changes and AWS replies show up without the
user doing anything.
"""
from __future__ import annotations

import asyncio
import logging
import re
import uuid as _uuid
from collections import defaultdict
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from aws import readiness as readiness
from deployment import infra_profiles
from aws import terraform_demand
from aws.connection import AWSConnectionError, aws_connection_service
from api.discovery import _require_user
from core.models import (
    AsyncSessionLocal, AWSServiceRequest, CloudAccount, CloudAccountStatus, Deployment, Project, User, get_db,
    serialize_utc_datetime,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/cloud", tags=["aws-readiness"])

TRACK_INTERVAL_SECONDS = 10 * 60
CLOUDFRONT_FAILURE_TITLE = "Your AWS account must be verified before it can use CloudFront"


# ── Schemas ───────────────────────────────────────────────────────────────────

class FileRequestBody(BaseModel):
    requirement_key: str
    project_id: Optional[_uuid.UUID] = None
    profile: str = infra_profiles.SCALABLE
    desired_value: Optional[float] = Field(default=None, gt=0)
    # Editable text the fix asks for (support case subject/body, SES website/use case).
    inputs: Optional[dict[str, str]] = None


class ReplyBody(BaseModel):
    message: str = Field(min_length=1, max_length=8000)


class CaseIdBody(BaseModel):
    case_id: str = Field(min_length=3, max_length=64)


class CloseBody(BaseModel):
    resolved: bool = False


# ── Helpers ───────────────────────────────────────────────────────────────────

async def _account(db: AsyncSession, connection_id: _uuid.UUID, user: User, *, connected: bool = True) -> CloudAccount:
    res = await db.execute(select(CloudAccount).where(
        CloudAccount.id == connection_id, CloudAccount.user_id == user.id))
    record = res.scalar_one_or_none()
    if record is None:
        raise HTTPException(status_code=404, detail="Cloud account connection not found.")
    if connected and (record.status != CloudAccountStatus.connected or not record.role_arn):
        raise HTTPException(status_code=400, detail="The AWS account must be connected. Verify the connection first.")
    return record


async def _request_for_user(db: AsyncSession, request_id: _uuid.UUID, user: User) -> AWSServiceRequest:
    res = await db.execute(select(AWSServiceRequest).where(
        AWSServiceRequest.id == request_id, AWSServiceRequest.user_id == user.id))
    req = res.scalar_one_or_none()
    if req is None:
        raise HTTPException(status_code=404, detail="Request not found.")
    return req


async def _assume(record: CloudAccount, purpose: str):
    return await asyncio.to_thread(
        aws_connection_service._sts.assume_role,
        role_arn=record.role_arn,
        external_id=record.external_id,
        session_name=f"InfraGenie{purpose}-{str(record.id)[:8]}",
    )


def _aws_error(exc: AWSConnectionError) -> HTTPException:
    return HTTPException(status_code=502, detail=f"Could not access the AWS account: {exc.message}")


def serialize_request(req: AWSServiceRequest) -> dict[str, Any]:
    return {
        "id": str(req.id),
        "cloud_account_id": str(req.cloud_account_id),
        "requirement_key": req.requirement_key,
        "kind": req.kind,
        "channel": req.channel,
        "title": req.title,
        "status": req.status,
        "is_open": req.status in readiness.OPEN_STATUSES,
        "needs_user": req.status in readiness.NEEDS_USER_STATUSES,
        "aws_status": req.aws_status,
        "region": req.region,
        "service_code": req.service_code,
        "quota_code": req.quota_code,
        "quota_name": req.quota_name,
        "current_value": req.current_value,
        "desired_value": req.desired_value,
        "aws_request_id": req.aws_request_id,
        "aws_case_id": req.aws_case_id,
        "display_case_id": req.display_case_id,
        "case_url": readiness.case_console_url(req.display_case_id),
        "create_case_url": readiness.manual_case_url() if req.channel == "console" else None,
        "subject": req.subject,
        "body": req.body,
        "communications": req.communications or [],
        "events": req.events or [],
        "error": req.error,
        "created_at": serialize_utc_datetime(req.created_at),
        "updated_at": serialize_utc_datetime(req.updated_at),
        "last_checked_at": serialize_utc_datetime(req.last_checked_at),
        "resolved_at": serialize_utc_datetime(req.resolved_at),
    }


def _event(status: str, message: str, **extra: Any) -> dict[str, Any]:
    return {"at": readiness._iso(readiness.utcnow()), "status": status, "message": message, **extra}


def _append_event(req: AWSServiceRequest, event: dict[str, Any]) -> None:
    # Reassign so SQLAlchemy sees the JSON column change.
    req.events = [*(req.events or []), event]


_STATUS_MESSAGES = {
    readiness.SUBMITTED: "Submitted to AWS.",
    readiness.PENDING: "AWS is reviewing the request.",
    readiness.CASE_OPENED: "AWS opened a support case to review the request.",
    readiness.ACTION_REQUIRED: "AWS is waiting for your reply.",
    readiness.AWAITING_USER: "Waiting for you to file the case in the AWS console.",
    readiness.APPROVED: "AWS approved the request.",
    readiness.RESOLVED: "Resolved.",
    readiness.DENIED: "AWS denied the request.",
    readiness.FAILED: "The request failed.",
    readiness.CLOSED: "The request was closed.",
}


async def _account_requests(db: AsyncSession, account_id: _uuid.UUID) -> list[AWSServiceRequest]:
    res = await db.execute(select(AWSServiceRequest)
                           .where(AWSServiceRequest.cloud_account_id == account_id)
                           .order_by(AWSServiceRequest.created_at.desc()))
    return list(res.scalars().all())


async def _cloudfront_failure_at(db: AsyncSession, account_id: _uuid.UUID) -> Optional[str]:
    """Newest deployment on this account that failed because CloudFront is not enabled."""
    res = await db.execute(select(Deployment.updated_at, Deployment.failure_details)
                           .where(Deployment.cloud_account_id == account_id,
                                  Deployment.failure_details.is_not(None))
                           .order_by(Deployment.updated_at.desc()).limit(25))
    for updated_at, failure in res.all():
        if isinstance(failure, dict) and str(failure.get("title", "")).startswith(CLOUDFRONT_FAILURE_TITLE):
            return readiness._iso(updated_at) if updated_at else None
    return None


# ── Deployment targets ────────────────────────────────────────────────────────

async def _org_projects(db: AsyncSession, user: User) -> list[Project]:
    from main import resolve_current_org  # lazy: main imports this module
    org = await resolve_current_org(user, db)
    res = await db.execute(select(Project).where(Project.org_id == org.id).order_by(Project.updated_at.desc()))
    return list(res.scalars().all())


async def _project_terraform(db: AsyncSession, project: Project, account_id: _uuid.UUID) -> tuple[dict, list, str]:
    """The Terraform that deploying this project will apply: the newest
    deployment plan (preferring this account's), else the project analysis."""
    res = await db.execute(select(Deployment).where(Deployment.project_id == project.id)
                           .order_by(Deployment.created_at.desc()).limit(20))
    deployments = sorted(res.scalars().all(), key=lambda d: d.cloud_account_id != account_id)
    for d in deployments:
        files, specs = terraform_demand.terraform_from_artifacts(d.artifacts)
        if files:
            return files, specs, "deployment_plan"
    files, specs = terraform_demand.terraform_from_artifacts(project.deployment_plan)
    return files, specs, "project_analysis" if files else "none"


async def _demand(db: AsyncSession, user: User, record: CloudAccount,
                  project_id: Optional[_uuid.UUID], profile: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """(demand, target description) for a project's Terraform or a profile baseline."""
    if project_id:
        project = next((p for p in await _org_projects(db, user) if p.id == project_id), None)
        if project is None:
            raise HTTPException(status_code=404, detail="Project not found in your workspace.")
        files, specs, source = await _project_terraform(db, project, record.id)
        if not files:
            raise HTTPException(status_code=409, detail=(
                f"\"{project.name}\" has no Terraform yet. Analyze the project first, so Infra Genie knows "
                "which AWS services it will deploy."))
        demand = terraform_demand.demand_from_terraform(files, profile=project.infra_profile,
                                                        resource_specifications=specs)
        if not demand["resource_count"]:
            raise HTTPException(status_code=409, detail=(
                f"The Terraform for \"{project.name}\" declares no AWS resources. Re-analyze the project "
                "or generate a new deployment plan."))
        return demand, {"kind": "project", "project_id": str(project.id), "project_name": project.name,
                        "terraform_source": source}
    demand = terraform_demand.baseline_demand(profile)
    return demand, {"kind": "baseline", "project_id": None, "project_name": None, "terraform_source": "baseline"}


async def _evaluated(db: AsyncSession, record: CloudAccount, demand: dict[str, Any],
                     target: dict[str, Any]) -> dict[str, Any]:
    requests = [serialize_request(r) for r in await _account_requests(db, record.id)]
    return readiness.evaluate(record.readiness_result, demand, target=target, requests=requests,
                              cloudfront_failure_at=await _cloudfront_failure_at(db, record.id))


async def run_readiness_check(db: AsyncSession, record: CloudAccount, demand: dict[str, Any]) -> dict[str, Any]:
    """Fetch what `demand` needs from AWS and merge it into the account's facts."""
    session = await _assume(record, "Readiness")
    facts = await asyncio.to_thread(
        readiness.collect_facts, session, account_id=record.account_id, region=record.region,
        demand=demand, previous=record.readiness_result)
    record.readiness_result = facts
    record.readiness_checked_at = readiness.utcnow()
    await db.commit()
    logger.info("[AUDIT] aws_readiness.checked | account=%s | quotas=%d | errors=%d",
                record.account_id, len(demand.get("quota_needs", {})), len(facts.get("errors", [])))
    return facts


async def run_readiness_for_workspace(db: AsyncSession, record: CloudAccount, user: User) -> None:
    """Discovery hook: check everything any of the workspace's projects (and
    both baselines) will need, so every target is ready to view."""
    demands = [terraform_demand.baseline_demand(p) for p in infra_profiles.PROFILES]
    for project in await _org_projects(db, user):
        files, specs, _ = await _project_terraform(db, project, record.id)
        if files:
            demands.append(terraform_demand.demand_from_terraform(
                files, profile=project.infra_profile, resource_specifications=specs))
    await run_readiness_check(db, record, terraform_demand.merge_for_collection(demands))


def _mark_requirement_met(record: CloudAccount, key: str, req: AWSServiceRequest) -> None:
    """Reflect a finished request in the stored facts so the check turns green
    without waiting for the next full readiness run."""
    facts = dict(record.readiness_result or {})
    if not facts:
        return
    if key.startswith("slr:"):
        facts["service_linked_roles"] = {**(facts.get("service_linked_roles") or {}), key[4:]: True}
    elif key == "default_vpc":
        facts["default_vpc"] = True
    elif key == "cloudfront_access":
        facts["cloudfront"] = {"state": readiness.OK, "confirmed": True,
                               "detail": "AWS enabled CloudFront for this account."}
    elif key == "ses_production_access":
        facts["ses"] = {**(facts.get("ses") or {}), "production_access": True, "review_status": "GRANTED"}
    elif key.startswith("quota:") and key[6:] in (facts.get("quotas") or {}) and req.desired_value:
        quotas = dict(facts["quotas"])
        quotas[key[6:]] = {**quotas[key[6:]], "value": req.desired_value, "pending_request": None}
        facts["quotas"] = quotas
    record.readiness_result = facts


# ── Readiness ─────────────────────────────────────────────────────────────────

@router.get("/aws/{connection_id}/readiness/targets", summary="Projects whose deployment readiness can be checked")
async def readiness_targets(
    connection_id: _uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_require_user),
):
    record = await _account(db, connection_id, current_user, connected=False)
    out = []
    for project in await _org_projects(db, current_user):
        files, specs, source = await _project_terraform(db, project, record.id)
        demand = terraform_demand.demand_from_terraform(files, profile=project.infra_profile,
                                                        resource_specifications=specs) if files else None
        out.append({
            "project_id": str(project.id),
            "project_name": project.name,
            "infra_profile": infra_profiles.normalize(project.infra_profile),
            "terraform_source": source,
            "resource_count": demand["resource_count"] if demand else 0,
            "services": [s["label"] for s in demand["services"]] if demand else [],
            "updated_at": serialize_utc_datetime(project.updated_at),
        })
    return out


@router.get("/aws/{connection_id}/readiness", summary="Readiness of a deployment target from stored facts")
async def get_readiness(
    connection_id: _uuid.UUID,
    project_id: Optional[_uuid.UUID] = None,
    profile: str = infra_profiles.SCALABLE,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_require_user),
):
    record = await _account(db, connection_id, current_user, connected=False)
    demand, target = await _demand(db, current_user, record, project_id, profile)
    return {"status": "SUCCESS" if record.readiness_result else "NOT_RUN",
            "readiness": await _evaluated(db, record, demand, target)}


@router.post("/aws/{connection_id}/readiness", summary="Check a deployment target against AWS now")
async def check_readiness(
    connection_id: _uuid.UUID,
    project_id: Optional[_uuid.UUID] = None,
    profile: str = infra_profiles.SCALABLE,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_require_user),
):
    record = await _account(db, connection_id, current_user)
    demand, target = await _demand(db, current_user, record, project_id, profile)
    try:
        await run_readiness_check(db, record, demand)
    except AWSConnectionError as exc:
        raise _aws_error(exc)
    return {"status": "SUCCESS", "readiness": await _evaluated(db, record, demand, target)}


# ── Requests ──────────────────────────────────────────────────────────────────

@router.get("/aws/requests/attention", summary="Requests that are waiting on the user")
async def requests_needing_attention(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_require_user),
):
    res = await db.execute(select(AWSServiceRequest, CloudAccount.account_id)
                           .join(CloudAccount, CloudAccount.id == AWSServiceRequest.cloud_account_id)
                           .where(AWSServiceRequest.user_id == current_user.id,
                                  AWSServiceRequest.status.in_(readiness.NEEDS_USER_STATUSES))
                           .order_by(AWSServiceRequest.updated_at.desc()))
    return [{**serialize_request(req), "aws_account_id": account_id} for req, account_id in res.all()]


@router.get("/aws/{connection_id}/requests", summary="AWS requests filed for this account")
async def list_requests(
    connection_id: _uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_require_user),
):
    record = await _account(db, connection_id, current_user, connected=False)
    return [serialize_request(r) for r in await _account_requests(db, record.id)]


_CHANNEL = {"quota_increase": "service_quotas", "auto_fix": "direct", "ses_production": "ses_api"}


@router.post("/aws/{connection_id}/requests", summary="File a confirmed fix with AWS", status_code=201)
async def file_request(
    connection_id: _uuid.UUID,
    body: FileRequestBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_require_user),
):
    record = await _account(db, connection_id, current_user)
    if not record.readiness_result:
        raise HTTPException(status_code=400, detail="Run the readiness check first.")
    key = body.requirement_key
    for existing in await _account_requests(db, record.id):
        if existing.requirement_key == key and existing.status in readiness.OPEN_STATUSES:
            raise HTTPException(status_code=409, detail="A request for this is already open. Track it below.")

    demand, target = await _demand(db, current_user, record, body.project_id, body.profile)
    evaluation = await _evaluated(db, record, demand, target)
    check = next((c for c in evaluation["checks"] if c["key"] == key), None)
    fix = (check or {}).get("fix")
    if not check or not fix or fix["type"] == "manual":
        raise HTTPException(status_code=400, detail="Nothing to request for this item. Run the readiness check again.")

    inputs = {i["name"]: (body.inputs or {}).get(i["name"]) or i.get("value") for i in fix.get("inputs") or []}
    missing = [i["label"] for i in fix.get("inputs") or [] if i.get("required") and not str(inputs.get(i["name"]) or "").strip()]
    if missing:
        raise HTTPException(status_code=400, detail=f"Fill in: {', '.join(missing)}.")

    channel = _CHANNEL.get(fix["type"]) or fix.get("channel", "support_api")
    req = AWSServiceRequest(
        cloud_account_id=record.id, user_id=current_user.id, requirement_key=key,
        kind=fix["type"], channel=channel, title=check["title"], region=record.region,
        status=readiness.SUBMITTED, communications=[], events=[],
    )
    cf = record.readiness_result.get("cloudfront") or {}
    cloudfront_block_confirmed = bool(cf.get("confirmed")) and cf.get("state") == readiness.ACTION_NEEDED

    try:
        if channel == "console":
            # Basic support plan: AWS only accepts this case from the console.
            req.subject, req.body = inputs.get("subject"), inputs.get("body")
            req.status = readiness.AWAITING_USER
            _append_event(req, _event(req.status,
                                      "Case text prepared. File it in AWS Support Center, then enter the case ID here.",
                                      cloudfront_block_confirmed=cloudfront_block_confirmed))
        else:
            session = await _assume(record, "Request")
            if fix["type"] == "quota_increase":
                result = await asyncio.to_thread(
                    readiness.file_quota_increase, session, region=record.region, qid=key.removeprefix("quota:"),
                    desired_value=body.desired_value or fix["desired_value"])
                req.title = f"Increase {result.get('quota_name') or check['title']}"
                req.region = result["api_region"]
                req.service_code, req.quota_code = result["service_code"], result["quota_code"]
                req.quota_name = result.get("quota_name")
                req.current_value, req.desired_value = result.get("current_value"), result.get("desired_value")
                req.aws_request_id, req.aws_status = result.get("aws_request_id"), result.get("aws_status")
                req.aws_case_id, req.status = result.get("aws_case_id"), result["status"]
                _append_event(req, _event(req.status, result.get("note") or
                                          f"Requested {readiness._fmt(req.current_value)} → {readiness._fmt(req.desired_value)} through Service Quotas."))
            elif fix["type"] == "support_case":
                req.subject, req.body = inputs.get("subject"), inputs.get("body")
                result = await asyncio.to_thread(readiness.file_support_case, session, subject=req.subject, body=req.body)
                req.aws_case_id, req.display_case_id = result["aws_case_id"], result.get("display_case_id")
                req.aws_status, req.status = result.get("aws_status"), result["status"]
                _append_event(req, _event(req.status, f"Opened AWS Support case {req.display_case_id or ''}".strip() + ".",
                                          cloudfront_block_confirmed=cloudfront_block_confirmed))
            elif fix["type"] == "ses_production":
                req.subject = f"SES production access ({inputs.get('mail_type')}) for {inputs.get('website_url')}"
                req.body = inputs.get("use_case")
                result = await asyncio.to_thread(
                    readiness.file_ses_production_access, session, region=record.region,
                    website_url=inputs["website_url"], use_case=inputs["use_case"],
                    mail_type=inputs.get("mail_type") or "TRANSACTIONAL")
                req.aws_status, req.aws_case_id, req.status = result.get("aws_status"), result.get("aws_case_id"), result["status"]
                _append_event(req, _event(req.status, "Submitted the SES production access request."))
                if req.status == readiness.APPROVED:
                    req.resolved_at = readiness.utcnow()
                    _mark_requirement_met(record, key, req)
            else:  # auto_fix
                result = await asyncio.to_thread(readiness.apply_auto_fix, session, region=record.region, key=key)
                req.status = result["status"]
                req.resolved_at = readiness.utcnow()
                _append_event(req, _event(req.status, result["note"]))
                _mark_requirement_met(record, key, req)
    except AWSConnectionError as exc:
        raise _aws_error(exc)
    except readiness.RequestError as exc:
        # Keep a record so the user sees what was attempted and why it failed.
        req.status = readiness.FAILED
        req.error = str(exc)
        _append_event(req, _event(readiness.FAILED, str(exc)))
        db.add(req)
        await db.commit()
        raise HTTPException(status_code=422, detail=str(exc))

    req.last_checked_at = readiness.utcnow()
    db.add(req)
    await db.commit()
    await db.refresh(req)
    logger.info("[AUDIT] aws_request.filed | user=%s | account=%s | key=%s | kind=%s | channel=%s | status=%s",
                current_user.id, record.account_id, key, req.kind, req.channel, req.status)
    return serialize_request(req)


@router.post("/aws/{connection_id}/requests/refresh", summary="Check AWS for updates on open requests now")
async def refresh_requests(
    connection_id: _uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_require_user),
):
    record = await _account(db, connection_id, current_user)
    open_requests = [r for r in await _account_requests(db, record.id) if r.status in readiness.OPEN_STATUSES]
    if open_requests:
        try:
            await _refresh_account_requests(db, record, open_requests)
        except AWSConnectionError as exc:
            raise _aws_error(exc)
    return [serialize_request(r) for r in await _account_requests(db, record.id)]


@router.post("/aws/requests/{request_id}/reply", summary="Reply to AWS on the request's support case")
async def reply_to_request(
    request_id: _uuid.UUID,
    body: ReplyBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_require_user),
):
    req = await _request_for_user(db, request_id, current_user)
    if not req.aws_case_id:
        raise HTTPException(status_code=400, detail="This request has no AWS Support case to reply to.")
    record = await _account(db, req.cloud_account_id, current_user)
    if (record.readiness_result or {}).get("support_api") is not True:
        raise HTTPException(status_code=400, detail="Your support plan does not allow replies through the API. "
                                                    "Reply from the AWS Support Center instead.")
    try:
        session = await _assume(record, "Reply")
        await asyncio.to_thread(readiness.reply_to_case, session, case_id=req.aws_case_id, message=body.message)
    except AWSConnectionError as exc:
        raise _aws_error(exc)
    except readiness.RequestError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    req.communications = [*(req.communications or []), {
        "at": readiness._iso(readiness.utcnow()), "from": current_user.email, "from_aws": False, "body": body.message,
    }]
    if req.status == readiness.ACTION_REQUIRED:
        req.status = readiness.PENDING
    _append_event(req, _event(req.status, "You replied to AWS."))
    await db.commit()
    await db.refresh(req)
    return serialize_request(req)


@router.post("/aws/requests/{request_id}/case", summary="Record the case ID of a case filed in the AWS console")
async def record_console_case(
    request_id: _uuid.UUID,
    body: CaseIdBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_require_user),
):
    req = await _request_for_user(db, request_id, current_user)
    if req.channel != "console":
        raise HTTPException(status_code=400, detail="Only requests filed in the AWS console take a case ID.")
    case_id = body.case_id.strip()
    if not re.fullmatch(r"[A-Za-z0-9-]{3,64}", case_id):
        raise HTTPException(status_code=400, detail="Enter the case ID exactly as AWS shows it, e.g. 171234567800123.")
    req.display_case_id = case_id
    if req.status == readiness.AWAITING_USER:
        req.status = readiness.PENDING
    _append_event(req, _event(req.status, f"You filed AWS Support case {case_id}. Infra Genie re-checks CloudFront access until it is enabled."))
    await db.commit()
    await db.refresh(req)
    return serialize_request(req)


@router.post("/aws/requests/{request_id}/close", summary="Stop tracking a request")
async def close_request(
    request_id: _uuid.UUID,
    body: CloseBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_require_user),
):
    req = await _request_for_user(db, request_id, current_user)
    if req.status in readiness.OPEN_STATUSES:
        req.status = readiness.RESOLVED if body.resolved else readiness.CLOSED
        req.resolved_at = readiness.utcnow()
        _append_event(req, _event(req.status, "Marked resolved by you." if body.resolved
                                  else "You stopped tracking this request. Nothing was changed in AWS."))
        await db.commit()
        await db.refresh(req)
    return serialize_request(req)


# ── Tracking ──────────────────────────────────────────────────────────────────

async def _refresh_account_requests(db: AsyncSession, record: CloudAccount,
                                    open_requests: list[AWSServiceRequest]) -> None:
    session = await _assume(record, "Tracking")
    support_api = (record.readiness_result or {}).get("support_api")
    for req in open_requests:
        try:
            updates = await asyncio.to_thread(
                readiness.refresh_request, session, serialize_request(req), support_api=support_api)
        except Exception as exc:  # one bad request must not stop the others
            logger.warning("[READINESS] refresh failed | request=%s | %s", req.id, readiness._error_message(exc))
            req.last_checked_at = readiness.utcnow()
            continue
        _apply_updates(record, req, updates)
        req.last_checked_at = readiness.utcnow()
    await db.commit()


def _apply_updates(record: CloudAccount, req: AWSServiceRequest, updates: dict[str, Any]) -> None:
    for field in ("aws_status", "aws_case_id", "display_case_id"):
        if updates.get(field) and updates[field] != getattr(req, field):
            if field == "aws_case_id" and not req.aws_case_id:
                _append_event(req, _event(req.status, "AWS opened a support case for this request."))
            setattr(req, field, updates[field])

    if "communications" in updates:
        known = {(c.get("at"), c.get("body")) for c in req.communications or []}
        fresh = [c for c in updates["communications"] if (c.get("at"), c.get("body")) not in known]
        if any(c.get("from_aws") for c in fresh):
            _append_event(req, _event(updates.get("status", req.status), "AWS replied on the support case."))
        # AWS's copy is authoritative; keep local replies AWS has not echoed yet.
        aws_bodies = {c.get("body") for c in updates["communications"]}
        pending_local = [c for c in req.communications or [] if not c.get("from_aws") and c.get("body") not in aws_bodies]
        req.communications = sorted([*updates["communications"], *pending_local], key=lambda c: c.get("at") or "")

    status = updates.get("status")
    if status and status != req.status:
        req.status = status
        _append_event(req, _event(status, updates.get("note") or _STATUS_MESSAGES.get(status, status)))
        if status not in readiness.OPEN_STATUSES:
            req.resolved_at = readiness.utcnow()
        if status in (readiness.APPROVED, readiness.RESOLVED):
            _mark_requirement_met(record, req.requirement_key, req)


async def track_open_requests_once() -> int:
    """Refresh every open request, grouped per account. Returns how many were checked."""
    checked = 0
    async with AsyncSessionLocal() as db:
        res = await db.execute(select(AWSServiceRequest)
                               .where(AWSServiceRequest.status.in_(readiness.OPEN_STATUSES)))
        by_account: dict[_uuid.UUID, list[AWSServiceRequest]] = defaultdict(list)
        for req in res.scalars().all():
            by_account[req.cloud_account_id].append(req)
        for account_id, requests in by_account.items():
            record = await db.get(CloudAccount, account_id)
            if record is None or record.status != CloudAccountStatus.connected or not record.role_arn:
                continue
            try:
                await _refresh_account_requests(db, record, requests)
                checked += len(requests)
            except Exception as exc:
                logger.warning("[READINESS] tracking failed | account=%s | %s", record.account_id, exc)
                await db.rollback()
    return checked


async def track_open_requests_forever(interval: int = TRACK_INTERVAL_SECONDS) -> None:
    """Background loop started at API startup."""
    while True:
        await asyncio.sleep(interval)
        try:
            checked = await track_open_requests_once()
            if checked:
                logger.info("[READINESS] tracked %d open AWS request(s)", checked)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("[READINESS] tracking loop error")
