"""Charts and logs read from the client's AWS account (read-only, on request).

Nothing here runs in the background: CloudWatch bills the client's account for
metric requests, so they are made only while somebody looks at the page, and
answers are reused for a minute.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from monitoring.targets import flat_outputs

RANGES = {  # name: (seconds shown, seconds per point)
    "1h": (3600, 60), "6h": (6 * 3600, 300), "24h": (24 * 3600, 900), "7d": (7 * 24 * 3600, 3600),
}
LOG_PAGE = 200
LOG_HISTORY_SECONDS = 7 * 24 * 3600
LOG_BUDGET_SECONDS = 12
_CONFIG = Config(connect_timeout=5, read_timeout=10, retries={"max_attempts": 2, "mode": "standard"})
_ERROR_LINE = re.compile(
    r"error\b|exception|fatal|critical|traceback|panic|unhandled|\bfailed\b|HTTP/[\d.]+\"? 5\d\d\b", re.IGNORECASE)


class AWSReadError(Exception):
    """Message is safe and useful to show to the client."""


def explain(exc: Exception) -> AWSReadError:
    if isinstance(exc, ClientError):
        code = exc.response.get("Error", {}).get("Code", "")
        if "AccessDenied" in code or "Unauthorized" in code:
            return AWSReadError("The connected AWS role is not allowed to read this. It needs the "
                                "CloudWatchReadOnlyAccess and AmazonECS read permissions.")
        if "Throttl" in code or code == "TooManyRequestsException":
            return AWSReadError("AWS is limiting requests right now. Try again in a minute.")
        return AWSReadError(f"AWS answered with an error ({code or 'unknown'}).")
    return AWSReadError("AWS could not be reached. Try again in a minute.")


@dataclass
class Resources:
    """What the charts and logs need to know about a deployment in AWS."""
    region: str
    load_balancer: Optional[str] = None      # CloudWatch dimension "app/name/id"
    cluster: Optional[str] = None
    service: Optional[str] = None
    instance: Optional[str] = None
    distribution: Optional[str] = None
    rds: Optional[str] = None
    docdb: Optional[str] = None
    log_groups: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def find_resources(session: Any, deployment: Any, region: str) -> Resources:
    out = flat_outputs(deployment.deployment_outputs)
    res = Resources(
        region=region, cluster=out.get("ecs_cluster_name"), service=out.get("ecs_service_name"),
        instance=out.get("instance_id"), distribution=out.get("cloudfront_distribution_id"),
        # Both endpoints start with the identifier: <id>.<hash>.<region>.rds.amazonaws.com
        rds=str(out["db_endpoint"]).split(".")[0] if out.get("db_endpoint") else None,
        docdb=str(out["mongodb_endpoint"]).split(".")[0] if out.get("mongodb_endpoint") else None,
    )
    dns = str(out.get("alb_dns_name") or "").lower()
    if dns:
        # The DNS name is <name>-<number>.<region>.elb.amazonaws.com
        name = dns.split(".")[0].rsplit("-", 1)[0]
        try:
            found = session.client("elbv2", region_name=region, config=_CONFIG).describe_load_balancers(Names=[name])
            res.load_balancer = next((lb["LoadBalancerArn"].split(":loadbalancer/", 1)[1]
                                      for lb in found["LoadBalancers"] if lb["DNSName"].lower() == dns), None)
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "LoadBalancerNotFound":
                raise
        if res.load_balancer is None:
            res.notes.append("The load balancer was not found in AWS, so visitor requests cannot be shown.")
    if res.cluster and res.service:
        ecs = session.client("ecs", region_name=region, config=_CONFIG)
        services = ecs.describe_services(cluster=res.cluster, services=[res.service])["services"]
        if services:
            task = ecs.describe_task_definition(taskDefinition=services[0]["taskDefinition"])["taskDefinition"]
            groups = [(c.get("logConfiguration") or {}).get("options", {}).get("awslogs-group")
                      for c in task["containerDefinitions"]]
            res.log_groups = list(dict.fromkeys(g for g in groups if g))
        else:
            res.notes.append("The app's ECS service was not found in AWS.")
    return res


# ── Charts ────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class _Chart:
    id: str
    part: str                 # frontend | backend | database
    title: str
    about: str
    unit: str                 # count | percent | ms | gb
    namespace: str
    metrics: tuple[str, ...]  # added together
    dimensions: tuple[tuple[str, str], ...]
    stat: str                 # Sum | Average | p50 | p95
    scale: float = 1.0
    region: Optional[str] = None


def _charts(r: Resources) -> list[_Chart]:
    charts: list[_Chart] = []
    if r.distribution:
        dims = (("DistributionId", r.distribution), ("Region", "Global"))
        cdn = dict(namespace="AWS/CloudFront", dimensions=dims, region="us-east-1")  # CloudFront reports only there
        charts += [
            _Chart("frontend_requests", "frontend", "Frontend requests", "Files and pages requested by visitors.",
                   "count", metrics=("Requests",), stat="Sum", **cdn),
            _Chart("frontend_errors", "frontend", "Frontend error rate", "Share of requests answered with an error.",
                   "percent", metrics=("TotalErrorRate",), stat="Average", **cdn),
        ]
    if r.load_balancer:
        alb = dict(namespace="AWS/ApplicationELB", dimensions=(("LoadBalancer", r.load_balancer),))
        charts += [
            _Chart("requests", "backend", "Requests", "Requests that reached your app.",
                   "count", metrics=("RequestCount",), stat="Sum", **alb),
            _Chart("errors", "backend", "Server errors", "Requests answered with a 5xx error.",
                   "count", metrics=("HTTPCode_Target_5XX_Count", "HTTPCode_ELB_5XX_Count"), stat="Sum", **alb),
            # Not the average: a chat request is held open for up to half a minute on
            # purpose, and a few of them make a fast app look seconds slow.
            _Chart("latency", "backend", "Typical response time", "Half of all real requests were answered faster than this (median).",
                   "ms", metrics=("TargetResponseTime",), stat="p50", scale=1000, **alb),
            _Chart("latency_p95", "backend", "Slowest requests", "95% of real requests were answered faster than this. "
                   "Live connections such as chat stay open on purpose and count as slow here.",
                   "ms", metrics=("TargetResponseTime",), stat="p95", scale=1000, **alb),
        ]
    if r.cluster and r.service:
        ecs = dict(namespace="AWS/ECS", dimensions=(("ClusterName", r.cluster), ("ServiceName", r.service)))
        charts += [
            _Chart("cpu", "backend", "CPU", "Processor use, average of all running copies.",
                   "percent", metrics=("CPUUtilization",), stat="Average", **ecs),
            _Chart("memory", "backend", "Memory", "Memory use, average of all running copies.",
                   "percent", metrics=("MemoryUtilization",), stat="Average", **ecs),
        ]
    if r.instance:
        charts.append(_Chart("cpu", "backend", "CPU", "Processor use of the server.", "percent", "AWS/EC2",
                             ("CPUUtilization",), (("InstanceId", r.instance),), "Average"))
    for identifier, namespace, dimension in (
            (r.rds, "AWS/RDS", "DBInstanceIdentifier"), (r.docdb, "AWS/DocDB", "DBClusterIdentifier")):
        if not identifier:
            continue
        db = dict(namespace=namespace, dimensions=((dimension, identifier),), stat="Average")
        prefix = "rds" if namespace == "AWS/RDS" else "docdb"
        charts += [
            _Chart(f"{prefix}_cpu", "database", "Database CPU", "Processor use of the database.",
                   "percent", metrics=("CPUUtilization",), **db),
            _Chart(f"{prefix}_connections", "database", "Database connections", "Connections your app has open.",
                   "count", metrics=("DatabaseConnections",), **db),
        ]
        if prefix == "rds":
            charts.append(_Chart("rds_storage", "database", "Free database storage", "Space left before the disk is full.",
                                 "gb", metrics=("FreeStorageSpace",), scale=1 / 1024 ** 3, **db))
    return charts


def read_charts(session: Any, resources: Resources, range_name: str, live_since: Optional[datetime],
                now: Optional[float] = None) -> list[dict[str, Any]]:
    seconds, period = RANGES[range_name]
    end = int((now or time.time()) // period + 1) * period
    start = end - seconds
    charts = _charts(resources)
    values: dict[str, dict[int, float]] = {}
    for region in {c.region or resources.region for c in charts}:
        queries, owner = [], {}
        for index, chart in enumerate(charts):
            if (chart.region or resources.region) != region:
                continue
            for n, metric in enumerate(chart.metrics):
                query_id = f"q{index}_{n}"
                owner[query_id] = chart
                queries.append({"Id": query_id, "ReturnData": True, "MetricStat": {
                    "Metric": {"Namespace": chart.namespace, "MetricName": metric,
                               "Dimensions": [{"Name": k, "Value": v} for k, v in chart.dimensions]},
                    "Period": period, "Stat": chart.stat}})
        client = session.client("cloudwatch", region_name=region, config=_CONFIG)
        request: dict[str, Any] = {
            "MetricDataQueries": queries, "ScanBy": "TimestampAscending",
            "StartTime": datetime.fromtimestamp(start, timezone.utc), "EndTime": datetime.fromtimestamp(end, timezone.utc)}
        while True:
            page = client.get_metric_data(**request)
            for result in page["MetricDataResults"]:
                chart = owner[result["Id"]]
                points = values.setdefault(chart.id, {})
                for stamp, value in zip(result["Timestamps"], result["Values"]):
                    t = int(stamp.timestamp())
                    points[t] = points.get(t, 0.0) + value * chart.scale
            if not page.get("NextToken"):
                break
            request["NextToken"] = page["NextToken"]

    born = live_since.replace(tzinfo=timezone.utc).timestamp() if live_since else start
    output = []
    for chart in charts:
        points = values.get(chart.id, {})
        row = []
        for t in range(start, end, period):
            value = points.get(t)
            # AWS sends no point when nothing was counted; for totals that is a real
            # zero. The last two points may still be on their way, so they stay empty.
            if value is None and chart.stat == "Sum" and born <= t < end - 2 * period:
                value = 0.0
            row.append([t, None if value is None else round(value, 3)])
        output.append({"id": chart.id, "part": chart.part, "title": chart.title, "about": chart.about,
                       "unit": chart.unit, "kind": "bar" if chart.stat == "Sum" else "line",
                       "series": [{"part": chart.part, "points": row}]})
    return output


# ── Logs ──────────────────────────────────────────────────────────────────────

def read_logs(session: Any, resources: Resources, *, search: str = "", errors_only: bool = False,
              before_ms: Optional[int] = None, clock: Callable[[], float] = time.monotonic,
              now: Optional[float] = None) -> dict[str, Any]:
    """The newest matching lines, newest first.

    CloudWatch returns the oldest lines of a period first, so short periods are
    read going back in time, each four times longer than the last. A period that
    cannot be read completely in time is dropped (it would leave a silent gap);
    `next_before` continues the search from there.
    """
    client = session.client("logs", region_name=resources.region, config=_CONFIG)
    now_ms = int((now or time.time()) * 1000)
    oldest = now_ms - LOG_HISTORY_SECONDS * 1000
    end = min(before_ms or now_ms, now_ms)
    newest_allowed = end
    needle = search.strip().lower()
    deadline = clock() + LOG_BUDGET_SECONDS
    span = 60_000
    lines: list[dict[str, Any]] = []

    def matches(message: str) -> bool:
        return (not needle or needle in message.lower()) and (not errors_only or bool(_ERROR_LINE.search(message)))

    def read(start: int, stop: int) -> Optional[list[dict[str, Any]]]:
        found = []
        for group in resources.log_groups:
            request: dict[str, Any] = {"logGroupName": group, "startTime": start, "endTime": stop}
            while True:
                page = client.filter_log_events(**request)
                for event in page.get("events", []):
                    message = event.get("message", "").rstrip()
                    if message and matches(message):
                        found.append({"id": event["eventId"], "at": event["timestamp"], "message": message[:8000],
                                      "is_error": bool(_ERROR_LINE.search(message))})
                if not page.get("nextToken"):
                    break
                if clock() > deadline:
                    return None
                request["nextToken"] = page["nextToken"]
        return found

    while end >= oldest and len(lines) < LOG_PAGE and clock() <= deadline:
        start = max(end - span, oldest)
        found = read(start, end)
        if found is None:
            if span > 15_000 and not lines and clock() <= deadline + LOG_BUDGET_SECONDS:
                span, deadline = span // 4, clock() + LOG_BUDGET_SECONDS / 2  # a very busy app: look at less
                continue
            break
        lines += found
        end, span = start - 1, span * 4
    lines.sort(key=lambda line: (line["at"], line["id"]), reverse=True)
    if len(lines) > LOG_PAGE:
        lines = lines[:LOG_PAGE]
        end = lines[-1]["at"]  # same-millisecond lines come again; the page removes repeats
        if end == newest_allowed:
            end -= 1
    return {"lines": lines, "next_before": end if end >= oldest else None, "searched_to": max(end, oldest)}


# ── Short-lived reuse ─────────────────────────────────────────────────────────

class Cache:
    """Keeps answers for a short time so several viewers cost one AWS request."""

    def __init__(self, seconds: float, limit: int = 500) -> None:
        self.seconds, self.limit = seconds, limit
        self._items: dict[Any, tuple[float, Any]] = {}

    def get(self, key: Any) -> Any:
        item = self._items.get(key)
        return item[1] if item and item[0] > time.monotonic() else None

    def put(self, key: Any, value: Any) -> Any:
        if len(self._items) >= self.limit:
            self._items.clear()
        self._items[key] = (time.monotonic() + self.seconds, value)
        return value


AWS_ERRORS = (ClientError, BotoCoreError)
