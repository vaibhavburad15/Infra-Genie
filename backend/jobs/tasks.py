"""
InfraGenie - background tasks (RQ workers).

Workflow for task_analyze_project() in v3:
  1. Resolve source (upload zip OR GitHub URL -> shallow clone into settings.repo_clone_dir)
  2. Run deterministic static analyzer (no LLM needed)
  3. Stream static findings to logs AND db so UI shows the SAAS-quality
     "Project Overview / Frameworks / Versions / ..." panel immediately -
     even when the LLM is unreachable.
  4. LLM preflight health check
  5. Launch specialist agents in parallel (passing the static analysis into
     each prompt so the LLM augments real detection, never invents it)
  6. Stream each agent's tokens into the live log feed (kind=llm)

Cloning fix (v3): GitPython's `kill_after_timeout` is POSIX-only and crashes
on Windows with "'kill_after_timeout' is not supported on Windows". We now
build clone kwargs conditionally on the platform. The cross-platform code
returns a `RuntimeError` with a clear user-facing message on failure
(auth missing, private repo, network). Logs always include the absolute
local path the repo was checked out to (settings.resolved_clone_dir/<slug>).
"""
import asyncio
import hashlib
import json as _json
import os
import shutil
import sys
import threading
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import redis
from rq import Queue
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

# GitPython import is guarded so Pylance keeps working in environments that
# have not pip-installed it yet (Pylance would otherwise mark every name
# imported from tasks.py as unknown in main.py).
Repo = None  # type: Any
_GIT_AVAILABLE = True
try:  # pragma: no cover
    from git import Repo  # type: ignore[no-redef]
except ImportError:  # pragma: no cover
    _GIT_AVAILABLE = False

from core.config import settings
from core.llm import check_llm_health, LLMContextError, LLMUnavailableError
from analysis.service_discovery import build_llm_evidence
from analysis.static_analysis import analyze_repo_static

sync_engine = create_engine(settings.database_url)
_SessionMaker = sessionmaker(bind=sync_engine)


def _get_sync_session() -> Session:
    return _SessionMaker()


def get_redis_conn() -> redis.Redis:
    return redis.from_url(settings.redis_url)


def get_queue() -> Queue:
    return Queue("infragenie", connection=get_redis_conn())


# ── Log helpers ───────────────────────────────────────────────────────────────

LOG_KIND_INFO = "info"
LOG_KIND_SUCCESS = "success"
LOG_KIND_ERROR = "error"
LOG_KIND_LLM = "llm"       # streamed LLM tokens - rendered in copper "thoughts" color
LOG_KIND_SYSTEM = "system"


def _emit_log(r: redis.Redis, db: Session, project, kind: str, agent: str,
              message: str, *, extra: Optional[dict[str, Any]] = None) -> None:
    entry: dict[str, Any] = {
        "ts": datetime.utcnow().isoformat() + "Z",
        "level": str(kind),  # type: ignore[arg-type]
        "kind": str(kind),    # type: ignore[arg-type]
        "agent": agent,
        "message": message,
    }
    if extra:
        entry.update(extra)
    try:
        current = list(project.logs or [])
        current.append(entry)
        if len(current) > 500:
            current = current[-500:]
        project.logs = current
        db.commit()
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass
    try:
        r.publish(f"project_logs:{project.id}", _json.dumps(entry, default=str))
    except Exception:
        pass


def _finish_stream(r: redis.Redis, project, error: Optional[str] = None) -> None:
    payload: dict[str, Any] = {"__done__": True}
    if error:
        payload["error"] = error
    try:
        r.publish(f"project_logs:{project.id}", _json.dumps(payload))
    except Exception:
        pass


def persist_audit(db: Session, project, action: str, target_type: str,
                  target_id: str, *, metadata: Optional[dict[str, Any]] = None) -> None:
    """Best-effort audit log row. Failure here must never abort the run."""
    try:
        from core.models import AuditLog
        db.add(AuditLog(
            org_id=getattr(project, "org_id", None),
            actor_id=getattr(project, "owner_id", None),
            action=action,
            target_type=target_type,
            target_id=target_id,
            metadata_json=metadata or {},
        ))
        db.commit()
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass


# ── Repository cloning (cross-platform) ──────────────────────────────────────

def _build_clone_kwargs() -> dict[str, Any]:
    """GitPython clone kwargs - kill_after_timeout is POSIX-only; without this
    gate Python raises `TypeError: 'kill_after_timeout' is not supported on
    Windows` before the clone even starts."""
    kw: dict[str, Any] = {"depth": 1, "single_branch": True}
    if sys.platform != "win32":
        kw["kill_after_timeout"] = 120.0
    return kw


def _safe_slug(text: str) -> str:
    h = hashlib.sha1(text.encode()).hexdigest()[:8]
    if "://" in text:
        tail = text.split("://", 1)[1].split("/")[-1] or "repo"
    else:
        tail = text.split("/")[-1] or "repo"
    tail = tail.replace(".git", "").strip("/")
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in tail)[:40]
    return f"{safe}_{h}"


def clone_repo(url: str) -> Path:
    """Shallow-clone `url` into settings.resolved_clone_dir/<slug>. Logs and
    raises a `RuntimeError` with a friendly message on failure."""
    if not _GIT_AVAILABLE:
        raise RuntimeError(
            "GitPython is not installed in this environment. "
            "Run `pip install -r backend/requirements.txt` first."
        )
    base = settings.resolved_clone_dir
    base.mkdir(parents=True, exist_ok=True)
    target = base / _safe_slug(url)
    if target.exists():
        try:
            shutil.rmtree(target)
        except Exception:
            # On Windows, locked files (git index, pack files) can prevent rmtree.
            # Forcibly clear read-only flags and retry.
            import stat

            def _force_remove(func, path, _exc):
                try:
                    os.chmod(path, stat.S_IWRITE)
                    func(path)
                except Exception:
                    pass

            shutil.rmtree(target, onerror=_force_remove)
        # If the directory still exists after both attempts, use a fresh slug
        if target.exists():
            import uuid
            target = target.parent / (target.name + "_" + uuid.uuid4().hex[:6])
    try:
        Repo.clone_from(url, str(target), **_build_clone_kwargs())
    except Exception as exc:
        msg = (str(exc) or type(exc).__name__).strip()
        low = msg.lower()
        if "could not read username" in low or "could not resolve" in low:
            pretty = "Repository not found or is private (requires authentication)."
        elif "connection timed out" in low or "unable to access" in low:
            pretty = "Could not reach GitHub (network / DNS issue)."
        else:
            pretty = ("git error: " + msg)[:240]
        raise RuntimeError(f"Failed to clone '{url}': {pretty}") from exc
    return target


def _extract_zip(zf_path: Path) -> Path:
    """Extract a user-uploaded zip to settings.resolved_clone_dir/<uuid>."""
    base = settings.resolved_clone_dir
    base.mkdir(parents=True, exist_ok=True)
    target = base / f"upload_{datetime.utcnow().strftime('%Y%m%d_%H%M%S')}_{os.urandom(3).hex()}"
    target.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zf_path) as zf:
        for member in zf.namelist():
            tgt = target / member
            try:
                tgt.resolve().relative_to(target.resolve())
            except ValueError:
                continue
            if member.endswith("/"):
                tgt.mkdir(parents=True, exist_ok=True)
                continue
            tgt.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member) as src, open(tgt, "wb") as dst:
                shutil.copyfileobj(src, dst)
    return target


# ── Agent run stats ───────────────────────────────────────────────────────────

# Maps the agent display name emitted in pipeline logs to the registry id used
# by /agents (see agent_routes.AGENT_ROSTER). Keep in sync with agents.py.
AGENT_ID_BY_LOG_NAME = {
    "AI Project Analyzer": "analyzer",
    "Application Discovery": "discovery",
    "Docker Agent": "docker",
    "Terraform Agent": "terraform",
    "Kubernetes Agent": "kubernetes",
    "CI/CD Agent": "cicd",
    "Architecture Agent": "architecture",
    "Monitoring Agent": "monitoring",
    "Security Agent": "security",
    "Cost Agent": "cost",
}


