"""What a deployment will ask AWS for, read from its Terraform.

The deployment's AWS services are whatever its Terraform declares: a vetted
template or whatever the LLM generator decided. This module reads the
Terraform files (no Terraform CLI, no AWS calls) and turns them into a
*demand*: every AWS service used, how much quota-limited capacity it consumes
(vCPUs per EC2 family, Fargate vCPUs, Lambda concurrency, NAT gateways, ...),
and which account-level prerequisites it depends on (CloudFront verification,
service-linked roles, SES production access, default VPC).

aws_readiness.collect_facts() fetches exactly what a demand needs from AWS and
aws_readiness.evaluate() compares the two.

The parser is deliberately small: it reads top-level resource / data /
module / variable blocks and literal attribute values. Anything it cannot
resolve (count = length(var.x), for_each over a map, ...) is counted once and
listed in `assumptions` so the UI can say so.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from typing import Any, Iterable, Optional

from deployment import infra_profiles

# ── Services ──────────────────────────────────────────────────────────────────
# Terraform resource-type prefix -> (display label, SSM global-infrastructure
# service id used to check regional availability; None = global or unknown).
# Longest prefix wins.
_SERVICES: list[tuple[str, str, Optional[str]]] = [
    ("aws_api_gateway_", "Amazon API Gateway (REST)", "apigateway"),
    ("aws_apigatewayv2_", "Amazon API Gateway (HTTP / WebSocket)", "apigateway"),
    ("aws_appautoscaling_", "Application Auto Scaling", "application-autoscaling"),
    ("aws_autoscaling_", "EC2 Auto Scaling", "autoscaling"),
    ("aws_launch_template", "EC2 Auto Scaling", "autoscaling"),
    ("aws_launch_configuration", "EC2 Auto Scaling", "autoscaling"),
    ("aws_cloudfront_", "Amazon CloudFront", None),
    ("aws_cloudwatch_event_", "Amazon EventBridge", "events"),
    ("aws_scheduler_", "EventBridge Scheduler", "scheduler"),
    ("aws_cloudwatch_", "Amazon CloudWatch", "cloudwatch"),
    ("aws_cognito_", "Amazon Cognito", "cognito-idp"),
    ("aws_db_", "Amazon RDS", "rds"),
    ("aws_rds_", "Amazon Aurora / RDS", "rds"),
    ("aws_docdb_", "Amazon DocumentDB", "docdb"),
    ("aws_dynamodb_", "Amazon DynamoDB", "dynamodb"),
    ("aws_ecr_", "Amazon ECR", "ecr"),
    ("aws_ecs_", "Amazon ECS", "ecs"),
    ("aws_efs_", "Amazon EFS", "efs"),
    ("aws_eks_", "Amazon EKS", "eks"),
    ("aws_elasticache_", "Amazon ElastiCache", "elasticache"),
    ("aws_memorydb_", "Amazon MemoryDB", "memorydb"),
    ("aws_elastic_beanstalk_", "AWS Elastic Beanstalk", "elasticbeanstalk"),
    ("aws_opensearch_", "Amazon OpenSearch Service", "es"),
    ("aws_elasticsearch_", "Amazon OpenSearch Service", "es"),
    ("aws_lb", "Elastic Load Balancing", "elb"),
    ("aws_alb", "Elastic Load Balancing", "elb"),
    ("aws_elb", "Elastic Load Balancing", "elb"),
    ("aws_lambda_", "AWS Lambda", "lambda"),
    ("aws_sfn_", "AWS Step Functions", "stepfunctions"),
    ("aws_sqs_", "Amazon SQS", "sqs"),
    ("aws_sns_", "Amazon SNS", "sns"),
    ("aws_sesv2_", "Amazon SES", "ses"),
    ("aws_ses_", "Amazon SES", "ses"),
    ("aws_s3_", "Amazon S3", "s3"),
    ("aws_secretsmanager_", "AWS Secrets Manager", "secretsmanager"),
    ("aws_ssm_", "AWS Systems Manager", "ssm"),
    ("aws_kms_", "AWS KMS", "kms"),
    ("aws_acm_", "AWS Certificate Manager", "acm"),
    ("aws_route53_", "Amazon Route 53", None),
    ("aws_wafv2_", "AWS WAF", None),
    ("aws_kinesis_firehose_", "Amazon Data Firehose", "firehose"),
    ("aws_kinesis_", "Amazon Kinesis", "kinesis"),
    ("aws_msk_", "Amazon MSK", "kafka"),
    ("aws_mq_", "Amazon MQ", "mq"),
    ("aws_neptune_", "Amazon Neptune", "neptune"),
    ("aws_redshift_", "Amazon Redshift", "redshift"),
    ("aws_glue_", "AWS Glue", "glue"),
    ("aws_athena_", "Amazon Athena", "athena"),
    ("aws_batch_", "AWS Batch", "batch"),
    ("aws_apprunner_", "AWS App Runner", "apprunner"),
    ("aws_amplify_", "AWS Amplify", "amplify"),
    ("aws_appsync_", "AWS AppSync", "appsync"),
    ("aws_bedrock", "Amazon Bedrock", "bedrock"),
    ("aws_sagemaker_", "Amazon SageMaker", "sagemaker"),
    ("aws_iam_", "AWS IAM", None),
    ("aws_cloudtrail", "AWS CloudTrail", "cloudtrail"),
    ("aws_xray_", "AWS X-Ray", "xray"),
    # Networking last: aws_vpc_endpoint etc. all belong to VPC.
    ("aws_vpc", "Amazon VPC", "vpc"),
    ("aws_subnet", "Amazon VPC", "vpc"),
    ("aws_route", "Amazon VPC", "vpc"),
    ("aws_internet_gateway", "Amazon VPC", "vpc"),
    ("aws_nat_gateway", "Amazon VPC", "vpc"),
    ("aws_eip", "Amazon EC2", "ec2"),
    ("aws_security_group", "Amazon VPC", "vpc"),
    ("aws_network_", "Amazon VPC", "vpc"),
    ("aws_default_", "Amazon VPC", "vpc"),
    ("aws_instance", "Amazon EC2", "ec2"),
    ("aws_spot_", "Amazon EC2", "ec2"),
    ("aws_key_pair", "Amazon EC2", "ec2"),
    ("aws_ebs_", "Amazon EC2", "ec2"),
    ("aws_ami", "Amazon EC2", "ec2"),
]
_SERVICES.sort(key=lambda s: len(s[0]), reverse=True)


def service_for(resource_type: str) -> tuple[str, str, Optional[str]]:
    """(service key, label, ssm id) for a Terraform resource type."""
    for prefix, label, ssm in _SERVICES:
        if resource_type.startswith(prefix):
            return label.lower().replace(" ", "_"), label, ssm
    # Unknown to the catalog: still shown, named after the type.
    stem = resource_type.removeprefix("aws_").split("_")[0]
    return f"aws_{stem}", f"AWS {stem.upper() if len(stem) <= 4 else stem.title()}", None


# ── EC2 instance families -> On-Demand vCPU quota ─────────────────────────────

def ec2_family_quota(instance_type: str) -> str:
    """Quota id (see aws_readiness.QUOTAS) that an instance type's vCPUs count against."""
    family = instance_type.split(".")[0].lower()
    for prefix, quota in (("inf", "ec2_vcpu_inf"), ("trn", "ec2_vcpu_trn"), ("dl", "ec2_vcpu_dl"),
                          ("vt", "ec2_vcpu_g"), ("g", "ec2_vcpu_g"), ("p", "ec2_vcpu_p"),
                          ("x", "ec2_vcpu_x"), ("f", "ec2_vcpu_f")):
        if family.startswith(prefix):
            return quota
    return "ec2_vcpu_standard"


