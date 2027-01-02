"""Deployment reports: what happened, in plain facts, once a deployment ends.

A report is built only from what was recorded (plan, strategy, health checks,
Terraform state), never from AI-written text. Terraform state holds passwords,
so only the yes/no facts derived here leave it.
"""
from __future__ import annotations

import logging
import re
import uuid
from collections import Counter
from datetime import datetime
from typing import Any, Optional

from deployment.cost_overview import parse_time

log = logging.getLogger(__name__)

# Deployment status -> what the report says happened.
OUTCOMES = {
    "deployed": "deployed", "success": "deployed",
    "verification_failed": "checks_failed",
    "application_deploy_failed": "failed", "apply_failed": "failed",
    "rolled_back": "rolled_back", "rollback_failed": "rollback_failed",
}
_ROLLBACKS = ("rolled_back", "rollback_failed")

GROUPS = {"compute": "Servers and containers", "data": "Database", "web": "Website and public addresses",
          "network": "Network and access", "other": "Permissions, logs and other"}
# Terraform type -> (group, name a client understands)
_TYPES = {
    "aws_ecs_cluster": ("compute", "Container cluster"), "aws_ecs_service": ("compute", "Running app service"),
    "aws_ecs_task_definition": ("compute", "App settings and size"), "aws_ecr_repository": ("compute", "Image storage"),
    "aws_ecr_lifecycle_policy": ("compute", "Image clean-up rule"), "aws_instance": ("compute", "Server"),
    "aws_appautoscaling_target": ("compute", "Automatic scaling"), "aws_appautoscaling_policy": ("compute", "Scaling rule"),
    "aws_key_pair": ("compute", "Server login key"),
    "aws_docdb_cluster": ("data", "MongoDB-compatible database"), "aws_docdb_cluster_instance": ("data", "Database server"),
    "aws_docdb_cluster_parameter_group": ("data", "Database settings"), "aws_docdb_subnet_group": ("data", "Database network"),
    "aws_db_instance": ("data", "SQL database"), "aws_db_subnet_group": ("data", "Database network"),
    "aws_elasticache_cluster": ("data", "Redis cache"), "aws_elasticache_replication_group": ("data", "Redis cache"),
    "aws_elasticache_subnet_group": ("data", "Cache network"),
    "aws_s3_bucket": ("web", "Website file storage"), "aws_s3_bucket_policy": ("web", "File access rule"),
    "aws_s3_bucket_ownership_controls": ("web", "File ownership setting"),
    "aws_s3_bucket_public_access_block": ("web", "Public access setting"),
    "aws_s3_bucket_website_configuration": ("web", "Website hosting setting"),
    "aws_s3_bucket_versioning": ("web", "File version history"),
    "aws_cloudfront_distribution": ("web", "CloudFront delivery network"),
    "aws_cloudfront_origin_access_control": ("web", "CloudFront file access"),
    "aws_cloudfront_function": ("web", "CloudFront address rule"),
    "aws_apigatewayv2_api": ("web", "HTTPS address"), "aws_apigatewayv2_integration": ("web", "Connection to the app"),
    "aws_apigatewayv2_route": ("web", "Address rule"), "aws_apigatewayv2_stage": ("web", "Published version"),
    "aws_lb": ("network", "Load balancer"), "aws_lb_listener": ("network", "Load balancer entrance"),
    "aws_lb_target_group": ("network", "Load balancer health group"), "aws_security_group": ("network", "Firewall"),
    "aws_vpc": ("network", "Private network"), "aws_subnet": ("network", "Network section"),
    "aws_route_table": ("network", "Network route"), "aws_route_table_association": ("network", "Route link"),
    "aws_internet_gateway": ("network", "Internet connection"), "aws_nat_gateway": ("network", "Outgoing internet access"),
    "aws_eip": ("network", "Fixed public address"), "aws_vpc_endpoint": ("network", "Private AWS connection"),
    "aws_iam_role": ("other", "Permission role"), "aws_iam_role_policy": ("other", "Permission rule"),
    "aws_iam_role_policy_attachment": ("other", "Permission link"), "aws_iam_instance_profile": ("other", "Server permissions"),
    "aws_iam_openid_connect_provider": ("other", "GitHub sign-in"), "aws_cloudwatch_log_group": ("other", "Log storage"),
    "aws_cloudwatch_metric_alarm": ("other", "Alarm"),
}
_COMPONENTS = {
    "static_web": "Website", "containerized_api": "Backend API", "containerized_web": "Web app",
    "virtual_machine": "Server", "managed_database": "Database",
}
_ANYWHERE = {"0.0.0.0/0", "::/0"}
_SECRET_NAME = re.compile(r"SECRET|PASSWORD|PASSWD|TOKEN|API_?KEY|PRIVATE_KEY|MONGO\w*_UR[IL]|DATABASE_URL|REDIS_URL", re.I)
_LOGIN_IN_URL = re.compile(r"(\w+://)[^\s/@]+@")
_SECRET_VALUE = re.compile(r"((?:secret|password|passwd|token|api_?key)\w*[\"']?\s*[=:]\s*)[\"']?[^\s\"',;]+", re.I)