def _record_agent_run(db, owner_id, agent_name: str, level: str) -> None:
    """Increment run/success counters for an agent in the agent_configs table."""
    from core.models import AgentConfig

    agent_id = AGENT_ID_BY_LOG_NAME.get(agent_name)
    if not agent_id:
        return

    cfg = (
        db.query(AgentConfig)
        .filter(
            AgentConfig.user_id == owner_id,
            AgentConfig.agent_id == agent_id,
        )
        .first()
    )
    if cfg is None:
        cfg = AgentConfig(user_id=owner_id, agent_id=agent_id, enabled=True)
        db.add(cfg)

    cfg.runs = (cfg.runs or 0) + 1
    if level == "success":
        cfg.successes = (cfg.successes or 0) + 1
    cfg.last_run_at = datetime.utcnow()
    try:
        db.commit()
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass


# ── Main task: analyze project ────────────────────────────────────────────────

def task_analyze_project(project_id: str) -> None:
    from core.models import Project, ProjectStatus

    db = _get_sync_session()
    r = get_redis_conn()

    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        return

    try:
        project.logs = []
        project.detailed_analysis = None
        project.status = ProjectStatus.analyzing
        db.commit()

        def log(kind: str, agent: str, message: str, **kw: Any) -> None:
            _emit_log(r, db, project, kind, agent, message, **kw)

        log(LOG_KIND_SYSTEM, "InfraGenie", "Analysis pipeline started")
        log(LOG_KIND_INFO, "InfraGenie",
            "Repo clone directory: " + str(settings.resolved_clone_dir))

        # ── 1. Resolve source ──────────────────────────────────────────────
        source = project.file_path or project.github_url or project.name
        log(LOG_KIND_INFO, "Source Loader", "Reading project source: " + Path(str(source)).name)

        local_root: Optional[Path] = None
        try:
            s = str(source)
            if s.startswith(("http://", "https://", "git@", "ssh://")):
                log(LOG_KIND_INFO, "Source Loader", "Cloning repository (shallow, depth=1)...")
                local_root = clone_repo(s)
                log(LOG_KIND_SUCCESS, "Source Loader", "Repository cloned -> " + str(local_root))
                persist_audit(db, project, "project.clone", "project", str(project.id),
                              metadata={"repo": s, "local_path": str(local_root),
                                        "clone_dir": str(settings.resolved_clone_dir)})
            elif s.endswith(".zip"):
                log(LOG_KIND_INFO, "Source Loader", "Extracting uploaded archive...")
                local_root = _extract_zip(Path(s))
                log(LOG_KIND_SUCCESS, "Source Loader", "Archive extracted -> " + str(local_root))
            else:
                raise RuntimeError(
                    "Unsupported project source: '" + s + "'. Use a .zip upload or git URL."
                )
        except Exception as exc:
            log(LOG_KIND_ERROR, "Source Loader", str(exc))
            project.status = ProjectStatus.failed
            db.commit()
            _finish_stream(r, project, error=str(exc))
            return

        # ── 2. Deterministic static analysis (NO LLM required) ────────────
        log(LOG_KIND_INFO, "Static Analyzer", "Running deterministic project analysis...")
        source_evidence: dict[str, Any] = {}
        try:
            analysis = analyze_repo_static(str(local_root))
            project.detailed_analysis = analysis
            db.commit()
            summary = analysis.get("summary", {})
            primary = summary.get("primary_language", "?")
            framed = summary.get("primary_framework", "no framework detected")
            loc = summary.get("total_loc", 0) or 0
            log(LOG_KIND_SUCCESS, "Static Analyzer",
                "Project: " + str(primary) + " / " + str(framed) +
                " - " + str(summary.get("total_files", "?")) + " files, " +
                f"{loc:,} LOC, " + str(summary.get("source_files", "?")) + " source",
                extra={"structured": {
                    "summary": summary,
                    "languages": analysis.get("languages", [])[:6],
                    "frameworks": analysis.get("frameworks", [])[:6],
                    "build_tools": analysis.get("build_tools", [])[:6],
                    "tests": analysis.get("tests", [])[:6],
                    "linters_formatters": analysis.get("linters_formatters", [])[:6],
                    "databases_orms": analysis.get("databases_orms", [])[:6],
                    "containerization": analysis.get("containerization", {}),
                    "ci_cd": analysis.get("ci_cd", {}),
                    "entry_points": analysis.get("entry_points", [])[:5],
                }})
            if analysis.get("services"):
                log(LOG_KIND_SUCCESS, "Static Analyzer", "Services in the code: " + ", ".join(
                    f"{s['name']} ({s['type']}, {s['tech']})" for s in analysis["services"]))
            # Only passed to the LLM, not stored: it contains source code.
            source_evidence = build_llm_evidence(local_root, analysis.get("services") or [])
            if analysis.get("frameworks"):
                names = ", ".join(f["name"] for f in analysis["frameworks"])
                log(LOG_KIND_SUCCESS, "Static Analyzer", "Frameworks: " + names)
            if analysis.get("databases_orms"):
                names = ", ".join(f["name"] for f in analysis["databases_orms"])
                log(LOG_KIND_SUCCESS, "Static Analyzer", "Databases / ORMs: " + names)
            if analysis.get("containerization", {}).get("has_dockerfile"):
                log(LOG_KIND_SUCCESS, "Static Analyzer", "Dockerfile detected")
            if analysis.get("ci_cd", {}).get("present"):
                log(LOG_KIND_SUCCESS, "Static Analyzer",
                    "CI/CD: " + ", ".join(analysis["ci_cd"]["systems"]))
            persist_audit(db, project, "project.analyze.static_done", "project",
                          str(project.id),
                          metadata={"summary": summary,
                                    "clone_dir": str(settings.resolved_clone_dir)})
        except Exception as exc:
            log(LOG_KIND_ERROR, "Static Analyzer", "Static analysis failed: " + str(exc))

        if project.source_type == "github":
            log(LOG_KIND_INFO, "InfraGenie",
                "Repo retained at " + str(local_root) +
                " (move via REPO_CLONE_DIR env var).")

        # ── 3. LLM preflight ──────────────────────────────────────────────
        log(LOG_KIND_INFO, "InfraGenie", "LLM preflight check...")
        try:
            asyncio.run(check_llm_health())
            log(LOG_KIND_SUCCESS, "InfraGenie",
                "LLM is reachable - starting specialist agent pipeline")
        except LLMUnavailableError as e:
            log(LOG_KIND_ERROR, "InfraGenie", "LLM is not working: " + str(e))
            log(LOG_KIND_ERROR, "InfraGenie",
                "Analysis cannot proceed without LLM. Fix LLM connectivity and retry.")
            project.status = ProjectStatus.failed
            db.commit()
            _finish_stream(r, project, error="LLM unavailable: " + str(e))
            persist_audit(db, project, "project.analyze.failed", "project",
                          str(project.id), metadata={"reason": "llm_unavailable"})
            return

        # ── 4. Specialist agents (with live LLM token streaming) ─────────────
        from analysis.agents import run_orchestrator_with_progress

        from deployment.infra_profiles import LABELS as PROFILE_LABELS, normalize as normalize_profile
        log(LOG_KIND_INFO, "InfraGenie",
            "Infrastructure profile: " +
            PROFILE_LABELS[normalize_profile(project.infra_profile)])
        log(LOG_KIND_INFO, "InfraGenie",
            "Launching 8 specialist agents in parallel (concurrency cap = " +
            str(settings.llm_max_concurrency) + ")...")

        def on_agent_event(agent: str, message: str, level: str = "info") -> None:
            try:
                p = db.query(Project).filter(Project.id == project_id).first()
                if p:
                    _emit_log(r, db, p, level, agent, message[:1500])
                    # Track real run stats for the agent fleet page
                    _record_agent_run(db, p.owner_id, agent, level)
            except Exception:
                pass

        def on_llm_token(agent: str, token: str) -> None:
            if not settings.llm_stream_to_logs:
                return
            try:
                p = db.query(Project).filter(Project.id == project_id).first()
                if p:
                    _emit_log(r, db, p, LOG_KIND_LLM, agent, token,
                              extra={"streaming": True})
            except Exception:
                pass

        try:
            result = asyncio.run(run_orchestrator_with_progress(
                project_id=str(project.id),
                project_name=project.name,
                source_summary=project.detailed_analysis or {},
                on_log=on_agent_event,
                on_llm_token=on_llm_token,
                infra_profile=project.infra_profile,
                source_evidence=source_evidence,
            ))
        except LLMUnavailableError as e:
            log(LOG_KIND_ERROR, "InfraGenie", "Agent pipeline failed: " + str(e))
            log(LOG_KIND_ERROR, "InfraGenie",
                "The LLM is reachable, but this request does not fit its context window. "
                "Raise --max-model-len on the model server and retry."
                if isinstance(e, LLMContextError) else
                "Cannot build deployment plan without LLM. Fix LLM connectivity and retry.")
            project.status = ProjectStatus.failed
            db.commit()
            _finish_stream(r, project, error=str(e))
            return

        db.expire(project)
        project = db.query(Project).filter(Project.id == project_id).first()
        if project is None:
            return

        artifacts = result.get("final_artifacts", {})
        artifacts["detailed_analysis"] = project.detailed_analysis or {}
        project.analysis_result = artifacts.get("analysis", {})
        project.deployment_plan = artifacts
        project.status = ProjectStatus.ready
        db.commit()

        log(LOG_KIND_SUCCESS, "InfraGenie",
            "All 8 specialist agents completed - deployment plan is ready!")
        persist_audit(db, project, "project.analyze.success", "project",
                      str(project.id),
                      metadata={"framework_count": len(
                          (project.detailed_analysis or {}).get("frameworks", []))})

        try:
            r.publish(f"project_logs:{project.id}",
                      _json.dumps({"__done__": True}))  # type: ignore[arg-type]
        except Exception:
            pass

    except Exception as e:
        try:
            p2 = db.query(Project).filter(Project.id == project_id).first()
            if p2:
                _emit_log(r, db, p2, LOG_KIND_ERROR, "InfraGenie",
                          "Analysis failed: " + str(e))
                p2.status = ProjectStatus.failed
                db.commit()
        except Exception:
            pass
        try:
            r.publish(f"project_logs:{project_id}",
                      _json.dumps({"__done__": True, "error": str(e)}))
        except Exception:
            pass
    finally:
        try:
            db.close()
        except Exception:
            pass


