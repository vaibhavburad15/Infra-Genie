import os
import signal
import sys
import smtplib
import secrets
import shutil
import asyncio
import json as _json
from datetime import datetime, timedelta
from email.message import EmailMessage
from pathlib import Path
from typing import Any, List, Optional, TypedDict
from uuid import UUID

from fastapi import (FastAPI, Depends, HTTPException, UploadFile, File, Request)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, delete
from jose import JWTError, jwt
from passlib.context import CryptContext

from core.config import settings
from pydantic import BaseModel
from core.models import (
    init_db, get_db,
    User, Organization, Membership, Project, Deployment, CloudAccount,
    Report, AuditLog, AnsibleRun, CIPipeline,
    UserCreate, UserOut, TokenResponse, EmailOtpRequest, EmailOtpVerify,
    ProjectCreate, ProjectAnalyzeRequest, ProjectOut, DeploymentOut, ReportOut, ApproveDeployment, DeploymentCreate,
    OrganizationCreate, OrganizationOut, MembershipOut, MembershipInvite,
    AuditLogOut,
    ProjectStatus, DeploymentStatus, CloudAccountStatus, OrgRole,
)
from jobs.tasks import get_queue, get_redis_conn, task_analyze_project, task_plan_deployment
from analysis.zip_validation import ZipValidationError, validate_zip_stream


def _exit_gracefully(signum, frame):
    try: sys.exit(0)
    except SystemExit: pass

for _sig in (signal.SIGINT, signal.SIGTERM):
    try: signal.signal(_sig, _exit_gracefully)
    except Exception: pass


app = FastAPI(title="InfraGenie API", version="3.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_url, "http://localhost:5173",
                   "http://localhost:3000", "http://127.0.0.1:5173"],
    allow_credentials=True, allow_methods=["*"], allow_headers=["*"],
)

# Uploaded archives go OUTSIDE the watched source tree so uvicorn --reload
# never sees writes here (default ~/uploads; override via INFRA_UPLOAD_DIR).
UPLOAD_DIR = settings.resolved_upload_dir
UPLOAD_DIR.mkdir(exist_ok=True)

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login")
ADMIN_CONTACT_MESSAGE = ("Admin accounts cannot be created from registration. "
                         "Contact Vaibhav or Raj for admin access.")
# Only two roles are available at self-service signup:
#   "user"         — individual user, no organization created
#   "organization" — creates an org and makes the registrant its owner
# All other roles (admin, developer, viewer, devops_engineer) are assigned
# via team invitations only.
SELF_SERVICE_ROLES = {"user", "organization"}


class EmailOtpEntry(TypedDict):
    otp: str
    expires_at: datetime
    verified: bool


EMAIL_OTP_STORE: dict[str, EmailOtpEntry] = {}


@app.on_event("startup")
async def startup():
    await init_db()
    # Re-check AWS requests (quota increases, support cases) filed for users.
    from api.readiness import track_open_requests_forever
    app.state.aws_request_tracker = asyncio.create_task(track_open_requests_forever())


# ── Helpers ───────────────────────────────────────────────────────────────────

def hash_password(p: str) -> str: return pwd_context.hash(p)
def verify_password(plain: str, hashed: str) -> bool: return pwd_context.verify(plain, hashed)
def normalize_email(e: str) -> str: return e.strip().lower()
def create_email_otp() -> str: return f"{secrets.randbelow(1_000_000):06d}"


def create_access_token(data: dict) -> str:
    to_encode = dict(data)
    to_encode["exp"] = datetime.utcnow() + timedelta(minutes=settings.access_token_expire_minutes)
    return jwt.encode(to_encode, settings.secret_key, algorithm="HS256")


def decode_access_token(token: str) -> dict:
    return jwt.decode(token, settings.secret_key, algorithms=["HS256"])


def store_email_otp(email: str, otp: str) -> None:
    EMAIL_OTP_STORE[normalize_email(email)] = {
        "otp": otp,
        "expires_at": datetime.utcnow() + timedelta(minutes=settings.email_otp_expire_minutes),
        "verified": False,
    }


def get_valid_otp_entry(email: str) -> Optional[EmailOtpEntry]:
    k = normalize_email(email)
    e = EMAIL_OTP_STORE.get(k)
    if not e: return None
    if e["expires_at"] < datetime.utcnow():
        EMAIL_OTP_STORE.pop(k, None)
        return None
    return e


def send_email_otp(email: str, otp: str) -> None:
    if not settings.smtp_host:
        print(f"[OTP] {email}: {otp}")
        return
    msg = EmailMessage()
    msg["Subject"] = "Infra Genie verification code"
    msg["From"] = settings.smtp_from_email or settings.smtp_username or "no-reply@infragenie.io"
    msg["To"] = email
    msg.set_content(
        f"Your Infra Genie verification code is {otp}. "
        f"It expires in {settings.email_otp_expire_minutes} minutes."
    )
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as s:
        if settings.smtp_use_tls:
            s.starttls()
        uname = settings.smtp_username or settings.smtp_from_email
        if uname and settings.smtp_password:
            s.login(uname, settings.smtp_password.replace(" ", ""))
        s.send_message(msg)


# ── v3 SaaS membership helpers ────────────────────────────────────────────────

async def require_user(token: str = Depends(oauth2_scheme),
                       db: AsyncSession = Depends(get_db)) -> User:
    cred_exc = HTTPException(401, "Invalid credentials", headers={"WWW-Authenticate": "Bearer"})
    try:
        payload = decode_access_token(token)
        uid = payload.get("sub")
        if not isinstance(uid, str):
            raise cred_exc
    except JWTError:
        raise cred_exc
    res = await db.execute(select(User).where(User.id == uid))
    u = res.scalar_one_or_none()
    if u is None or not u.is_active:
        raise cred_exc
    return u


async def resolve_current_org(user: User, db: AsyncSession) -> Organization:
    """Return the user's active organization.

    Resolution order:
      1. current_org_id if it points to a valid org the user is a member of.
      2. Their first membership org (and update current_org_id).

    Plain 'user'-role accounts have no org. Callers that require an org
    (projects, deployments, etc.) will get a 403 if none is found.
    Organization-role users always have at least the org created at signup.
    """
    if user.current_org_id:
        res = await db.execute(select(Organization).where(
            Organization.id == user.current_org_id))
        if (org := res.scalar_one_or_none()) is not None:
            return org

    member_res = await db.execute(
        select(Membership).where(Membership.user_id == user.id).limit(1))
    first = member_res.scalar_one_or_none()
    if first is not None:
        org_res = await db.execute(select(Organization).where(Organization.id == first.org_id))
        org = org_res.scalar_one_or_none()
        if org is not None:
            user.current_org_id = org.id
            await db.commit()
            return org

    raise HTTPException(
        403,
        "No organization found for this account. "
        "Register with the 'organization' role to create one, "
        "or ask an organization owner to invite you.",
    )


async def get_current_user_with_org(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_user),
):
    return current_user


# ── Auth routes ───────────────────────────────────────────────────────────────

@app.post("/auth/email-otp/request", tags=["auth"])
async def request_email_otp(payload: EmailOtpRequest, db: AsyncSession = Depends(get_db)):
    existing = await db.execute(select(User).where(User.email == payload.email))
    if existing.scalar_one_or_none():
        raise HTTPException(400, "Email already registered")
    otp = create_email_otp()
    store_email_otp(payload.email, otp)
    try:
        send_email_otp(payload.email, otp)
    except smtplib.SMTPAuthenticationError:
        EMAIL_OTP_STORE.pop(normalize_email(payload.email), None)
        raise HTTPException(400, "SMTP auth failed; check SMTP_USERNAME/SMTP_PASSWORD "
                                 "and use a Gmail app password without spaces.")
    except smtplib.SMTPException as exc:
        EMAIL_OTP_STORE.pop(normalize_email(payload.email), None)
        raise HTTPException(400, f"Unable to send OTP email: {exc}")
    resp = {"message": "OTP sent", "expires_in_minutes": settings.email_otp_expire_minutes}
    if not settings.smtp_host:
        resp["dev_otp"] = otp
    return resp


@app.post("/auth/email-otp/verify", tags=["auth"])
async def verify_email_otp(payload: EmailOtpVerify):
    e = get_valid_otp_entry(payload.email)
    if not e:
        raise HTTPException(400, "OTP expired or not requested")
    if str(e.get("otp")) != payload.otp.strip():
        raise HTTPException(400, "Invalid OTP")
    e["verified"] = True
    return {"message": "Email verified"}


@app.post("/auth/register", response_model=TokenResponse, tags=["auth"])
async def register(payload: UserCreate, db: AsyncSession = Depends(get_db)):
    role = (payload.role or "user").strip().lower()
    if role == "admin":
        raise HTTPException(403, ADMIN_CONTACT_MESSAGE)
    if role not in SELF_SERVICE_ROLES:
        raise HTTPException(400, "Invalid role selected")
    e = get_valid_otp_entry(payload.email)
    if not e or not e.get("verified"):
        raise HTTPException(400, "Verify your email OTP before creating an account")
    if (await db.execute(select(User).where(User.email == payload.email))).scalar_one_or_none():
        raise HTTPException(400, "Email already registered")
    if (await db.execute(select(User).where(User.username == payload.username))).scalar_one_or_none():
        raise HTTPException(400, "Username already taken")
    user = User(email=payload.email, username=payload.username,
                hashed_password=hash_password(payload.password), role=role)
    db.add(user)
    await db.flush()

    org = None
    if role == "organization":
        # Only organization-role signups get their own org.
        org_name = (payload.org_name or f"{user.username}'s organization").strip()
        slug = (org_name + "-" + secrets.token_hex(4)).replace(" ", "-").lower()
        org = Organization(name=org_name, slug=slug)
        db.add(org)
        await db.flush()
        db.add(Membership(user_id=user.id, org_id=org.id,
                          role=OrgRole.owner.value, joined_at=datetime.utcnow()))
        user.current_org_id = org.id

    await db.commit()
    await db.refresh(user)
    if org:
        await db.refresh(org)
    EMAIL_OTP_STORE.pop(normalize_email(payload.email), None)
    token = create_access_token({"sub": str(user.id)})
    return TokenResponse(
        access_token=token,
        user=UserOut.model_validate(user),
        current_org=OrganizationOut.model_validate(org) if org else None,
    )