# ── Small helpers ─────────────────────────────────────────────────────────────

def _clean(text: Any) -> str:
    """Recorded error text without logins, secret values or AWS account numbers."""
    text = _LOGIN_IN_URL.sub(r"\1****@", str(text or ""))
    text = _SECRET_VALUE.sub(r"\1****", text)
    return re.sub(r"\b\d{12}\b", "****", text)


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() + "Z" if value else None


def _status(deployment: Any) -> str:
    return deployment.status.value if deployment.status else ""


def finished_at(deployment: Any) -> Optional[datetime]:
    """When the outcome the deployment now has was reached."""
    if _status(deployment) in _ROLLBACKS:
        return parse_time((deployment.rollback_details or {}).get("finished_at")) or deployment.updated_at
    return deployment.completed_at


def report_id(deployment: Any) -> Optional[uuid.UUID]:
    """The same outcome always gets the same id, so it can never be reported twice."""
    outcome, finished = OUTCOMES.get(_status(deployment)), finished_at(deployment)
    if outcome is None or finished is None:
        return None
    return uuid.uuid5(deployment.id, f"report/{outcome}/{finished.isoformat()}")


def group_resources(types: list[str]) -> list[dict[str, Any]]:
    """AWS resources counted by what they are for, in a fixed order."""
    counts: dict[str, Counter] = {key: Counter() for key in GROUPS}
    for kind in types:
        group, name = _TYPES.get(kind, ("other", re.sub(r"^aws_", "", kind).replace("_", " ").capitalize()))
        counts[group][name] += 1
    return [{"key": key, "label": label, "count": sum(counts[key].values()),
             "items": [{"name": name, "count": n} for name, n in counts[key].items()]}
            for key, label in GROUPS.items() if counts[key]]


def _destroyed_type(address: str) -> str:
    found = re.search(r"\baws_[a-z0-9_]+", address)
    return found.group(0) if found else "pipeline_access"


# ── Security facts ────────────────────────────────────────────────────────────