# ── Deployment task ───────────────────────────────────────────────────────────


def task_run_deployment(deployment_id: str) -> None:
    """Execute an approved Terraform plan, then deploy the application.

    Full lifecycle:
      APPROVED
        → APPLYING          (infrastructure provisioning starts)
        → INFRASTRUCTURE_READY  (Terraform apply succeeded)
        → DEPLOYING_APPLICATION (adapter deploys the packaged app)
        → VERIFYING         (health checks run)
        → DEPLOYED          (all checks pass)

    Failure states per stage:
      APPLY_FAILED              — Terraform apply failed
      APPLICATION_DEPLOY_FAILED — infra succeeded but app deploy failed
      VERIFICATION_FAILED       — app deployed but health checks failed

    Concurrency protection:
      Uses SELECT … FOR UPDATE SKIP LOCKED so only one worker processes
      a given deployment at a time. A second worker skips cleanly.

    Plan integrity:
      Re-runs terraform plan to obtain a fresh fingerprint and compares it
      to the approved fingerprint.  If they differ, the deployment is reset
      to AWAITING_APPROVAL and the user must re-review.  The apply only ever
      executes the saved plan file produced in this same run.
    """
    import logging as _log_mod
    _log = _log_mod.getLogger(__name__)

    from core.models import (
        AuditLog, CloudAccount, CloudAccountStatus, Deployment, DeploymentStatus,
        Project, ProjectStatus,
    )
    from deployment.planner import (
        TerraformError, assume_role_environment, deployment_workspace,
        run_terraform_plan, apply_plan,
    )
    from deployment.adapter import (
        discard_image_prebuild, run_application_deployment, run_verification,
        start_artifact_prebuild,
    )

    from deployment.reports import save_report

    db = _get_sync_session()
    apply_start: Optional[datetime] = None
    env: Optional[dict] = None

    try:
        # ── Acquire exclusive lock — skip if another worker holds it ─────────
        deployment = (
            db.query(Deployment)
            .filter(Deployment.id == deployment_id)
            .with_for_update(skip_locked=True)
            .first()
        )
        if deployment is None:
            _log.info(
                "[DEPLOYMENT] apply_skipped_locked | deployment_id=%s", deployment_id
            )
            return

        # ── Guard: only APPROVED deployments may proceed ──────────────────────
        if deployment.status != DeploymentStatus.approved:
            _log.info(
                "[DEPLOYMENT] apply_skipped_wrong_status | deployment_id=%s | status=%s",
                deployment_id, deployment.status,
            )
            return

        project = db.query(Project).filter(Project.id == deployment.project_id).first()
        account = db.query(CloudAccount).filter(
            CloudAccount.id == deployment.cloud_account_id
        ).first()

        if not project or not account:
            raise TerraformError(
                "Project or connected AWS account no longer exists.",
                error_kind="workspace_error",
            )
        if account.status != CloudAccountStatus.connected:
            raise TerraformError(
                "AWS account is no longer connected. Reconnect it and create a new plan.",
                error_kind="assume_role_failed",
            )

        # ── Verify workspace binding ──────────────────────────────────────────
        workspace = deployment_workspace(deployment.id)
        if (
            not deployment.terraform_workspace
            or Path(deployment.terraform_workspace).resolve() != workspace
        ):
            raise TerraformError(
                "The deployment workspace path does not match this deployment record. "
                "Create a new deployment plan.",
                error_kind="workspace_error",
            )

        if not workspace.exists():
            raise TerraformError(
                "The deployment workspace directory no longer exists. "
                "Create a new deployment plan.",
                error_kind="workspace_error",
            )

        # ── Atomically transition to APPLYING ─────────────────────────────────
        apply_start = datetime.utcnow()
        deployment.status = DeploymentStatus.applying
        deployment.apply_started_at = apply_start
        deployment.started_at = apply_start
        deployment.infra_status = "applying"
        deployment.error_message = None
        deployment.failure_details = None
        deployment.updated_at = apply_start
        db.commit()

        _log.info(
            "[DEPLOYMENT] apply_started | deployment_id=%s | account_id=%s | region=%s",
            deployment_id, account.account_id, deployment.region,
        )

        # ── Obtain temporary AWS credentials ──────────────────────────────────
        # Credentials are returned as a subprocess env dict and are never logged.
        env = assume_role_environment(account)

        # ── Re-plan to verify nothing changed ─────────────────────────────────
        _log.info(
            "[DEPLOYMENT] apply_verify_plan | deployment_id=%s", deployment_id
        )
        fresh = run_terraform_plan(workspace, env)

        if fresh.fingerprint != deployment.plan_fingerprint:
            # AWS infrastructure state changed between review and apply.
            # Reset to AWAITING_APPROVAL with the fresh plan — require re-review.
            _log.warning(
                "[DEPLOYMENT] plan_fingerprint_mismatch | deployment_id=%s | "
                "stored=%s | fresh=%s",
                deployment_id,
                (deployment.plan_fingerprint or "")[:16],
                fresh.fingerprint[:16],
            )
            stored_fingerprint = deployment.plan_fingerprint or ""
            approver_id = deployment.approved_by
            deployment.status = DeploymentStatus.awaiting_approval
            deployment.plan_summary = fresh.summary
            deployment.terraform_plan = fresh.display
            deployment.plan_fingerprint = fresh.fingerprint
            deployment.plan_created_at = fresh.plan_created_at
            deployment.approved_by = None
            deployment.approved_at = None
            deployment.apply_started_at = None
            deployment.started_at = None
            deployment.infra_status = None
            deployment.error_message = (
                "The Terraform plan changed since you approved it — likely because "
                "your AWS environment was modified externally. "
                "The refreshed plan is shown below. Review and approve it again."
            )
            deployment.updated_at = datetime.utcnow()
            db.add(AuditLog(
                org_id=deployment.org_id,
                actor_id=approver_id,
                action="deployment.apply.plan_mismatch",
                target_type="deployment",
                target_id=str(deployment.id),
                metadata_json={
                    "stored_fingerprint": stored_fingerprint[:16],
                    "fresh_fingerprint": fresh.fingerprint[:16],
                },
            ))
            db.commit()
            return

        # ── Execute the approved saved plan ───────────────────────────────────
        _log.info(
            "[DEPLOYMENT] terraform_apply_started | deployment_id=%s | fingerprint=%s",
            deployment_id, fresh.fingerprint[:16],
        )
        # Build the application image while Terraform creates the infrastructure.
        try:
            start_artifact_prebuild(deployment, project, workspace)
        except Exception as prebuild_exc:  # the deploy step builds inline instead
            _log.warning("[DEPLOYMENT] image_prebuild_not_started | %s", prebuild_exc)
        try:
            outputs = apply_plan(workspace, env, "deployment.tfplan")
        except Exception:
            discard_image_prebuild(deployment_id)
            raise
        infra_finished = datetime.utcnow()

        deployment.infra_status = "ready"
        deployment.status = DeploymentStatus.infrastructure_ready
        deployment.deployment_outputs = outputs.get("outputs", {})
        deployment.updated_at = infra_finished
        db.commit()

        _log.info(
            "[DEPLOYMENT] terraform_apply_done | deployment_id=%s", deployment_id
        )

        # ── Application deployment ────────────────────────────────────────────
        deployment.status = DeploymentStatus.deploying_application
        deployment.app_deploy_status = "deploying"
        deployment.updated_at = datetime.utcnow()
        db.commit()

        try:
            app_result = run_application_deployment(
                deployment=deployment,
                project=project,
                account=account,
                workspace=workspace,
                env=env,
            )
            deployment.app_deploy_status = "ready"
            # Merge any application-level outputs (endpoint URLs etc.)
            existing_outputs = dict(deployment.deployment_outputs or {})
            existing_outputs.update(app_result.get("outputs", {}))
            deployment.deployment_outputs = existing_outputs
            # How each component was built/released; the CI/CD workflow repeats it.
            deployment.artifacts = {**(deployment.artifacts or {}),
                                    "ci_build": app_result.get("ci") or []}
            deployment.updated_at = datetime.utcnow()
            db.commit()
        except Exception as app_exc:
            _log.error(
                "[DEPLOYMENT] app_deploy_failed | deployment_id=%s | error=%.500s",
                deployment_id, str(app_exc),
            )
            finished = datetime.utcnow()
            deployment.status = DeploymentStatus.application_deploy_failed
            deployment.app_deploy_status = "failed"
            _record_failure(deployment, app_exc, "app_deploy", env)
            deployment.completed_at = finished
            deployment.updated_at = finished
            if apply_start:
                deployment.duration_seconds = int((finished - apply_start).total_seconds())
            db.add(AuditLog(
                org_id=deployment.org_id,
                actor_id=deployment.approved_by,
                action="deployment.apply.app_failed",
                target_type="deployment",
                target_id=str(deployment.id),
                metadata_json={"error": str(app_exc)[:500]},
            ))
            db.commit()
            return

        # ── Verification ──────────────────────────────────────────────────────
        deployment.status = DeploymentStatus.verifying
        deployment.verification_status = "running"
        deployment.updated_at = datetime.utcnow()
        db.commit()

        try:
            verification = run_verification(
                deployment=deployment,
                project=project,
                workspace=workspace,
            )
            deployment.verification_status = "passed"
            deployment.verification_results = verification
        except Exception as verify_exc:
            _log.warning(
                "[DEPLOYMENT] verification_failed | deployment_id=%s | error=%.300s",
                deployment_id, str(verify_exc),
            )
            deployment.verification_status = "failed"
            deployment.verification_results = {"error": str(verify_exc)[:2000]}
            # Verification failure does not roll back infrastructure.
            # Mark it separately so the UI can show partial success.
            finished = datetime.utcnow()
            deployment.status = DeploymentStatus.verification_failed
            _record_failure(deployment, verify_exc, "verification", env)
            deployment.completed_at = finished
            deployment.updated_at = finished
            if apply_start:
                deployment.duration_seconds = int((finished - apply_start).total_seconds())
            db.add(AuditLog(
                org_id=deployment.org_id,
                actor_id=deployment.approved_by,
                action="deployment.apply.verification_failed",
                target_type="deployment",
                target_id=str(deployment.id),
                metadata_json={"error": str(verify_exc)[:500]},
            ))
            db.commit()
            return

        # ── Full success ──────────────────────────────────────────────────────
        finished = datetime.utcnow()
        deployment.status = DeploymentStatus.deployed
        deployment.error_message = None
        deployment.failure_details = None
        deployment.completed_at = finished
        deployment.updated_at = finished
        if apply_start:
            deployment.duration_seconds = int((finished - apply_start).total_seconds())
        project.status = ProjectStatus.deployed

        db.add(AuditLog(
            org_id=deployment.org_id,
            actor_id=deployment.approved_by,
            action="deployment.apply.success",
            target_type="deployment",
            target_id=str(deployment.id),
            metadata_json={
                "duration_seconds": deployment.duration_seconds,
                "region": deployment.region,
                "infra_status": deployment.infra_status,
                "app_deploy_status": deployment.app_deploy_status,
                "verification_status": deployment.verification_status,
            },
        ))
        db.commit()

        _log.info(
            "[DEPLOYMENT] apply_success | deployment_id=%s | duration=%s",
            deployment_id, deployment.duration_seconds,
        )

        # The first successful deploy produces the CI/CD pipeline: the workflow
        # is built from what was actually deployed (cicd_service).
        try:
            from cicd.service import queue_generation
            queue_generation(deployment_id)
        except Exception as cicd_exc:  # never fail a finished deployment
            _log.warning("[DEPLOYMENT] cicd_generation_not_queued | %s", cicd_exc)

    except TerraformError as exc:
        _log.error(
            "[DEPLOYMENT] apply_terraform_error | deployment_id=%s | "
            "error_kind=%s | message=%.500s",
            deployment_id, getattr(exc, "error_kind", "unknown"), str(exc),
        )
        try:
            db.rollback()
            deployment = db.query(Deployment).filter(Deployment.id == deployment_id).first()
            if deployment and deployment.status == DeploymentStatus.applying:
                finished = datetime.utcnow()
                deployment.status = DeploymentStatus.apply_failed
                deployment.infra_status = "failed"
                _record_failure(deployment, exc, "apply", env)
                deployment.completed_at = finished
                deployment.updated_at = finished
                if apply_start:
                    deployment.duration_seconds = int((finished - apply_start).total_seconds())
                db.commit()
        except Exception:
            try:
                db.rollback()
            except Exception:
                pass

    except Exception as exc:
        _log.exception(
            "[DEPLOYMENT] apply_unexpected_error | deployment_id=%s", deployment_id
        )
        try:
            db.rollback()
            deployment = db.query(Deployment).filter(Deployment.id == deployment_id).first()
            if deployment and deployment.status in (
                DeploymentStatus.applying,
                DeploymentStatus.infrastructure_ready,
            ):
                finished = datetime.utcnow()
                deployment.status = DeploymentStatus.apply_failed
                deployment.infra_status = "failed"
                _record_failure(deployment, exc, "apply", env)
                deployment.completed_at = finished
                deployment.updated_at = finished
                if apply_start:
                    deployment.duration_seconds = int((finished - apply_start).total_seconds())
                db.commit()
        except Exception:
            try:
                db.rollback()
            except Exception:
                pass

    finally:
        db.close()
        save_report(deployment_id)


