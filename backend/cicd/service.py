"""CI/CD pipeline lifecycle (RQ jobs + helpers used by cicd_routes).

  queue_generation(deployment_id)   after the first successful deploy (tasks.py)
  task_generate_cicd                 fresh clone -> facts (what was deployed, tests,
                                     existing CI) -> LLM steps for targets without a
                                     template -> workflow + Terraform preview
  task_setup_cicd                    after the user confirms: apply the GitHub OIDC
                                     role Terraform in their AWS account, then open
                                     (or update) the pull request in their repository
  refresh_pr / list_runs             PR state and GitHub Actions runs for the UI

Nothing here changes the user's AWS account or repository without the
explicit setup request.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import time
import uuid as _uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from cicd import pipeline as cp
from cicd.github_client import GitHubClient, GitHubError, parse_repo

logger = logging.getLogger(__name__)

_SENSITIVE = ("password", "secret", "token", "key", "credential", "private", "cert", "pem", "dsn",
              "connection_string", "uri", "url_with")
_RUN_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_RUN_CACHE_LOCK = threading.Lock()
RUN_CACHE_SECONDS = 30
PR_REFRESH_SECONDS = 60


# ── Shared helpers ────────────────────────────────────────────────────────────

def _now() -> datetime:
    return datetime.utcnow()


def add_event(pipe: Any, kind: str, message: str, **extra: Any) -> None:
    events = list(pipe.events or [])
    events.append({"at": _now().isoformat() + "Z", "kind": kind, "message": message, **extra})
    pipe.events = events[-50:]


def derive_status(pipe: Any) -> str:
    if pipe.pr_state == "merged":
        return "active"
    if pipe.pr_state == "open":
        return "pr_open"
    if pipe.role_status == "ready":
        return "role_ready"
    return "generated" if pipe.workflow_yaml else "generating"


def role_is_stale(pipe: Any) -> bool:
    """The role trusts another repo/branch than the pipeline now targets."""
    if pipe.role_status != "ready" or not pipe.repo_full_name or not pipe.branch:
        return False
    return pipe.role_subject != cp.oidc_subject(pipe.repo_full_name, pipe.branch)


def github_token(db: Any, user_id: Any) -> Optional[str]:
    """The user's decrypted GitHub token (sync session), or None."""
    from core.models import GitHubConnection
    from core import secret_box

    if not user_id:
        return None
    conn = db.query(GitHubConnection).filter(GitHubConnection.user_id == user_id).first()
    if conn is None:
        return None
    try:
        return secret_box.decrypt(conn.token_encrypted)
    except ValueError:
        return None


def render(pipe: Any) -> None:
    """Re-render the workflow (and the Terraform preview) from stored facts."""
    facts = pipe.facts or {}
    text, extra, warnings = cp.render_workflow(
        facts, repo=pipe.repo_full_name, branch=pipe.branch or "main",
        role_arn=pipe.role_arn if pipe.role_status == "ready" and not role_is_stale(pipe) else None,
    )
    pipe.workflow_yaml = text
    pipe.extra_files = extra
    pipe.warnings = warnings
    if pipe.repo_full_name and (pipe.role_status != "ready" or role_is_stale(pipe)):
        manage = (pipe.role_details or {}).get("manages_provider", True)
        pipe.role_terraform = cp.render_role_terraform(
            facts, repo=pipe.repo_full_name, branch=pipe.branch or "main", manage_provider=manage)


def queue_generation(deployment_id: Any, repo: Optional[str] = None, branch: Optional[str] = None,
                     user_id: Optional[str] = None) -> None:
    from jobs.tasks import get_queue
    get_queue().enqueue(task_generate_cicd, str(deployment_id), repo, branch,
                        str(user_id) if user_id else None, job_timeout=1200)


def queue_setup(pipeline_id: Any, user_id: Any, create_role: bool, open_pr: bool) -> None:
    from jobs.tasks import get_queue
    get_queue().enqueue(task_setup_cicd, str(pipeline_id), str(user_id), create_role, open_pr,
                        job_timeout=1800)


# ── Facts ─────────────────────────────────────────────────────────────────────

def _scalar_outputs(outputs: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in (outputs or {}).items()
            if isinstance(v, (str, int, float)) and v != "<sensitive>"
            and not any(s in k.lower() for s in _SENSITIVE)}


