"""Security findings read from a saved AWS Discovery result.

Pure functions: nothing here calls AWS. Only what discovery collects is
checked, so an empty list means "none of these problems in the last scan",
not "the account is secure".
"""
from __future__ import annotations

import json
import re
from typing import Any

SEVERITIES = ("critical", "high", "medium", "low")

_ANYWHERE = {"0.0.0.0/0", "::/0"}
_WEB_PORTS = {80, 443}
_PRIVATE_PORTS = {
    22: "SSH", 3389: "Remote Desktop", 2375: "Docker", 3306: "MySQL", 5432: "PostgreSQL",
    1433: "SQL Server", 1521: "Oracle", 27017: "MongoDB", 6379: "Redis", 11211: "Memcached",
    9200: "Elasticsearch",
}


def security_findings(discovery: dict[str, Any]) -> list[dict[str, Any]]:
    """Problems in one account's discovery result, most severe first."""
    groups = discovery.get("security_groups") or []
    users = _group_users(discovery)
    findings: list[dict[str, Any]] = []
    for group in groups:
        findings += _open_ports(group, users.get(group.get("sg_id"), []))
    findings += _databases(discovery, {g.get("sg_id"): g for g in groups})
    for cluster in discovery.get("eks_clusters") or []:
        if cluster.get("endpoint_public_access"):
            findings.append(_finding(
                "medium", "Kubernetes API is reachable from the internet",
                "EKS cluster", cluster.get("cluster_name"),
                "Anyone can reach the cluster's API address. They still need valid credentials to use it.",
                "Turn on private endpoint access, or limit the public endpoint to your own IP addresses."))
    for repo in discovery.get("ecr_repositories") or []:
        if not repo.get("scan_on_push"):
            findings.append(_finding(
                "low", "Container images are not scanned", "ECR repository", repo.get("name"),
                "New images are not checked for known vulnerabilities when they are pushed.",
                "Turn on \"Scan on push\" for this repository."))
    return sorted(findings, key=lambda f: SEVERITIES.index(f["severity"]))


def _finding(severity: str, title: str, kind: str, resource: Any, detail: str, fix: str) -> dict[str, Any]:
    return {"severity": severity, "title": title, "resource_type": kind,
            "resource": str(resource or "unnamed"), "detail": detail, "fix": fix}


def _group_users(discovery: dict[str, Any]) -> dict[str, list[str]]:
    """Security group id -> the discovered resources that use it."""
    users: dict[str, list[str]] = {}

    def add(sg_id: Any, label: str) -> None:
        if sg_id:
            users.setdefault(sg_id, []).append(label)

    for item in discovery.get("ec2_instances") or []:
        for sg in item.get("security_groups") or []:
            add(sg.get("sg_id"), f"server {item.get('name') or item.get('instance_id')}")
    for item in discovery.get("load_balancers") or []:
        for sg_id in item.get("security_groups") or []:
            add(sg_id, f"load balancer {item.get('name')}")
    for item in discovery.get("rds_instances") or []:
        for sg in item.get("vpc_security_groups") or []:
            add(sg.get("sg_id"), f"database {item.get('db_identifier')}")
    for item in discovery.get("eks_clusters") or []:
        for sg_id in {*(item.get("security_group_ids") or []), item.get("cluster_sg_id")}:
            add(sg_id, f"cluster {item.get('cluster_name')}")
    return users


def _public_ranges(group: dict[str, Any]) -> list[tuple[str, int, int]]:
    """(protocol, first port, last port) of the rules open to the whole internet."""
    ranges = []
    for rule in group.get("inbound") or []:
        protocol = str(rule.get("protocol") or "")
        if not _ANYWHERE.intersection(rule.get("cidr_ranges") or []) or protocol.startswith("icmp"):
            continue
        first, last = rule.get("from_port"), rule.get("to_port")
        if protocol == "-1" or first is None or last is None:
            first, last = 0, 65535
        ranges.append((protocol, int(first), int(last)))
    return ranges