def task_rollback_deployment(deployment_id: str) -> None:
    """Destroy every AWS resource a deployment created.

      ROLLING_BACK → ROLLED_BACK | ROLLBACK_FAILED

    Runs terraform destroy on the deployment's own state, then removes the
    CI/CD role. Repeatable: a retry continues from what is left in the state.
    """
    import logging as _log_mod
    _log = _log_mod.getLogger(__name__)

    from cicd.service import destroy_role
    from core.models import (
        AuditLog, CIPipeline, CloudAccount, Deployment, DeploymentStatus, Project, ProjectStatus,
    )
    from deployment.errors import terraform_error_block
    from deployment.planner import (
        TerraformError, assume_role_environment, deployment_workspace, destroy_infrastructure,
    )

    from deployment.reports import save_report

    db = _get_sync_session()
    started = datetime.utcnow()
    try:
        deployment = (
            db.query(Deployment)
            .filter(Deployment.id == deployment_id)
            .with_for_update(skip_locked=True)
            .first()
        )
        if deployment is None or deployment.status != DeploymentStatus.rolling_back:
            _log.info("[ROLLBACK] skipped | deployment_id=%s", deployment_id)
            return
        details = dict(deployment.rollback_details or {})
        destroyed = list(details.get("destroyed") or [])  # from an earlier partial attempt
        details.pop("error", None)
        db.commit()  # release the row lock; status keeps other actions out

        try:
            account = db.query(CloudAccount).filter(
                CloudAccount.id == deployment.cloud_account_id).first()
            if account is None:
                raise TerraformError("The connected AWS account no longer exists.",
                                     error_kind="workspace_error")
            terraform_dir = deployment_workspace(deployment.id) / "terraform"
            if deployment.deployment_outputs and not (terraform_dir / "terraform.tfstate").exists():
                # Without the state nothing can be destroyed; never claim success.
                raise TerraformError(
                    f"The Terraform state for this deployment is missing ({terraform_dir}), so its "
                    "resources cannot be identified. Delete them in the AWS console.",
                    error_kind="workspace_error")

            _log.info("[ROLLBACK] started | deployment_id=%s", deployment_id)
            env = assume_role_environment(account)
            destroyed = list(dict.fromkeys(
                [*destroyed, *destroy_infrastructure(terraform_dir, env)]))
            details["destroyed"] = destroyed
            deployment.rollback_details = dict(details)
            db.commit()

            notes: list[str] = []
            pipe = db.query(CIPipeline).filter(CIPipeline.deployment_id == deployment.id).first()
            if pipe is not None:
                role_resources, notes = destroy_role(pipe, deployment, env)
                destroyed += [f"cicd: {address}" for address in role_resources]
        except Exception as exc:
            _log.exception("[ROLLBACK] failed | deployment_id=%s", deployment_id)
            db.rollback()
            message = (terraform_error_block(str(exc)) or str(exc)).strip()[:4000]
            finished = datetime.utcnow()
            deployment.status = DeploymentStatus.rollback_failed
            deployment.error_message = message
            deployment.updated_at = finished
            deployment.rollback_details = {
                **(deployment.rollback_details or {}), "error": message,
                "destroyed": destroyed + list(getattr(exc, "destroyed", [])),
                "finished_at": finished.isoformat() + "Z",
            }
            db.add(AuditLog(
                org_id=deployment.org_id, action="deployment.rollback.failed",
                target_type="deployment", target_id=str(deployment.id),
                metadata_json={"error": message[:500]}))
            db.commit()
            return

        finished = datetime.utcnow()
        deployment.status = DeploymentStatus.rolled_back
        deployment.infra_status = "destroyed"
        deployment.app_deploy_status = "destroyed"
        deployment.verification_status = None
        deployment.verification_results = None
        deployment.deployment_outputs = {}
        deployment.error_message = None
        deployment.failure_details = None
        deployment.updated_at = finished
        deployment.rollback_details = {
            **details, "destroyed": destroyed, "notes": notes, "error": None,
            "finished_at": finished.isoformat() + "Z",
            "duration_seconds": int((finished - started).total_seconds()),
        }
        project = db.query(Project).filter(Project.id == deployment.project_id).first()
        still_deployed = db.query(Deployment.id).filter(
            Deployment.project_id == deployment.project_id,
            Deployment.id != deployment.id,
            Deployment.status == DeploymentStatus.deployed,
        ).first()
        if project and project.status == ProjectStatus.deployed and not still_deployed:
            project.status = ProjectStatus.ready
        db.add(AuditLog(
            org_id=deployment.org_id, action="deployment.rollback.success",
            target_type="deployment", target_id=str(deployment.id),
            metadata_json={"destroyed": len(destroyed)}))
        db.commit()
        _log.info("[ROLLBACK] success | deployment_id=%s | destroyed=%d", deployment_id, len(destroyed))
    finally:
        db.close()
        save_report(deployment_id)