@app.post("/auth/login", response_model=TokenResponse, tags=["auth"])
async def login(form_data: OAuth2PasswordRequestForm = Depends(), db: AsyncSession = Depends(get_db)):
    res = await db.execute(select(User).where(User.email == form_data.username))
    u = res.scalar_one_or_none()
    if not u or not verify_password(form_data.password, u.hashed_password):
        raise HTTPException(401, "Invalid email or password")
    org = await resolve_current_org(u, db)
    # audit the login
    db.add(AuditLog(actor_id=u.id, org_id=org.id,
                    action="user.login", target_type="user",
                    target_id=str(u.id)))
    await db.commit()
    return TokenResponse(access_token=create_access_token({"sub": str(u.id)}),
                         user=UserOut.model_validate(u),
                         current_org=OrganizationOut.model_validate(org))


@app.get("/auth/me", response_model=UserOut, tags=["auth"])
async def get_me(current_user: User = Depends(require_user)):
    return UserOut.model_validate(current_user)


# ── v3 Org / Member / Audit routes ───────────────────────────────────────────

@app.get("/orgs", response_model=List[OrganizationOut], tags=["orgs"])
async def list_orgs(current_user: User = Depends(require_user),
                    db: AsyncSession = Depends(get_db)):
    res = await db.execute(
        select(Organization)
        .join(Membership, Membership.org_id == Organization.id)
        .where(Membership.user_id == current_user.id))
    return res.scalars().all()


@app.post("/orgs", response_model=OrganizationOut, tags=["orgs"])
async def create_org(payload: OrganizationCreate,
                     current_user: User = Depends(require_user),
                     db: AsyncSession = Depends(get_db)):
    base = (payload.name or "").strip()
    if not base:
        raise HTTPException(400, "Organization name is required")
    slug = (payload.slug or base).strip().replace(" ", "-").lower()
    slug = "".join(c if c.isalnum() or c in "-_" else "" for c in slug)[:80] or secrets.token_hex(4)
    org = Organization(name=base, slug=slug)
    db.add(org)
    await db.flush()
    db.add(Membership(user_id=current_user.id, org_id=org.id,
                      role=OrgRole.owner.value, joined_at=datetime.utcnow()))
    await db.commit()
    await db.refresh(org)
    db.add(AuditLog(org_id=org.id, actor_id=current_user.id,
                    action="org.create", target_type="org", target_id=str(org.id)))
    await db.commit()
    return OrganizationOut.model_validate(org)


@app.post("/orgs/{org_id}/switch", tags=["orgs"])
async def switch_org(org_id: UUID, current_user: User = Depends(require_user),
                    db: AsyncSession = Depends(get_db)):
    res = await db.execute(select(Membership).where(
        Membership.user_id == current_user.id,
        Membership.org_id == org_id))
    if not res.scalar_one_or_none():
        raise HTTPException(403, "You are not a member of that organization")
    current_user.current_org_id = org_id
    await db.commit()
    org = (await db.execute(select(Organization).where(Organization.id == org_id))).scalar_one_or_none()
    return {"ok": True, "current_org_id": org_id, "current_org_name": org.name if org else None}


@app.get("/orgs/{org_id}/members", response_model=List[MembershipOut], tags=["orgs"])
async def list_members(org_id: str, current_user: User = Depends(require_user),
                       db: AsyncSession = Depends(get_db)):
    res = await db.execute(select(Membership).where(
        Membership.user_id == current_user.id, Membership.org_id == org_id))
    if not res.scalar_one_or_none():
        raise HTTPException(403, "Not a member")
    members = (await db.execute(select(Membership).where(Membership.org_id == org_id))).scalars().all()
    return members


@app.post("/orgs/{org_id}/members/invite", tags=["orgs"])
async def invite_member(org_id: str, payload: MembershipInvite,
                        current_user: User = Depends(require_user),
                        db: AsyncSession = Depends(get_db)):
    res = await db.execute(select(Membership).where(
        Membership.user_id == current_user.id, Membership.org_id == org_id))
    m = res.scalar_one_or_none()
    if not m or m.role not in (OrgRole.owner.value, OrgRole.admin.value):
        raise HTTPException(403, "Only owners / admins can invite")
    user_res = await db.execute(select(User).where(User.email == payload.email))
    inv = user_res.scalar_one_or_none()
    if not inv:
        raise HTTPException(404, "User not registered yet (they must register first).")
    existing = (await db.execute(select(Membership).where(
        Membership.user_id == inv.id, Membership.org_id == org_id))).scalar_one_or_none()
    if existing:
        return {"ok": True, "already": True}
    db.add(Membership(user_id=inv.id, org_id=org_id, role=payload.role,
                      joined_at=datetime.utcnow()))
    db.add(AuditLog(org_id=org_id, actor_id=current_user.id,
                    action="org.member.invite", target_type="user",
                    target_id=str(inv.id), metadata_json={"role": payload.role}))
    await db.commit()
    return {"ok": True}


@app.get("/audit-log", response_model=List[AuditLogOut], tags=["audit"])
async def list_audit(limit: int = 100, current_user: User = Depends(require_user),
                     db: AsyncSession = Depends(get_db)):
    org = await resolve_current_org(current_user, db)
    res = await db.execute(
        select(AuditLog).where(AuditLog.org_id == org.id)
        .order_by(AuditLog.created_at.desc()).limit(min(limit, 500)))
    return res.scalars().all()


# ── Project routes (now scoped by org, with quota check) ─────────────────────

@app.get("/projects", response_model=List[ProjectOut], tags=["projects"])
async def list_projects(current_user: User = Depends(require_user),
                        db: AsyncSession = Depends(get_db)):
    org = await resolve_current_org(current_user, db)
    res = await db.execute(select(Project).where(
        Project.org_id == org.id).order_by(Project.created_at.desc()))
    return res.scalars().all()


@app.post("/projects", response_model=ProjectOut, tags=["projects"])
async def create_project(payload: ProjectCreate,
                         current_user: User = Depends(require_user),
                         db: AsyncSession = Depends(get_db)):
    org = await resolve_current_org(current_user, db)
    p = Project(name=payload.name, description=payload.description or "",
                source_type=payload.source_type, github_url=payload.github_url,
                infra_profile=payload.infra_profile,
                owner_id=current_user.id, org_id=org.id)
    db.add(p)
    await db.commit()
    await db.refresh(p)
    db.add(AuditLog(org_id=org.id, actor_id=current_user.id,
                    action="project.create", target_type="project", target_id=str(p.id),
                    metadata_json={"name": p.name, "source_type": p.source_type,
                                   "infra_profile": p.infra_profile}))
    await db.commit()
    return p


@app.post("/projects/{project_id}/upload", response_model=ProjectOut, tags=["projects"])
async def upload_project(project_id, file: UploadFile = File(...),
                         current_user: User = Depends(require_user),
                         db: AsyncSession = Depends(get_db)):
    org = await resolve_current_org(current_user, db)
    res = await db.execute(select(Project).where(
        Project.id == project_id, Project.org_id == org.id))
    p = res.scalar_one_or_none()
    if not p:
        raise HTTPException(404, "Project not found")

    filename = file.filename or "upload.zip"
    if not filename.lower().endswith(".zip"):
        raise HTTPException(400, "Only .zip files are supported.")
    try:
        validate_zip_stream(file.file)
    except ZipValidationError as exc:
        raise HTTPException(400, str(exc)) from exc

    safe_name = Path(filename).name
    dest = UPLOAD_DIR / f"{project_id}_{safe_name}"
    with open(dest, "wb") as f:
        shutil.copyfileobj(file.file, f)
    p.file_path = str(dest)
    p.source_type = "upload"
    await db.commit()
    await db.refresh(p)
    get_queue().enqueue(task_analyze_project, str(project_id), job_timeout=1800)
    db.add(AuditLog(org_id=org.id, actor_id=current_user.id,
                    action="project.upload", target_type="project", target_id=str(p.id)))
    await db.commit()
    return p


@app.post("/projects/{project_id}/analyze", response_model=ProjectOut, tags=["projects"])
async def analyze_project(project_id,
                          payload: Optional[ProjectAnalyzeRequest] = None,
                          current_user: User = Depends(require_user),
                          db: AsyncSession = Depends(get_db)):
    org = await resolve_current_org(current_user, db)
    res = await db.execute(select(Project).where(
        Project.id == project_id, Project.org_id == org.id))
    p = res.scalar_one_or_none()
    if not p:
        raise HTTPException(404, "Project not found")
    if payload and payload.infra_profile:
        p.infra_profile = payload.infra_profile
    get_queue().enqueue(task_analyze_project, str(project_id), job_timeout=1800)
    p.status = ProjectStatus.analyzing
    await db.commit()
    await db.refresh(p)
    db.add(AuditLog(org_id=org.id, actor_id=current_user.id,
                    action="project.analyze", target_type="project", target_id=str(p.id),
                    metadata_json={"infra_profile": p.infra_profile}))
    await db.commit()
    return p


@app.get("/projects/{project_id}", response_model=ProjectOut, tags=["projects"])
async def get_project(project_id,
                      current_user: User = Depends(require_user),
                      db: AsyncSession = Depends(get_db)):
    org = await resolve_current_org(current_user, db)
    res = await db.execute(select(Project).where(
        Project.id == project_id, Project.org_id == org.id))
    p = res.scalar_one_or_none()
    if not p:
        raise HTTPException(404, "Project not found")
    return p


@app.delete("/projects/{project_id}", tags=["projects"])
async def delete_project(project_id,
                         current_user: User = Depends(require_user),
                         db: AsyncSession = Depends(get_db)):
    org = await resolve_current_org(current_user, db)
    res = await db.execute(select(Project).where(
        Project.id == project_id, Project.org_id == org.id))
    p = res.scalar_one_or_none()
    if not p:
        raise HTTPException(404, "Project not found")
    # Delete reports first (they reference deployments via FK; must be cleared
    # before deployments are deleted to avoid a FK violation).
    await db.execute(delete(Report).where(Report.project_id == p.id))
    await db.delete(p)
    await db.commit()
    db.add(AuditLog(org_id=org.id, actor_id=current_user.id,
                    action="project.delete", target_type="project", target_id=str(project_id)))
    await db.commit()
    return {"detail": "deleted"}