def security_facts(resources: list[dict[str, Any]], live_url: Optional[str]) -> dict[str, list[dict[str, str]]]:
    """What protects this deployment and what needs attention, from its real AWS settings."""
    good: list[dict[str, str]] = []
    attention: list[dict[str, str]] = []
    of: dict[str, list[dict[str, Any]]] = {}
    for r in resources:
        of.setdefault(r["type"], []).append(r["attributes"])

    def ok(title: str, detail: str) -> None:
        good.append({"title": title, "detail": detail})

    def warn(level: str, title: str, detail: str, fix: str) -> None:
        attention.append({"level": level, "title": title, "detail": detail, "fix": fix})

    https = str(live_url or "").startswith("https://")
    if https:
        ok("Visitors use HTTPS", "Traffic between the browser and your app's address is encrypted.")
    elif live_url:
        warn("high", "The app has no HTTPS", "Passwords and other data travel unencrypted between the browser and your app.",
             "Use CloudFront, or your own domain with a certificate.")

    groups = {g.get("id"): g for g in of.get("aws_security_group", [])}

    def world_open(group: dict[str, Any]) -> list[dict[str, Any]]:
        return [rule for rule in group.get("ingress") or []
                if _ANYWHERE & {*(rule.get("cidr_blocks") or []), *(rule.get("ipv6_cidr_blocks") or [])}]

    app_groups = [groups[i] for s in of.get("aws_ecs_service", []) for n in s.get("network_configuration") or []
                  for i in n.get("security_groups") or [] if i in groups]
    if app_groups and of.get("aws_lb") and not any(world_open(g) for g in app_groups):
        ok("The app cannot be reached directly", "Its firewall accepts traffic only from the load balancer.")
    ports = sorted({f"{r['from_port']}" if r.get("from_port") == r.get("to_port") else f"{r.get('from_port')}-{r.get('to_port')}"
                    for g in groups.values() for r in world_open(g)
                    if str(r.get("protocol")) == "-1" or {r.get("from_port"), r.get("to_port")} - {80, 443}})
    if ports:
        ports = ["all" if p in ("0", "0-0", "0-65535") else p for p in ports]
        warn("high", "More than web traffic is open to the internet", f"Open ports: {', '.join(ports)}.",
             "Limit these ports to your own IP addresses.")

    databases = of.get("aws_docdb_cluster_instance", []) + of.get("aws_db_instance", [])
    stores = of.get("aws_docdb_cluster", []) + of.get("aws_db_instance", [])
    if databases:
        if any(d.get("publicly_accessible") for d in databases):
            warn("high", "The database has a public address", "It can be contacted from the internet.",
                 "Turn off public access for the database.")
        else:
            ok("The database is private", "It has no public address, so it cannot be contacted from the internet.")
    if stores:
        if all(d.get("storage_encrypted") for d in stores):
            ok("Stored data is encrypted", "The database and its backups are encrypted on disk.")
        else:
            warn("high", "Stored data is not encrypted", "The database files are kept unencrypted.",
                 "Create the database again with storage encryption on.")
        days = min(int(d.get("backup_retention_period") or 0) for d in stores)
        if days:
            ok("Automatic backups", f"AWS keeps daily database backups for {days} {'day' if days == 1 else 'days'}.")
        else:
            warn("high", "The database has no automatic backups", "Lost data could not be restored.",
                 "Turn on automatic backups.")
        if any(p.get("name") == "tls" and p.get("value") == "disabled"
               for g in of.get("aws_docdb_cluster_parameter_group", []) for p in g.get("parameter") or []):
            warn("medium", "The database connection is not encrypted",
                 "Traffic between your app and the database stays inside the AWS network but is readable there.",
                 "Turn on TLS for the database and in the app's connection settings.")
        if not all(d.get("deletion_protection") for d in stores):
            warn("low", "The database can be deleted by mistake", "Deletion protection is off.",
                 "Turn on deletion protection once the app holds real data.")
        if len(databases) == 1 and not databases[0].get("multi_az"):
            warn("low", "One database server", "If it fails, the app stops working until AWS replaces it.",
                 "Add a second database server when the app must always be available.")

    if any(_plain_secrets(t) for t in of.get("aws_ecs_task_definition", [])):
        warn("medium", "App secrets are kept as plain settings",
             "Anyone who can view the app's container settings in your AWS account can read its keys and database password.",
             "Move them to AWS Secrets Manager.")
    listeners = {str(x.get("protocol")).upper() for x in of.get("aws_lb_listener", [])}
    if https and listeners and "HTTPS" not in listeners:
        warn("medium", "The load balancer accepts plain HTTP",
             "Visitors use HTTPS, but the load balancer behind it also answers unencrypted requests sent to its own address.",
             "Add a certificate to the load balancer. This needs your own domain.")
    if of.get("aws_ecr_repository") and not all(
            any(c.get("scan_on_push") for c in r.get("image_scanning_configuration") or []) for r in of["aws_ecr_repository"]):
        warn("low", "App images are not scanned", "New versions are not checked for known security problems.",
             "Turn on \"Scan on push\" for the image storage.")
    if of.get("aws_s3_bucket") and not of.get("aws_cloudfront_distribution"):
        warn("low", "No CloudFront yet", "Website files come from one region, without CloudFront's speed and attack protection.",
             "Ask AWS to turn on CloudFront under Cloud Accounts, Production readiness. Then deploy again.")
    order = ("high", "medium", "low")
    return {"protected": good, "attention": sorted(attention, key=lambda a: order.index(a["level"]))}


def _plain_secrets(task: dict[str, Any]) -> bool:
    import json
    try:
        containers = json.loads(task.get("container_definitions") or "[]")
        return any(_SECRET_NAME.search(str(e.get("name"))) for c in containers for e in c.get("environment") or [])
    except (ValueError, AttributeError, TypeError):
        return False


# ── Report content ────────────────────────────────────────────────────────────