def task_check_rollback(deployment_id: str, check_id: str) -> None:
    """Ask AWS whether everything a rollback had to remove is really gone.

    Read-only in AWS. The answer is stored in rollback_details["check"]:
      clean | found (with `remaining`) | unknown (nothing recorded) | error
    A failed rollback with nothing left is then completed as ROLLED_BACK.
    """
    import logging as _log_mod
    _log = _log_mod.getLogger(__name__)

    from core.models import CIPipeline, CloudAccount, Deployment, DeploymentStatus
    from deployment.errors import terraform_error_block
    from deployment.planner import (
        TerraformError, assume_role_environment, deployment_workspace, surviving_resources,
    )

    db = _get_sync_session()
    finish = False
    try:
        deployment = db.query(Deployment).filter(Deployment.id == deployment_id).first()
        if deployment is None or ((deployment.rollback_details or {}).get("check") or {}).get("id") != check_id:
            return
        account = db.query(CloudAccount).filter(CloudAccount.id == deployment.cloud_account_id).first()
        checked: list[str] = []
        remaining: list[str] = []
        try:
            if account is None:
                raise TerraformError("The connected AWS account no longer exists.")
            workspace = deployment_workspace(deployment.id)
            db.commit()  # no open transaction while AWS is queried
            env = assume_role_environment(account)
            for folder, label in (("terraform", ""), ("cicd", "cicd: ")):
                known, left = surviving_resources(workspace / folder, env)
                checked += [label + a for a in known]
                remaining += [label + a for a in left]
            result: dict[str, Any] = {
                "status": "found" if remaining else "clean" if checked else "unknown",
                "checked": len(checked), "remaining": remaining,
            }
        except Exception as exc:
            _log.exception("[ROLLBACK] check_failed | deployment_id=%s", deployment_id)
            db.rollback()
            result = {"status": "error",
                      "error": (terraform_error_block(str(exc)) or str(exc)).strip()[:2000]}

        # A rollback may have been started meanwhile: its details win.
        deployment = (db.query(Deployment).filter(Deployment.id == deployment_id)
                      .populate_existing().with_for_update().first())
        details = dict((deployment.rollback_details if deployment else None) or {})
        if deployment is None or (details.get("check") or {}).get("id") != check_id:
            db.rollback()
            return
        details["check"] = {"id": check_id, **result, "checked_at": datetime.utcnow().isoformat() + "Z"}
        if result["status"] == "clean" and deployment.status == DeploymentStatus.rollback_failed:
            finish = True
            details["job_id"] = check_id
            details["started_at"] = datetime.utcnow().isoformat() + "Z"
            details["destroyed"] = list(dict.fromkeys([*(details.get("destroyed") or []), *checked]))
            deployment.status = DeploymentStatus.rolling_back
            deployment.error_message = None
            deployment.updated_at = datetime.utcnow()
        deployment.rollback_details = details
        db.commit()
        _log.info("[ROLLBACK] checked | deployment_id=%s | result=%s | remaining=%d",
                  deployment_id, result["status"], len(remaining))
    finally:
        db.close()
    if finish:
        # Nothing is left to destroy: this only clears the state and records the result.
        task_rollback_deployment(deployment_id)


