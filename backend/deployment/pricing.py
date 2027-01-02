"""What each AWS service of a deployment costs per month.

Sizes come from the deployment's Terraform state, prices from AWS's own price
list (read through the connected account; AWS does not charge for it). Amounts
that depend on use are worked out for the light traffic stated in LIGHT_USE.
Taxes, discounts and free-tier credits are not included.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

log = logging.getLogger(__name__)

HOURS = 730  # an average month, as AWS's own calculator counts it
LIGHT_USE = {"requests": 300_000, "traffic_gb": 10, "logs_gb": 1, "images_gb": 1, "files_gb": 1,
             "database_gb": 1, "database_io": 10_000_000, "load_units": 0.1}
_FREE_TRAFFIC_GB = 100  # AWS gives every account this much traffic to the internet each month
_KEEP_SECONDS = 24 * 3600

_prices: dict[tuple, tuple[float, list[dict[str, Any]]]] = {}
_clients: dict[Any, tuple[float, Any]] = {}
_failed: dict[Any, float] = {}  # accounts whose prices could not be read: not asked again until then
_lock = threading.Lock()


class PricingError(Exception):
    """AWS's price list could not be read. The text is shown to the client."""


@dataclass(frozen=True)
class Price:
    """Where a price is in AWS's price list."""
    service: str
    usage: str                      # usage type without the region prefix, as a regular expression
    filters: tuple[tuple[str, str], ...] = ()
    attributes: tuple[tuple[str, str], ...] = ()


@dataclass
class Line:
    label: str
    price: Optional[Price]          # None: free
    quantity: float
    formula: str                    # with {price}
    usage: bool = False             # depends on how much the app is used
    per_copy: bool = False          # grows when the app adds copies of itself
    scale: float = 1                # the formula shows the price of this many units


@dataclass
class Service:
    key: str
    name: str
    role: str
    lines: list[Line] = field(default_factory=list)