def _components(deployment: Any) -> list[dict[str, Any]]:
    strategy = deployment.strategy_json or {}
    comps = [c for c in strategy.get("components") or [] if isinstance(c, dict)]
    if not comps and strategy.get("primary_target"):
        comps = [{"name": "app", "target": strategy["primary_target"]}]
    return comps


def _facts_from_outputs(deployment: Any, source_dir: Path, workspace: Path) -> list[dict[str, Any]]:
    """Rebuild the `ci` facts for deployments made before the adapter recorded
    them, the same way the adapter would choose the Dockerfile / site folder."""
    from deployment.adapter import _ansible_settings, _frontend_dir, _select_dockerfile, _API_URL_ENV_NAMES

    outputs = deployment.deployment_outputs or {}
    region = deployment.region or "us-east-1"
    apps = list((deployment.artifacts or {}).get("discovered_apps") or [])
    targets: list[dict[str, Any]] = []
    for comp in _components(deployment):
        kind = str(comp.get("target") or "")
        name = comp.get("name") or kind
        if kind == "ecs_fargate":
            cluster = outputs.get("ecs_cluster_name") or outputs.get("cluster_name")
            service = outputs.get("ecs_service_name") or outputs.get("service_name")
            repo_url = outputs.get("ecr_repository_url") or outputs.get("repository_url")
            if not (cluster and service and repo_url):
                continue
            fact = {"kind": kind, "component": name, "cluster": cluster, "service": service,
                    "repository_url": repo_url, "region": region}
            try:
                dockerfile, context = _select_dockerfile(source_dir, apps, workspace)
                try:
                    fact["dockerfile"] = dockerfile.relative_to(source_dir).as_posix()
                    fact["context"] = context.relative_to(source_dir).as_posix() or "."
                except ValueError:
                    fact["dockerfile"] = None
                    fact["dockerfile_content"] = dockerfile.read_text(encoding="utf-8")
                    fact["context"] = "."
            except Exception as exc:
                fact["error"] = str(exc)
                continue
            targets.append(fact)
        elif kind == "s3_cloudfront":
            bucket = outputs.get("s3_bucket_name") or outputs.get("bucket_name")
            if not bucket:
                continue
            try:
                app_dir = _frontend_dir(source_dir).relative_to(source_dir).as_posix() or "."
            except Exception:
                app_dir = "."
            api_url = outputs.get("api_url")
            targets.append({
                "kind": kind, "component": name, "bucket": bucket, "region": region,
                "distribution_id": outputs.get("cloudfront_distribution_id") or outputs.get("distribution_id"),
                "app_dir": app_dir,
                "build_env": {n: str(api_url) for n in _API_URL_ENV_NAMES} if api_url else {},
            })
        elif kind == "ec2" and outputs.get("instance_id") and (workspace / "ansible").exists():
            targets.append({"kind": kind, "component": name, "instance_id": outputs["instance_id"],
                            "region": region, "settings": _ansible_settings(workspace)})
    return targets


