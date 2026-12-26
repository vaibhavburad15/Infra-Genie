"""Production readiness of a connected AWS account for a specific deployment.

Discovery tells us what already exists. Readiness tells us whether *this*
deployment can be created: new AWS accounts often have low service quotas
(EC2 / Fargate vCPUs, Lambda concurrency, Elastic IPs, ...) or account-level
restrictions (CloudFront must be verified, SES is in the sandbox) that only
surface as a failed `terraform apply`.

What is checked comes from the deployment's own Terraform - whatever services
the template or the LLM generator chose - via terraform_demand.py. With no
project selected, a baseline for the chosen infra profile is used instead.

Fixes are filed for the user after they confirm:
  * quota too low          -> Service Quotas increase request (any support plan)
  * CloudFront not enabled -> AWS Support case (Support API on Business support
                              or higher; otherwise pre-filled for the console)
  * SES sandbox            -> SES production access request (SES API, any plan)
  * missing account setup  -> created directly (service-linked roles, default VPC)

Each request is stored (models.AWSServiceRequest) and re-checked until closed.

Layout
  collect_facts()   blocking boto3: quotas, usage, restrictions for a demand
  evaluate()        pure: facts + demand + requests -> checks for the UI
  file_*() / apply_auto_fix()   blocking: perform a confirmed fix
  refresh_request() blocking: poll AWS for a filed request's state
"""
from __future__ import annotations

import copy
import logging
import math
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

import boto3
import botocore.exceptions

from deployment import infra_profiles
from aws import terraform_demand

logger = logging.getLogger(__name__)

FACTS_VERSION = 2

# The Support API, CloudFront, IAM and Route 53 are served from us-east-1.
GLOBAL_REGION = "us-east-1"

SUPPORT_CONSOLE_CREATE_CASE = "https://support.console.aws.amazon.com/support/home#/case/create"
SUPPORT_CONSOLE_CASE = "https://support.console.aws.amazon.com/support/home#/case/?displayId={case}"
QUOTAS_CONSOLE = "https://{region}.console.aws.amazon.com/servicequotas/home/services/{service}/quotas/{quota}"

# ── Request statuses ──────────────────────────────────────────────────────────
SUBMITTED = "submitted"              # just filed, AWS has not picked it up yet
PENDING = "pending"                  # AWS is reviewing it
CASE_OPENED = "case_opened"          # AWS opened a support case for it
ACTION_REQUIRED = "action_required"  # AWS replied and is waiting for the user
AWAITING_USER = "awaiting_user"      # user must file the pre-filled case in the console
APPROVED = "approved"                # quota raised
RESOLVED = "resolved"                # requirement met
DENIED = "denied"
FAILED = "failed"                    # we could not file it
CLOSED = "closed"                    # closed without a result (by AWS or the user)

OPEN_STATUSES = {SUBMITTED, PENDING, CASE_OPENED, ACTION_REQUIRED, AWAITING_USER}
NEEDS_USER_STATUSES = {ACTION_REQUIRED, AWAITING_USER}

_QUOTA_STATUS = {
    "PENDING": PENDING, "CASE_OPENED": CASE_OPENED, "APPROVED": APPROVED,
    "DENIED": DENIED, "NOT_APPROVED": DENIED, "CASE_CLOSED": CLOSED, "INVALID_REQUEST": FAILED,
}
_CASE_STATUS = {
    "opened": PENDING, "unassigned": PENDING, "work-in-progress": PENDING, "reopened": PENDING,
    "customer-action-completed": PENDING, "pending-customer-action": ACTION_REQUIRED, "resolved": RESOLVED,
}
_SES_STATUS = {"PENDING": PENDING, "GRANTED": APPROVED, "DENIED": DENIED, "FAILED": FAILED}

# Check statuses
OK = "ok"
WARNING = "warning"
ACTION_NEEDED = "action_needed"
IN_PROGRESS = "in_progress"
UNKNOWN = "unknown"


# ── Quota catalog ─────────────────────────────────────────────────────────────
# Quota ids are what terraform_demand emits. Codes are tried first; if AWS does
# not know a code, the quota is looked up by name in the service's quota list.

def _q(title: str, category: str, service: str, code: Optional[str], name: str, why: str, *,
       usage: str = "metric", is_global: bool = False, unit: str = "") -> dict[str, Any]:
    return {"title": title, "category": category, "service_code": service, "quota_code": code,
            "quota_name": name, "why": why, "usage": usage, "global": is_global, "unit": unit}


_EC2_WHY = "On-Demand instances are limited by total vCPUs per instance family; new accounts often start low (and at 0 for GPU families)."