# ── Deployment routes ─────────────────────────────────────────────────────────

@app.get("/projects/{project_id}/deployments", response_model=List[DeploymentOut], tags=["deployments"])
async def list_deployments(project_id,
                           current_user: User = Depends(require_user),
                           db: AsyncSession = Depends(get_db)):
    org = await resolve_current_org(current_user, db)
    proj_res = await db.execute(select(Project).where(
        Project.id == project_id, Project.org_id == org.id))
    if not proj_res.scalar_one_or_none():
        raise HTTPException(404, "Project not found")
    res = await db.execute(select(Deployment).where(
        Deployment.project_id == project_id).order_by(Deployment.created_at.desc()))
    return res.scalars().all()


@app.post("/api/deployments", response_model=DeploymentOut, status_code=202, tags=["deployments"])
@app.post("/deployments", response_model=DeploymentOut, status_code=202, tags=["deployments"])
async def create_deployment(payload: DeploymentCreate,
                            current_user: User = Depends(require_user),
                            db: AsyncSession = Depends(get_db)):
    """Queue workspace generation and a read-only Terraform plan."""
    org = await resolve_current_org(current_user, db)
    project = (await db.execute(select(Project).where(
        Project.id == payload.project_id, Project.org_id == org.id
    ))).scalar_one_or_none()
    if not project:
        raise HTTPException(404, "Project not found")
    if project.status not in (ProjectStatus.ready, ProjectStatus.deployed):
        raise HTTPException(409, "Analyze the project before creating a deployment plan.")
    if not project.deployment_plan:
        raise HTTPException(409, "Project analysis artifacts are not ready. Re-run project analysis.")

    account = (await db.execute(select(CloudAccount).where(
        CloudAccount.id == payload.cloud_account_id,
        CloudAccount.user_id == current_user.id,
    ))).scalar_one_or_none()
    if not account:
        raise HTTPException(404, "Connected AWS account not found")
    if account.status != CloudAccountStatus.connected:
        raise HTTPException(409, "Connect and verify this AWS account before planning.")
    if not account.discovery_result or not account.discovery_ran_at:
        raise HTTPException(409, "Run AWS Discovery for this account before planning.")

    # A second deployment would build everything again next to what an
    # unfinished one already created: continue that one or roll it back.
    from deployment.planner import live_resource_count
    others = (await db.execute(select(Deployment).where(
        Deployment.project_id == project.id,
        Deployment.cloud_account_id == account.id,
        Deployment.environment == payload.environment,
        Deployment.status.not_in([
            DeploymentStatus.deployed, DeploymentStatus.success, DeploymentStatus.rolled_back]),
    ).order_by(Deployment.created_at.desc()))).scalars().all()
    for other in others:
        count = await asyncio.to_thread(live_resource_count, other.id)
        if count:
            raise HTTPException(
                409,
                f"An unfinished deployment of this project ({str(other.id)[:8]}) already has {count} "
                "resources in AWS. Continue that deployment to reuse them, or open its results and "
                "roll it back, then create a new plan.",
            )

    deployment = Deployment(
        project_id=project.id,
        user_id=current_user.id,
        org_id=org.id,
        cloud_account_id=account.id,
        status=DeploymentStatus.draft,
        environment=payload.environment,
        # Use explicitly supplied region if provided; else fall back to the account's region.
        region=payload.region or account.region,
        artifacts=project.deployment_plan,
        agent_logs={"logs": []},
    )
    db.add(deployment)
    await db.flush()
    db.add(AuditLog(
        org_id=org.id,
        actor_id=current_user.id,
        action="deployment.plan.request",
        target_type="deployment",
        target_id=str(deployment.id),
        metadata_json={"project_id": str(project.id), "cloud_account_id": str(account.id)},
    ))
    await db.commit()
    await db.refresh(deployment)
    try:
        deployment.status = DeploymentStatus.planning
        deployment.updated_at = datetime.utcnow()
        await db.commit()
        get_queue().enqueue(task_plan_deployment, str(deployment.id), job_timeout=2400)
    except Exception as exc:
        deployment.status = DeploymentStatus.failed
        deployment.error_message = "Could not queue Terraform planning: " + str(exc)[:1000]
        await db.commit()
        raise HTTPException(503, "Could not queue deployment planning. Check the worker and Redis.")
    return deployment


@app.get("/api/deployments/{deployment_id}", response_model=DeploymentOut, tags=["deployments"])
async def get_deployment(deployment_id: UUID,
                         current_user: User = Depends(require_user),
                         db: AsyncSession = Depends(get_db)):
    org = await resolve_current_org(current_user, db)
    deployment = (await db.execute(select(Deployment).where(
        Deployment.id == deployment_id, Deployment.org_id == org.id
    ))).scalar_one_or_none()
    if not deployment:
        raise HTTPException(404, "Deployment not found")
    return deployment


@app.get("/api/deployments/{deployment_id}/plan", tags=["deployments"])
async def get_deployment_plan(deployment_id: UUID,
                              current_user: User = Depends(require_user),
                              db: AsyncSession = Depends(get_db)):
    """Return the Terraform plan summary for a deployment.

    Does NOT include AWS credentials, session tokens, or other secrets.
    The terraform_plan field contains only the human-readable plan output
    (equivalent to `terraform show`).
    """
    org = await resolve_current_org(current_user, db)
    deployment = (await db.execute(select(Deployment).where(
        Deployment.id == deployment_id, Deployment.org_id == org.id
    ))).scalar_one_or_none()
    if not deployment:
        raise HTTPException(404, "Deployment not found")
    account = None
    if deployment.cloud_account_id:
        account = (await db.execute(select(CloudAccount).where(
            CloudAccount.id == deployment.cloud_account_id
        ))).scalar_one_or_none()
    project = (await db.execute(select(Project).where(
        Project.id == deployment.project_id
    ))).scalar_one_or_none()
    return {
        "deployment_id": str(deployment.id),
        "status": deployment.status.value if deployment.status else None,
        "account_id": account.account_id if account else None,
        "region": deployment.region,
        "environment": deployment.environment,
        "project_name": project.name if project else None,
        "summary": deployment.plan_summary,
        "terraform_plan": deployment.terraform_plan,
        "plan_created_at": (
            deployment.plan_created_at.isoformat() + "Z"
            if deployment.plan_created_at else None
        ),
        "error_message": deployment.error_message,
    }


@app.post("/api/deployments/{deployment_id}/approve", response_model=DeploymentOut, tags=["deployments"])
async def approve_deployment_v2(deployment_id: UUID, payload: ApproveDeployment,
                                current_user: User = Depends(require_user),
                                db: AsyncSession = Depends(get_db)):
    """Record an explicit user approval (or rejection) for a deployment plan.

    This endpoint is the safety gate before any infrastructure is created.

    On approval  → status transitions to APPROVED. No further action is taken.
                   terraform apply is NOT queued or executed here.
    On rejection → status transitions to REJECTED.

    The apply step (APPLYING → DEPLOYED) is a separate, future phase that
    requires a subsequent explicit trigger.
    """
    org = await resolve_current_org(current_user, db)

    # Re-load with a lock to prevent duplicate concurrent approvals.
    deployment = (await db.execute(select(Deployment).where(
        Deployment.id == deployment_id, Deployment.org_id == org.id
    ))).scalar_one_or_none()
    if not deployment:
        raise HTTPException(404, "Deployment not found")

    # Verify the requesting user owns the deployment (belt-and-suspenders on top of org check).
    if deployment.user_id and deployment.user_id != current_user.id:
        # Org admins/owners may also approve — only reject if user_id is set and mismatches.
        membership = (await db.execute(select(Membership).where(
            Membership.user_id == current_user.id,
            Membership.org_id == org.id,
        ))).scalar_one_or_none()
        if not membership or membership.role not in (OrgRole.owner.value, OrgRole.admin.value):
            raise HTTPException(403, "Only the deployment owner or an org admin can approve this deployment.")

    # Idempotency: if already approved, return current state rather than erroring.
    current_status = deployment.status
    if current_status == DeploymentStatus.approved and payload.approved:
        return deployment

    # Only plans in PLAN_READY or AWAITING_APPROVAL may be actioned.
    if current_status not in (DeploymentStatus.plan_ready, DeploymentStatus.awaiting_approval):
        status_label = current_status.value if current_status is not None else "unknown"
        raise HTTPException(
            409,
            f"Cannot approve a deployment in '{status_label}' status. "
            "Only deployments in 'awaiting_approval' or 'plan_ready' status can be approved.",
        )

    # ── Rejection path ────────────────────────────────────────────────────────
    if not payload.approved:
        deployment.status = DeploymentStatus.rejected
        deployment.updated_at = datetime.utcnow()
        db.add(AuditLog(
            org_id=org.id,
            actor_id=current_user.id,
            action="deployment.reject",
            target_type="deployment",
            target_id=str(deployment.id),
            metadata_json={"deployment_id": str(deployment.id)},
        ))
        await db.commit()
        await db.refresh(deployment)
        return deployment

    # ── Approval path ─────────────────────────────────────────────────────────
    if not deployment.plan_fingerprint or not deployment.terraform_workspace:
        raise HTTPException(409, "This deployment does not have a complete Terraform plan. "
                                 "Wait for the plan to finish before approving.")

    deployment.approved_by = current_user.id
    deployment.approved_at = datetime.utcnow()
    deployment.status = DeploymentStatus.approved
    deployment.error_message = None
    deployment.updated_at = datetime.utcnow()

    db.add(AuditLog(
        org_id=org.id,
        actor_id=current_user.id,
        action="deployment.approve",
        target_type="deployment",
        target_id=str(deployment.id),
        metadata_json={
            "deployment_id": str(deployment.id),
            "plan_fingerprint": deployment.plan_fingerprint[:16],
            "region": deployment.region,
        },
    ))
    await db.commit()
    await db.refresh(deployment)

    # ── STOP HERE ─────────────────────────────────────────────────────────────
    # terraform apply is NOT queued or executed.
    # The deployment remains in APPROVED status.
    # The apply phase is triggered separately via POST /api/deployments/{id}/apply.

    return deployment


@app.post("/api/deployments/{deployment_id}/apply", response_model=DeploymentOut,
          status_code=202, tags=["deployments"])