def _extra_targets(deployment: Any, targets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Release targets with no template: from the strategy and from Terraform outputs."""
    outputs = deployment.deployment_outputs or {}
    covered = {t["kind"] for t in targets}
    region = deployment.region or "us-east-1"
    extra: list[dict[str, Any]] = []
    for comp in _components(deployment):
        kind = str(comp.get("target") or "")
        if not kind or kind in cp.TEMPLATE_KINDS or kind in cp.NO_RELEASE_KINDS or kind == "unsupported":
            continue
        extra.append({"kind": kind, "component": comp.get("name") or kind, "region": region})
    keys = {k.lower() for k in outputs}
    kinds = {e["kind"] for e in extra} | covered
    if "lambda" not in kinds and any(k.startswith("lambda_function") or k == "function_name" for k in keys):
        extra.append({"kind": "lambda", "component": "function", "region": region})
    if "eks" not in kinds and any(k in keys for k in ("eks_cluster_name", "eks_cluster_endpoint")):
        extra.append({"kind": "eks", "component": "cluster", "region": region})
    for e in extra:
        e["outputs"] = _scalar_outputs(outputs)
    return extra


def _layout(root: Path, limit: int = 60) -> list[str]:
    entries: list[str] = []
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if len(rel.parts) > 2 or any(p in cp.SKIP_DIRS or p.startswith(".") for p in rel.parts):
            continue
        entries.append(rel.as_posix() + ("/" if path.is_dir() else ""))
        if len(entries) >= limit:
            break
    return entries


async def _llm_steps(target: dict[str, Any], layout: list[str]) -> list[dict[str, Any]]:
    from core.llm import chat

    system = ("You write GitHub Actions workflow steps that release an application to AWS. "
              "Return ONLY a YAML list of steps, no prose.")
    user = (
        f"Write the steps that deploy the `{target['component']}` component ({target['kind']}) of this "
        f"repository to AWS region {target['region']}.\n\n"
        "These steps already ran before yours: actions/checkout at $RELEASE_SHA, and "
        "aws-actions/configure-aws-credentials with an OIDC role (the AWS CLI is ready to use). "
        "Use $RELEASE_SHA for image tags or versions.\n\n"
        f"Terraform outputs of the running deployment:\n{json.dumps(target.get('outputs') or {}, indent=2)}\n\n"
        f"Repository layout:\n" + "\n".join(layout) + "\n\n"
        "Rules: use the AWS CLI or official actions/* and aws-actions/* actions only; no secrets, "
        "no access keys, no checkout or credentials steps; at most 10 steps; use the real names from "
        "the outputs above, never placeholders."
    )
    raw = await chat([{"role": "system", "content": system}, {"role": "user", "content": user}],
                     temperature=0.1, max_tokens=1500)
    return cp.validate_llm_steps(raw)


def _llm_enabled(db: Any, owner_id: Any) -> bool:
    from core.models import AgentConfig
    cfg = db.query(AgentConfig).filter(AgentConfig.user_id == owner_id,
                                       AgentConfig.agent_id == "cicd").first()
    return cfg is None or cfg.enabled is not False


def _repo_workflows(client: GitHubClient, repo: str, branch: str) -> Optional[list[dict[str, Any]]]:
    """Workflows of `repo` read through the API (when it is not the analysed source)."""
    try:
        listing = client._request("GET", f"/repos/{repo}/contents/.github/workflows",
                                  params={"ref": branch}, ok_404=True)
    except GitHubError:
        return None
    if not isinstance(listing, list):
        return []
    files = []
    for item in listing[:20]:
        name = str(item.get("name") or "")
        if name.endswith((".yml", ".yaml")):
            got = client.file(repo, f".github/workflows/{name}", ref=branch)
            if got:
                files.append((name, got["content"]))
    return cp.detect_workflows_from(files)


# ── Generation job ────────────────────────────────────────────────────────────

def task_generate_cicd(deployment_id: str, repo: Optional[str] = None, branch: Optional[str] = None,
                       user_id: Optional[str] = None) -> None:
    from core.models import CIPipeline, CloudAccount, Deployment, DeploymentStatus, Project
    from deployment.adapter import _project_source_dir
    from deployment.planner import deployment_workspace
    from jobs.tasks import _get_sync_session, _record_agent_run

    db = _get_sync_session()
    pipe = None
    try:
        deployment = db.query(Deployment).filter(Deployment.id == _uuid.UUID(deployment_id)).first()
        if deployment is None or deployment.status != DeploymentStatus.deployed:
            logger.info("[CICD] generate_skipped | deployment_id=%s", deployment_id)
            return
        project = db.query(Project).filter(Project.id == deployment.project_id).first()
        account = db.query(CloudAccount).filter(CloudAccount.id == deployment.cloud_account_id).first()
        pipe = db.query(CIPipeline).filter(CIPipeline.deployment_id == deployment.id).first()
        if pipe is None:
            pipe = CIPipeline(project_id=project.id, deployment_id=deployment.id,
                              cloud_account_id=deployment.cloud_account_id, org_id=deployment.org_id,
                              user_id=deployment.user_id or project.owner_id, events=[])
            db.add(pipe)
        pipe.status = "generating"
        pipe.error = None
        db.commit()

        actor = _uuid.UUID(user_id) if user_id else (pipe.user_id or project.owner_id)
        token = github_token(db, actor)
        client = GitHubClient(token)
        warnings: list[dict[str, str]] = []

        repo = parse_repo(repo) or pipe.repo_full_name or parse_repo(project.github_url)
        repo_info: dict[str, Any] = {}
        if repo:
            try:
                repo_info = client.repo(repo)
                repo = repo_info["full_name"]
            except GitHubError as exc:
                warnings.append({"level": "warning", "message": str(exc)})
        branch = (branch or "").strip() or pipe.branch or repo_info.get("default_branch") or "main"

        # Fresh copy of the source the deployment was built from.
        source = str(project.file_path or project.github_url or "")
        source_dir = _project_source_dir(source)
        workspace = deployment_workspace(deployment.id)

        targets = [dict(t) for t in (deployment.artifacts or {}).get("ci_build") or []]
        if not targets:
            targets = _facts_from_outputs(deployment, source_dir, workspace)
        extra = _extra_targets(deployment, targets)

        llm_used = False
        if extra:
            if _llm_enabled(db, project.owner_id):
                layout = _layout(source_dir)
                for target in extra:
                    try:
                        target["steps"] = asyncio.run(_llm_steps(target, layout))
                        llm_used = True
                    except Exception as exc:
                        target["steps"] = None
                        target["error"] = f"the LLM could not write valid steps ({str(exc)[:200]})."
            else:
                for target in extra:
                    target["steps"] = None
                    target["error"] = "the CI/CD agent is disabled on the Agents page."

        dirs = [t.get("context") for t in targets if t["kind"] == "ecs_fargate"]
        dirs += [t.get("app_dir") for t in targets if t["kind"] == "s3_cloudfront"]
        dirs += [(t.get("settings") or {}).get("app_workdir") or "." for t in targets if t["kind"] == "ec2"]
        tests = cp.detect_tests(source_dir, [d for d in dirs if d])

        same_repo = repo and repo.lower() == (parse_repo(project.github_url) or "").lower()
        workflows = None if same_repo or not repo else _repo_workflows(client, repo, branch)
        if workflows is None:
            workflows = cp.detect_workflows(source_dir)
        static = project.detailed_analysis or {}
        systems = list(((static.get("ci_cd") or {}).get("systems")) or [])

        account_id = account.account_id if account else ""
        pipe.facts = {
            "version": cp.FACTS_VERSION,
            "project_name": project.name,
            "deployment_id": str(deployment.id),
            "account_id": account_id,
            "region": deployment.region or (account.region if account else "us-east-1"),
            "targets": targets,
            "extra_targets": extra,
            "tests": tests,
            "existing_ci": {"workflows": workflows, "systems": systems},
            "workflow_file": cp.choose_workflow_file(workflows),
            "repo_private": repo_info.get("private"),
            "repo_can_push": repo_info.get("can_push"),
            "source_type": project.source_type,
            "generation_warnings": warnings,
        }
        pipe.repo_full_name = repo
        pipe.branch = branch
        pipe.workflow_path = f".github/workflows/{pipe.facts['workflow_file']}"
        render(pipe)
        pipe.warnings = warnings + list(pipe.warnings or [])
        pipe.status = derive_status(pipe)
        add_event(pipe, "generated",
                  f"Workflow generated for {len(cp.deploy_targets(pipe.facts))} component(s)"
                  + (" (LLM filled targets without a template)" if llm_used else ""))
        db.commit()
        _record_agent_run(db, project.owner_id, "CI/CD Agent", "success")
        logger.info("[CICD] generated | deployment_id=%s | targets=%d", deployment_id, len(targets))
    except Exception as exc:
        logger.exception("[CICD] generate_failed | deployment_id=%s", deployment_id)
        try:
            db.rollback()
            if pipe is not None:
                pipe = db.merge(pipe)
                pipe.status = "failed"
                pipe.error = f"Could not generate the CI/CD workflow: {str(exc)[:1500]}"
                add_event(pipe, "error", pipe.error)
                db.commit()
        except Exception:
            db.rollback()
    finally:
        db.close()


# ── Setup job (user confirmed) ────────────────────────────────────────────────

def _state_has_provider(folder: Path) -> bool:
    state = folder / "terraform.tfstate"
    try:
        return "aws_iam_openid_connect_provider" in state.read_text(encoding="utf-8")
    except OSError:
        return False


def _attach_ssm_profile(session: Any, target: dict[str, Any], profile: str) -> dict[str, Any]:
    from botocore.exceptions import ClientError

    ec2 = session.client("ec2", region_name=target.get("region"))
    instance = target["instance_id"]
    current = ec2.describe_iam_instance_profile_associations(
        Filters=[{"Name": "instance-id", "Values": [instance]}]).get("IamInstanceProfileAssociations") or []
    active = [a for a in current if a.get("State") in ("associating", "associated")]
    if active:
        arn = (active[0].get("IamInstanceProfile") or {}).get("Arn", "")
        if arn.endswith("/" + profile):
            return {"instance_id": instance, "status": "attached"}
        return {"instance_id": instance, "status": "other_profile", "profile": arn,
                "message": f"Instance {instance} already has the instance profile {arn}. Attach the "
                           "AmazonSSMManagedInstanceCore policy to its role so deploys can reach it."}
    for attempt in range(10):
        try:
            ec2.associate_iam_instance_profile(IamInstanceProfile={"Name": profile}, InstanceId=instance)
            return {"instance_id": instance, "status": "attached"}
        except ClientError as exc:  # a new profile takes a few seconds to propagate
            if "Invalid IAM Instance Profile" in str(exc) and attempt < 9:
                time.sleep(6)
                continue
            raise
    return {"instance_id": instance, "status": "failed"}


def _apply_role(pipe: Any, deployment: Any, account: Any) -> None:
    import boto3
    from deployment.planner import (
        _terraform_command, _with_plugin_cache, assume_role_environment, deployment_workspace,
    )

    if not pipe.repo_full_name or not pipe.branch:
        raise RuntimeError("Set the GitHub repository and branch first: the role trusts only that repository.")
    if account is None:
        raise RuntimeError("The AWS account of this deployment is no longer connected.")
    facts = pipe.facts or {}
    env = assume_role_environment(account)
    session = boto3.Session(aws_access_key_id=env["AWS_ACCESS_KEY_ID"],
                            aws_secret_access_key=env["AWS_SECRET_ACCESS_KEY"],
                            aws_session_token=env.get("AWS_SESSION_TOKEN") or None,
                            region_name=facts.get("region") or account.region)
    folder = deployment_workspace(deployment.id) / "cicd"
    folder.mkdir(parents=True, exist_ok=True)

    details = dict(pipe.role_details or {})
    if _state_has_provider(folder):
        manage = True
    else:
        providers = session.client("iam").list_open_id_connect_providers().get("OpenIDConnectProviderList") or []
        manage = not any(p.get("Arn", "").endswith("/" + cp.GITHUB_OIDC_HOST) for p in providers)

    terraform = cp.render_role_terraform(facts, repo=pipe.repo_full_name, branch=pipe.branch,
                                         manage_provider=manage)
    (folder / "main.tf").write_text(terraform, encoding="utf-8")
    tf_env = _with_plugin_cache(env)
    _terraform_command(["init", "-input=false", "-no-color"], folder, tf_env, 900)
    _terraform_command(["apply", "-input=false", "-no-color", "-auto-approve"], folder, tf_env, 900)
    outputs = json.loads(_terraform_command(["output", "-json"], folder, tf_env, 120) or "{}")

    _, summary = cp.role_permissions(facts)
    details.update({"manages_provider": manage, "permissions": summary,
                    "applied_at": _now().isoformat() + "Z", "role_name": cp.role_names(facts)["deploy"]})
    profile = (outputs.get("ssm_instance_profile_name") or {}).get("value")
    if profile:
        details["ssm"] = [_attach_ssm_profile(session, t, profile)
                          for t in cp.deploy_targets(facts) if t.get("kind") == "ec2"]
    pipe.role_arn = (outputs.get("role_arn") or {}).get("value")
    pipe.role_status = "ready"
    pipe.role_subject = cp.oidc_subject(pipe.repo_full_name, pipe.branch)
    pipe.role_terraform = terraform
    pipe.role_details = details


def destroy_role(pipe: Any, deployment: Any, env: dict[str, str]) -> tuple[list[str], list[str]]:
    """Remove the AWS role CI/CD setup created. Returns (destroyed, notes).

    The GitHub OIDC provider is account-wide: when another role still trusts it,
    it is dropped from this state and left in AWS instead of being destroyed.
    """
    import boto3
    from deployment.planner import (
        _terraform_command, _with_plugin_cache, deployment_workspace, destroy_infrastructure,
    )

    folder = deployment_workspace(deployment.id) / "cicd"
    notes: list[str] = []
    if _state_has_provider(folder):
        tf_env = _with_plugin_cache(env)
        _terraform_command(["init", "-input=false", "-no-color"], folder, tf_env, 900)
        state = _terraform_command(["state", "list"], folder, tf_env, 120).split()
        own = {cp.role_names(pipe.facts or {})["deploy"], (pipe.role_details or {}).get("role_name")}
        iam = boto3.Session(aws_access_key_id=env["AWS_ACCESS_KEY_ID"],
                            aws_secret_access_key=env["AWS_SECRET_ACCESS_KEY"],
                            aws_session_token=env.get("AWS_SESSION_TOKEN") or None).client("iam")
        shared = any(
            role["RoleName"] not in own
            and cp.GITHUB_OIDC_HOST in json.dumps(role.get("AssumeRolePolicyDocument") or {})
            for page in iam.get_paginator("list_roles").paginate() for role in page["Roles"]
        )
        providers = [a for a in state if a.startswith("aws_iam_openid_connect_provider.")]
        if shared and providers:
            _terraform_command(["state", "rm", *providers], folder, tf_env, 120)
            notes.append("Kept the GitHub OIDC provider in AWS because other roles in the account use it.")
    destroyed = destroy_infrastructure(folder, env)

    pipe.role_status = "not_created"
    pipe.role_arn = None
    pipe.role_subject = None
    pipe.status = derive_status(pipe)
    if destroyed:
        add_event(pipe, "role_removed", "Deployment rolled back: the AWS role was removed")
    if pipe.pr_number and pipe.pr_state != "closed":
        notes.append(
            f"The GitHub Actions workflow in {pipe.repo_full_name} was not changed. "
            + ("Delete it from the repository, or its runs will fail." if pipe.pr_state == "merged"
               else f"Close pull request #{pipe.pr_number} if you no longer need it."))
    return destroyed, notes


def _open_pr(pipe: Any, token: Optional[str]) -> None:
    if not token:
        raise RuntimeError("Connect GitHub first: Infra Genie needs a token to open the pull request.")
    if not pipe.repo_full_name:
        raise RuntimeError("Set the GitHub repository first.")
    client = GitHubClient(token)
    repo = pipe.repo_full_name
    info = client.repo(repo)
    if not info["can_push"]:
        raise RuntimeError(f"Your GitHub account cannot push to {repo}. Ask a maintainer, or download "
                           "the workflow and open the pull request yourself.")
    base = pipe.branch or info["default_branch"]
    base_sha = client.branch_sha(repo, base)
    if not base_sha:
        raise RuntimeError(f"Branch {base} does not exist in {repo}.")
    existing = client.file(repo, pipe.workflow_path, ref=base)
    if existing and cp.MARKER not in existing["content"]:
        raise RuntimeError(f"{pipe.workflow_path} already exists in {repo} and was not written by "
                           "Infra Genie. Regenerate the workflow to pick another file name.")

    head = pipe.pr_branch if pipe.pr_branch and pipe.pr_state != "merged" else None
    head = head or f"infragenie/cicd-{str(pipe.deployment_id)[:8]}-{int(time.time()) % 100000}"
    if not client.branch_sha(repo, head):
        client.create_branch(repo, head, base_sha)
    files = {pipe.workflow_path: pipe.workflow_yaml, **(pipe.extra_files or {})}
    for path, content in files.items():
        client.put_file(repo, path, content, branch=head,
                        message=f"Add InfraGenie continuous deployment ({path})")
    pr = client.find_open_pr(repo, head)
    if pr is None:
        pr = client.create_pr(
            repo, head=head, base=base,
            title=f"Add continuous deployment to AWS ({pipe.facts.get('project_name')})",
            body=cp.pull_request_body(pipe.facts or {}, repo=repo, branch=base,
                                      workflow_path=pipe.workflow_path, role_arn=pipe.role_arn,
                                      warnings=pipe.warnings or []),
        )
    pipe.pr_number = pr["number"]
    pipe.pr_url = pr["url"]
    pipe.pr_state = pr["state"]
    pipe.pr_branch = head
    pipe.pr_checked_at = _now()


def task_setup_cicd(pipeline_id: str, user_id: str, create_role: bool, open_pr: bool) -> None:
    from core.models import CIPipeline, CloudAccount, Deployment
    from jobs.tasks import _get_sync_session

    db = _get_sync_session()
    try:
        pipe = db.query(CIPipeline).filter(CIPipeline.id == _uuid.UUID(pipeline_id)).first()
        if pipe is None:
            return
        deployment = db.query(Deployment).filter(Deployment.id == pipe.deployment_id).first()
        account = db.query(CloudAccount).filter(CloudAccount.id == deployment.cloud_account_id).first()
        token = github_token(db, _uuid.UUID(user_id))
        pipe.status = "setting_up"
        pipe.error = None
        db.commit()

        step = "role"
        try:
            if create_role:
                add_event(pipe, "role", "Creating the GitHub OIDC role in AWS")
                db.commit()
                _apply_role(pipe, deployment, account)
                add_event(pipe, "role_ready", f"Role ready: {pipe.role_arn}")
                for item in (pipe.role_details or {}).get("ssm") or []:
                    if item.get("message"):
                        add_event(pipe, "warning", item["message"])
                db.commit()
            render(pipe)
            if open_pr:
                step = "pr"
                add_event(pipe, "pr", f"Opening the pull request in {pipe.repo_full_name}")
                db.commit()
                _open_pr(pipe, token)
                add_event(pipe, "pr_open", f"Pull request #{pipe.pr_number} is open", url=pipe.pr_url)
        except Exception as exc:
            what = "create the AWS role" if step == "role" else "open the pull request"
            message = str(exc).strip()[-3000:]
            pipe.error = f"Could not {what}: {message}"
            add_event(pipe, "error", pipe.error)
            logger.warning("[CICD] setup_failed | pipeline=%s | step=%s | %s", pipeline_id, step, message[:500])
        pipe.status = derive_status(pipe)
        db.commit()
    finally:
        db.close()


# ── Read-side helpers (called through asyncio.to_thread) ──────────────────────

def refresh_pr(pipe: Any, token: Optional[str], *, force: bool = False) -> bool:
    """Update the PR state from GitHub; True when something changed."""
    if not (pipe.pr_number and pipe.repo_full_name) or pipe.pr_state == "merged":
        return False
    if not force and pipe.pr_checked_at and (_now() - pipe.pr_checked_at).total_seconds() < PR_REFRESH_SECONDS:
        return False
    try:
        pr = GitHubClient(token).pr(pipe.repo_full_name, pipe.pr_number)
    except GitHubError:
        pipe.pr_checked_at = _now()
        return False
    pipe.pr_checked_at = _now()
    if pr["state"] != pipe.pr_state:
        pipe.pr_state = pr["state"]
        add_event(pipe, f"pr_{pr['state']}", {
            "merged": "Pull request merged: pushes now deploy automatically",
            "closed": "Pull request was closed without merging",
            "open": "Pull request reopened",
        }.get(pr["state"], f"Pull request is {pr['state']}"), url=pipe.pr_url)
        pipe.status = derive_status(pipe)
        return True
    return False


def list_runs(pipe: Any, token: Optional[str], *, limit: int = 10) -> list[dict[str, Any]]:
    """Recent runs of the pipeline's workflow, with failed job/step for failures."""
    if not (pipe.repo_full_name and pipe.workflow_path):
        return []
    key = f"{pipe.id}:{pipe.repo_full_name}:{pipe.workflow_path}:{limit}"
    with _RUN_CACHE_LOCK:
        cached = _RUN_CACHE.get(key)
        if cached and time.monotonic() - cached[0] < RUN_CACHE_SECONDS:
            return cached[1]
    client = GitHubClient(token)
    runs = client.workflow_runs(pipe.repo_full_name, Path(pipe.workflow_path).name, limit=limit)
    failures = 0
    for run in runs:
        run["duration_seconds"] = _duration(run)
        if run.get("conclusion") in ("failure", "timed_out") and failures < 3:
            failures += 1
            try:
                run["failed_jobs"] = client.failed_steps(pipe.repo_full_name, run["id"])
            except GitHubError:
                run["failed_jobs"] = []
    with _RUN_CACHE_LOCK:
        _RUN_CACHE[key] = (time.monotonic(), runs)
    return runs


def _duration(run: dict[str, Any]) -> Optional[int]:
    if run.get("status") != "completed":
        return None
    try:
        start = datetime.fromisoformat(str(run["started_at"]).replace("Z", "+00:00"))
        end = datetime.fromisoformat(str(run["updated_at"]).replace("Z", "+00:00"))
    except (KeyError, ValueError):
        return None
    return max(int((end - start).total_seconds()), 0)