def _number(value: Any, default: float = 0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _n(value: float) -> str:
    return f"{value:,.4f}".rstrip("0").rstrip(".")


# ── What is billed ────────────────────────────────────────────────────────────

def billed_services(resources: list[dict[str, Any]], copies: int = 1) -> list[Service]:
    """The billed services of a Terraform state. `copies` is how many times the app runs."""
    of: dict[str, list[dict[str, Any]]] = {}
    for r in resources:
        of.setdefault(r["type"], []).append(r["attributes"])
    services: list[Service] = []
    use = LIGHT_USE

    def hourly(label: str, price: Price, count: float = 1, **more: Any) -> Line:
        times = f"{_n(count)} × " if count != 1 else ""
        return Line(label, price, count * HOURS, f"{times}{HOURS} hours × {{price}} an hour", **more)

    def monthly(label: str, price: Price, gb: float, **more: Any) -> Line:
        return Line(label, price, gb, f"{_n(gb)} GB × {{price}} per GB", **more)

    addresses: list[tuple[str, int, bool]] = []  # whose public IP addresses, how many, grows with copies

    fargate = (("tenancy", "Shared"),)
    for task in of.get("aws_ecs_task_definition", []) if copies else []:
        cpu, memory = _number(task.get("cpu")) / 1024, _number(task.get("memory")) / 1024
        arm = any(p.get("cpu_architecture") == "ARM64" for p in task.get("runtime_platform") or [])
        kind = "Fargate-ARM" if arm else "Fargate"
        each = f"{copies} copies × " if copies > 1 else ""
        services.append(Service("fargate", "ECS Fargate", "Runs your app", [
            Line("Processor", Price("AmazonECS", rf"{kind}-vCPU-Hours:perCPU", fargate), copies * cpu * HOURS,
                 f"{each}{_n(cpu)} vCPU × {HOURS} hours × {{price}}", per_copy=True),
            Line("Memory", Price("AmazonECS", rf"{kind}-GB-Hours", fargate), copies * memory * HOURS,
                 f"{each}{_n(memory)} GB × {HOURS} hours × {{price}}", per_copy=True)]))
        if any(n.get("assign_public_ip") for s in of.get("aws_ecs_service", []) for n in s.get("network_configuration") or []):
            addresses.append(("your app", copies, True))

    for server in of.get("aws_instance", []):
        size = str(server.get("instance_type"))
        lines = [hourly(f"Server {size}", Price("AmazonEC2", rf"BoxUsage:{re.escape(size)}", (
            ("instanceType", size), ("operatingSystem", "Linux"), ("tenancy", "Shared"), ("preInstalledSw", "NA"),
            ("capacitystatus", "Used"))))]
        for disk in server.get("root_block_device") or []:
            volume = str(disk.get("volume_type") or "gp3")
            lines.append(monthly("Disk", Price("AmazonEC2", rf"EBS:VolumeUsage(\.{volume})?", (("volumeApiName", volume),)),
                                 _number(disk.get("volume_size"))))
        services.append(Service("ec2", "EC2", "Runs your app", lines))
    servers_with_address = sum(1 for s in of.get("aws_instance", []) if s.get("associate_public_ip_address") or s.get("public_ip"))
    elastic = len(of.get("aws_eip", []))
    nat_addresses = min(elastic, len(of.get("aws_nat_gateway", [])))
    # An elastic address replaces the server's own address, so it is counted once.
    if of.get("aws_instance") and max(elastic - nat_addresses, servers_with_address):
        addresses.append(("your server", max(elastic - nat_addresses, servers_with_address), False))

    instances = of.get("aws_docdb_cluster_instance", [])
    if instances:
        sizes: dict[str, int] = {}
        for i in instances:
            sizes[str(i.get("instance_class"))] = sizes.get(str(i.get("instance_class")), 0) + 1
        doc = lambda usage: Price("AmazonDocDB", usage)  # noqa: E731
        services.append(Service("documentdb", "DocumentDB", "Your MongoDB database", [
            *[hourly(f"Server {size}", doc(rf"InstanceUsage:{re.escape(size)}"), n) for size, n in sizes.items()],
            monthly("Stored data", doc("StorageUsage"), use["database_gb"], usage=True),
            Line("Reads and writes", doc("StorageIOUsage"), use["database_io"],
                 f"{use['database_io'] // 1_000_000} million × {{price}} per million", usage=True, scale=1_000_000)]))

    for db in of.get("aws_db_instance", []):
        size, engine = str(db.get("instance_class")), {"postgres": "PostgreSQL", "mysql": "MySQL", "mariadb": "MariaDB"}.get(
            str(db.get("engine")), str(db.get("engine")))
        both = bool(db.get("multi_az"))
        where = (("databaseEngine", engine),)
        deployment = (("deploymentOption", "Multi-AZ" if both else "Single-AZ"),)
        volume = str(db.get("storage_type") or "gp3")
        suffix = "GP3-Storage" if volume == "gp3" else "GP2-Storage"
        services.append(Service("rds", f"RDS {engine}", "Your database" + (", with a standby copy" if both else ""), [
            hourly(f"Server {size}", Price("AmazonRDS", rf"(InstanceUsage|Multi-AZUsage):{re.escape(size)}",
                                           (*where, ("instanceType", size)), deployment)),
            monthly("Disk", Price("AmazonRDS", rf"RDS:(Multi-AZ-)?{suffix}", (
                *where, ("volumeType", "General Purpose-GP3" if volume == "gp3" else "General Purpose")), deployment),
                _number(db.get("allocated_storage")))]))

    for kind, count_field in (("aws_elasticache_cluster", "num_cache_nodes"), ("aws_elasticache_replication_group", "num_cache_clusters")):
        for cache in of.get(kind, []):
            size, engine = str(cache.get("node_type")), str(cache.get("engine") or "redis").capitalize()
            count = _number(cache.get(count_field), 1) or 1
            services.append(Service("redis", f"ElastiCache {engine}", "Your cache", [
                hourly(f"Server {size}", Price("AmazonElastiCache", rf"NodeUsage:{re.escape(size)}", (("instanceType", size),),
                                               (("cacheEngine", engine),)), count)]))

    for balancer in of.get("aws_lb", []):
        alb = (("operation", "LoadBalancing:Application"),)
        services.append(Service("alb", "Load balancer", "Passes visitors on to your app", [
            hourly("Always on", Price("AWSELB", "LoadBalancerUsage", (), alb)),
            Line("Traffic", Price("AWSELB", "LCUUsage", (), alb), use["load_units"] * HOURS,
                 f"{use['load_units']} capacity units × {HOURS} hours × {{price}}", usage=True)]))
        if not balancer.get("internal"):
            addresses.append(("the load balancer", len(balancer.get("subnets") or []) or 2, False))

    for _ in of.get("aws_nat_gateway", []):
        nat = (("operation", "NatGateway"),)
        gateway = (("productFamily", "NAT Gateway"),)
        services.append(Service("nat", "NAT gateway", "Lets your private servers reach the internet", [
            hourly("Always on", Price("AmazonEC2", "NatGateway-Hours", gateway, nat)),
            monthly("Traffic", Price("AmazonEC2", "NatGateway-Bytes", gateway, nat), use["traffic_gb"], usage=True)]))
    if nat_addresses:
        addresses.append(("the NAT gateway", nat_addresses, False))

    if addresses:
        ip = Price("AmazonVPC", "PublicIPv4:InUseAddress", (("group", "VPCPublicIPv4Address"),))
        services.append(Service("ip", "Public IP addresses", "AWS charges for every public address", [
            hourly(f"{n} for {owner}", ip, n, per_copy=grows) for owner, n, grows in addresses]))

    if of.get("aws_apigatewayv2_api"):
        million = use["requests"] / 1_000_000
        services.append(Service("gateway", "API Gateway", "Gives your app its HTTPS address", [
            Line("Requests", Price("AmazonApiGateway", "ApiGatewayHttpRequest"), use["requests"],
                 f"{_n(million)} million × {{price}} per million", usage=True, scale=1_000_000)]))
    if of.get("aws_cloudfront_distribution"):
        services.append(Service("cloudfront", "CloudFront", "Delivers your website quickly, with HTTPS", [
            Line("Traffic", None, 0, f"{use['traffic_gb']} GB. The first 1,000 GB each month are free.", usage=True)]))
    if of.get("aws_s3_bucket"):
        services.append(Service("s3", "S3", "Stores your website files", [
            monthly("Stored files", Price("AmazonS3", "TimedStorage-ByteHrs", (("volumeType", "Standard"),)),
                    use["files_gb"], usage=True)]))
    if of.get("aws_ecr_repository"):
        services.append(Service("ecr", "ECR", "Stores the versions of your app", [
            monthly("Stored images", Price("AmazonECR", "TimedStorage-ByteHrs"), use["images_gb"], usage=True)]))

    watch = []
    if of.get("aws_cloudwatch_log_group"):
        watch.append(monthly("New logs", Price("AmazonCloudWatch", "DataProcessing-Bytes"), use["logs_gb"], usage=True))
    if of.get("aws_cloudwatch_metric_alarm"):
        alarms = len(of["aws_cloudwatch_metric_alarm"])
        watch.append(Line("Alarms", Price("AmazonCloudWatch", "CW:AlarmMonitorUsage"), alarms, f"{alarms} × {{price}} each"))
    if watch:
        services.append(Service("cloudwatch", "CloudWatch", "Keeps the logs of your app", watch))
    if services and not of.get("aws_cloudfront_distribution"):
        services.append(Service("transfer", "Traffic to the internet", "Data sent to your visitors", [
            Line("Traffic", None, 0, f"{use['traffic_gb']} GB. The first {_FREE_TRAFFIC_GB} GB each month are free.", usage=True)]))
    return services


# ── AWS's price list ──────────────────────────────────────────────────────────

def _products(client: Callable[[], Any], price: Price, region: str) -> list[dict[str, Any]]:
    key = (region, price.service, price.filters)
    kept = _prices.get(key)
    if kept and kept[0] > time.monotonic():
        return kept[1]
    filters = [{"Type": "TERM_MATCH", "Field": k, "Value": v} for k, v in (("regionCode", region), *price.filters)]
    found: list[dict[str, Any]] = []
    for page in client().get_paginator("get_products").paginate(ServiceCode=price.service, Filters=filters):
        for text in page["PriceList"]:
            item = json.loads(text)
            on_demand = (item.get("terms") or {}).get("OnDemand")
            if on_demand:
                found.append({"attributes": item["product"]["attributes"], "terms": on_demand})
    _prices[key] = (time.monotonic() + _KEEP_SECONDS, found)
    return found


def _unit_price(products: list[dict[str, Any]], price: Price) -> Optional[float]:
    """The first-tier price, or None when the list has no such price."""
    wanted = re.compile(rf"(?:[A-Z0-9]+-)?{price.usage}")
    matches = [p for p in products if wanted.fullmatch(p["attributes"].get("usagetype") or "")
               and all(p["attributes"].get(k) == v for k, v in price.attributes)]
    # Where the region has no prefix, "TS-..." would look like one: the shortest name is the plain one.
    for product in sorted(matches, key=lambda p: len(p["attributes"]["usagetype"])):
        for term in product["terms"].values():
            for dimension in term["priceDimensions"].values():
                if _number(dimension.get("beginRange")) == 0 and dimension["pricePerUnit"].get("USD") is not None:
                    return float(dimension["pricePerUnit"]["USD"])
    return None


def _money(value: float) -> str:
    """A unit price with at least cents and no meaningless zeros."""
    text = f"{value:.6f}".rstrip("0")
    whole, _, cents = text.partition(".")
    return f"${whole}.{cents.ljust(2, '0')}"


def breakdown(resources: list[dict[str, Any]], *, region: str, client: Callable[[], Any],
              copies: int = 1, max_copies: int = 1) -> dict[str, Any]:
    """Monthly cost per service. Raises PricingError when no price could be read."""
    services = billed_services(resources, copies)
    wanted = {(p.service, p.filters): p for s in services for line in s.lines if (p := line.price)}
    try:
        with ThreadPoolExecutor(8) as pool:
            lists = dict(zip(wanted, pool.map(lambda p: _products(client, p, region), wanted.values())))
    except (ClientError, BotoCoreError) as exc:
        code = exc.response.get("Error", {}).get("Code", "") if isinstance(exc, ClientError) else ""
        log.warning("[PRICING] not_read | %s", exc)
        raise PricingError("The connected AWS role is not allowed to read AWS prices. Add the permission pricing:GetProducts."
                           if "AccessDenied" in code else "AWS's price list could not be read right now. Try again in a minute.") from exc

    rows, missing, extra_per_copy = [], [], 0.0
    for service in services:
        lines = []
        for line in service.lines:
            unit = _unit_price(lists[(line.price.service, line.price.filters)], line.price) if line.price else 0.0
            amount = None if unit is None else unit * line.quantity
            if unit is None:
                missing.append(f"{service.name}: {line.label}")
            elif line.per_copy and copies:
                extra_per_copy += amount / copies
            lines.append({"label": line.label, "amount": None if amount is None else round(amount, 2), "usage": line.usage,
                          "formula": "AWS lists no price for this size." if unit is None
                          else line.formula.format(price=_money(unit * line.scale))})
        rows.append({"key": service.key, "name": service.name, "role": service.role, "lines": lines,
                     "amount": round(sum(x["amount"] or 0 for x in lines), 2)})
    rows.sort(key=lambda r: -r["amount"])
    # Totals add the shown amounts, so the page always adds up.
    every = [x for r in rows for x in r["lines"]]
    fixed = round(sum(x["amount"] or 0 for x in every if not x["usage"]), 2)
    usage = round(sum(x["amount"] or 0 for x in every if x["usage"]), 2)
    total = round(fixed + usage, 2)
    return {"total": total, "fixed": fixed, "usage": usage, "services": rows, "missing": missing,
            "copies": copies, "max_copies": max_copies,
            "max_total": round(total + extra_per_copy * (max_copies - copies), 2) if max_copies > copies else total}


# ── One deployment ────────────────────────────────────────────────────────────

def _client_for(account: Any) -> Any:
    """A price list client of the connected account, kept while its session is valid."""
    from aws.connection import AWSConnectionError, aws_connection_service

    key = (account.id, account.role_arn, account.external_id)
    with _lock:
        kept = _clients.get(key)
        if kept and kept[0] > time.monotonic():
            return kept[1]
        try:
            session = aws_connection_service._sts.assume_role(
                role_arn=account.role_arn, external_id=account.external_id, session_name=f"InfraGeniePrices-{str(account.id)[:8]}")
        except AWSConnectionError as exc:
            raise PricingError(f"The AWS account could not be accessed: {exc.message}") from exc
        except BotoCoreError as exc:
            raise PricingError("The AWS account could not be accessed. Check its connection under Cloud Accounts.") from exc
        # The price list has one address per part of the world; each holds every region's prices.
        client = session.client("pricing", region_name="us-east-1", config=Config(
            connect_timeout=5, read_timeout=15, retries={"max_attempts": 2}))
        _clients[key] = (time.monotonic() + 600, client)
        return client


def deployment_cost(deployment: Any, account: Any, resources: Optional[list[dict[str, Any]]] = None) -> dict[str, Any]:
    """The cost breakdown of a deployment that has resources in AWS. Blocking."""
    from deployment.planner import state_resources
    from monitoring.targets import flat_outputs

    resources = state_resources(deployment.id) if resources is None else resources
    if not resources:
        raise PricingError("This deployment has nothing in AWS, so nothing is billed.")
    if account is None or not account.role_arn:
        raise PricingError("The AWS account of this deployment is no longer connected.")
    # The app starts only in the deploy step; before that no copy of it runs.
    started = deployment.app_deploy_status not in (None, "pending")
    copies = max(int(_number(flat_outputs(deployment.deployment_outputs).get("ecs_min_tasks"), 1)), 1) if started else 0
    limits = [int(_number(r["attributes"].get("max_capacity"))) for r in resources if r["type"] == "aws_appautoscaling_target"]
    return breakdown(resources, region=deployment.region or account.region, client=lambda: _client_for(account),
                     copies=copies, max_copies=max([copies, *limits]) if started else copies)


def cost_or_none(deployment: Any, account: Any, resources: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """The same for lists of deployments: None when prices cannot be read. Blocking."""
    key = getattr(account, "id", None)
    if _failed.get(key, 0) > time.monotonic():
        return None
    try:
        return deployment_cost(deployment, account, resources)
    except PricingError:
        _failed[key] = time.monotonic() + 300
    except Exception:
        log.exception("[PRICING] failed | deployment_id=%s", deployment.id)
    return None


def assumptions(cost: dict[str, Any]) -> list[str]:
    """What the amount is based on, in sentences."""
    top = [f"{s['name']}: ${s['amount']:,.2f}" for s in cost["services"] if s["amount"] >= 1]
    use = LIGHT_USE
    text = [*top, f"AWS list prices, always on. Light use: {use['requests']:,} requests, {use['traffic_gb']} GB of traffic "
                  f"and {use['logs_gb']} GB of logs a month."]
    if cost["max_copies"] > cost["copies"]:
        text.append(f"The higher amount is for {cost['max_copies']} copies of the app running all month.")
    return text