def _record_failure(deployment: Any, error: Any, stage: str,
                    env: Optional[dict] = None) -> None:
    """Store structured failure details (actual error + one-click fixes) and a
    plain-text error_message for older clients. Never raises."""
    from deployment.errors import classify_failure, summary_message
    try:
        failure = classify_failure(
            error,
            stage=stage,
            region=deployment.region or "",
            env=env,
            has_workspace=bool(deployment.terraform_workspace),
        )
    except Exception as exc:  # classification must never mask the original failure
        failure = {"stage": stage, "title": "Deployment failed",
                   "detail": str(error)[:4000], "suggestion": "", "resolutions": [],
                   "raw": f"(classification failed: {exc})"}
    deployment.failure_details = failure
    deployment.error_message = summary_message(failure)


def _terraform_user_message(exc: Any) -> str:
    """Convert a TerraformError to a user-facing message (no stack traces)."""
    kind = getattr(exc, "error_kind", "unknown")
    _kind_messages = {
        "missing_binary": (
            "Terraform CLI is not installed on the worker. "
            "Install Terraform and restart the worker."
        ),
        "init_failed": (
            "Terraform initialization failed. Review the Terraform "
            "configuration and ensure the AWS provider version is valid."
        ),
        "validate_failed": (
            "Terraform validation failed. The generated configuration "
            "has syntax or semantic errors. Re-run project analysis."
        ),
        "plan_failed": (
            "Terraform plan failed. Check the AWS permissions for the "
            "connected IAM role and review the plan error details."
        ),
        "apply_failed": (
            "Terraform apply failed. Some resources may have been partially created. "
            "Review the AWS console and check the worker logs before retrying."
        ),
        "show_failed": (
            "Terraform produced output but it could not be parsed. "
            "Check the worker logs for details."
        ),
        "assume_role_failed": (
            "AWS credential setup failed. Verify the IAM role ARN and "
            "trust policy for the connected account, then try again."
        ),
        "timeout": (
            "Terraform command timed out. The AWS account may be "
            "experiencing delays. Try again or increase the timeout."
        ),
        "workspace_error": str(exc),
    }
    _use_exc_directly = {"invalid_artifact", "fmt_failed", "terraform_artifact_missing_resources"}
    if kind in _use_exc_directly:
        user_msg = getattr(exc, "user_message", "") or str(exc)
        suggestion = getattr(exc, "suggestion", "")
        stage = getattr(exc, "stage", "")
        parts = [user_msg]
        if stage:
            parts.append(f"Stage: {stage}.")
        if suggestion:
            parts.append(suggestion)
        return " ".join(p.strip(" .") for p in parts if p) + "."
    return _kind_messages.get(kind, str(exc)[:12000])


_S3_HOSTING_NOTE = (
    "CloudFront is not available: AWS must verify this account before it can create CloudFront "
    "resources. This plan serves the site from S3 website hosting and the API from the load "
    "balancer, both over HTTP only (no HTTPS, no CDN). To get CloudFront, request access under "
    "Cloud Accounts > Production readiness."
)
_GATEWAY_HOSTING_NOTE = (
    "AWS does not allow this account to create CloudFront resources yet, and this frontend calls its "
    "backend at its own address. The site and its API are served together over HTTPS through Amazon API "
    "Gateway instead (no CDN; live connections such as chat use slower polling). To get CloudFront, "
    "request access under Cloud Accounts > Production readiness."
)


def _read_source_facts(project: Any, strategy: Any) -> tuple[Optional[Path], dict]:
    """(source folder, facts from it) for a plan that runs the app on a server.

    Reading it now also finds a missing repository before anything is created
    in AWS: the deployment builds from the same source later.
    """
    from deployment.adapter import _frontend_dir, _project_source_dir
    from deployment.planner import TerraformError
    from deployment.source_facts import read_source_facts

    targets = {c.target.value for c in strategy.components}
    if not targets & {"ecs_fargate", "ec2"}:
        return None, {}
    try:
        source_dir = _project_source_dir(str(project.file_path or project.github_url or ""))
    except Exception as exc:
        raise TerraformError(f"The project's source code could not be read: {exc}",
                             error_kind="workspace_error") from exc
    frontend_dir = None
    if "s3_cloudfront" in targets:
        try:
            frontend_dir = _frontend_dir(source_dir)
        except RuntimeError:
            pass  # reported by the site build
    return source_dir, read_source_facts(source_dir, frontend_dir)


def _choose_static_hosting(db: Session, account: Any, strategy: Any, artifacts: dict,
                           infra_profile: Optional[str]) -> dict:
    """Switch the plan to S3 website hosting when it needs CloudFront and AWS
    does not allow this account to create it. Returns the artifacts to use."""
    import logging
    from aws.readiness import ACTION_NEEDED, check_cloudfront_access
    from deployment.planner import assume_role_environment

    targets = {c.target.value for c in strategy.components}
    if not ("s3_cloudfront" in targets or (infra_profile == "scalable" and "ecs_fargate" in targets)):
        return artifacts
    if not artifacts.get("static_hosting"):
        env = assume_role_environment(account)
        try:
            access = check_cloudfront_access(env)
        except Exception as exc:  # inconclusive: plan CloudFront as before
            logging.getLogger(__name__).warning("[DEPLOYMENT] cloudfront_check_failed | %s", exc)
            return artifacts
        if account.readiness_result:  # keep the Cloud Accounts page in agreement
            account.readiness_result = {**account.readiness_result, "cloudfront": access}
        if access.get("state") == ACTION_NEEDED:
            artifacts = {**artifacts, "static_hosting": "s3_website"}
    if artifacts.get("static_hosting") == "s3_website":
        one_address = {"s3_cloudfront", "ecs_fargate"} <= targets and (artifacts.get("source_facts") or {}).get("api_paths")
        strategy.limitations.append(_GATEWAY_HOSTING_NOTE if one_address else _S3_HOSTING_NOTE)
    return artifacts