def _open_ports(group: dict[str, Any], used_by: list[str]) -> list[dict[str, Any]]:
    ranges = _public_ranges(group)
    if not ranges:
        return []
    fix = ("Edit this security group's inbound rules and allow only your own IP address, "
           "or remove the rule.")
    if used_by:
        usage = f"Used by {', '.join(used_by[:3])}{' and others' if len(used_by) > 3 else ''}."
    else:
        usage = ("No server, load balancer or database in the last scan uses it. "
                 "If nothing else does (containers are not scanned), delete the group.")

    def finding(severity: str, title: str) -> dict[str, Any]:
        # An unattached group exposes nothing yet; it does once something uses it.
        if not used_by and severity in ("critical", "high"):
            severity = "medium"
        return _finding(severity, title, "Security group", group.get("name") or group.get("sg_id"), usage, fix)

    if any(first == 0 and last == 65535 for _, first, last in ranges):
        return [finding("critical", "Every port is open to the internet")]
    found = []
    exposed = [port for port in _PRIVATE_PORTS
               if any(proto == "tcp" and first <= port <= last for proto, first, last in ranges)]
    if exposed:
        names = ", ".join(f"{_PRIVATE_PORTS[p]} (port {p})" for p in exposed)
        found.append(finding("high", f"{names} open to the internet"))
    other = sorted({(first, last) for _, first, last in ranges
                    if not (first == last and (first in _WEB_PORTS or first in _PRIVATE_PORTS))})
    if other:
        ports = ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in other)
        found.append(finding("medium", f"Port {ports} open to the internet"))
    return found


def _databases(discovery: dict[str, Any], groups: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    found = []
    for db in discovery.get("rds_instances") or []:
        name = db.get("db_identifier")
        if db.get("publicly_accessible"):
            port = int(db.get("endpoint_port") or 0)
            reachable = any(
                first <= port <= last
                for sg in db.get("vpc_security_groups") or []
                for _, first, last in _public_ranges(groups.get(sg.get("sg_id")) or {}))
            found.append(_finding(
                "critical" if reachable else "high", "Database has a public address", "Database", name,
                "Its security group also lets the whole internet connect." if reachable
                else "Its security group currently blocks the internet, so one wrong rule would expose it.",
                "Set \"Public access\" to No in the database's connectivity settings."))
        if not db.get("storage_encrypted"):
            found.append(_finding(
                "medium", "Database storage is not encrypted", "Database", name,
                "Data and backups are stored unencrypted.",
                "Encryption cannot be turned on in place: restore an encrypted copy from a snapshot."))
    return found


# ── AI security checklist ────────────────────────────────────────────────────

_SECTION_TITLES = {
    "image_hardening": "Container image", "network_policies": "Network",
    "secrets_management": "Secrets", "rbac": "Access control",
}


def parse_checklist(text: Any) -> dict[str, Any]:
    """Turn the Security Agent's saved output into sections of plain items.

    The model answers with JSON, JSON that does not quite parse, or Markdown,
    sometimes after a <think> block. Returns {"sections", "text", "error"}.
    """
    empty: dict[str, Any] = {"sections": [], "text": None, "error": None}
    source = text if isinstance(text, str) else json.dumps(text) if text else ""
    source = re.sub(r"<think>.*?</think>", "", source, flags=re.DOTALL).strip()
    if not source:
        return empty
    if source.startswith("[Unavailable"):
        return {**empty, "error": "The AI could not write this checklist. Analyze the project again to create it."}
    source = re.sub(r"^```\w*\n|\n```$", "", source).strip()
    start = source.find("{")
    data: Any = None
    if start >= 0:
        try:
            data = json.loads(source[start:source.rfind("}") + 1])
        except ValueError:
            # Usually one bad escape: read the lists line by line instead.
            data = {
                key: re.findall(r'^\s*"(.*)"\s*,?\s*$', body, re.MULTILINE)
                for key, body in re.findall(r'"(\w+)"\s*:\s*\[\s*\n(.*?)\n\s*\]', source[start:], re.DOTALL)
            }
    if isinstance(data, dict):
        sections = [{"title": _section_title(key), "items": items}
                    for key, value in data.items() if (items := _items(value))]
        if sections:
            return {**empty, "sections": sections}
    return {**empty, "text": source}


def _section_title(key: str) -> str:
    if key.startswith("vulnerabilit"):
        return "Known framework risks"
    return _SECTION_TITLES.get(key, key.replace("_", " ").capitalize())


def _items(value: Any) -> list[str]:
    if isinstance(value, dict):
        return [f"{str(k).replace('_', ' ')}: {item}" for k, v in value.items() for item in _items(v)]
    if isinstance(value, list):
        return [item for v in value for item in _items(v)]
    return [str(value)] if value not in (None, "") else []