QUOTAS: dict[str, dict[str, Any]] = {
    "ec2_vcpu_standard": _q("EC2 vCPUs: standard instances (A, C, D, H, I, M, R, T, Z)", "Compute", "ec2", "L-1216C47A",
                            "Running On-Demand Standard (A, C, D, H, I, M, R, T, Z) instances", _EC2_WHY, unit="vCPUs"),
    "ec2_vcpu_g": _q("EC2 vCPUs: GPU instances (G, VT)", "Compute", "ec2", "L-DB2E81BA",
                     "Running On-Demand G and VT instances", _EC2_WHY, unit="vCPUs"),
    "ec2_vcpu_p": _q("EC2 vCPUs: GPU instances (P)", "Compute", "ec2", "L-417A185B",
                     "Running On-Demand P instances", _EC2_WHY, unit="vCPUs"),
    "ec2_vcpu_inf": _q("EC2 vCPUs: Inferentia instances", "Compute", "ec2", "L-1945791B",
                       "Running On-Demand Inf instances", _EC2_WHY, unit="vCPUs"),
    "ec2_vcpu_trn": _q("EC2 vCPUs: Trainium instances", "Compute", "ec2", "L-2C3B7624",
                       "Running On-Demand Trn instances", _EC2_WHY, unit="vCPUs"),
    "ec2_vcpu_dl": _q("EC2 vCPUs: DL instances", "Compute", "ec2", "L-6E869C2A",
                      "Running On-Demand DL instances", _EC2_WHY, unit="vCPUs"),
    "ec2_vcpu_x": _q("EC2 vCPUs: memory-optimized X instances", "Compute", "ec2", "L-7295265B",
                     "Running On-Demand X instances", _EC2_WHY, unit="vCPUs"),
    "ec2_vcpu_f": _q("EC2 vCPUs: FPGA instances (F)", "Compute", "ec2", "L-74FC7D96",
                     "Running On-Demand F instances", _EC2_WHY, unit="vCPUs"),
    "fargate_vcpu": _q("Fargate vCPUs", "Compute", "fargate", "L-3032A538", "Fargate On-Demand vCPU resource count",
                       "ECS / EKS tasks on Fargate share one regional vCPU limit, including tasks started during rolling deploys.",
                       unit="vCPUs"),
    "lambda_concurrency": _q("Lambda concurrent executions", "Compute", "lambda", "L-B99A9384", "Concurrent executions",
                             "All functions in the region share this concurrency. New accounts can start at 10, which throttles real traffic.",
                             usage="none"),
    "eks_clusters": _q("EKS clusters", "Compute", "eks", "L-1194D53C", "Clusters",
                       "Each Kubernetes cluster counts against the regional EKS cluster limit.", usage="eks_clusters"),
    "vpcs": _q("VPCs", "Networking", "vpc", "L-F678F1CE", "VPCs per Region",
               "The deployment creates its own VPC.", usage="vpcs"),
    "internet_gateways": _q("Internet gateways", "Networking", "vpc", "L-A4707A72", "Internet gateways per Region",
                            "Public subnets need an internet gateway.", usage="internet_gateways"),
    "nat_gateways": _q("NAT gateways per availability zone", "Networking", "vpc", "L-FE5A380F",
                       "NAT gateways per Availability Zone",
                       "Private subnets reach the internet (image pulls, external APIs) through NAT gateways.",
                       usage="nat_gateways"),
    "elastic_ips": _q("Elastic IP addresses", "Networking", "ec2", "L-0263D0A3", "EC2-VPC Elastic IPs",
                      "NAT gateways and servers with a fixed public IP each use an Elastic IP.", usage="elastic_ips"),
    "application_load_balancers": _q("Application Load Balancers", "Networking", "elasticloadbalancing", "L-53DA6B97",
                                     "Application Load Balancers per Region", "HTTP(S) services sit behind an ALB.",
                                     usage="application_load_balancers"),
    "network_load_balancers": _q("Network Load Balancers", "Networking", "elasticloadbalancing", "L-69A177A2",
                                 "Network Load Balancers per Region", "TCP/UDP services sit behind an NLB.",
                                 usage="network_load_balancers"),
    "gateway_load_balancers": _q("Gateway Load Balancers", "Networking", "elasticloadbalancing", None,
                                 "Gateway Load Balancers per Region", "Traffic inspection appliances use a Gateway Load Balancer.",
                                 usage="gateway_load_balancers"),
    "classic_load_balancers": _q("Classic Load Balancers", "Networking", "elasticloadbalancing", "L-E9E9831D",
                                 "Classic Load Balancers per Region", "The deployment uses a Classic Load Balancer.",
                                 usage="classic_load_balancers"),
    "rds_instances": _q("RDS DB instances", "Database", "rds", "L-7B6409FD", "DB instances",
                        "Every RDS and Aurora instance counts against this limit.", usage="rds_instances"),
    "rds_clusters": _q("Aurora DB clusters", "Database", "rds", "L-952B80B8", "DB clusters",
                       "Aurora clusters count against this limit.", usage="rds_clusters"),
    "elasticache_nodes": _q("ElastiCache nodes", "Database", "elasticache", None, "Nodes per Region",
                            "Every cache node (including replicas) counts against this limit.", usage="elasticache_nodes"),
    "opensearch_domains": _q("OpenSearch domains", "Database", "es", None, "Domains per Region",
                             "Each OpenSearch domain counts against this limit.", usage="opensearch_domains"),
    "cloudfront_distributions": _q("CloudFront distributions", "CDN", "cloudfront", "L-24B04930",
                                   "Web distributions per AWS account",
                                   "Each CDN endpoint is a CloudFront distribution.", usage="cloudfront_distributions",
                                   is_global=True),
}

# Service-linked roles some services cannot create on the fly from Terraform.
SERVICE_LINKED_ROLES = {
    "ecs.amazonaws.com": ("AWSServiceRoleForECS", "Amazon ECS",
                          "ECS needs this role to manage tasks and load balancer targets. The first ECS deployment in a new account can fail while AWS creates it."),
    "opensearchservice.amazonaws.com": ("AWSServiceRoleForAmazonOpenSearchService", "Amazon OpenSearch Service",
                                        "OpenSearch domains inside a VPC fail to create until this role exists."),
}

ACCOUNT_CHECKS = {
    "cloudfront_access": ("CloudFront enabled for this account", "CDN",
                          "AWS blocks CloudFront on new accounts until AWS Support verifies them. Without it there is no CDN and no HTTPS for the site."),
    "ses_production_access": ("SES production access", "Messaging",
                              "New accounts are in the SES sandbox: they can only email verified addresses, 200 messages a day."),
    "default_vpc": ("Default VPC", "Networking",
                    "The Terraform reads the region's default VPC instead of creating a network."),
}


def requirement_title(key: str) -> str:
    if key.startswith("quota:"):
        return QUOTAS.get(key[6:], {}).get("title", key)
    if key.startswith("slr:"):
        return f"Service-linked role for {SERVICE_LINKED_ROLES.get(key[4:], ('', key[4:]))[1]}"
    return ACCOUNT_CHECKS.get(key, (key,))[0]


# ── Helpers ───────────────────────────────────────────────────────────────────

def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)  # naive UTC, matches DB convention


def _iso(value: Any) -> str:
    if isinstance(value, datetime):
        if value.tzinfo:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        return value.isoformat() + "Z"
    return str(value or "")


def _error_code(exc: Exception) -> str:
    if isinstance(exc, botocore.exceptions.ClientError):
        return exc.response.get("Error", {}).get("Code", "")
    return ""


def _error_message(exc: Exception) -> str:
    if isinstance(exc, botocore.exceptions.ClientError):
        err = exc.response.get("Error", {})
        return f"{err.get('Code', 'Error')}: {err.get('Message', '')}".strip()
    return str(exc)