def task_plan_deployment(deployment_id: str) -> None:
    """Generate a Terraform workspace and run a read-only plan for user review.

    State machine:
        PLANNING → (workspace + terraform fmt/init/validate/plan) → PLAN_READY
                 → AWAITING_APPROVAL
        PLANNING → (any error) → FAILED

    IMPORTANT: terraform apply is NOT called here.
    The plan stops at AWAITING_APPROVAL and waits for an explicit user decision
    via POST /api/deployments/{id}/approve.
    """
    import logging as _logging
    from core.models import (
        CloudAccount, CloudAccountStatus, Deployment, DeploymentStatus, Project,
    )
    from deployment.planner import (
        TerraformError, assume_role_environment, build_terraform_generation_context,
        generate_terraform_artifacts, generate_workspace, reusable_terraform,
        run_terraform_plan,
    )

    _log = _logging.getLogger(__name__)
    db = _get_sync_session()
    try:
        deployment = db.query(Deployment).filter(Deployment.id == deployment_id).first()
        if not deployment or deployment.status != DeploymentStatus.planning:
            return

        project = db.query(Project).filter(Project.id == deployment.project_id).first()
        account = db.query(CloudAccount).filter(
            CloudAccount.id == deployment.cloud_account_id
        ).first()

        _log.info(
            "[DEPLOYMENT] deployment_planning_started | deployment_id=%s | "
            "user_id=%s | project_id=%s",
            deployment_id,
            deployment.user_id,
            deployment.project_id,
        )

        # ── Validation ────────────────────────────────────────────────────────
        if not project or not account:
            raise TerraformError(
                "Project or connected AWS account no longer exists.",
                error_kind="workspace_error",
            )
        if account.status != CloudAccountStatus.connected:
            raise TerraformError(
                "AWS account is not connected. Reconnect it and create a new plan.",
                error_kind="assume_role_failed",
            )
        if not account.discovery_result or not account.discovery_ran_at:
            raise TerraformError(
                "Run AWS Discovery for this account before creating a deployment plan.",
                error_kind="workspace_error",
            )
        artifacts = deployment.artifacts or project.deployment_plan or {}
        if not isinstance(artifacts, dict):
            raise TerraformError(
                "Project artifacts are not in a supported format.",
                error_kind="invalid_artifact",
            )

        # ── Derive and validate deployment strategy ───────────────────────────
        from deployment.strategy import select_strategy, assert_strategy_deployable
        static_analysis = project.detailed_analysis or {}
        strategy = select_strategy(
            deployment_id=str(deployment.id),
            project_id=str(deployment.project_id),
            static_analysis=static_analysis,
            analysis_result=project.analysis_result,
            deployment_plan=artifacts,
            infra_profile=project.infra_profile,
        )
        source_dir, source_facts = _read_source_facts(project, strategy)
        artifacts = {**artifacts, "source_facts": source_facts}
        # AWS refuses new CloudFront resources on unverified accounts. Find out
        # now: discovering it during apply leaves a half-created deployment.
        artifacts = _choose_static_hosting(db, account, strategy, artifacts, project.infra_profile)
        deployment.strategy_json = strategy.to_db_json()
        deployment.strategy_digest = strategy.strategy_digest
        db.commit()
        _log.info(
            "[DEPLOYMENT] strategy_selected | deployment_id=%s | primary_target=%s | "
            "components=%d | valid=%s | digest=%s",
            deployment_id,
            strategy.primary_target.value,
            len(strategy.components),
            strategy.is_valid,
            (strategy.strategy_digest or "")[:16],
        )

        # Block on unsupported targets before spending time on Terraform
        try:
            assert_strategy_deployable(strategy)
        except ValueError as strat_err:
            raise TerraformError(
                str(strat_err),
                error_kind="invalid_artifact",
            ) from strat_err
        # ── Generate workspace ────────────────────────────────────────────────
        # Use the region from the deployment record if set (allows override),
        # otherwise fall back to the cloud account's region.
        effective_region = deployment.region or account.region
        deployment.region = effective_region
        generation_context = build_terraform_generation_context(
            project=project,
            deployment=deployment,
            account=account,
            artifacts=artifacts,
        )
        # Reuse the Terraform generated during project analysis when it was
        # built for the same profile and requirements (it only needs this
        # deployment's name prefix and region, supplied in terraform.tfvars).
        # Otherwise generate it for this region and discovery snapshot.
        generated_terraform, reuse_reason = reusable_terraform(
            artifacts.get("terraform"), generation_context
        )
        if generated_terraform is not None:
            _log.info("[DEPLOYMENT] terraform_reused_from_analysis | deployment_id=%s", deployment_id)
        else:
            _log.info(
                "[DEPLOYMENT] terraform_regenerating | deployment_id=%s | reason=%s",
                deployment_id, reuse_reason,
            )
            generated_terraform = asyncio.run(
                generate_terraform_artifacts(generation_context)
            )
        artifacts = {**artifacts, "terraform": generated_terraform}
        deployment.artifacts = artifacts
        db.commit()

        workspace = generate_workspace(
            deployment_id=deployment.id,
            project_name=project.name,
            artifacts=artifacts,
            account_id=account.account_id,
            region=effective_region,
            discovery_ran_at=(account.discovery_ran_at.isoformat() + "Z"),
            discovery_result=account.discovery_result or {},
            required_components=generation_context.get("required_application_components") or [],
            name_prefix=generation_context["resource_name_prefix"],
        )
        deployment.terraform_workspace = str(workspace)
        deployment.artifact_dir = str(workspace)
        deployment.updated_at = datetime.utcnow()
        db.commit()

        # Server deployments: generate the Ansible project (inventory is
        # filled in after apply) and give Terraform the SSH key + worker IP.
        terraform_main = workspace / "terraform" / "main.tf"
        if terraform_main.exists() and 'variable "ssh_public_key"' in terraform_main.read_text(encoding="utf-8"):
            from deployment.ansible_engine import prepare_workspace
            from deployment.adapter import _project_source_dir
            source = str(project.file_path or project.github_url or "")
            ec2_health = next(
                (c.health_check.path for c in strategy.components
                 if c.target.value == "ec2" and c.health_check and c.health_check.path),
                "/",
            )
            server_vars = prepare_workspace(
                workspace,
                app_name=project.name,
                source=source,
                source_dir=source_dir or _project_source_dir(source),
                health_path=ec2_health or "/",
            )
            with (workspace / "terraform" / "terraform.tfvars").open("a", encoding="utf-8") as tfvars:
                for name, value in server_vars.items():
                    tfvars.write(f"{name} = {_json.dumps(value)}\n")

        # ── Obtain temporary AWS credentials (never logged, never returned) ───
        _log.info(
            "[DEPLOYMENT] terraform_init_started | deployment_id=%s", deployment_id
        )
        env = assume_role_environment(account)

        # ── Run the full planning pipeline (fmt → init → validate → plan) ────
        result = run_terraform_plan(workspace, env)

        # ── Persist plan results ──────────────────────────────────────────────
        deployment.plan_summary = result.summary
        deployment.terraform_plan = result.display
        deployment.plan_fingerprint = result.fingerprint
        deployment.plan_created_at = result.plan_created_at
        deployment.status = DeploymentStatus.plan_ready
        deployment.updated_at = datetime.utcnow()
        db.commit()

        _log.info(
            "[DEPLOYMENT] deployment_plan_ready | deployment_id=%s | "
            "create=%d | modify=%d | destroy=%d | replace=%d | fingerprint=%s",
            deployment_id,
            result.summary.get("create", 0),
            result.summary.get("modify", 0),
            result.summary.get("destroy", 0),
            result.summary.get("replace", 0),
            result.fingerprint[:16],
        )

        # ── Transition to AWAITING_APPROVAL ───────────────────────────────────
        deployment.status = DeploymentStatus.awaiting_approval
        deployment.infra_status = None
        deployment.app_deploy_status = None
        deployment.verification_status = None
        deployment.error_message = None
        deployment.failure_details = None
        deployment.updated_at = datetime.utcnow()
        db.commit()

        _log.info(
            "[DEPLOYMENT] deployment_approval_requested | deployment_id=%s | "
            "user_id=%s | project_id=%s",
            deployment_id,
            deployment.user_id,
            deployment.project_id,
        )

    except TerraformError as exc:
        _log.error(
            "[DEPLOYMENT] deployment_failed | deployment_id=%s | "
            "error_kind=%s | message=%.500s",
            deployment_id,
            getattr(exc, "error_kind", "unknown"),
            str(exc),
        )
        try:
            db.rollback()
            deployment = db.query(Deployment).filter(Deployment.id == deployment_id).first()
            if deployment:
                deployment.status = DeploymentStatus.failed
                # Build a user-friendly message keyed on error_kind.
                # For invalid_artifact, fmt_failed, and terraform_artifact_missing_resources
                # the TerraformError carries specific diagnostics — surface them directly.
                kind = getattr(exc, "error_kind", "unknown")
                # A retry must not reuse analysis-time Terraform that just
                # failed: the next plan regenerates it for this deployment.
                reused = (deployment.artifacts or {}).get("terraform") or {}
                if (isinstance(reused, dict) and reused.get("reused_from_analysis")
                        and kind in {"fmt_failed", "init_failed", "validate_failed", "plan_failed"}):
                    deployment.artifacts = {
                        **(deployment.artifacts or {}),
                        "terraform": {**reused, "reuse_failed": True},
                    }
                _kind_messages = {
                    "missing_binary": (
                        "Terraform CLI is not installed on the worker. "
                        "Install Terraform and restart the worker."
                    ),
                    "init_failed": (
                        "Terraform initialization failed. Review the Terraform "
                        "configuration and ensure the AWS provider version is valid."
                    ),
                    "validate_failed": (
                        "Terraform validation failed. The generated configuration "
                        "has syntax or semantic errors. Create a new plan to regenerate it."
                    ),
                    "plan_failed": (
                        "Terraform plan failed. Check the AWS permissions for the "
                        "connected IAM role and review the plan error details."
                    ),
                    "show_failed": (
                        "Terraform produced a plan but it could not be parsed. "
                        "Check the worker logs for details."
                    ),
                    "assume_role_failed": (
                        "AWS credential setup failed. Verify the IAM role ARN and "
                        "trust policy for the connected account, then try again."
                    ),
                    "timeout": (
                        "Terraform command timed out. The AWS account may be "
                        "experiencing delays. Try again or increase the timeout."
                    ),
                }
                # These error kinds carry precise per-instance diagnostics —
                # use the exception message directly rather than a generic fallback.
                _use_exc_message_directly = {
                    "invalid_artifact",
                    "fmt_failed",
                    "terraform_artifact_missing_resources",
                }
                if kind in _use_exc_message_directly:
                    # Build a rich message that includes user_message and suggestion
                    # when those fields are populated (new TerraformError fields).
                    user_msg = getattr(exc, "user_message", "") or str(exc)
                    suggestion = getattr(exc, "suggestion", "")
                    stage = getattr(exc, "stage", "")
                    parts = [user_msg]
                    if stage:
                        parts.append(f"Stage: {stage}.")
                    if suggestion:
                        parts.append(suggestion)
                    user_message = " ".join(p.strip(" .") for p in parts if p) + "."
                else:
                    user_message = _kind_messages.get(kind, str(exc)[:12000])
                    # Terraform CLI failures: show what Terraform actually said.
                    if kind in {"init_failed", "validate_failed", "plan_failed"} and str(exc).strip():
                        user_message += " Terraform output: " + str(exc).strip()[-4000:]
                deployment.error_message = user_message
                stage = ("artifact_generation"
                         if kind in {"llm_unavailable", "invalid_artifact",
                                     "terraform_artifact_missing_resources"}
                         else "planning")
                _record_failure(deployment, exc, stage)
                deployment.updated_at = datetime.utcnow()
                db.commit()
        except Exception:
            try:
                db.rollback()
            except Exception:
                pass

    except Exception as exc:
        _log.exception(
            "[DEPLOYMENT] deployment_failed_unexpected | deployment_id=%s", deployment_id
        )
        try:
            db.rollback()
            deployment = db.query(Deployment).filter(Deployment.id == deployment_id).first()
            if deployment:
                deployment.status = DeploymentStatus.failed
                _record_failure(deployment, exc, "planning")
                deployment.updated_at = datetime.utcnow()
                db.commit()
        except Exception:
            try:
                db.rollback()
            except Exception:
                pass
    finally:
        db.close()