def _runs_on(target: str, types: set[str]) -> str:
    if target == "s3_cloudfront":
        if "aws_cloudfront_distribution" in types:
            return "Amazon S3 with CloudFront"
        return "Amazon S3 behind Amazon API Gateway" if "aws_apigatewayv2_api" in types else "Amazon S3 website hosting"
    return {"ec2": "Amazon EC2 server", "ecs_fargate": "Amazon ECS Fargate (containers)", "rds": "Amazon RDS",
            "documentdb": "Amazon DocumentDB (works like MongoDB)"}.get(target, target.replace("_", " "))


def _checks(results: Optional[dict[str, Any]]) -> list[dict[str, Any]]:
    checks = []
    for name, result in (results or {}).items():
        if not isinstance(result, dict) or result.get("status") in (None, "skipped"):
            continue
        code = result.get("http_status")
        checks.append({"name": name.replace("_", " ").capitalize(), "passed": result["status"] == "passed",
                       "url": _clean(result.get("url")) or None,
                       "detail": _clean(result.get("detail") or (f"Answered with status {code}." if code else ""))})
    return checks


def _next_steps(outcome: str, content: dict[str, Any], scalable: bool) -> list[dict[str, str]]:
    steps: list[dict[str, str]] = []

    def add(title: str, detail: str) -> None:
        steps.append({"title": title, "detail": detail})

    left = content["resources"]["count"]
    if outcome == "rolled_back":
        add("Check your next AWS bill", "Charges stop when resources are removed, but the hours before that are still billed.")
        add("Deploy again when you are ready", "Create a new plan for this project under Deployments.")
        return steps
    if outcome == "rollback_failed":
        add("Retry the rollback", "Open the deployment and choose Retry rollback. What is left may still be billed.")
        return steps
    if content["problem"] and content["problem"]["fix"]:
        add("Fix the problem" if outcome == "failed" else "Look at the health check", content["problem"]["fix"])
    if outcome == "failed":
        if left:
            add("Remove what was created", f"{left} AWS {'resource' if left == 1 else 'resources'} may still be billed. "
                "Use Roll back on this deployment if you do not continue with it.")
        return steps
    urgent = [a for a in content["security"]["attention"] if a["level"] == "high"]
    for item in urgent:
        add(item["title"], item["fix"])
    planned = [a for a in content["security"]["attention"] if a["level"] == "medium"]
    if planned:
        add("Before real customers use it", "Work on these security points: "
            + "; ".join(a["title"][0].lower() + a["title"][1:] for a in planned) + ".")
    if any("CloudFront" in a["title"] for a in content["security"]["attention"]):
        add("Ask AWS to turn on CloudFront", "Do this under Cloud Accounts, Production readiness. Your next deployment can then use it.")
    if not scalable:
        add("Plan for more visitors", "This is the Basic setup: one copy of the app and no automatic scaling. "
            "Choose the Scalable setup when more people use it.")
    add("Compare the cost", "Look at AWS Billing after a few days. The amount in this report is an estimate.")
    return steps


