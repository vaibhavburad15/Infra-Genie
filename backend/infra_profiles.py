"""Infrastructure profiles a user picks before artifact generation.

* basic    — the fewest AWS services that run the app: default VPC, one
             container / server, single-AZ data services. Lowest cost.
* scalable — production-grade: dedicated VPC with private subnets across two
             AZs, autoscaling container service, Multi-AZ data services,
             backups, alarms and an HTTPS edge.

The choice is stored on the project and handed to every agent (so the
architecture, cost, CI/CD... reflect it) and to Terraform generation.
"""
from __future__ import annotations

from typing import Any

BASIC = "basic"
SCALABLE = "scalable"
PROFILES = (BASIC, SCALABLE)

LABELS = {
    BASIC: "Basic deployment (minimal AWS services, lowest cost)",
    SCALABLE: "Scalable production infrastructure (high availability + autoscaling)",
}

# Shown to every LLM agent so its output matches what will be provisioned.
_GUIDANCE = {
    BASIC: (
        "The user chose a BASIC deployment: use as few AWS services as possible and keep "
        "monthly cost minimal. Single instance / single task, default VPC, single-AZ "
        "managed data services only when the app needs them, no NAT gateway, no "
        "autoscaling, no Multi-AZ. Do not recommend extra services the app does not need."
    ),
    SCALABLE: (
        "The user chose SCALABLE production infrastructure: design for high availability "
        "and horizontal scaling. Dedicated VPC across 2 availability zones with public "
        "subnets (load balancer, NAT) and private subnets (application, data); the app "
        "runs as at least 2 containers behind an Application Load Balancer with CPU/memory "
        "target-tracking autoscaling; managed data services are Multi-AZ with automated "
        "backups and encryption; CloudFront provides the HTTPS edge; CloudWatch logs, "
        "Container Insights and alarms provide observability; ECR scans images on push. "
        "Include every AWS service this project actually needs for production, and "
        "nothing it does not use."
    ),
}


def normalize(value: Any) -> str:
    text = str(value or "").strip().lower()
    return text if text in PROFILES else BASIC


def llm_guidance(profile: Any) -> str:
    return _GUIDANCE[normalize(profile)]