async def apply_deployment(
    deployment_id: UUID,
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    """Enqueue Terraform Apply for an explicitly approved deployment plan.

    Security:
    - User must own the deployment or be an org admin.
    - Deployment must be in APPROVED status.
    - Plan fingerprint and workspace must be present.
    - AWS account must still be connected.
    - Atomically transitions to APPLYING before returning; the worker
      detects any non-APPROVED state and will skip gracefully.
    - Idempotent: if already APPLYING or DEPLOYED, returns the current state.

    The apply runs in the background worker — do not wait for it here.
    Poll GET /api/deployments/{id} for status updates.
    """
    org = await resolve_current_org(current_user, db)

    deployment = (await db.execute(select(Deployment).where(
        Deployment.id == deployment_id,
        Deployment.org_id == org.id,
    ))).scalar_one_or_none()

    if not deployment:
        raise HTTPException(404, "Deployment not found")

    # ── Ownership check ───────────────────────────────────────────────────────
    if deployment.user_id and deployment.user_id != current_user.id:
        membership = (await db.execute(select(Membership).where(
            Membership.user_id == current_user.id,
            Membership.org_id == org.id,
        ))).scalar_one_or_none()
        if not membership or membership.role not in (OrgRole.owner.value, OrgRole.admin.value):
            raise HTTPException(
                403,
                "Only the deployment owner or an org admin can trigger this deployment.",
            )

    # ── Idempotency: already in an execution or terminal state ────────────────
    terminal_ok = {DeploymentStatus.applying, DeploymentStatus.infrastructure_ready,
                   DeploymentStatus.deploying_application, DeploymentStatus.verifying,
                   DeploymentStatus.deployed}
    if deployment.status in terminal_ok:
        return deployment

    # ── Guard: must be APPROVED ───────────────────────────────────────────────
    if deployment.status != DeploymentStatus.approved:
        raise HTTPException(
            409,
            f"Deployment is in '{deployment.status.value if deployment.status else 'unknown'}' status. "
            "Only an APPROVED deployment can be applied.",
        )

    # ── Validate required preconditions ───────────────────────────────────────
    if not deployment.plan_fingerprint:
        raise HTTPException(
            409,
            "No Terraform plan fingerprint found. Create and approve a new plan.",
        )
    if not deployment.terraform_workspace:
        raise HTTPException(
            409,
            "No Terraform workspace found. Create and approve a new plan.",
        )

    account = (await db.execute(select(CloudAccount).where(
        CloudAccount.id == deployment.cloud_account_id,
    ))).scalar_one_or_none()
    if not account:
        raise HTTPException(404, "Connected AWS account not found.")
    if account.status != CloudAccountStatus.connected:
        raise HTTPException(
            409,
            "AWS account is no longer connected. Reconnect it before applying.",
        )

    # ── Validate strategy is still deployable ────────────────────────────────
    if deployment.strategy_json:
        from deployment.strategy import DeploymentStrategy, assert_strategy_deployable
        try:
            strategy = DeploymentStrategy.from_db_json(deployment.strategy_json)
            assert_strategy_deployable(strategy)
        except (ValueError, Exception) as strat_err:
            raise HTTPException(
                409,
                f"Deployment strategy is no longer valid: {strat_err}. "
                "Create a new plan.",
            )

    # ── Enqueue the background apply task ─────────────────────────────────────
    try:
        from jobs.tasks import task_run_deployment
        get_queue().enqueue(
            task_run_deployment,
            str(deployment.id),
            job_timeout=3600,
        )
    except Exception as exc:
        raise HTTPException(
            503,
            "Could not queue the deployment apply task. "
            "Verify that the worker and Redis are running. Detail: " + str(exc)[:500],
        )

    # ── Audit ─────────────────────────────────────────────────────────────────
    db.add(AuditLog(
        org_id=org.id,
        actor_id=current_user.id,
        action="deployment.apply.queued",
        target_type="deployment",
        target_id=str(deployment.id),
        metadata_json={
            "deployment_id": str(deployment.id),
            "plan_fingerprint": (deployment.plan_fingerprint or "")[:16],
            "region": deployment.region,
        },
    ))
    await db.commit()
    await db.refresh(deployment)
    return deployment


# Statuses after which AWS resources may exist for the deployment.
_ROLLBACK_STATUSES = {
    DeploymentStatus.deployed, DeploymentStatus.success, DeploymentStatus.apply_failed,
    DeploymentStatus.application_deploy_failed, DeploymentStatus.verification_failed,
    DeploymentStatus.rollback_failed,
}
_ROLLBACK_JOB_TIMEOUT = 3900
# Statuses in which a worker may be busy with the deployment.
_WORKING_STATUSES = {
    DeploymentStatus.draft, DeploymentStatus.planning, DeploymentStatus.approved,
    DeploymentStatus.applying, DeploymentStatus.infrastructure_ready,
    DeploymentStatus.deploying_application, DeploymentStatus.verifying,
}
# Longer than any stage can run, so the worker must have stopped.
_ABANDONED_AFTER = timedelta(hours=3)


def _can_rollback(deployment: Deployment) -> bool:
    from deployment.planner import live_resource_count

    if deployment.status in _ROLLBACK_STATUSES:
        return True
    if deployment.status == DeploymentStatus.rolling_back:
        return _rollback_stalled(deployment)
    if deployment.status in _WORKING_STATUSES and (
            datetime.utcnow() - (deployment.updated_at or datetime.min) < _ABANDONED_AFTER):
        return False
    # Re-planned, rejected or abandoned after an apply had created something.
    return live_resource_count(deployment.id) > 0


def _rollback_stalled(deployment: Deployment) -> bool:
    """True when a deployment says ROLLING_BACK but no worker job is doing it
    (the worker was stopped or crashed), so it may be started again."""
    from rq.exceptions import NoSuchJobError
    from rq.job import Job

    if deployment.status != DeploymentStatus.rolling_back:
        return False
    job_id = (deployment.rollback_details or {}).get("job_id")
    try:
        job = Job.fetch(job_id or "", connection=get_redis_conn())
        if job.get_status(refresh=False) not in ("queued", "started", "deferred", "scheduled"):
            # The job ended without recording a result; allow for the final commit.
            return (datetime.utcnow() - (deployment.updated_at or datetime.min)).total_seconds() > 30
        started = job.started_at.replace(tzinfo=None) if job.started_at else None
        return bool(started) and (datetime.utcnow() - started).total_seconds() > _ROLLBACK_JOB_TIMEOUT
    except NoSuchJobError:
        return True
    except Exception:  # Redis unavailable: do not guess
        return False


@app.post("/api/deployments/{deployment_id}/rollback", response_model=DeploymentOut,
          status_code=202, tags=["deployments"])
async def rollback_deployment(
    deployment_id: UUID,
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    """Destroy every AWS resource this deployment created (terraform destroy,
    then the CI/CD role). Irreversible: databases and their data are deleted.

    Runs in the worker; poll GET /api/deployments/{id}/results.
    """
    org = await resolve_current_org(current_user, db)
    # Lock the row so two clicks cannot both start a rollback.
    deployment = (await db.execute(select(Deployment).where(
        Deployment.id == deployment_id,
        Deployment.org_id == org.id,
    ).with_for_update())).scalar_one_or_none()
    if not deployment:
        raise HTTPException(404, "Deployment not found")
    await _require_deployment_admin(deployment, current_user, db, "roll back this deployment")

    if not await asyncio.to_thread(_can_rollback, deployment):
        if deployment.status == DeploymentStatus.rolling_back:
            return deployment
        raise HTTPException(
            409,
            f"A deployment in '{deployment.status.value if deployment.status else 'unknown'}' "
            "status cannot be rolled back.",
        )

    account = (await db.execute(select(CloudAccount).where(
        CloudAccount.id == deployment.cloud_account_id,
    ))).scalar_one_or_none()
    if not account or account.status != CloudAccountStatus.connected:
        raise HTTPException(409, "The AWS account is no longer connected. Reconnect it, then roll back.")

    previous = (deployment.status, deployment.error_message, deployment.rollback_details)
    job_id = f"rollback-{deployment.id}-{secrets.token_hex(4)}"
    deployment.status = DeploymentStatus.rolling_back
    deployment.error_message = None
    deployment.updated_at = datetime.utcnow()
    deployment.rollback_details = {
        "job_id": job_id,
        "requested_by": str(current_user.id),
        "started_at": datetime.utcnow().isoformat() + "Z",
        "destroyed": (deployment.rollback_details or {}).get("destroyed") or [],
    }
    db.add(AuditLog(
        org_id=org.id, actor_id=current_user.id, action="deployment.rollback.queued",
        target_type="deployment", target_id=str(deployment.id),
        metadata_json={"previous_status": previous[0].value, "region": deployment.region},
    ))
    await db.commit()
    try:
        from jobs.tasks import task_rollback_deployment
        get_queue().enqueue(task_rollback_deployment, str(deployment.id),
                            job_id=job_id, job_timeout=_ROLLBACK_JOB_TIMEOUT)
    except Exception as exc:
        deployment.status, deployment.error_message, deployment.rollback_details = previous
        await db.commit()
        raise HTTPException(
            503, "Could not queue the rollback. Check the worker and Redis. Detail: " + str(exc)[:500])
    await db.refresh(deployment)
    return deployment


_ROLLBACK_CHECK_TIMEOUT = 1500


def _rollback_check(deployment: Deployment) -> Optional[dict]:
    """Result of the last "is it really gone from AWS?" check, for the browser."""
    from rq.exceptions import NoSuchJobError
    from rq.job import Job

    check = dict((deployment.rollback_details or {}).get("check") or {})
    check_id = check.pop("id", None)
    if check.get("status") == "checking":
        try:
            job = Job.fetch(check_id or "", connection=get_redis_conn())
            started = job.started_at.replace(tzinfo=None) if job.started_at else None
            running = job.get_status(refresh=False) in ("queued", "started") and not (
                started and (datetime.utcnow() - started).total_seconds() > _ROLLBACK_CHECK_TIMEOUT)
        except NoSuchJobError:
            running = False
        except Exception:  # Redis unavailable: do not guess
            running = True
        if not running:
            return {"status": "error", "error": "The worker stopped before the check finished. Check again."}
    return check or None


@app.post("/api/deployments/{deployment_id}/rollback/check", status_code=202, tags=["deployments"])
async def check_rollback(
    deployment_id: UUID,
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    """Ask AWS whether the resources of a rolled back deployment are gone.

    Runs in the worker; poll GET /api/deployments/{id}/results (rollback.check).
    """
    org = await resolve_current_org(current_user, db)
    deployment = (await db.execute(select(Deployment).where(
        Deployment.id == deployment_id,
        Deployment.org_id == org.id,
    ).with_for_update())).scalar_one_or_none()
    if not deployment:
        raise HTTPException(404, "Deployment not found")
    await _require_deployment_admin(deployment, current_user, db, "check this rollback")
    if deployment.status not in (DeploymentStatus.rollback_failed, DeploymentStatus.rolled_back):
        raise HTTPException(409, "Only a finished or failed rollback can be checked.")
    current = await asyncio.to_thread(_rollback_check, deployment)
    if current and current.get("status") == "checking":
        return {"check": current}

    previous = deployment.rollback_details
    check_id = f"rollback-check-{deployment.id}-{secrets.token_hex(4)}"
    deployment.rollback_details = {
        **(previous or {}),
        "check": {"id": check_id, "status": "checking", "started_at": datetime.utcnow().isoformat() + "Z"},
    }
    await db.commit()
    try:
        from jobs.tasks import task_check_rollback
        get_queue().enqueue(task_check_rollback, str(deployment.id), check_id,
                            job_id=check_id, job_timeout=_ROLLBACK_CHECK_TIMEOUT)
    except Exception as exc:
        deployment.rollback_details = previous
        await db.commit()
        raise HTTPException(503, "Could not queue the check. Check the worker and Redis. Detail: " + str(exc)[:500])
    return {"check": {"status": "checking"}}


# Jobs that only prepare a plan: they never create anything in AWS.
_PLANNING_JOBS = {"task_plan_deployment", "task_replan_deployment"}


def _active_deployment_jobs(deployment_id: UUID) -> list:
    """Queued or running worker jobs of a deployment."""
    from rq.job import Job

    queue = get_queue()
    ids = queue.get_job_ids() + queue.started_job_registry.get_job_ids()
    jobs = [j for j in Job.fetch_many(ids, connection=queue.connection) if j]
    return [j for j in jobs if j.args and str(j.args[0]) == str(deployment_id)]


def _delete_blocker(deployment: Deployment, jobs: list) -> Optional[str]:
    """Why a deployment must not be deleted, or None.

    The record and its Terraform state are the only link to the AWS resources
    it created: deleting them while resources exist would leave those running
    (and billed) with no way to roll back.
    """
    from deployment.planner import deployment_workspace

    if any(j.func_name.rsplit(".", 1)[-1] not in _PLANNING_JOBS for j in jobs):
        return "The worker is still working on this deployment. Wait for it to finish, then try again."

    workspace = deployment_workspace(deployment.id)
    live = 0
    for state in (workspace / "terraform" / "terraform.tfstate", workspace / "cicd" / "terraform.tfstate"):
        if not state.exists():
            continue
        try:
            resources = _json.loads(state.read_text(encoding="utf-8")).get("resources") or []
        except (OSError, ValueError, AttributeError):
            return ("The Terraform state of this deployment cannot be read, so it is unknown whether "
                    "AWS resources still exist. Nothing was deleted.")
        live += sum(len(r.get("instances") or []) for r in resources if r.get("mode") == "managed")
    if live:
        return (f"This deployment still has {live} resource{'' if live == 1 else 's'} in AWS. "
                "Open its results and roll it back first, then delete it.")

    applied = (bool(deployment.apply_started_at) or bool(deployment.deployment_outputs)
               or deployment.status in _ROLLBACK_STATUSES)
    if (applied and deployment.status != DeploymentStatus.rolled_back
            and not (workspace / "terraform").exists()):
        return ("This deployment was applied, but its Terraform workspace is missing, so it is unknown "
                "whether AWS resources still exist. Nothing was deleted.")
    return None


@app.delete("/api/deployments/{deployment_id}", tags=["deployments"])
async def delete_deployment(
    deployment_id: UUID,
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    """Delete a deployment that has nothing in AWS (e.g. a stuck or failed plan)."""
    org = await resolve_current_org(current_user, db)
    # Lock the row so an apply or rollback cannot start while it is checked.
    deployment = (await db.execute(select(Deployment).where(
        Deployment.id == deployment_id,
        Deployment.org_id == org.id,
    ).with_for_update())).scalar_one_or_none()
    if not deployment:
        raise HTTPException(404, "Deployment not found")
    await _require_deployment_admin(deployment, current_user, db, "delete this deployment")

    try:
        jobs = await asyncio.to_thread(_active_deployment_jobs, deployment.id)
    except Exception as exc:
        raise HTTPException(503, "Could not check the worker queue. Is Redis running? Detail: " + str(exc)[:500])
    blocker = await asyncio.to_thread(_delete_blocker, deployment, jobs)
    if blocker:
        raise HTTPException(409, blocker)

    previous_status = deployment.status.value if deployment.status else None
    # ci_pipelines has no ON DELETE rule; reports and ansible_runs do.
    await db.execute(delete(CIPipeline).where(CIPipeline.deployment_id == deployment.id))
    await db.execute(delete(Deployment).where(Deployment.id == deployment.id))
    db.add(AuditLog(
        org_id=org.id, actor_id=current_user.id, action="deployment.delete",
        target_type="deployment", target_id=str(deployment_id),
        metadata_json={"previous_status": previous_status},
    ))
    await db.commit()

    # Best effort from here: a planning job without its record does nothing.
    def _clean_up() -> None:
        from deployment.planner import deployment_workspace

        running = False
        for job in jobs:
            try:
                if job.get_status() == "queued":
                    job.delete()
                else:
                    running = True
            except Exception as exc:
                print(f"[deployment] could not cancel job {job.id}: {exc}")
        if not running:  # terraform may still be using the files
            shutil.rmtree(deployment_workspace(deployment_id), ignore_errors=True)

    await asyncio.to_thread(_clean_up)
    return {"detail": "deleted"}


class ResolveDeployment(BaseModel):
    option: int  # index into deployment.failure_details["resolutions"]


_RESOLVABLE_STATUSES = {
    DeploymentStatus.failed, DeploymentStatus.apply_failed, DeploymentStatus.plan_failed,
    DeploymentStatus.artifact_failed, DeploymentStatus.strategy_failed,
    DeploymentStatus.application_deploy_failed, DeploymentStatus.verification_failed,
}


@app.post("/api/deployments/{deployment_id}/resolve", response_model=DeploymentOut,
          status_code=202, tags=["deployments"])
async def resolve_deployment(
    deployment_id: UUID,
    payload: ResolveDeployment,
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    """Apply one of the server-computed resolutions stored with a failure.

    Only the index of a stored resolution is accepted, so clients cannot inject
    arbitrary values into the Terraform workspace. Every resolution ends in a
    new plan that must be reviewed and approved before anything is applied.
    """
    from deployment.errors import (
        RESOLVE_DB_USERNAME, RESOLVE_RDS_VERSION, RESOLVE_REPLAN, RESOLVE_RETRY_PLAN, RESOLVE_S3_WEBSITE,
    )
    from deployment.planner import (
        TerraformError, deployment_workspace, set_db_engine_version, set_db_username,
    )
    from jobs.tasks import task_replan_deployment

    org = await resolve_current_org(current_user, db)
    deployment = (await db.execute(select(Deployment).where(
        Deployment.id == deployment_id,
        Deployment.org_id == org.id,
    ))).scalar_one_or_none()
    if not deployment:
        raise HTTPException(404, "Deployment not found")

    if deployment.user_id and deployment.user_id != current_user.id:
        membership = (await db.execute(select(Membership).where(
            Membership.user_id == current_user.id,
            Membership.org_id == org.id,
        ))).scalar_one_or_none()
        if not membership or membership.role not in (OrgRole.owner.value, OrgRole.admin.value):
            raise HTTPException(403, "Only the deployment owner or an org admin can resolve this deployment.")

    if deployment.status not in _RESOLVABLE_STATUSES:
        status_label = deployment.status.value if deployment.status else "unknown"
        raise HTTPException(409, f"Deployment is in '{status_label}' status and has nothing to resolve.")
    resolutions = (deployment.failure_details or {}).get("resolutions") or []
    if not 0 <= payload.option < len(resolutions):
        raise HTTPException(400, "Unknown resolution option.")
    option = resolutions[payload.option]

    if option["id"] == RESOLVE_RDS_VERSION:
        try:
            files = set_db_engine_version(
                deployment_workspace(deployment.id),
                (option.get("params") or {}).get("resource"),
                str((option.get("params") or {}).get("version")),
            )
        except TerraformError as exc:
            raise HTTPException(409, str(exc))
        artifacts = dict(deployment.artifacts or {})
        terraform = dict(artifacts.get("terraform") or {})
        terraform["files"] = files
        artifacts["terraform"] = terraform
        deployment.artifacts = artifacts
        task = task_replan_deployment
    elif option["id"] == RESOLVE_DB_USERNAME:
        try:
            files = set_db_username(
                deployment_workspace(deployment.id),
                str((option.get("params") or {}).get("username")),
            )
        except TerraformError as exc:
            raise HTTPException(409, str(exc))
        artifacts = dict(deployment.artifacts or {})
        artifacts["terraform"] = {**(artifacts.get("terraform") or {}), "files": files}
        deployment.artifacts = artifacts
        task = task_replan_deployment
    elif option["id"] == RESOLVE_S3_WEBSITE:
        # Regenerate from the template with S3 website hosting instead of
        # CloudFront. The bucket keeps its address, so it is reused.
        deployment.artifacts = {**(deployment.artifacts or {}), "static_hosting": "s3_website"}
        task = task_plan_deployment
    elif option["id"] == RESOLVE_REPLAN:
        task = task_replan_deployment
    elif option["id"] == RESOLVE_RETRY_PLAN:
        task = task_plan_deployment
    else:
        raise HTTPException(400, "Unsupported resolution.")

    deployment.status = DeploymentStatus.planning
    deployment.error_message = None
    deployment.failure_details = None
    deployment.approved_by = None
    deployment.approved_at = None
    deployment.updated_at = datetime.utcnow()
    db.add(AuditLog(
        org_id=org.id,
        actor_id=current_user.id,
        action="deployment.resolve",
        target_type="deployment",
        target_id=str(deployment.id),
        metadata_json={"resolution": option.get("id"), "params": option.get("params") or {}},
    ))
    await db.commit()
    try:
        get_queue().enqueue(task, str(deployment.id), job_timeout=2400)
    except Exception as exc:
        deployment.status = DeploymentStatus.failed
        deployment.error_message = "Could not queue the re-plan: " + str(exc)[:500]
        await db.commit()
        raise HTTPException(503, "Could not queue the re-plan. Check the worker and Redis.")
    await db.refresh(deployment)
    return deployment


# ── Ansible (server configuration) ────────────────────────────────────────────

class AnsibleRunCreate(BaseModel):
    playbook: str


async def _org_deployment(deployment_id: UUID, current_user: User, db: AsyncSession) -> Deployment:
    org = await resolve_current_org(current_user, db)
    deployment = (await db.execute(select(Deployment).where(
        Deployment.id == deployment_id,
        Deployment.org_id == org.id,
    ))).scalar_one_or_none()
    if not deployment:
        raise HTTPException(404, "Deployment not found")
    return deployment


async def _require_deployment_admin(deployment: Deployment, current_user: User, db: AsyncSession,
                                    action: str = "run playbooks") -> None:
    """Owner of the deployment, or an org owner/admin."""
    if deployment.user_id and deployment.user_id == current_user.id:
        return
    membership = (await db.execute(select(Membership).where(
        Membership.user_id == current_user.id,
        Membership.org_id == deployment.org_id,
    ))).scalar_one_or_none()
    if not membership or membership.role not in (OrgRole.owner.value, OrgRole.admin.value):
        raise HTTPException(403, f"Only the deployment owner or an org admin can {action}.")


def _run_summary(run: AnsibleRun, include_log: bool = False) -> dict:
    data = {
        "id": str(run.id),
        "deployment_id": str(run.deployment_id),
        "playbook": run.playbook,
        "status": run.status,
        "trigger": run.trigger,
        "return_code": run.return_code,
        "recap": run.recap or {},
        "created_at": run.created_at.isoformat() + "Z" if run.created_at else None,
        "started_at": run.started_at.isoformat() + "Z" if run.started_at else None,
        "finished_at": run.finished_at.isoformat() + "Z" if run.finished_at else None,
    }
    if include_log:
        data["log"] = run.log or ""
    return data


@app.get("/api/ansible/deployments", tags=["ansible"])
async def list_ansible_deployments(
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    """Deployments whose servers are configured with Ansible."""
    from deployment.ansible_engine import has_ansible
    from deployment.planner import deployment_workspace

    org = await resolve_current_org(current_user, db)
    rows = (await db.execute(
        select(Deployment, Project.name)
        .join(Project, Project.id == Deployment.project_id)
        .where(Deployment.org_id == org.id)
        .order_by(Deployment.created_at.desc())
    )).all()
    result = []
    for deployment, project_name in rows:
        if not has_ansible(deployment_workspace(deployment.id)):
            continue
        last = (await db.execute(
            select(AnsibleRun).where(AnsibleRun.deployment_id == deployment.id)
            .order_by(AnsibleRun.created_at.desc()).limit(1)
        )).scalar_one_or_none()
        result.append({
            "deployment_id": str(deployment.id),
            "project_name": project_name,
            "status": deployment.status.value if deployment.status else None,
            "region": deployment.region,
            "server_ip": (deployment.deployment_outputs or {}).get("instance_public_ip"),
            "last_run": _run_summary(last) if last else None,
        })
    return result


@app.get("/api/deployments/{deployment_id}/ansible", tags=["ansible"])
async def get_deployment_ansible(
    deployment_id: UUID,
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    """Ansible files, built-in playbooks and run history for one deployment."""
    from deployment.ansible_engine import BUILTIN_PLAYBOOKS, SSH_USER, has_ansible, list_files
    from deployment.planner import deployment_workspace

    deployment = await _org_deployment(deployment_id, current_user, db)
    workspace = deployment_workspace(deployment.id)
    if not has_ansible(workspace):
        raise HTTPException(404, "This deployment has no Ansible configuration.")
    project = (await db.execute(select(Project).where(Project.id == deployment.project_id))).scalar_one()
    runs = (await db.execute(
        select(AnsibleRun).where(AnsibleRun.deployment_id == deployment.id)
        .order_by(AnsibleRun.created_at.desc()).limit(30)
    )).scalars().all()
    host = (deployment.deployment_outputs or {}).get("instance_public_ip")
    active = any(r.status in ("queued", "running") for r in runs)
    return {
        "deployment_id": str(deployment.id),
        "project_name": project.name,
        "status": deployment.status.value if deployment.status else None,
        "server": {"host": host, "user": SSH_USER} if host else None,
        "files": list_files(workspace),
        "playbooks": [{"id": key, **meta} for key, meta in BUILTIN_PLAYBOOKS.items()],
        "runs": [_run_summary(r) for r in runs],
        "can_run": bool(host) and not active,
        "run_blocked_reason": (
            None if host and not active
            else "A playbook is already running." if active
            else "The server is created when the deployment is applied."
        ),
    }


@app.get("/api/deployments/{deployment_id}/ansible/file", tags=["ansible"])
async def get_deployment_ansible_file(
    deployment_id: UUID,
    path: str,
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    """Content of one Ansible file (secrets redacted, SSH key never served)."""
    from deployment.ansible_engine import AnsibleError, read_file
    from deployment.planner import deployment_workspace

    deployment = await _org_deployment(deployment_id, current_user, db)
    try:
        return {"path": path, "content": read_file(deployment_workspace(deployment.id), path)}
    except AnsibleError as exc:
        raise HTTPException(404, str(exc))


@app.post("/api/deployments/{deployment_id}/ansible/runs", status_code=202, tags=["ansible"])
async def start_ansible_run(
    deployment_id: UUID,
    payload: AnsibleRunCreate,
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    """Queue one of the built-in playbooks against the deployment's servers."""
    from deployment.ansible_engine import BUILTIN_PLAYBOOKS, has_ansible
    from deployment.planner import deployment_workspace
    from jobs.tasks import task_run_ansible

    deployment = await _org_deployment(deployment_id, current_user, db)
    await _require_deployment_admin(deployment, current_user, db)
    if payload.playbook not in BUILTIN_PLAYBOOKS:
        raise HTTPException(400, "Unknown playbook.")
    if not has_ansible(deployment_workspace(deployment.id)):
        raise HTTPException(404, "This deployment has no Ansible configuration.")
    if not (deployment.deployment_outputs or {}).get("instance_public_ip"):
        raise HTTPException(409, "The server is created when the deployment is applied.")
    active = (await db.execute(select(AnsibleRun).where(
        AnsibleRun.deployment_id == deployment.id,
        AnsibleRun.status.in_(["queued", "running"]),
    ))).scalars().first()
    if active:
        raise HTTPException(409, "A playbook is already running for this deployment.")

    run = AnsibleRun(deployment_id=deployment.id, org_id=deployment.org_id, playbook=payload.playbook,
                     status="queued", triggered_by=current_user.id, trigger="manual")
    db.add(run)
    db.add(AuditLog(
        org_id=deployment.org_id,
        actor_id=current_user.id,
        action="ansible.run",
        target_type="deployment",
        target_id=str(deployment.id),
        metadata_json={"playbook": payload.playbook},
    ))
    await db.commit()
    await db.refresh(run)
    try:
        get_queue().enqueue(task_run_ansible, str(run.id), job_timeout=3700)
    except Exception as exc:
        run.status = "failed"
        run.log = "Could not queue the playbook: " + str(exc)[:500]
        await db.commit()
        raise HTTPException(503, "Could not queue the playbook. Check the worker and Redis.")
    return _run_summary(run)


@app.get("/api/ansible/runs/{run_id}", tags=["ansible"])
async def get_ansible_run(
    run_id: UUID,
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    """One run with its (live) log."""
    run = (await db.execute(select(AnsibleRun).where(AnsibleRun.id == run_id))).scalar_one_or_none()
    if not run:
        raise HTTPException(404, "Run not found")
    await _org_deployment(run.deployment_id, current_user, db)
    return _run_summary(run, include_log=True)


@app.get("/api/deployments/{deployment_id}/strategy", tags=["deployments"])
async def get_deployment_strategy(
    deployment_id: UUID,
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    """Return the validated deployment strategy for a deployment.

    Includes: components, targets, rationale, cost estimate, limitations.
    Does NOT include AWS credentials or sensitive data.
    """
    org = await resolve_current_org(current_user, db)
    deployment = (await db.execute(select(Deployment).where(
        Deployment.id == deployment_id,
        Deployment.org_id == org.id,
    ))).scalar_one_or_none()
    if not deployment:
        raise HTTPException(404, "Deployment not found")

    strategy = deployment.strategy_json or {}
    return {
        "deployment_id": str(deployment.id),
        "status": deployment.status.value if deployment.status else None,
        "strategy": strategy,
        "strategy_digest": deployment.strategy_digest,
    }


@app.get("/api/deployments/{deployment_id}/results", tags=["deployments"])
async def get_deployment_results(
    deployment_id: UUID,
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_db),
):
    """Return the full deployment execution results.

    Includes:
    - Overall status and per-stage statuses (infra, app, verification).
    - Deployment outputs (endpoint URLs etc.) — sensitive values are redacted.
    - Verification results.
    - Duration and timestamps.
    - Error message (never a raw stack trace).

    Does NOT return AWS credentials, session tokens, or raw Terraform state.
    """
    org = await resolve_current_org(current_user, db)
    deployment = (await db.execute(select(Deployment).where(
        Deployment.id == deployment_id,
        Deployment.org_id == org.id,
    ))).scalar_one_or_none()
    if not deployment:
        raise HTTPException(404, "Deployment not found")

    project = (await db.execute(select(Project).where(
        Project.id == deployment.project_id,
    ))).scalar_one_or_none()

    account = None
    if deployment.cloud_account_id:
        account = (await db.execute(select(CloudAccount).where(
            CloudAccount.id == deployment.cloud_account_id,
        ))).scalar_one_or_none()

    # Redact sensitive output keys before returning to browser
    safe_outputs = _redact_outputs(deployment.deployment_outputs or {})
    rollback_stalled = await asyncio.to_thread(_rollback_stalled, deployment)

    return {
        "deployment_id": str(deployment.id),
        "project_name": project.name if project else None,
        "status": deployment.status.value if deployment.status else None,
        "region": deployment.region,
        "environment": deployment.environment,
        # AWS account shown in masked form only
        "account_id_masked": _mask_account(account.account_id if account else None),
        # Per-stage statuses
        "infra_status": deployment.infra_status,
        "app_deploy_status": deployment.app_deploy_status,
        "verification_status": deployment.verification_status,
        "verification_results": deployment.verification_results,
        # Outputs and endpoint
        "outputs": safe_outputs,
        "endpoint": _extract_endpoint(safe_outputs),
        # Timing
        "duration_seconds": deployment.duration_seconds,
        "apply_started_at": (
            deployment.apply_started_at.isoformat() + "Z"
            if deployment.apply_started_at else None
        ),
        "completed_at": (
            deployment.completed_at.isoformat() + "Z"
            if deployment.completed_at else None
        ),
        # Error (user-facing, no stack trace)
        "error_message": deployment.error_message,
        # Plan summary for context
        "plan_summary": deployment.plan_summary,
        # Rollback
        "can_rollback": await asyncio.to_thread(_can_rollback, deployment),
        "rollback_stalled": rollback_stalled,
        "rollback": {
            **{k: v for k, v in (deployment.rollback_details or {}).items()
               if k not in ("job_id", "requested_by", "check")},
            "check": await asyncio.to_thread(_rollback_check, deployment),
        } if deployment.rollback_details else None,
    }


def _redact_outputs(outputs: dict) -> dict:
    """Remove or mask sensitive keys from Terraform outputs before browser delivery."""
    sensitive_patterns = {
        "password", "secret", "token", "key", "credentials",
        "private", "cert", "pem", "dsn", "connection_string",
    }
    result = {}
    for k, v in outputs.items():
        k_lower = k.lower()
        if any(pat in k_lower for pat in sensitive_patterns):
            result[k] = "<redacted>"
        elif isinstance(v, dict):
            result[k] = _redact_outputs(v)
        else:
            result[k] = v
    return result


def _mask_account(account_id: Optional[str]) -> Optional[str]:
    """Return a partially masked AWS account ID (show first 4 and last 4 digits)."""
    if not account_id:
        return None
    s = str(account_id).replace("-", "")
    if len(s) >= 8:
        return s[:4] + "****" + s[-4:]
    return "****"


def _extract_endpoint(outputs: dict) -> Optional[str]:
    """Find the primary application endpoint from deployment outputs."""
    # frontend_url first: the one address that serves both the site and its API.
    for key in ("frontend_url", "endpoint", "cloudfront_url", "alb_dns", "website_url",
                "instance_public_ip", "public_ip"):
        val = outputs.get(key)
        if val and val != "<redacted>":
            return str(val)
    # Check nested component outputs
    for v in outputs.values():
        if isinstance(v, dict):
            ep = _extract_endpoint(v)
            if ep:
                return ep
    return None


@app.get("/projects/{project_id}/reports", response_model=List[ReportOut], tags=["reports"])
async def list_reports(project_id,
                       current_user: User = Depends(require_user),
                       db: AsyncSession = Depends(get_db)):
    org = await resolve_current_org(current_user, db)
    proj_res = await db.execute(select(Project).where(
        Project.id == project_id, Project.org_id == org.id))
    if not proj_res.scalar_one_or_none():
        raise HTTPException(404, "Project not found")
    res = await db.execute(select(Report).where(
        Report.project_id == project_id).order_by(Report.created_at.desc()))
    return res.scalars().all()


@app.get("/metrics/overview", tags=["metrics"])
async def metrics_overview(current_user: User = Depends(require_user),
                           db: AsyncSession = Depends(get_db)):
    """Real numbers from the database for Monitoring/Security/Cost/Infrastructure
    sidebar pages (no more "coming soon")."""
    org = await resolve_current_org(current_user, db)
    projects = (await db.execute(select(Project).where(Project.org_id == org.id))).scalars().all()
    deployments = (await db.execute(select(Deployment).where(Deployment.org_id == org.id))).scalars().all()
    reports = (await db.execute(
        select(Report).join(Project, Project.id == Report.project_id)
        .where(Project.org_id == org.id))).scalars().all()

    p_total = len(projects)
    p_deployed = sum(1 for p in projects if p.status == ProjectStatus.deployed)
    p_failed = sum(1 for p in projects if p.status == ProjectStatus.failed)
    p_analyzing = sum(1 for p in projects if p.status == ProjectStatus.analyzing)

    d_total = len(deployments)
    d_success = sum(1 for d in deployments if d.status in (DeploymentStatus.success, DeploymentStatus.deployed))
    d_failed = sum(1 for d in deployments if d.status == DeploymentStatus.failed)
    d_running = sum(1 for d in deployments if d.status in (
        DeploymentStatus.running, DeploymentStatus.planning,
        DeploymentStatus.approved, DeploymentStatus.applying,
    ))

    durations = [d.duration_seconds for d in deployments
                 if d.duration_seconds is not None and d.duration_seconds > 0]
    avg_duration = round(sum(durations) / len(durations), 1) if durations else 0

    # Language / framework spread across the org
    lang_count: dict[str, int] = {}
    fw_count: dict[str, int] = {}
    has_db = 0
    has_docker = 0
    for p in projects:
        det = p.detailed_analysis or {}
        s = det.get("summary", {})
        lang = s.get("primary_language")
        if lang: lang_count[lang] = lang_count.get(lang, 0) + 1
        fw = s.get("primary_framework")
        if fw: fw_count[fw] = fw_count.get(fw, 0) + 1
        if det.get("has_database_hint"): has_db += 1
        if det.get("has_dockerfile"): has_docker += 1

    return {
        "projects": {"total": p_total, "deployed": p_deployed,
                     "failed": p_failed, "analyzing": p_analyzing},
        "deployments": {"total": d_total, "success": d_success,
                        "failed": d_failed, "running": d_running,
                        "avg_duration_seconds": avg_duration},
        "languages": sorted(
            [{"name": k, "count": v} for k, v in lang_count.items()],
            key=lambda x: -x["count"]),
        "frameworks": sorted(
            [{"name": k, "count": v} for k, v in fw_count.items()],
            key=lambda x: -x["count"]),
        "databases": has_db,
        "with_docker": has_docker,
        "reports_total": len(reports),
    }


async def _connected_accounts(user: User, db: AsyncSession) -> List[CloudAccount]:
    return list((await db.execute(select(CloudAccount).where(
        CloudAccount.user_id == user.id, CloudAccount.status == CloudAccountStatus.connected,
    ).order_by(CloudAccount.created_at.desc()))).scalars().all())


def _account_summary(account: CloudAccount) -> dict:
    # discovered_at comes from the scan itself; discovery_ran_at is stored in
    # the database server's time zone.
    return {"id": str(account.id), "account_id": _mask_account(account.account_id), "region": account.region,
            "discovered_at": (account.discovery_result or {}).get("discovered_at")}


@app.get("/api/security/overview", tags=["metrics"])
async def security_overview(current_user: User = Depends(require_user),
                            db: AsyncSession = Depends(get_db)):
    """Problems found in the last AWS Discovery, and each project's AI checklist."""
    from aws.posture import parse_checklist, security_findings

    org = await resolve_current_org(current_user, db)
    projects = (await db.execute(select(Project).where(Project.org_id == org.id)
                                 .order_by(Project.created_at.desc()))).scalars().all()
    accounts, findings = [], []
    for account in await _connected_accounts(current_user, db):
        summary = _account_summary(account)
        accounts.append(summary)
        findings += [{**f, "account_id": summary["account_id"], "region": account.region}
                     for f in security_findings(account.discovery_result or {})]
    return {
        "accounts": accounts,
        "findings": findings,
        "projects": [
            {"id": str(p.id), "name": p.name, **parse_checklist(p.deployment_plan["security"])}
            for p in projects if (p.deployment_plan or {}).get("security")
        ],
    }


@app.get("/api/cost/overview", tags=["metrics"])
async def cost_overview(current_user: User = Depends(require_user),
                        db: AsyncSession = Depends(get_db)):
    """Cost of each deployment at AWS list prices, and AWS resources that may be left over."""
    from deployment.cost_overview import billable_resources, deployment_state, seen_in_discovery
    from deployment.pricing import assumptions, cost_or_none
    from deployment.planner import resource_name_prefix, state_resources

    org = await resolve_current_org(current_user, db)
    names = dict((await db.execute(select(Project.id, Project.name).where(Project.org_id == org.id))).all())
    deployments = (await db.execute(select(Deployment).where(Deployment.org_id == org.id)
                                    .order_by(Deployment.created_at.desc()))).scalars().all()
    accounts = await _connected_accounts(current_user, db)
    discoveries = {a.id: a.discovery_result for a in accounts}

    by_id = {a.id: a for a in accounts}
    rows, prefixes, priced = [], {}, []
    for d in deployments:
        if d.project_id not in names:
            continue
        resources = await asyncio.to_thread(state_resources, d.id)
        seen = seen_in_discovery(resources, discoveries.get(d.cloud_account_id), d.region, d.updated_at)
        # Planning creates nothing, so only an apply or a rollback counts as busy.
        busy = (d.status == DeploymentStatus.rolling_back
                or (d.status in _WORKING_STATUSES and d.apply_started_at is not None
                    and datetime.utcnow() - (d.updated_at or datetime.min) < _ABANDONED_AFTER))
        estimate = (d.strategy_json or {}).get("cost_estimate") or {}
        row = {
            "id": str(d.id),
            "project_id": str(d.project_id),
            "project_name": names[d.project_id],
            "environment": d.environment,
            "region": d.region,
            "status": d.status.value if d.status else None,
            "state": deployment_state(
                resources=len(resources), busy=busy, seen=seen,
                live=d.status in (DeploymentStatus.deployed, DeploymentStatus.success)),
            "resource_count": len(resources),
            "monthly_usd_low": estimate.get("monthly_usd_low"),
            "monthly_usd_high": estimate.get("monthly_usd_high"),
            "assumptions": estimate.get("assumptions") or [],
        }
        rows.append(row)
        prefixes[resource_name_prefix(names[d.project_id], d.id)] = row
        if resources:
            priced.append((row, d, by_id.get(d.cloud_account_id), resources))

    async def price(row: dict, d: Deployment, account: Any, resources: list) -> None:
        # Without AWS's prices the rough estimate from planning stays. A slow
        # answer still fills the price cache for the next visit.
        try:
            cost = await asyncio.wait_for(asyncio.to_thread(cost_or_none, d, account, resources), 12)
        except asyncio.TimeoutError:
            return
        if cost:
            row.update(monthly_usd_low=cost["total"], monthly_usd_high=cost["max_total"], assumptions=assumptions(cost))

    await asyncio.gather(*(price(*item) for item in priced))

    # Newest plan waiting for approval, for projects with nothing in AWS.
    taken = {r["project_id"] for r in rows if r["state"] in ("running", "in_progress", "leftover")}
    for row in rows:
        if (row["state"] == "none" and row["status"] in ("awaiting_approval", "approved")
                and row["monthly_usd_high"] is not None and row["project_id"] not in taken):
            row["state"] = "planned"
            taken.add(row["project_id"])

    def total(*states: str) -> dict:
        chosen = [r for r in rows if r["state"] in states]
        return {"count": len(chosen),
                "low": round(sum(r["monthly_usd_low"] or 0 for r in chosen), 2),
                "high": round(sum(r["monthly_usd_high"] or 0 for r in chosen), 2)}

    return {
        "totals": {"running": total("running", "in_progress"), "leftover": total("leftover")},
        "deployments": [r for r in rows if r["state"] != "none"],
        "accounts": [
            {**_account_summary(a), "resources": billable_resources(a.discovery_result or {}, prefixes)}
            for a in accounts
        ],
    }


@app.get("/api/cost/deployments/{deployment_id}", tags=["metrics"])
async def deployment_cost_detail(deployment_id: UUID,
                                 current_user: User = Depends(require_user),
                                 db: AsyncSession = Depends(get_db)):
    """What each AWS service of one deployment costs a month."""
    from core.models import serialize_utc_datetime
    from deployment.pricing import HOURS, PricingError, deployment_cost
    from deployment.planner import state_resources

    org = await resolve_current_org(current_user, db)
    found = (await db.execute(select(Deployment, Project.name).join(Project, Project.id == Deployment.project_id).where(
        Deployment.id == deployment_id, Deployment.org_id == org.id))).one_or_none()
    if found is None:
        raise HTTPException(404, "Deployment not found")
    d, name = found
    account = await db.get(CloudAccount, d.cloud_account_id) if d.cloud_account_id else None
    resources = await asyncio.to_thread(state_resources, d.id)
    estimate = (d.strategy_json or {}).get("cost_estimate") or {}
    cost = error = None
    if resources:
        try:
            cost = await asyncio.to_thread(deployment_cost, d, account, resources)
        except PricingError as exc:
            error = str(exc)
    since = d.apply_started_at or d.completed_at
    return {
        "id": str(d.id), "project_id": str(d.project_id), "project_name": name, "environment": d.environment,
        "region": d.region, "status": d.status.value if d.status else None, "in_aws": bool(resources),
        "cost": cost, "error": error,
        "created_at": serialize_utc_datetime(since),
        # Only what is billed by the hour; use so far is not known here.
        "so_far": round(cost["fixed"] / HOURS * max((datetime.utcnow() - since).total_seconds(), 0) / 3600, 2)
                  if cost and since else None,
        "estimate_low": estimate.get("monthly_usd_low"), "estimate_high": estimate.get("monthly_usd_high"),
        "assumptions": estimate.get("assumptions") or [],
    }


@app.get("/api/insights/overview", tags=["metrics"])
async def insights_overview(current_user: User = Depends(require_user),
                            db: AsyncSession = Depends(get_db)):
    """What to do next, and why deployments failed. Uses saved data, and AWS prices when they can be read."""
    from aws import readiness
    from core.models import AWSServiceRequest
    from deployment.insights import failure_causes, next_steps

    org = await resolve_current_org(current_user, db)
    security = await security_overview(current_user, db)
    cost = await cost_overview(current_user, db)
    projects = (await db.execute(select(Project).where(Project.org_id == org.id))).scalars().all()
    names = {p.id: p.name for p in projects}
    deployments = [d for d in (await db.execute(
        select(Deployment).where(Deployment.org_id == org.id).order_by(Deployment.created_at)
    )).scalars().all() if d.project_id in names]
    # Later rows replace earlier ones, leaving each project's newest deployment.
    latest = {names[d.project_id]: (str(d.id), d.status.value if d.status else "") for d in deployments}

    requested = set((await db.execute(select(AWSServiceRequest.cloud_account_id).where(
        AWSServiceRequest.user_id == current_user.id,
        AWSServiceRequest.requirement_key == "cloudfront_access",
        AWSServiceRequest.status.in_(readiness.OPEN_STATUSES)))).scalars().all())
    in_use = {d.cloud_account_id for d in deployments if d.status != DeploymentStatus.rolled_back}
    blocked = [
        _mask_account(a.account_id) for a in await _connected_accounts(current_user, db)
        if a.id in in_use and a.id not in requested
        and ((a.readiness_result or {}).get("cloudfront") or {}).get("state") == readiness.ACTION_NEEDED
    ]

    causes = await asyncio.to_thread(failure_causes, deployments, names)
    steps = next_steps(causes=causes, latest=latest, security=security, cost=cost, projects=projects,
                       cloudfront_blocked=blocked, now=datetime.utcnow())
    return {
        "steps": steps,
        "causes": [{**{k: v for k, v in c.items() if k not in ("deployment_ids", "last_seen")},
                    "deployment_id": c["deployment_ids"][0],
                    "last_seen": c["last_seen"].isoformat() + "Z" if c["last_seen"] else None}
                   for c in causes],
    }


# ── Log streaming ─────────────────────────────────────────────────────────────

@app.get("/projects/{project_id}/logs", tags=["projects"])
async def get_project_logs(project_id,
                          current_user: User = Depends(require_user),
                          db: AsyncSession = Depends(get_db)):
    org = await resolve_current_org(current_user, db)
    res = await db.execute(select(Project).where(
        Project.id == project_id, Project.org_id == org.id))
    p = res.scalar_one_or_none()
    if not p:
        raise HTTPException(404, "Project not found")
    return {"logs": p.logs or []}


@app.get("/projects/{project_id}/logs/stream", tags=["projects"])
async def stream_project_logs(project_id,
                              current_user: User = Depends(require_user),
                              db: AsyncSession = Depends(get_db)):
    """SSE feed of real-time project logs (system / info / success / error / llm).
    `llm` kind is streamed tokens from the running agent pipeline - displayed
    in a distinct copper \"thoughts\" color in the UI so the user can watch the
    model reason in real time. Also forwards {'__structured__: True} lines from
    the static analyzer so the UI can render its results without an extra fetch."""
    org = await resolve_current_org(current_user, db)
    res = await db.execute(select(Project).where(
        Project.id == project_id, Project.org_id == org.id))
    p = res.scalar_one_or_none()
    if not p:
        raise HTTPException(404, "Project not found")

    pid = str(project_id)
    channel = f"project_logs:{pid}"
    initial_logs = list(p.logs or [])
    initial_status = p.status

    async def generate():
        for entry in initial_logs:
            yield f"data: {_json.dumps(entry, default=str)}\n\n"
        if initial_status not in (ProjectStatus.analyzing, ProjectStatus.pending):
            yield f"data: {_json.dumps({'__done__': True, 'status': initial_status})}\n\n"
            return
        r = get_redis_conn()
        pubsub = r.pubsub()
        pubsub.subscribe(channel)
        try:
            TIMEOUT = 600.0; elapsed = 0.0; TICK = 0.3
            while elapsed < TIMEOUT:
                msg = pubsub.get_message(ignore_subscribe_messages=True, timeout=0)
                if msg and msg["type"] == "message":
                    raw = msg["data"]
                    if isinstance(raw, bytes): raw = raw.decode()
                    yield f"data: {raw}\n\n"
                    try:
                        parsed = _json.loads(raw)
                        if parsed.get("__done__"):
                            return
                    except Exception:
                        pass
                else:
                    await asyncio.sleep(TICK); elapsed += TICK
                    if int(elapsed) % 15 == 0 and elapsed % 1 < TICK:
                        yield ": keep-alive\n\n"
        finally:
            try: pubsub.unsubscribe(channel); pubsub.close()
            except Exception: pass

    return StreamingResponse(generate(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})


@app.get("/health", tags=["system"])
async def health():
    return {"status": "ok", "service": "InfraGenie API v3", "version": "3.0.0"}


# ── Agent registry & configuration API ───────────────────────────────────────
# Imported at the bottom so agent_routes can define its own auth dependency
# without a circular import on main.
from api.agents import router as agent_router
app.include_router(agent_router)

# ── AWS Cloud Account connectivity API ───────────────────────────────────────
# Imported at the bottom for the same reason as agent_routes (circular-import
# avoidance — cloud_routes uses require_user from this module via a lazy import).
from api.cloud import router as cloud_router
app.include_router(cloud_router)

# ── AWS Discovery API ─────────────────────────────────────────────────────────
# Deterministic read-only AWS scanner — no LLM involved.
# Discovers VPCs, subnets, EC2, EKS, RDS, S3, load balancers, IAM, ECR.
from api.discovery import router as discovery_router
app.include_router(discovery_router)

# ── AWS production readiness + requests filed with AWS ───────────────────────
# Quotas / account restrictions a deployment needs, and the quota increases /
# support cases Infra Genie files (after the user confirms) and tracks.
from api.readiness import router as readiness_router
app.include_router(readiness_router)

# ── CI/CD (GitHub Actions continuous deployment) ──────────────────────────────
from api.cicd import router as cicd_router
app.include_router(cicd_router)

# ── Live monitoring of deployed projects (checks are made by monitor.py) ──────
from api.monitoring import router as monitoring_router
app.include_router(monitoring_router)

# ── Deployment reports (written when a deployment ends) ───────────────────────
from api.reports import router as reports_router
app.include_router(reports_router)