def build_content(deployment: Any, *, project_name: str, account_id: Optional[str], people: dict[Any, str],
                  resources: list[dict[str, Any]], priced: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Everything the report says. `resources` is the deployment's Terraform state, `priced` its cost at AWS prices."""
    from deployment.infra_profiles import SCALABLE, normalize
    from deployment.insights import explain_failure
    from monitoring.targets import find_parts

    status = _status(deployment)
    outcome = OUTCOMES[status]
    rollback = status in _ROLLBACKS
    strategy = deployment.strategy_json or {}
    details = deployment.rollback_details or {}
    types = [r["type"] for r in resources]
    if not types and outcome in ("deployed", "checks_failed"):
        types = [r.get("type") or "" for r in (deployment.plan_summary or {}).get("resources") or []
                 if r.get("action") in ("create", "update", "modify", "no-op", "replace")]
    removed = [_destroyed_type(str(a)) for a in details.get("destroyed") or []] if rollback else []
    addresses = [] if rollback else find_parts(deployment)
    live_url = addresses[0].base_url if addresses and outcome != "failed" else None

    problem = None
    if outcome in ("failed", "checks_failed", "rollback_failed"):
        why = (explain_failure(status, details.get("error") or deployment.error_message, None) if rollback
               else explain_failure(status, deployment.error_message, deployment.failure_details))
        problem = {k: _clean(why[k]) for k in ("title", "reason", "fix")}

    cost = None
    estimate = strategy.get("cost_estimate") or {}
    if not rollback and outcome != "failed" and estimate.get("monthly_usd_high") is not None:
        assumptions = [str(a) for a in estimate.get("assumptions") or []]
        if "aws_cloudfront_distribution" not in types:
            assumptions = [a.replace("S3+CloudFront:", "Website files:") for a in assumptions]
        cost = {"low": estimate.get("monthly_usd_low") or 0, "high": estimate["monthly_usd_high"],
                "currency": estimate.get("currency") or "USD", "assumptions": assumptions}

    if cost and priced:
        from deployment.pricing import assumptions as based_on
        cost = {"low": priced["total"], "high": priced["max_total"], "currency": "USD", "assumptions": based_on(priced)}

    started = parse_time(details.get("started_at")) if rollback else deployment.apply_started_at or deployment.started_at
    requester = details.get("requested_by") if rollback else deployment.approved_by
    scalable = normalize(strategy.get("infra_profile")) == SCALABLE
    kind_of = types + removed
    content: dict[str, Any] = {
        "version": 1, "outcome": outcome, "project": project_name,
        "environment": deployment.environment, "region": deployment.region, "aws_account": account_id,
        "setup": "Scalable" if scalable else "Basic",
        "live_url": live_url, "person": people.get(str(requester)) if requester else None,
        "approved_at": None if rollback else _iso(deployment.approved_at),
        "started_at": _iso(started), "finished_at": _iso(finished_at(deployment)),
        "duration_seconds": details.get("duration_seconds") if rollback else deployment.duration_seconds,
        "parts": [{"name": str(c.get("name") or "").replace("_", " ").capitalize(),
                   "kind": _COMPONENTS.get(c.get("component_type"), str(c.get("component_type") or "").replace("_", " ").capitalize()),
                   "runs_on": _runs_on(str(c.get("target") or ""), set(kind_of))}
                  for c in strategy.get("components") or [] if c.get("target") != "ecr"],
        "resources": {"count": len(types), "groups": group_resources(types)},
        "removed": {"count": len(removed), "groups": group_resources(removed),
                    "notes": [_clean(n) for n in details.get("notes") or []]} if rollback else None,
        "cost": cost,
        "security": security_facts(resources, live_url) if outcome in ("deployed", "checks_failed") and resources else
                    {"protected": [], "attention": []},
        "limitations": [] if rollback else [str(x) for x in strategy.get("limitations") or []],
        "checks": [] if rollback else _checks(deployment.verification_results),
        "problem": problem,
    }
    content["next_steps"] = _next_steps(outcome, content, scalable)
    return content


def save_report(deployment_id: Any) -> bool:
    """Write the report for the outcome a deployment has reached, once.

    Called when a deployment job ends and for older deployments without a
    report. It never raises: a report must not break a deployment.
    """
    from sqlalchemy.dialects.postgresql import insert

    from core.models import CloudAccount, Deployment, Project, Report, User
    from deployment.planner import state_resources
    from deployment.pricing import cost_or_none
    from jobs.tasks import _get_sync_session

    try:
        db = _get_sync_session()
        try:
            deployment = db.get(Deployment, uuid.UUID(str(deployment_id)))
            key = report_id(deployment) if deployment else None
            if key is None or db.get(Report, key) is not None:
                return False
            project = db.get(Project, deployment.project_id)
            account = db.get(CloudAccount, deployment.cloud_account_id) if deployment.cloud_account_id else None
            people = {}
            for user_id in {str(deployment.approved_by or ""), str((deployment.rollback_details or {}).get("requested_by") or "")} - {""}:
                user = db.get(User, uuid.UUID(user_id))
                if user:
                    people[user_id] = user.username or user.email
            number = str(account.account_id or "") if account else ""
            resources = state_resources(deployment.id)
            running = OUTCOMES[_status(deployment)] in ("deployed", "checks_failed")
            content = build_content(
                deployment, project_name=project.name, people=people, resources=resources,
                priced=cost_or_none(deployment, account, resources) if running and resources else None,
                account_id=f"{number[:4]}****{number[-4:]}" if len(number) >= 8 else None)
            saved = db.execute(insert(Report).values(
                id=key, project_id=project.id, deployment_id=deployment.id, report_type=content["outcome"],
                content=content, created_at=finished_at(deployment)).on_conflict_do_nothing())
            db.commit()
            return bool(saved.rowcount)
        finally:
            db.close()
    except Exception:
        log.exception("[REPORT] not_created | deployment_id=%s", deployment_id)
        return False