# ── HCL reading ───────────────────────────────────────────────────────────────

_BLOCK_START = re.compile(r'^[ \t]*(resource|data|module|variable)\s+"([^"]+)"(?:\s+"([^"]+)")?\s*\{', re.M)


def _block_body(source: str, start: int) -> tuple[str, int]:
    """Body of the block whose opening brace ends at `start`; skips strings and comments."""
    depth, i, n = 1, start, len(source)
    while i < n and depth:
        ch = source[i]
        if ch == '"':
            i += 1
            while i < n and source[i] != '"':
                i += 2 if source[i] == "\\" else 1
        elif ch == "#" or source.startswith("//", i):
            while i < n and source[i] != "\n":
                i += 1
        elif source.startswith("/*", i):
            end = source.find("*/", i + 2)
            i = n if end < 0 else end + 1
        elif source.startswith("<<", i):
            marker = re.match(r"<<-?(\w+)", source[i:])
            if marker:
                end = re.search(rf"^\s*{marker.group(1)}\s*$", source[i + marker.end():], re.M)
                i = n if not end else i + marker.end() + end.end()
                continue
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        i += 1
    return source[start:i - 1], i


def parse_blocks(files: dict[str, str]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for filename, source in (files or {}).items():
        if not isinstance(source, str) or not filename.endswith(".tf"):
            continue
        pos = 0
        while True:
            m = _BLOCK_START.search(source, pos)
            if not m:
                break
            body, pos = _block_body(source, m.end())
            kind, first, second = m.group(1), m.group(2), m.group(3)
            out[kind].append({"type": first if second else None, "name": second or first, "body": body})
    return out


def _tfvars(files: dict[str, str]) -> dict[str, str]:
    values: dict[str, str] = {}
    for filename, source in (files or {}).items():
        if isinstance(source, str) and filename.endswith(".tfvars"):
            for key, raw in re.findall(r'(?m)^\s*([A-Za-z_][\w-]*)\s*=\s*(.+?)\s*$', source):
                values[key] = raw
    return values


class _Resolver:
    """Literal attribute values, following var.x to its default / tfvars value."""

    def __init__(self, blocks: dict[str, list[dict[str, Any]]], tfvars: dict[str, str]):
        self.vars: dict[str, str] = {}
        for var in blocks.get("variable", []):
            raw = _raw_attr(var["body"], "default")
            if raw is not None:
                self.vars[var["name"]] = raw
        self.vars.update(tfvars)

    def raw(self, body: str, key: str) -> Optional[str]:
        value = _raw_attr(body, key)
        for _ in range(3):
            ref = re.fullmatch(r"var\.([\w-]+)", value or "")
            if not ref:
                break
            value = self.vars.get(ref.group(1))
        return value

    def text(self, body: str, key: str) -> Optional[str]:
        value = self.raw(body, key)
        if value is None:
            return None
        m = re.fullmatch(r'"([^"]*)"', value)
        return m.group(1) if m else value

    def number(self, body: str, key: str) -> Optional[float]:
        value = self.text(body, key)
        try:
            return float(value) if value is not None else None
        except ValueError:
            return None

    def strings(self, body: str, key: str) -> list[str]:
        value = self.raw(body, key) or ""
        return re.findall(r'"([^"]+)"', value)


def _raw_attr(body: str, key: str) -> Optional[str]:
    m = re.search(rf'(?m)^\s*{re.escape(key)}\s*=\s*(.+?)\s*(?:#.*|//.*)?$', body)
    return m.group(1).strip() if m else None


def _count(block: dict[str, Any], resolver: _Resolver, assumptions: list[str], address: str) -> int:
    body = block["body"]
    count = resolver.raw(body, "count")
    if count is not None:
        if re.fullmatch(r"\d+", count.strip('"')):
            return int(count.strip('"'))
        conditional = re.search(r"\?\s*(\d+)\s*:\s*(\d+)", count)
        if conditional:
            return max(int(conditional.group(1)), int(conditional.group(2)))
        listed = re.search(r"length\(\s*\[(.*?)\]\s*\)", count, re.S)
        if listed:
            return max(1, len(re.findall(r'"[^"]*"', listed.group(1))))
        assumptions.append(f"{address}: count \"{count}\" could not be resolved; counted once.")
        return 1
    for_each = resolver.raw(body, "for_each")
    if for_each is not None:
        items = re.findall(r'"[^"]*"', for_each)
        if items and ("toset" in for_each or for_each.startswith("[")):
            return len(items)
        assumptions.append(f"{address}: for_each could not be resolved; counted once.")
    return 1


# ── Demand ────────────────────────────────────────────────────────────────────

def demand_from_terraform(
    files: dict[str, str],
    *,
    profile: str,
    resource_specifications: Optional[Iterable[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Everything the readiness check needs to know about one deployment."""
    profile = infra_profiles.normalize(profile)
    blocks = parse_blocks(files)
    resolver = _Resolver(blocks, _tfvars(files))
    assumptions: list[str] = []

    resources: list[dict[str, Any]] = []
    for block in blocks.get("resource", []):
        if not (block["type"] or "").startswith("aws_"):
            continue
        address = f"{block['type']}.{block['name']}"
        resources.append({**block, "address": address,
                          "count": _count(block, resolver, assumptions, address)})
    # Types the generator declared but the parser did not find as blocks.
    found = {r["address"] for r in resources}
    for spec in resource_specifications or []:
        if isinstance(spec, dict) and str(spec.get("type", "")).startswith("aws_"):
            address = f"{spec['type']}.{spec.get('name', 'unnamed')}"
            if address not in found:
                resources.append({"type": spec["type"], "name": spec.get("name", "unnamed"),
                                  "body": "", "address": address, "count": 1})
                found.add(address)
    modules = [m for m in blocks.get("module", [])]
    for module in modules:
        source = resolver.text(module["body"], "source") or "?"
        assumptions.append(f"module.{module['name']} ({source}): resources inside modules are not inspected.")

    by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in resources:
        by_type[r["type"]].append(r)

    def addresses(*types: str) -> list[str]:
        return [r["address"] for t in types for r in by_type.get(t, [])]

    def total(*types: str) -> int:
        return sum(r["count"] for t in types for r in by_type.get(t, []))

    quota_needs: dict[str, dict[str, Any]] = {}

    def need(qid: str, amount: float, used_by: list[str], *, recommended: Optional[float] = None, note: str = "") -> None:
        entry = quota_needs.setdefault(qid, {"needed": 0.0, "recommended": None, "used_by": [], "notes": []})
        entry["needed"] += amount
        entry["used_by"] = sorted(set(entry["used_by"]) | set(used_by))
        if recommended:
            entry["recommended"] = max(entry["recommended"] or 0, recommended)
        if note:
            entry["notes"].append(note)

    # Networking
    if total("aws_vpc"):
        need("vpcs", total("aws_vpc"), addresses("aws_vpc"))
    if total("aws_internet_gateway"):
        need("internet_gateways", total("aws_internet_gateway"), addresses("aws_internet_gateway"))
    if total("aws_nat_gateway"):
        # NAT gateways are spread one per AZ; the quota is per AZ.
        need("nat_gateways", 1, addresses("aws_nat_gateway"))
    if total("aws_eip"):
        need("elastic_ips", total("aws_eip"), addresses("aws_eip"))
    for lb in by_type.get("aws_lb", []) + by_type.get("aws_alb", []):
        kind = (resolver.text(lb["body"], "load_balancer_type") or "application").lower()
        qid = {"network": "network_load_balancers", "gateway": "gateway_load_balancers"}.get(kind, "application_load_balancers")
        need(qid, lb["count"], [lb["address"]])
    if total("aws_elb"):
        need("classic_load_balancers", total("aws_elb"), addresses("aws_elb"))

    # EC2 capacity: (instance type, instances, used_by)
    ec2_capacity: list[dict[str, Any]] = []
    launch_types = {lt["name"]: resolver.text(lt["body"], "instance_type")
                    for lt in by_type.get("aws_launch_template", []) + by_type.get("aws_launch_configuration", [])}
    for inst in by_type.get("aws_instance", []):
        itype = resolver.text(inst["body"], "instance_type")
        if not itype or "${" in itype or "." not in itype:
            assumptions.append(f"{inst['address']}: instance type not literal; assumed t3.micro.")
            itype = "t3.micro"
        ec2_capacity.append({"instance_type": itype, "instances": inst["count"], "used_by": [inst["address"]]})
    for asg in by_type.get("aws_autoscaling_group", []):
        ref = re.search(r"aws_launch_(?:template|configuration)\.([\w-]+)", asg["body"])
        itype = launch_types.get(ref.group(1)) if ref else next((t for t in launch_types.values() if t), None)
        if not itype:
            assumptions.append(f"{asg['address']}: launch template instance type not found; assumed t3.micro.")
            itype = "t3.micro"
        size = resolver.number(asg["body"], "max_size") or resolver.number(asg["body"], "desired_capacity") or 1
        ec2_capacity.append({"instance_type": itype, "instances": int(size) * asg["count"], "used_by": [asg["address"]]})
    for ng in by_type.get("aws_eks_node_group", []):
        types = resolver.strings(ng["body"], "instance_types") or ["t3.medium"]
        size = resolver.number(ng["body"], "max_size") or resolver.number(ng["body"], "desired_size") or 2
        ec2_capacity.append({"instance_type": types[0], "instances": int(size) * ng["count"], "used_by": [ng["address"]]})
    for cap in ec2_capacity:
        quota_needs.setdefault(ec2_family_quota(cap["instance_type"]),
                               {"needed": 0.0, "recommended": None, "used_by": [], "notes": []})
        entry = quota_needs[ec2_family_quota(cap["instance_type"])]
        entry["used_by"] = sorted(set(entry["used_by"]) | set(cap["used_by"]))
        entry.setdefault("ec2", []).append(cap)

    # ECS on Fargate: task vCPU x most tasks the service can run, plus one
    # extra task per service during a rolling deploy.
    task_cpu = {td["name"]: resolver.number(td["body"], "cpu") for td in by_type.get("aws_ecs_task_definition", [])}
    fargate_tds = {td["name"] for td in by_type.get("aws_ecs_task_definition", [])
                   if "FARGATE" in (resolver.raw(td["body"], "requires_compatibilities") or "")}
    for svc in by_type.get("aws_ecs_service", []):
        body = svc["body"]
        ref = re.search(r"aws_ecs_task_definition\.([\w-]+)", body)
        td = ref.group(1) if ref else None
        on_fargate = ("FARGATE" in (resolver.raw(body, "launch_type") or "")
                      or "FARGATE" in body.upper() and "capacity_provider" in body
                      or (td in fargate_tds))
        if not on_fargate:
            continue
        cpu_units = task_cpu.get(td) if td else None
        if cpu_units is None:
            cpu_units = max([c for c in task_cpu.values() if c] or [256])
            if not task_cpu:
                assumptions.append(f"{svc['address']}: task CPU not found; assumed 0.25 vCPU.")
        targets = by_type.get("aws_appautoscaling_target", [])
        own = [t for t in targets if f"aws_ecs_service.{svc['name']}" in t["body"]]
        if not own and len(by_type.get("aws_ecs_service", [])) == 1:
            own = [t for t in targets if "ecs" in t["body"] or "service/" in t["body"]]
        scaling_max = max([resolver.number(t["body"], "max_capacity") or 0 for t in own] or [0])
        desired = resolver.number(body, "desired_count") or 0
        tasks = max(scaling_max, desired, 1) * svc["count"]
        need("fargate_vcpu", (tasks + 1) * cpu_units / 1024, [svc["address"]] + ([f"aws_ecs_task_definition.{td}"] if td else []),
             note=f"{svc['address']}: up to {int(tasks)} task(s) of {cpu_units / 1024:g} vCPU + 1 during deploys")
    # Fargate task definitions no service runs (started as one-off / scheduled tasks).
    served = {m for svc in by_type.get("aws_ecs_service", [])
              for m in re.findall(r"aws_ecs_task_definition\.([\w-]+)", svc["body"])}
    for td in by_type.get("aws_ecs_task_definition", []):
        if td["name"] in fargate_tds and td["name"] not in served:
            cpu_units = task_cpu.get(td["name"]) or 256
            need("fargate_vcpu", td["count"] * cpu_units / 1024, [td["address"]],
                 note=f"{td['address']}: no ECS service runs it; counted as 1 task of {cpu_units / 1024:g} vCPU")
    if by_type.get("aws_eks_fargate_profile"):
        need("fargate_vcpu", 2, addresses("aws_eks_fargate_profile"),
             note="EKS Fargate pods: size unknown, assumed 2 vCPU")

    # Lambda: reserved concurrency must leave 10 unreserved; production
    # traffic needs far more than the 10 new accounts start with.
    if by_type.get("aws_lambda_function"):
        reserved = sum((resolver.number(f["body"], "reserved_concurrent_executions") or 0) * f["count"]
                       for f in by_type["aws_lambda_function"]
                       if (resolver.number(f["body"], "reserved_concurrent_executions") or 0) > 0)
        need("lambda_concurrency", reserved + 10, addresses("aws_lambda_function"),
             recommended=1000 if profile == infra_profiles.SCALABLE else 100,
             note=f"{int(reserved)} reserved + 10 that AWS keeps unreserved")

    # Containers / data
    if total("aws_eks_cluster"):
        need("eks_clusters", total("aws_eks_cluster"), addresses("aws_eks_cluster"))
    if total("aws_db_instance", "aws_rds_cluster_instance"):
        need("rds_instances", total("aws_db_instance", "aws_rds_cluster_instance"),
             addresses("aws_db_instance", "aws_rds_cluster_instance"))
    if total("aws_rds_cluster"):
        need("rds_clusters", total("aws_rds_cluster"), addresses("aws_rds_cluster"))
    nodes = 0.0
    for c in by_type.get("aws_elasticache_cluster", []):
        nodes += (resolver.number(c["body"], "num_cache_nodes") or 1) * c["count"]
    for g in by_type.get("aws_elasticache_replication_group", []):
        groups = resolver.number(g["body"], "num_node_groups")
        replicas = resolver.number(g["body"], "replicas_per_node_group")
        per_group = resolver.number(g["body"], "num_cache_clusters") or ((replicas or 0) + 1)
        nodes += (groups or 1) * per_group * g["count"]
    if nodes:
        need("elasticache_nodes", nodes, addresses("aws_elasticache_cluster", "aws_elasticache_replication_group"))
    domains = by_type.get("aws_opensearch_domain", []) + by_type.get("aws_elasticsearch_domain", [])
    if domains:
        need("opensearch_domains", sum(d["count"] for d in domains), [d["address"] for d in domains])
    if total("aws_cloudfront_distribution"):
        need("cloudfront_distributions", total("aws_cloudfront_distribution"), addresses("aws_cloudfront_distribution"))

    # Account-level prerequisites
    account_needs: dict[str, list[str]] = {}
    cloudfront = [r["address"] for r in resources if r["type"].startswith("aws_cloudfront_")]
    if cloudfront:
        account_needs["cloudfront_access"] = cloudfront
    ecs = [r["address"] for r in resources if r["type"].startswith("aws_ecs_")]
    if ecs:
        account_needs["slr:ecs.amazonaws.com"] = ecs
    vpc_domains = [d["address"] for d in domains if "vpc_options" in d["body"]]
    if vpc_domains:
        account_needs["slr:opensearchservice.amazonaws.com"] = vpc_domains
    ses = [r["address"] for r in resources if r["type"].startswith(("aws_ses_", "aws_sesv2_"))]
    if ses:
        account_needs["ses_production_access"] = ses
    default_vpc = [f"data.aws_vpc.{d['name']}" for d in blocks.get("data", [])
                   if d["type"] == "aws_vpc" and re.search(r"(?m)^\s*default\s*=\s*true", d["body"])]
    if default_vpc:
        account_needs["default_vpc"] = default_vpc

    # Services
    services: dict[str, dict[str, Any]] = {}
    for r in resources:
        key, label, ssm = service_for(r["type"])
        entry = services.setdefault(key, {"key": key, "label": label, "ssm": ssm, "resource_count": 0, "resources": []})
        entry["resource_count"] += r["count"]
        entry["resources"].append(r["address"])

    return {
        "profile": profile,
        "resource_count": sum(r["count"] for r in resources),
        "resources": [{"type": r["type"], "name": r["name"], "address": r["address"], "count": r["count"]}
                      for r in resources],
        "services": sorted(services.values(), key=lambda s: (-s["resource_count"], s["label"])),
        "quota_needs": quota_needs,
        "instance_types": sorted({c["instance_type"] for e in quota_needs.values() for c in e.get("ec2", [])}),
        "account_needs": account_needs,
        "assumptions": assumptions,
    }


def merge_for_collection(demands: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Union of what several demands need fetched from AWS (amounts are irrelevant here)."""
    merged = {"quota_needs": {}, "instance_types": set(), "account_needs": {}, "services": {}}
    for d in demands:
        merged["quota_needs"].update({k: v for k, v in d.get("quota_needs", {}).items()})
        merged["instance_types"].update(d.get("instance_types", []))
        merged["account_needs"].update(d.get("account_needs", {}))
        for s in d.get("services", []):
            merged["services"][s["key"]] = s
    merged["instance_types"] = sorted(merged["instance_types"])
    merged["services"] = list(merged["services"].values())
    return merged


# ── Baselines (no project selected) ───────────────────────────────────────────
# What the vetted templates create for a typical web app + API + database, so
# an account can be checked before any project is analyzed.

_BASELINE_COMMON = '''
resource "aws_ecs_cluster" "app" {}
resource "aws_ecs_task_definition" "app" {
  requires_compatibilities = ["FARGATE"]
  cpu                      = 512
}
resource "aws_ecr_repository" "app" {}
resource "aws_db_instance" "db" {}
resource "aws_s3_bucket" "site" {}
resource "aws_cloudfront_distribution" "site" {}
resource "aws_cloudfront_distribution" "api" {}
resource "aws_cloudwatch_log_group" "app" {}
'''

BASELINE_TERRAFORM = {
    infra_profiles.BASIC: _BASELINE_COMMON + '''
data "aws_vpc" "default" {
  default = true
}
resource "aws_lb" "app" {
  load_balancer_type = "application"
}
resource "aws_ecs_service" "app" {
  task_definition = aws_ecs_task_definition.app.arn
  launch_type     = "FARGATE"
  desired_count   = 1
}
resource "aws_instance" "server" {
  instance_type = "t3.small"
}
resource "aws_eip" "server" {}
''',
    infra_profiles.SCALABLE: _BASELINE_COMMON + '''
resource "aws_vpc" "main" {}
resource "aws_internet_gateway" "main" {}
resource "aws_eip" "nat" {}
resource "aws_nat_gateway" "main" {}
resource "aws_lb" "app" {
  load_balancer_type = "application"
}
resource "aws_ecs_service" "app" {
  task_definition = aws_ecs_task_definition.app.arn
  launch_type     = "FARGATE"
  desired_count   = 0
}
resource "aws_appautoscaling_target" "app" {
  resource_id  = "service/${aws_ecs_cluster.app.name}/${aws_ecs_service.app.name}"
  max_capacity = 10
}
resource "aws_elasticache_replication_group" "cache" {
  num_cache_clusters = 2
}
resource "aws_instance" "server" {
  instance_type = "t3.medium"
}
''',
}


def baseline_demand(profile: str) -> dict[str, Any]:
    profile = infra_profiles.normalize(profile)
    return demand_from_terraform({"main.tf": BASELINE_TERRAFORM[profile]}, profile=profile)


def terraform_from_artifacts(artifacts: Any) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """(files, resource_specifications) from a deployment's or project's artifacts."""
    if not isinstance(artifacts, dict):
        return {}, []
    terraform = artifacts.get("terraform")
    if isinstance(terraform, str):
        try:
            terraform = json.loads(terraform)
        except ValueError:
            terraform = {"files": {"main.tf": terraform}}
    if not isinstance(terraform, dict):
        return {}, []
    files = terraform.get("files") or {}
    if not files and isinstance(terraform.get("main.tf"), str):
        files = {"main.tf": terraform["main.tf"]}
    specs = terraform.get("resource_specifications") or []
    return ({k: v for k, v in files.items() if isinstance(v, str)},
            [s for s in specs if isinstance(s, dict)] if isinstance(specs, list) else [])