def task_replan_deployment(deployment_id: str) -> None:
    """Re-run `terraform plan` on an existing workspace (no LLM regeneration).

    Used after a one-click resolution patched the workspace (for example a
    newer RDS engine version) or to continue after a failed apply. Resources
    already created stay in the workspace's Terraform state, so the new plan
    only contains what is still missing or changed.

        PLANNING → AWAITING_APPROVAL   (or FAILED with failure_details)
    """
    import logging as _log_mod
    _log = _log_mod.getLogger(__name__)

    from core.models import CloudAccount, Deployment, DeploymentStatus
    from deployment.planner import (
        TerraformError, assume_role_environment, deployment_workspace, run_terraform_plan,
    )

    db = _get_sync_session()
    try:
        deployment = (
            db.query(Deployment)
            .filter(Deployment.id == deployment_id)
            .with_for_update(skip_locked=True)
            .first()
        )
        if deployment is None or deployment.status != DeploymentStatus.planning:
            return
        env = None
        try:
            account = db.query(CloudAccount).filter(
                CloudAccount.id == deployment.cloud_account_id
            ).first()
            if account is None:
                raise TerraformError("Connected AWS account no longer exists.",
                                     error_kind="workspace_error")
            workspace = deployment_workspace(deployment.id)
            if not (workspace / "terraform").exists():
                raise TerraformError("The deployment workspace no longer exists. Generate a new plan.",
                                     error_kind="workspace_error")
            env = assume_role_environment(account)
            result = run_terraform_plan(workspace, env)
            deployment.plan_summary = result.summary
            deployment.terraform_plan = result.display
            deployment.plan_fingerprint = result.fingerprint
            deployment.plan_created_at = result.plan_created_at
            deployment.approved_by = None
            deployment.approved_at = None
            deployment.status = DeploymentStatus.awaiting_approval
            deployment.infra_status = None
            deployment.app_deploy_status = None
            deployment.verification_status = None
            deployment.error_message = None
            deployment.failure_details = None
            deployment.updated_at = datetime.utcnow()
            db.commit()
            _log.info("[DEPLOYMENT] replan_ready | deployment_id=%s", deployment_id)
        except Exception as exc:
            _log.exception("[DEPLOYMENT] replan_failed | deployment_id=%s", deployment_id)
            db.rollback()
            deployment = db.query(Deployment).filter(Deployment.id == deployment_id).first()
            if deployment:
                deployment.status = DeploymentStatus.failed
                _record_failure(deployment, exc, "planning", env)
                deployment.updated_at = datetime.utcnow()
                db.commit()
    finally:
        db.close()


# ── Ansible runs ──────────────────────────────────────────────────────────────

def create_ansible_run(deployment_id: str, playbook: str, *, org_id: Any = None,
                       user_id: Any = None, trigger: str = "manual") -> str:
    """Insert a queued AnsibleRun row and return its id."""
    from core.models import AnsibleRun

    db = _get_sync_session()
    try:
        run = AnsibleRun(deployment_id=deployment_id, org_id=org_id, playbook=playbook,
                         status="queued", triggered_by=user_id, trigger=trigger)
        db.add(run)
        db.commit()
        return str(run.id)
    finally:
        db.close()


def execute_ansible_run(run_id: str) -> int:
    """Run one AnsibleRun to completion, streaming its output into the row so
    the Ansible page can show it live. Returns the playbook exit code."""
    import time as _time
    from core.models import AnsibleRun
    from deployment.ansible_engine import AnsibleError, parse_recap, run_playbook
    from deployment.planner import deployment_workspace

    db = _get_sync_session()
    try:
        run = db.query(AnsibleRun).filter(AnsibleRun.id == run_id).one()
        run.status = "running"
        run.started_at = datetime.utcnow()
        run.log = ""
        db.commit()

        buffer: list[str] = []
        flushed = {"at": _time.monotonic()}

        def on_output(line: str) -> None:
            buffer.append(line)
            if _time.monotonic() - flushed["at"] >= 2:
                run.log = "".join(buffer)[-200_000:]
                db.commit()
                flushed["at"] = _time.monotonic()

        try:
            code, output = run_playbook(deployment_workspace(run.deployment_id), run.playbook, on_output)
        except AnsibleError as exc:
            code, output = -1, "".join(buffer) + f"\n[InfraGenie] {exc}\n"
        run.log = output[-200_000:]
        run.return_code = code
        run.recap = parse_recap(output)
        run.status = "succeeded" if code == 0 else "failed"
        run.finished_at = datetime.utcnow()
        db.commit()
        return code
    finally:
        db.close()


def task_run_ansible(run_id: str) -> None:
    """RQ entry point for playbooks started from the Ansible page."""
    execute_ansible_run(run_id)
