"""What InfraGenie deployments cost, and which AWS resources may be left over.

Pure functions over saved data (deployment strategies, Terraform state and the
last AWS Discovery). Amounts are the strategy's estimates, not the AWS bill.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

# Terraform type -> (discovery list, field holding the state's name, state attribute)
_IN_DISCOVERY = {
    "aws_lb": ("load_balancers", "name", "name"),
    "aws_db_instance": ("rds_instances", "db_identifier", "identifier"),
    "aws_docdb_cluster_instance": ("rds_instances", "db_identifier", "identifier"),
    "aws_ecr_repository": ("ecr_repositories", "name", "name"),
    "aws_s3_bucket": ("s3_buckets", "name", "bucket"),
    "aws_instance": ("ec2_instances", "instance_id", "id"),
    "aws_nat_gateway": ("nat_gateways", "nat_gateway_id", "id"),
    "aws_eks_cluster": ("eks_clusters", "cluster_name", "name"),
}

_HOURLY = "Billed every hour, even when idle"
_STORAGE = "Billed for what it stores"
# Discovery list -> (label, field that identifies it, billing note)
_BILLABLE = {
    "nat_gateways": ("NAT gateway", "nat_gateway_id", _HOURLY),
    "load_balancers": ("Load balancer", "name", _HOURLY),
    "rds_instances": ("Database", "db_identifier", _HOURLY),
    "eks_clusters": ("EKS cluster", "cluster_name", _HOURLY),
    "ec2_instances": ("Server", "instance_id", _HOURLY),
    "ecr_repositories": ("Image repository", "name", _STORAGE),
    "s3_buckets": ("S3 bucket", "name", _STORAGE),
}


def parse_time(value: Any) -> Optional[datetime]:
    """ISO text as naive UTC, the way the database stores times."""
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


def seen_in_discovery(resources: list[dict[str, Any]], discovery: Optional[dict[str, Any]],
                      region: Optional[str], changed_at: Optional[datetime]) -> Optional[tuple[int, int]]:
    """(seen, checkable) resources of a Terraform state in the last discovery.

    None when it cannot tell: no scan, another region, a scan older than the
    deployment's last change, or nothing that discovery lists.
    """
    scanned_at = parse_time((discovery or {}).get("discovered_at"))
    if not discovery or scanned_at is None or (changed_at and scanned_at < changed_at):
        return None
    if region and discovery.get("region") != region:
        return None
    seen = checkable = 0
    for resource in resources:
        if resource["type"] not in _IN_DISCOVERY:
            continue
        section, field, attribute = _IN_DISCOVERY[resource["type"]]
        checkable += 1
        name = resource["attributes"].get(attribute)
        seen += any(item.get(field) == name for item in discovery.get(section) or [])
    return (seen, checkable) if checkable else None


def deployment_state(*, resources: int, live: bool, busy: bool, seen: Optional[tuple[int, int]]) -> str:
    """running | in_progress | leftover | gone | none"""
    if busy:
        return "in_progress"
    if not resources:
        return "none"
    if seen and seen[0] == 0:
        return "gone"
    return "running" if live else "leftover"


def billable_resources(discovery: dict[str, Any], prefixes: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Resources in a discovery result that cost money while they exist.

    `prefixes` maps each deployment's resource-name prefix to that deployment,
    so what a finished or rolled-back one left behind is marked as leftover.
    """
    rows = []
    for section, (label, field, note) in _BILLABLE.items():
        for item in discovery.get(section) or []:
            name = str(item.get("name") or item.get(field) or "")
            owner = next((d for prefix, d in prefixes.items() if name.startswith(prefix + "-")), None)
            stopped = section == "ec2_instances" and item.get("state") == "stopped"
            rows.append({
                "type": label,
                "name": name,
                "detail": item.get("instance_type") or item.get("db_class") or "",
                "note": "Stopped: only its disk is billed" if stopped else note,
                "deployment_id": owner["id"] if owner else None,
                "project_name": owner["project_name"] if owner else None,
                "leftover": bool(owner) and owner["state"] not in ("running", "in_progress"),
            })
    return sorted(rows, key=lambda r: not r["leftover"])