def _num(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _fmt(value: Optional[float]) -> str:
    if value is None:
        return "?"
    return str(int(value)) if float(value).is_integer() else f"{value:.2f}".rstrip("0").rstrip(".")


def quota_region(qid: str, region: str) -> str:
    return GLOBAL_REGION if QUOTAS.get(qid, {}).get("global") else region


# ── Fact collection (blocking boto3) ──────────────────────────────────────────

def collect_facts(
    session: boto3.Session,
    *,
    account_id: str,
    region: str,
    demand: dict[str, Any],
    previous: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Fetch from AWS what `demand` needs; merged into `previous` facts.

    Facts are a cache of the account's state keyed by quota id, instance type
    and check, so several deployments can share one account's facts.
    Read-only except for one CloudFront call that is invalid on purpose (see
    _cloudfront_access).
    """
    keep = previous if previous and previous.get("version") == FACTS_VERSION and previous.get("region") == region else None
    facts: dict[str, Any] = copy.deepcopy(keep) if keep else {
        "version": FACTS_VERSION, "quotas": {}, "instance_types": {}, "service_linked_roles": {},
        "region_services": None, "cloudfront": None, "ses": None, "default_vpc": None, "support_api": None,
    }
    facts.update(account_id=account_id, region=region, checked_at=_iso(utcnow()), errors=[])

    def attempt(label: str, fn: Callable[[], Any]) -> Any:
        try:
            return fn()
        except Exception as exc:  # each fact is best effort; its check shows "unknown"
            logger.warning("[READINESS] %s failed | account=%s | %s", label, account_id, _error_message(exc))
            facts["errors"].append({"check": label, "error": _error_message(exc)})
            return None

    # Quotas + usage
    quota_clients: dict[str, Any] = {}
    name_cache: dict[tuple[str, str], dict[str, dict]] = {}
    cloudwatch = session.client("cloudwatch", region_name=region)
    for qid in demand.get("quota_needs", {}):
        spec = QUOTAS.get(qid)
        if not spec:
            continue
        q_region = quota_region(qid, region)
        sq = quota_clients.setdefault(q_region, session.client("service-quotas", region_name=q_region))
        quota = attempt(f"quota:{qid}", lambda s=spec, c=sq, r=q_region: _resolve_quota(c, s, name_cache, r))
        if quota is None:
            facts["quotas"].pop(qid, None)
            continue
        quota["pending_request"] = attempt(
            f"quota_requests:{qid}", lambda q=quota, c=sq: _pending_quota_request(c, q["service_code"], q["quota_code"]))
        if spec["usage"] == "metric":
            quota["usage"] = attempt(f"usage:{qid}", lambda q=quota: _metric_usage(cloudwatch, q.get("usage_metric")))
        elif spec["usage"] == "none":
            quota["usage"] = None
        else:
            counter = _USAGE_COUNTERS[spec["usage"]]
            quota["usage"] = attempt(f"usage:{qid}", lambda f=counter: f(session, region))
        quota["usage_mode"] = spec["usage"]
        facts["quotas"][qid] = quota

    # Instance types: vCPUs and whether the region offers them
    types = list(demand.get("instance_types") or [])
    if types:
        ec2 = session.client("ec2", region_name=region)
        info = attempt("instance_types", lambda: _instance_types(ec2, types)) or {}
        facts["instance_types"].update(info)

    # Regional availability of every service the deployment uses
    if any(s.get("ssm") for s in demand.get("services", [])):
        services = attempt("region_services", lambda: _region_services(session, region))
        if services is not None:
            facts["region_services"] = services

    needs = demand.get("account_needs", {})
    if "cloudfront_access" in needs:
        cloudfront = session.client("cloudfront", region_name=GLOBAL_REGION)
        count = (facts["quotas"].get("cloudfront_distributions") or {}).get("usage")
        if count is None:
            count = attempt("cloudfront_distributions", lambda: _distribution_count(cloudfront))
        facts["cloudfront"] = attempt("cloudfront_access", lambda: _cloudfront_access(cloudfront, count)) or {
            "state": UNKNOWN, "detail": "Could not check CloudFront access."}
    for key in needs:
        if key.startswith("slr:"):
            service = key[4:]
            role = SERVICE_LINKED_ROLES.get(service, (None,))[0]
            if role:
                facts["service_linked_roles"][service] = attempt(key, lambda r=role: _role_exists(session, r))
    if "default_vpc" in needs:
        ec2 = session.client("ec2", region_name=region)
        facts["default_vpc"] = attempt("default_vpc", lambda: bool(
            ec2.describe_vpcs(Filters=[{"Name": "is-default", "Values": ["true"]}]).get("Vpcs")))
    if "ses_production_access" in needs:
        facts["ses"] = attempt("ses_production_access", lambda: _ses_account(session, region))

    facts["support_api"] = support_api_available(session)
    return facts


def _resolve_quota(sq, spec: dict[str, Any], name_cache: dict, region: str) -> dict[str, Any]:
    service, code, name = spec["service_code"], spec["quota_code"], spec["quota_name"]
    quota = None
    if code:
        try:
            quota = sq.get_service_quota(ServiceCode=service, QuotaCode=code)["Quota"]
        except botocore.exceptions.ClientError as exc:
            if _error_code(exc) not in ("NoSuchResourceException", "IllegalArgumentException"):
                raise
            try:
                quota = sq.get_aws_default_service_quota(ServiceCode=service, QuotaCode=code)["Quota"]
            except botocore.exceptions.ClientError as exc2:
                if _error_code(exc2) not in ("NoSuchResourceException", "IllegalArgumentException"):
                    raise
    if quota is None or (name and quota.get("QuotaName", "").lower() != name.lower() and not code):
        quota = _quota_by_name(sq, service, name, name_cache, region)
    if quota is None:
        raise LookupError(f"AWS has no quota named '{name}' for {service} in {region}.")
    return {
        "service_code": quota.get("ServiceCode", service),
        "quota_code": quota.get("QuotaCode", code),
        "name": quota.get("QuotaName", name),
        "value": _num(quota.get("Value")),
        "adjustable": bool(quota.get("Adjustable", False)),
        "usage_metric": quota.get("UsageMetric") or None,
    }


def _quota_by_name(sq, service: str, name: str, cache: dict, region: str) -> Optional[dict[str, Any]]:
    key = (region, service)
    if key not in cache:
        found: dict[str, dict] = {}
        for op in ("list_aws_default_service_quotas", "list_service_quotas"):  # applied values win
            for page in sq.get_paginator(op).paginate(ServiceCode=service):
                for q in page.get("Quotas", []):
                    found[q.get("QuotaName", "").lower()] = q
        cache[key] = found
    quotas = cache[key]
    wanted = name.lower()
    return quotas.get(wanted) or next((q for n, q in quotas.items() if n.startswith(wanted)), None)


def _pending_quota_request(sq, service_code: str, quota_code: str) -> Optional[dict[str, Any]]:
    """An increase already in flight in AWS (from us or filed elsewhere)."""
    for status in ("CASE_OPENED", "PENDING"):
        items = sq.list_requested_service_quota_change_history_by_quota(
            ServiceCode=service_code, QuotaCode=quota_code, Status=status,
        ).get("RequestedQuotas", [])
        if items:
            item = items[0]
            return {"id": item.get("Id"), "status": item.get("Status"),
                    "desired_value": _num(item.get("DesiredValue")), "case_id": item.get("CaseId") or None,
                    "created": _iso(item.get("Created"))}
    return None


def _metric_usage(cloudwatch, metric: Optional[dict[str, Any]]) -> Optional[float]:
    """Usage from the quota's AWS/Usage CloudWatch metric; no data points = 0."""
    if not metric or not metric.get("MetricName"):
        return None
    stat = metric.get("MetricStatisticRecommendation") or "Maximum"
    now = datetime.now(timezone.utc)
    points = cloudwatch.get_metric_statistics(
        Namespace=metric.get("MetricNamespace") or "AWS/Usage",
        MetricName=metric["MetricName"],
        Dimensions=[{"Name": k, "Value": v} for k, v in (metric.get("MetricDimensions") or {}).items()],
        StartTime=now - timedelta(hours=3), EndTime=now, Period=300, Statistics=[stat],
    ).get("Datapoints", [])
    return max((p.get(stat, 0) for p in points), default=0.0)


def _nat_usage(session: boto3.Session, region: str) -> int:
    """NAT gateways in the least-used AZ: one more must fit in some AZ."""
    ec2 = session.client("ec2", region_name=region)
    zones = [z["ZoneName"] for z in ec2.describe_availability_zones(
        Filters=[{"Name": "state", "Values": ["available"]}]).get("AvailabilityZones", [])]
    subnets = {s["SubnetId"]: s.get("AvailabilityZone") for s in ec2.describe_subnets().get("Subnets", [])}
    per_zone = {zone: 0 for zone in zones}
    nats = ec2.describe_nat_gateways(
        Filter=[{"Name": "state", "Values": ["available", "pending"]}]).get("NatGateways", [])
    for nat in nats:
        zone = subnets.get(nat.get("SubnetId", ""))
        if zone in per_zone:
            per_zone[zone] += 1
    return min(per_zone.values()) if per_zone else len(nats)


def _lb_count(kind: str) -> Callable[[boto3.Session, str], int]:
    def count(session: boto3.Session, region: str) -> int:
        if kind == "classic":
            return len(session.client("elb", region_name=region).describe_load_balancers()
                       .get("LoadBalancerDescriptions", []))
        total = 0
        for page in session.client("elbv2", region_name=region).get_paginator("describe_load_balancers").paginate():
            total += sum(1 for lb in page.get("LoadBalancers", []) if lb.get("Type") == kind)
        return total
    return count


def _paged_count(service: str, op: str, key: str, region_override: Optional[str] = None):
    def count(session: boto3.Session, region: str) -> int:
        client = session.client(service, region_name=region_override or region)
        return sum(len(page.get(key, [])) for page in client.get_paginator(op).paginate())
    return count


def _elasticache_nodes(session: boto3.Session, region: str) -> int:
    client = session.client("elasticache", region_name=region)
    return sum(c.get("NumCacheNodes", 0) for page in client.get_paginator("describe_cache_clusters").paginate()
               for c in page.get("CacheClusters", []))


def _opensearch_domains(session: boto3.Session, region: str) -> int:
    return len(session.client("opensearch", region_name=region).list_domain_names().get("DomainNames", []))


def _distribution_count(cloudfront) -> int:
    count = 0
    for page in cloudfront.get_paginator("list_distributions").paginate():
        count += len((page.get("DistributionList") or {}).get("Items") or [])
    return count


_USAGE_COUNTERS: dict[str, Callable[[boto3.Session, str], Any]] = {
    "vpcs": lambda s, r: len(s.client("ec2", region_name=r).describe_vpcs().get("Vpcs", [])),
    "internet_gateways": lambda s, r: len(s.client("ec2", region_name=r).describe_internet_gateways().get("InternetGateways", [])),
    "nat_gateways": _nat_usage,
    "elastic_ips": lambda s, r: len(s.client("ec2", region_name=r).describe_addresses().get("Addresses", [])),
    "application_load_balancers": _lb_count("application"),
    "network_load_balancers": _lb_count("network"),
    "gateway_load_balancers": _lb_count("gateway"),
    "classic_load_balancers": _lb_count("classic"),
    "rds_instances": _paged_count("rds", "describe_db_instances", "DBInstances"),
    "rds_clusters": _paged_count("rds", "describe_db_clusters", "DBClusters"),
    "eks_clusters": _paged_count("eks", "list_clusters", "clusters"),
    "elasticache_nodes": _elasticache_nodes,
    "opensearch_domains": _opensearch_domains,
    "cloudfront_distributions": lambda s, r: _distribution_count(s.client("cloudfront", region_name=GLOBAL_REGION)),
}


def _instance_types(ec2, types: list[str]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {t: {"vcpus": None, "offered": None} for t in types}
    valid = [t for t in types if re.fullmatch(r"[a-z0-9-]+\.[a-z0-9]+", t)]
    for t in set(types) - set(valid):
        out[t]["offered"] = False
    try:
        described = ec2.describe_instance_types(InstanceTypes=valid).get("InstanceTypes", []) if valid else []
    except botocore.exceptions.ClientError as exc:
        if _error_code(exc) != "InvalidInstanceType":
            raise
        described = []
        for t in valid:  # find which one is invalid
            try:
                described += ec2.describe_instance_types(InstanceTypes=[t]).get("InstanceTypes", [])
            except botocore.exceptions.ClientError:
                out[t]["offered"] = False
    for item in described:
        out[item["InstanceType"]]["vcpus"] = (item.get("VCpuInfo") or {}).get("DefaultVCpus")
    if valid:
        offered = {o["InstanceType"] for o in ec2.describe_instance_type_offerings(
            LocationType="region", Filters=[{"Name": "instance-type", "Values": valid}]).get("InstanceTypeOfferings", [])}
        for t in valid:
            if out[t]["offered"] is not False:
                out[t]["offered"] = t in offered
    return out


def _region_services(session: boto3.Session, region: str) -> list[str]:
    ssm = session.client("ssm", region_name=region)
    path = f"/aws/service/global-infrastructure/regions/{region}/services"
    names = []
    for page in ssm.get_paginator("get_parameters_by_path").paginate(Path=path):
        names += [p["Name"].rsplit("/", 1)[-1] for p in page.get("Parameters", [])]
    return sorted(names)


def _cloudfront_access(cloudfront, distributions: Optional[float]) -> dict[str, Any]:
    """Can this account create CloudFront distributions?

    Send a CreateDistribution whose default behaviour points at an origin that
    does not exist: it can never succeed, so nothing is created. An unverified
    account is refused with "must be verified"; any other refusal means AWS
    got past the account check to validating the request.

    Existing distributions prove nothing on their own: AWS can keep serving
    them while refusing to add new ones.
    """
    try:
        response = cloudfront.create_distribution(DistributionConfig={
            "CallerReference": f"infragenie-access-check-{uuid.uuid4()}",
            "Comment": "Infra Genie access check - invalid on purpose, never created",
            "Enabled": False,
            "Origins": {"Quantity": 1, "Items": [{
                "Id": "infragenie-check-origin",
                "DomainName": "access-check.infragenie.invalid",
                "CustomOriginConfig": {"HTTPPort": 80, "HTTPSPort": 443, "OriginProtocolPolicy": "https-only"},
            }]},
            "DefaultCacheBehavior": {
                "TargetOriginId": "infragenie-origin-that-does-not-exist",
                "ViewerProtocolPolicy": "redirect-to-https",
                "CachePolicyId": "4135ea2d-6df8-44a3-9df3-4b5a84be39ad",  # managed CachingDisabled
            },
        })
    except botocore.exceptions.ClientError as exc:
        message = exc.response.get("Error", {}).get("Message", "")
        if "must be verified" in message:
            return {"state": ACTION_NEEDED, "confirmed": True, "aws_message": message,
                    "detail": "AWS refused to create CloudFront resources: the account must be verified by AWS Support first."}
        if _error_code(exc) in ("AccessDenied", "AccessDeniedException", "UnauthorizedOperation"):
            return {"state": UNKNOWN, "confirmed": False, "aws_message": message,
                    "detail": "The connected role is not allowed to call CloudFront, so access could not be checked."}
        if distributions:
            return {"state": OK, "confirmed": True,
                    "detail": f"No account restriction detected, and this account already serves "
                              f"{_fmt(distributions)} CloudFront distribution(s)."}
        return {"state": OK, "confirmed": False,
                "detail": "No account restriction detected: AWS accepted the account and only rejected Infra Genie's deliberately invalid check request."}
    dist_id = (response.get("Distribution") or {}).get("Id", "")
    logger.error("[READINESS] CloudFront access check unexpectedly created distribution %s", dist_id)
    return {"state": OK, "confirmed": True, "probe_distribution_id": dist_id,
            "detail": f"CloudFront is enabled. Note: the access check created disabled distribution {dist_id}; it costs nothing and can be deleted."}


def check_cloudfront_access(env: dict[str, str]) -> dict[str, Any]:
    """_cloudfront_access for the credentials of a worker's subprocess env."""
    session = boto3.Session(aws_access_key_id=env["AWS_ACCESS_KEY_ID"],
                            aws_secret_access_key=env["AWS_SECRET_ACCESS_KEY"],
                            aws_session_token=env.get("AWS_SESSION_TOKEN") or None)
    cloudfront = session.client("cloudfront", region_name=GLOBAL_REGION)
    return _cloudfront_access(cloudfront, _distribution_count(cloudfront))


def _role_exists(session: boto3.Session, role_name: str) -> bool:
    iam = session.client("iam", region_name=GLOBAL_REGION)
    try:
        iam.get_role(RoleName=role_name)
        return True
    except botocore.exceptions.ClientError as exc:
        if _error_code(exc) == "NoSuchEntity":
            return False
        raise


def _ses_account(session: boto3.Session, region: str) -> dict[str, Any]:
    account = session.client("sesv2", region_name=region).get_account()
    review = (account.get("Details") or {}).get("ReviewDetails") or {}
    return {"production_access": bool(account.get("ProductionAccessEnabled")),
            "review_status": review.get("Status"), "case_id": review.get("CaseId"),
            "max_24h": (account.get("SendQuota") or {}).get("Max24HourSend")}


def support_api_available(session: boto3.Session) -> Optional[bool]:
    """True on Business / Enterprise support (Support API usable), False on
    Basic / Developer, None when the role may not call it."""
    try:
        session.client("support", region_name=GLOBAL_REGION).describe_severity_levels(language="en")
        return True
    except botocore.exceptions.ClientError as exc:
        if _error_code(exc) == "SubscriptionRequiredException":
            return False
        logger.warning("[READINESS] support API check failed: %s", _error_message(exc))
        return None
    except Exception as exc:
        logger.warning("[READINESS] support API check failed: %s", exc)
        return None


# ── Evaluation (pure) ─────────────────────────────────────────────────────────

def desired_quota_value(current: float, usage: float, needed: float, recommended: Optional[float] = None) -> int:
    """What to ask AWS for: room for this deployment twice over (or the
    recommended production value), and always more than today's quota."""
    target = max(usage + needed * 2, recommended or 0)
    return int(max(math.floor(current) + 1, math.ceil(target)))


def evaluate(
    facts: Optional[dict[str, Any]],
    demand: dict[str, Any],
    *,
    target: Optional[dict[str, Any]] = None,
    requests: Optional[list[dict[str, Any]]] = None,
    cloudfront_failure_at: Optional[str] = None,
) -> dict[str, Any]:
    """Checks for one deployment (demand) against the account's facts.

    requests              serialized AWSServiceRequest rows (newest first);
                          the latest per requirement is attached to its check.
    cloudfront_failure_at ISO time of the newest deployment that failed because
                          CloudFront is not enabled; overrides an inconclusive check.
    """
    facts = facts if facts and facts.get("version") == FACTS_VERSION else {}
    latest: dict[str, dict[str, Any]] = {}
    for req in requests or []:
        latest.setdefault(req["requirement_key"], req)

    checks: list[dict[str, Any]] = []
    for qid, need in demand.get("quota_needs", {}).items():
        if qid in QUOTAS:
            checks.append(_quota_check(qid, need, facts))
    if demand.get("instance_types"):
        checks.append(_instance_type_check(demand, facts))
    services = _service_rows(demand, facts)
    if any(s["available"] is not None or s["ssm"] for s in services):
        checks.append(_region_services_check(services, facts))
    for key, used_by in demand.get("account_needs", {}).items():
        check = _account_check(key, facts, cloudfront_failure_at)
        check["used_by"] = used_by
        checks.append(check)

    for check in checks:
        request = latest.get(check["key"])
        check["request"] = request
        if request and request["status"] in OPEN_STATUSES and check["status"] not in (OK,):
            check["status"] = IN_PROGRESS
        if check["status"] == OK:
            check["fix"] = None

    counts = {s: sum(1 for c in checks if c["status"] == s) for s in (OK, WARNING, ACTION_NEEDED, IN_PROGRESS, UNKNOWN)}
    if not facts:
        overall = "not_checked"
    elif counts[ACTION_NEEDED]:
        overall = "blocked"
    elif counts[IN_PROGRESS]:
        overall = "waiting_on_aws"
    elif counts[WARNING] or counts[UNKNOWN]:
        overall = "ready_with_warnings"
    else:
        overall = "ready"

    profile = infra_profiles.normalize(demand.get("profile"))
    return {
        "target": {**(target or {}), "profile": profile, "profile_label": infra_profiles.LABELS[profile],
                   "resource_count": demand.get("resource_count", 0)},
        "checked_at": facts.get("checked_at"),
        "account_id": facts.get("account_id"),
        "region": facts.get("region"),
        "support_api": facts.get("support_api"),
        "overall": overall,
        "counts": counts,
        "checks": checks,
        "services": services,
        "assumptions": demand.get("assumptions", []),
    }


def _check(key: str, title: str, category: str, why: str, used_by: Optional[list[str]] = None) -> dict[str, Any]:
    return {"key": key, "title": title, "category": category, "why": why, "used_by": used_by or [],
            "notes": [], "quota": None, "fix": None, "status": UNKNOWN, "summary": "", "detail": ""}


def _ec2_needed(need: dict[str, Any], facts: dict[str, Any]) -> tuple[float, list[str]]:
    total, notes = 0.0, []
    for cap in need.get("ec2", []):
        vcpus = (facts.get("instance_types") or {}).get(cap["instance_type"], {}).get("vcpus")
        if vcpus is None:
            vcpus = 2
            notes.append(f"vCPUs of {cap['instance_type']} unknown; assumed 2.")
        total += vcpus * cap["instances"]
        notes.append(f"{cap['instances']} × {cap['instance_type']} ({vcpus} vCPU) for {', '.join(cap['used_by'])}")
    return total, notes


def _quota_check(qid: str, need: dict[str, Any], facts: dict[str, Any]) -> dict[str, Any]:
    spec = QUOTAS[qid]
    check = _check(f"quota:{qid}", spec["title"], spec["category"], spec["why"], need.get("used_by"))
    needed = float(need.get("needed") or 0)
    notes = list(need.get("notes") or [])
    if need.get("ec2"):
        needed, ec2_notes = _ec2_needed(need, facts)
        notes += ec2_notes
    check["notes"] = notes
    recommended = need.get("recommended")
    quota = (facts.get("quotas") or {}).get(qid)
    if not quota or quota.get("value") is None:
        check.update(status=UNKNOWN, summary="Not checked yet." if not facts else "Could not read this quota from AWS.",
                     detail="" if not facts else "Run Re-check. If it keeps failing, the connected role may lack Service Quotas permissions.")
        return check

    value = float(quota["value"])
    usage = quota.get("usage")
    counts_usage = quota.get("usage_mode") != "none"
    used = float(usage) if (usage is not None and counts_usage) else 0.0
    available = max(value - used, 0.0)
    pending = quota.get("pending_request")
    unit = f" {spec['unit']}" if spec.get("unit") else ""
    check["quota"] = {
        "service_code": quota["service_code"], "quota_code": quota["quota_code"], "name": quota["name"],
        "value": value, "usage": usage if counts_usage else None, "needed": needed, "available": available,
        "recommended": recommended, "adjustable": quota["adjustable"], "pending_aws_request": pending,
        "console_url": QUOTAS_CONSOLE.format(region=quota_region(qid, facts.get("region") or GLOBAL_REGION),
                                             service=quota["service_code"], quota=quota["quota_code"]),
    }
    usage_note = " (current usage unknown, assumed 0)" if counts_usage and usage is None else ""
    free_text = (f"{_fmt(available)} of {_fmt(value)}{unit} free{usage_note}" if counts_usage
                 else f"Limit is {_fmt(value)}{unit}")
    desired = desired_quota_value(value, used, needed, recommended)

    if available >= needed:
        below_recommended = bool(recommended and value < recommended)
        thin = available < needed * 2
        check.update(
            status=WARNING if (thin or below_recommended) else OK,
            summary=f"{free_text}; this deployment needs {_fmt(needed)}.",
            detail=(f"Below the {_fmt(recommended)} recommended for production traffic; requests beyond the limit are throttled."
                    if below_recommended else
                    "Enough for one deployment, but a second deployment or a scale-up would hit the limit."
                    if thin else ""),
        )
        if (thin or below_recommended) and quota["adjustable"] and not pending:
            check["fix"] = _quota_fix(quota, desired, value)
        return check

    if pending:
        check.update(status=IN_PROGRESS,
                     summary=f"{free_text}; needs {_fmt(needed)}. An increase to {_fmt(pending.get('desired_value'))} is already pending in AWS.",
                     detail="AWS is reviewing an existing increase request for this quota.")
        return check

    check.update(status=ACTION_NEEDED, summary=f"{free_text}; this deployment needs {_fmt(needed)}.",
                 detail="The deployment would fail while creating these resources.")
    if quota["adjustable"]:
        check["fix"] = _quota_fix(quota, desired, value)
    else:
        check["fix"] = {"type": "manual", "label": "Free up capacity",
                        "description": "AWS does not allow increasing this quota. Delete unused resources of this type, then check again."}
    return check


def _quota_fix(quota: dict[str, Any], desired: int, value: float) -> dict[str, Any]:
    return {
        "type": "quota_increase",
        "label": f"Request increase to {desired}",
        "desired_value": desired,
        "description": (f"Infra Genie files a Service Quotas request in your account to raise "
                        f"\"{quota['name']}\" from {_fmt(value)} to {desired}. Small increases are often "
                        "approved automatically within minutes; otherwise AWS opens a support case, "
                        "which Infra Genie tracks here."),
    }


def _instance_type_check(demand: dict[str, Any], facts: dict[str, Any]) -> dict[str, Any]:
    types = demand["instance_types"]
    used_by = sorted({a for need in demand["quota_needs"].values() for c in need.get("ec2", []) for a in c["used_by"]})
    check = _check("instance_types", "EC2 instance types offered in this region", "Compute",
                   "Every instance type in the Terraform must be offered in the account's region.", used_by)
    info = facts.get("instance_types") or {}
    missing = [t for t in types if info.get(t, {}).get("offered") is False]
    unknown = [t for t in types if info.get(t, {}).get("offered") is None]
    if missing:
        check.update(status=ACTION_NEEDED, summary=f"Not offered in {facts.get('region')}: {', '.join(missing)}.",
                     detail="Change the instance type in the deployment's Terraform (or regenerate the plan) to one this region offers.")
        check["fix"] = {"type": "manual", "label": "Change instance type", "description": check["detail"]}
    elif unknown:
        check.update(status=UNKNOWN, summary=f"Not checked yet: {', '.join(unknown)}.")
    else:
        check.update(status=OK, summary=f"Offered: {', '.join(types)}.")
    return check


def _service_rows(demand: dict[str, Any], facts: dict[str, Any]) -> list[dict[str, Any]]:
    offered = facts.get("region_services")
    rows = []
    for s in demand.get("services", []):
        available = None if (not s.get("ssm") or offered is None) else s["ssm"] in offered
        rows.append({**s, "available": available})
    return rows


def _region_services_check(services: list[dict[str, Any]], facts: dict[str, Any]) -> dict[str, Any]:
    check = _check("region_services", f"Services available in {facts.get('region') or 'the region'}", "Region",
                   "Every AWS service this deployment uses must exist in the account's region.",
                   sorted({a for s in services for a in s["resources"]}))
    missing = [s["label"] for s in services if s["available"] is False]
    if facts.get("region_services") is None:
        check.update(status=UNKNOWN, summary="Not checked yet." if not facts else "Could not read the region's service list.")
    elif missing:
        check.update(status=ACTION_NEEDED, summary=f"Not available in {facts.get('region')}: {', '.join(missing)}.",
                     detail="Deploy to a region that offers these services, or regenerate the plan without them.")
        check["fix"] = {"type": "manual", "label": "Choose another region", "description": check["detail"]}
    else:
        check.update(status=OK, summary=f"All {sum(1 for s in services if s['available'])} regional services used are available.")
    return check


def _account_check(key: str, facts: dict[str, Any], cloudfront_failure_at: Optional[str]) -> dict[str, Any]:
    if key.startswith("slr:"):
        service = key[4:]
        role, label, why = SERVICE_LINKED_ROLES.get(service, (None, service, ""))
        check = _check(key, f"Service-linked role for {label}", "Account setup", why)
        exists = (facts.get("service_linked_roles") or {}).get(service)
        if exists is None:
            check.update(status=UNKNOWN, summary="Not checked yet." if not facts else "Could not check IAM for the role.")
        elif exists:
            check.update(status=OK, summary=f"{role} exists.")
        else:
            check.update(status=ACTION_NEEDED, summary=f"{role} does not exist yet.", detail=why)
            check["fix"] = {"type": "auto_fix", "label": "Create the role",
                            "description": f"Infra Genie creates the AWS-managed {role} role (iam:CreateServiceLinkedRole for {service}). It is free and only {label} can use it."}
        return check

    title, category, why = ACCOUNT_CHECKS.get(key, (key, "Account setup", ""))
    check = _check(key, title, category, why)

    if key == "cloudfront_access":
        cf = facts.get("cloudfront") or {}
        state = cf.get("state", UNKNOWN)
        detail = cf.get("detail", "")
        if cloudfront_failure_at and cloudfront_failure_at > (facts.get("checked_at") or "") and not cf.get("confirmed"):
            state = ACTION_NEEDED
            detail = "A deployment to this account failed because AWS has not enabled CloudFront for it yet."
        check.update(status=state, detail=detail, summary={
            OK: "CloudFront distributions can be created." if cf.get("confirmed") else "No restriction detected.",
            ACTION_NEEDED: "AWS must verify this account before CloudFront can be used.",
        }.get(state, "Not checked yet." if not cf else "Could not check CloudFront access."))
        if state == ACTION_NEEDED:
            via_api = facts.get("support_api") is True
            check["fix"] = {
                "type": "support_case",
                "label": "Request CloudFront access",
                "channel": "support_api" if via_api else "console",
                "description": (
                    "Infra Genie opens an AWS Support case asking AWS to verify the account for CloudFront, then tracks it and shows you AWS's replies."
                    if via_api else
                    "Your account is on the Basic support plan, so AWS only accepts this request from the AWS console. "
                    "Infra Genie prepares the full case text; you paste it into AWS Support Center and give us the case ID so we can track it."),
                "inputs": [
                    {"name": "subject", "label": "Subject", "value": cloudfront_case_subject(facts.get("account_id", "")), "required": True},
                    {"name": "body", "label": "Message to AWS Support", "multiline": True, "required": True,
                     "value": cloudfront_case_body(facts.get("account_id", ""), facts.get("region", ""), cf.get("aws_message"))},
                ],
            }
        return check

    if key == "ses_production_access":
        ses = facts.get("ses")
        if not ses:
            check.update(status=UNKNOWN, summary="Not checked yet." if not facts else "Could not read the SES account.")
        elif ses.get("production_access"):
            check.update(status=OK, summary=f"Production access enabled ({_fmt(ses.get('max_24h'))} emails / 24h).")
        elif ses.get("review_status") == "PENDING":
            check.update(status=IN_PROGRESS, summary="AWS is reviewing a production access request.")
        else:
            check.update(status=ACTION_NEEDED, summary="The account is in the SES sandbox.",
                         detail="Emails to unverified recipients will be rejected until AWS grants production access."
                         + (" A previous request was denied; explain the use case in more detail." if ses.get("review_status") == "DENIED" else ""))
            check["fix"] = {
                "type": "ses_production",
                "label": "Request production access",
                "description": "Infra Genie submits the SES production access request through the SES API (works on every support plan). AWS usually answers within 24 hours.",
                "inputs": [
                    {"name": "website_url", "label": "Website URL", "value": "", "required": True,
                     "placeholder": "https://your-app.example.com"},
                    {"name": "mail_type", "label": "Mail type", "value": "TRANSACTIONAL", "options": ["TRANSACTIONAL", "MARKETING"]},
                    {"name": "use_case", "label": "How you send email", "multiline": True, "required": True,
                     "value": ses_use_case_text()},
                ],
            }
        return check

    if key == "default_vpc":
        exists = facts.get("default_vpc")
        if exists is None:
            check.update(status=UNKNOWN, summary="Not checked yet." if not facts else "Could not check for a default VPC.")
        elif exists:
            check.update(status=OK, summary=f"The default VPC exists in {facts.get('region', 'this region')}.")
        else:
            check.update(status=ACTION_NEEDED, summary=f"There is no default VPC in {facts.get('region', 'this region')}.")
            check["fix"] = {"type": "auto_fix", "label": "Create default VPC",
                            "description": "Infra Genie runs ec2:CreateDefaultVpc, which recreates the standard default VPC with one public subnet per availability zone. It is free."}
        return check

    return check


# ── Request text ──────────────────────────────────────────────────────────────

def cloudfront_case_subject(account_id: str) -> str:
    return f"Please enable Amazon CloudFront for account {account_id}"


def cloudfront_case_body(account_id: str, region: str, aws_message: Optional[str] = None) -> str:
    error = aws_message or "Your account must be verified before you can add new CloudFront resources."
    return (
        "Hello AWS Support,\n\n"
        f"Please verify AWS account {account_id} so that it can create Amazon CloudFront distributions.\n\n"
        f"Creating a distribution currently fails with:\n\"{error}\"\n\n"
        "Use case: we are deploying a production web application. CloudFront serves the "
        "static frontend from a private S3 bucket and provides the HTTPS endpoint in front of our "
        f"application in {region or 'our primary region'}. All resources are created "
        "with Terraform through our deployment platform (Infra Genie).\n\n"
        "Expected usage: a small number of distributions per environment with regular web traffic.\n\n"
        "Thank you."
    )


def ses_use_case_text() -> str:
    return (
        "We send transactional email only: account sign-up confirmation, password resets and "
        "notifications that users trigger themselves. Recipients are our registered users who "
        "opted in. We process bounces and complaints automatically and remove those addresses, "
        "and every message includes our contact details."
    )


def manual_case_url() -> str:
    return SUPPORT_CONSOLE_CREATE_CASE + "?issueType=customer-service"


def case_console_url(display_case_id: Optional[str]) -> Optional[str]:
    return SUPPORT_CONSOLE_CASE.format(case=display_case_id) if display_case_id else None


# ── Filing a confirmed request (blocking boto3) ───────────────────────────────

class RequestError(Exception):
    """A confirmed fix could not be filed; message is shown to the user."""


def file_quota_increase(session: boto3.Session, *, region: str, qid: str, desired_value: float) -> dict[str, Any]:
    spec = QUOTAS[qid]
    api_region = quota_region(qid, region)
    sq = session.client("service-quotas", region_name=api_region)
    quota = _resolve_quota(sq, spec, {}, api_region)
    service_code, quota_code = quota["service_code"], quota["quota_code"]
    if desired_value <= (quota["value"] or 0):
        raise RequestError(f"The quota is already {_fmt(quota['value'])}; ask for more than that.")
    base = {"api_region": api_region, "service_code": service_code, "quota_code": quota_code,
            "quota_name": quota["name"], "current_value": quota["value"]}
    try:
        result = sq.request_service_quota_increase(
            ServiceCode=service_code, QuotaCode=quota_code, DesiredValue=float(desired_value))["RequestedQuota"]
    except botocore.exceptions.ClientError as exc:
        code = _error_code(exc)
        if code == "ResourceAlreadyExistsException":
            pending = _pending_quota_request(sq, service_code, quota_code)
            if pending:  # track the request already open in AWS instead of failing
                return {**base, "aws_request_id": pending["id"], "aws_status": pending["status"],
                        "status": _QUOTA_STATUS.get(pending["status"], PENDING), "aws_case_id": pending.get("case_id"),
                        "desired_value": pending.get("desired_value") or desired_value,
                        "note": "An increase for this quota was already open in AWS; Infra Genie is tracking that request."}
        hints = {
            "QuotaExceededException": "AWS limits how many quota increase requests can be open at once. Wait for one to finish, then try again.",
            "DependencyAccessDeniedException": "The connected role cannot create the service-linked role Service Quotas needs (iam:CreateServiceLinkedRole).",
            "AccessDeniedException": "The connected role is not allowed to request quota increases (servicequotas:RequestServiceQuotaIncrease).",
            "IllegalArgumentException": "AWS rejected the requested value.",
        }
        raise RequestError(f"{hints.get(code, 'AWS rejected the request.')} ({_error_message(exc)})") from exc
    return {**base, "aws_request_id": result.get("Id"), "aws_status": result.get("Status"),
            "status": _QUOTA_STATUS.get(result.get("Status", ""), SUBMITTED), "aws_case_id": result.get("CaseId") or None,
            "desired_value": _num(result.get("DesiredValue")) or desired_value}


def file_support_case(session: boto3.Session, *, subject: str, body: str) -> dict[str, Any]:
    """Open a CloudFront case through the Support API (Business support or higher)."""
    support = session.client("support", region_name=GLOBAL_REGION)
    services = support.describe_services(language="en").get("services", [])
    service = next((s for s in services if "cloudfront" in (s.get("code", "") + s.get("name", "")).lower()), None)
    if not service:
        raise RequestError("AWS Support did not list CloudFront as a service for this account.")
    categories = service.get("categories") or []
    category = next((c for c in categories if "general" in (c.get("code", "") + c.get("name", "")).lower()),
                    categories[0] if categories else {"code": "other"})
    try:
        case_id = support.create_case(subject=subject[:250], communicationBody=body, serviceCode=service["code"],
                                      categoryCode=category["code"], severityCode="low", issueType="technical",
                                      language="en")["caseId"]
    except botocore.exceptions.ClientError as exc:
        if _error_code(exc) == "SubscriptionRequiredException":
            raise RequestError("This account's support plan does not include the AWS Support API. "
                               "File the case from the AWS console instead.") from exc
        raise RequestError(f"AWS Support rejected the case. ({_error_message(exc)})") from exc
    case = _describe_case(support, case_id) or {}
    return {"aws_case_id": case_id, "display_case_id": case.get("displayId"),
            "aws_status": case.get("status", "opened"), "status": SUBMITTED}


def file_ses_production_access(session: boto3.Session, *, region: str, website_url: str,
                               use_case: str, mail_type: str = "TRANSACTIONAL") -> dict[str, Any]:
    sesv2 = session.client("sesv2", region_name=region)
    try:
        sesv2.put_account_details(MailType=mail_type if mail_type in ("TRANSACTIONAL", "MARKETING") else "TRANSACTIONAL",
                                  WebsiteURL=website_url, ContactLanguage="EN", UseCaseDescription=use_case,
                                  ProductionAccessEnabled=True)
    except botocore.exceptions.ClientError as exc:
        raise RequestError(f"SES did not accept the request. ({_error_message(exc)})") from exc
    account = _ses_account(session, region)
    return {"status": _SES_STATUS.get(account.get("review_status") or "", SUBMITTED),
            "aws_status": account.get("review_status"), "aws_case_id": account.get("case_id")}


def apply_auto_fix(session: boto3.Session, *, region: str, key: str) -> dict[str, Any]:
    if key.startswith("slr:"):
        service = key[4:]
        role = SERVICE_LINKED_ROLES.get(service, (service,))[0]
        iam = session.client("iam", region_name=GLOBAL_REGION)
        try:
            iam.create_service_linked_role(AWSServiceName=service)
            note = f"Created {role}."
        except botocore.exceptions.ClientError as exc:
            if "taken" in _error_message(exc) or _error_code(exc) == "EntityAlreadyExists":
                note = f"{role} already existed."
            else:
                raise RequestError(f"Could not create {role}. ({_error_message(exc)})") from exc
        return {"status": RESOLVED, "note": note}
    if key == "default_vpc":
        ec2 = session.client("ec2", region_name=region)
        try:
            note = f"Created default VPC {ec2.create_default_vpc()['Vpc']['VpcId']} in {region}."
        except botocore.exceptions.ClientError as exc:
            if _error_code(exc) != "DefaultVpcAlreadyExists":
                raise RequestError(f"Could not create the default VPC. ({_error_message(exc)})") from exc
            note = "A default VPC already existed."
        return {"status": RESOLVED, "note": note}
    raise RequestError(f"No automatic fix for {key}.")


def reply_to_case(session: boto3.Session, *, case_id: str, message: str) -> None:
    try:
        session.client("support", region_name=GLOBAL_REGION).add_communication_to_case(
            caseId=case_id, communicationBody=message)
    except botocore.exceptions.ClientError as exc:
        raise RequestError(f"AWS Support did not accept the reply. ({_error_message(exc)})") from exc


# ── Tracking (blocking boto3) ─────────────────────────────────────────────────

def refresh_request(session: boto3.Session, request: dict[str, Any], *, support_api: Optional[bool]) -> dict[str, Any]:
    """Poll AWS for a filed request. Returns the fields to update (may be empty).

    `request` is a serialized AWSServiceRequest; its `region` is the region the
    request was filed in.
    """
    updates: dict[str, Any] = {}
    case_id = request.get("aws_case_id")

    if request["kind"] == "quota_increase" and request.get("aws_request_id"):
        sq = session.client("service-quotas", region_name=request.get("region") or GLOBAL_REGION)
        quota = sq.get_requested_service_quota_change(RequestId=request["aws_request_id"])["RequestedQuota"]
        updates["aws_status"] = quota.get("Status", "")
        updates["status"] = _QUOTA_STATUS.get(updates["aws_status"], request["status"])
        if quota.get("CaseId"):
            case_id = updates["aws_case_id"] = quota["CaseId"]

    if request["kind"] == "ses_production":
        account = _ses_account(session, request.get("region") or GLOBAL_REGION)
        updates["aws_status"] = account.get("review_status")
        if account.get("production_access"):
            updates["status"] = APPROVED
        elif account.get("review_status") in _SES_STATUS:
            updates["status"] = _SES_STATUS[account["review_status"]]
        if account.get("case_id"):
            case_id = updates["aws_case_id"] = account["case_id"]

    if case_id and support_api:
        support = session.client("support", region_name=GLOBAL_REGION)
        case = _describe_case(support, case_id)
        if case:
            updates["display_case_id"] = case.get("displayId")
            case_status = _CASE_STATUS.get(case.get("status", ""), PENDING)
            updates["communications"] = _communications(support, case_id)
            if request["kind"] == "support_case":
                updates["aws_status"] = case.get("status")
                updates["status"] = case_status
            elif case_status == ACTION_REQUIRED and updates.get("status") in (PENDING, CASE_OPENED, SUBMITTED, None):
                updates["status"] = ACTION_REQUIRED

    # CloudFront: the requirement itself says when it is done, case readable
    # or not. An inconclusive probe only proves it if AWS had confirmed the
    # block when the request was filed.
    if request["requirement_key"] == "cloudfront_access" and request.get("status") in OPEN_STATUSES:
        cloudfront = session.client("cloudfront", region_name=GLOBAL_REGION)
        access = _cloudfront_access(cloudfront, _distribution_count(cloudfront))
        block_was_confirmed = any(e.get("cloudfront_block_confirmed") for e in request.get("events") or [])
        if access.get("state") == OK and (access.get("confirmed") or block_was_confirmed):
            updates["status"] = RESOLVED
            updates["note"] = "CloudFront is now enabled for this account."

    return updates


def _describe_case(support, case_id: str) -> Optional[dict[str, Any]]:
    cases = support.describe_cases(caseIdList=[case_id], includeResolvedCases=True,
                                   includeCommunications=False).get("cases", [])
    return cases[0] if cases else None


def _communications(support, case_id: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for page in support.get_paginator("describe_communications").paginate(caseId=case_id):
        for c in page.get("communications", []):
            sender = c.get("submittedBy", "")
            items.append({"at": c.get("timeCreated", ""), "from": sender,
                          "from_aws": "amazon" in sender.lower(), "body": c.get("body", "")})
    items.sort(key=lambda c: c["at"])
    return items
