"""Vetted Terraform for standard deployment shapes.

Generating Terraform with the LLM takes minutes and can produce configurations
that fail at apply time. For the common shapes this module renders a
known-good configuration instantly from the generation context:

  * static frontend           -> S3 + CloudFront (or S3 website hosting)
  * containerized backend     -> ECS Fargate behind an ALB, optional RDS / Redis
  * frontend + backend        -> both of the above; the frontend is built
                                 against the backend's public URL

Other shapes still go through the LLM generator. The output has the same
structure as the LLM agent's response ({"files": {...},
"resource_specifications": [...]}) and passes the same validation.

Infrastructure profiles (context["infra_profile"], see infra_profiles.py):
  * "basic"    — default VPC, one task / server, single-AZ data services.
  * "scalable" — dedicated VPC over 2 AZs (public + private subnets, NAT),
                 ECS service of 2-10 tasks with CPU/memory autoscaling,
                 Multi-AZ RDS, Redis replication group, 2-node DocumentDB,
                 backups, encryption, CloudWatch alarms, CloudFront HTTPS edge.

Portable output (context["portable"]):
  Project analysis renders Terraform before any deployment exists, so names
  use var.name_prefix and the provider uses var.aws_region. Planning reuses
  those files unchanged and supplies both values in terraform.tfvars.

Static hosting modes (context["static_hosting"]):
  * "cloudfront" (default) — private bucket behind CloudFront, HTTPS.
  * "s3_website" — public S3 website endpoint, HTTP only. For accounts where
    AWS has not yet enabled CloudFront, so the API gets no CloudFront
    endpoint either (it is served from the load balancer over HTTP).

One address for site and backend (context["same_origin_paths"]):
  Some frontends request "/api/..." from their own address. Those paths are
  then routed to the backend: by the site's CloudFront distribution, or in
  s3_website mode by Amazon API Gateway, which also provides HTTPS there.

Apply-time choices made for speed:
  * ECS service starts at desired_count = 0; the deploy step scales it to
    the profile's minimum (output ecs_min_tasks) after the image is pushed,
    so ECS never cycles failing tasks while the repository is still empty.
  * Short target-group health checks and deregistration delay.
  * Basic RDS without Multi-AZ, Performance Insights or enhanced monitoring;
    no automated backups outside production (skips the initial backup).
  * CloudFront `wait_for_deployment = false`: Terraform returns as soon as
    the distribution is accepted instead of waiting for edge propagation.
"""
from __future__ import annotations

import json
from typing import Any, Optional

_RDS_ENGINES = {
    "postgres": {"engine": "postgres", "version": "16", "port": 5432, "scheme": "postgresql"},
    "mysql": {"engine": "mysql", "version": "8.0", "port": 3306, "scheme": "mysql"},
}
# AWS managed CloudFront policies
_CACHING_OPTIMIZED = "658327ea-f89d-4fab-a63d-7e88639e58f6"
_CACHING_DISABLED = "4135ea2d-6df8-44a3-9df3-4b5a84be39ad"
_ALL_VIEWER_EXCEPT_HOST = "b689b0a8-53d0-40ab-baf2-68738e2966ac"

STATIC_HOSTING_CLOUDFRONT = "cloudfront"
STATIC_HOSTING_S3_WEBSITE = "s3_website"

# resource_name_prefix value for portable (analysis-time) output.
PORTABLE_PREFIX = "${var.name_prefix}"

# Scalable ECS service bounds.
SCALABLE_MIN_TASKS = 2
SCALABLE_MAX_TASKS = 10


def _targets(context: dict[str, Any]) -> set[str]:
    strategy = context.get("strategy")
    if not isinstance(strategy, dict):
        return set()
    targets = {str(c.get("target")) for c in strategy.get("components") or [] if isinstance(c, dict)}
    targets.add(str(strategy.get("primary_target") or ""))
    return targets - {""}


def _components(context: dict[str, Any], fallback: str) -> list[str]:
    return [str(c) for c in context.get("required_application_components") or []] or [fallback]


def _spec(kind: str, name: str, components: list[str], purpose: str) -> dict[str, Any]:
    return {"type": kind, "name": name, "components": components, "purpose": purpose}


def is_scalable(context: dict[str, Any]) -> bool:
    return str(context.get("infra_profile") or "") == "scalable"


def _production(context: dict[str, Any]) -> bool:
    return str((context.get("deployment") or {}).get("environment") or "") == "production"


def _providers(context: dict[str, Any]) -> str:
    if context.get("portable"):
        region_expr = "var.aws_region"
        variables = '''
variable "aws_region" {
  type = string
}

variable "name_prefix" {
  type = string
}
'''
    else:
        region_expr = '"' + str((context.get("deployment") or {}).get("region") or "") + '"'
        variables = ""
    return f'''terraform {{
  required_providers {{
    aws = {{
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }}
  }}
}}

provider "aws" {{
  region = {region_expr}
}}

data "aws_region" "current" {{}}
{variables}'''


def _outputs(outputs: dict[str, str]) -> str:
    return "".join(f'\noutput "{name}" {{\n  value = {expr}\n}}\n' for name, expr in outputs.items())


def render(context: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Template for the context's strategy, or None to use the LLM generator."""
    targets = _targets(context)
    if not context.get("resource_name_prefix"):
        return None
    if targets == {"s3_cloudfront"}:
        return render_static_site(context)
    if "ec2" in targets and targets <= {"ec2", "rds", "documentdb"} and has_default_vpc(context):
        return render_ec2(context)
    if template_applies(context):
        return render_ecs_fargate(context)
    return None


def has_default_vpc(context: dict[str, Any]) -> bool:
    """Portable (analysis-time) output assumes one; planning re-checks it
    against AWS discovery before reusing files that read the default VPC."""
    if context.get("portable"):
        return True
    vpcs = (context.get("aws_discovery") or {}).get("vpcs") or []
    return any(v.get("is_default") for v in vpcs)


def template_applies(context: dict[str, Any]) -> bool:
    """ECS Fargate (+ ECR, RDS, static frontend). Basic needs the account's
    default VPC; scalable creates its own network."""
    targets = _targets(context)
    return (
        "ecs_fargate" in targets
        and targets <= {"ecs_fargate", "ecr", "rds", "documentdb", "s3_cloudfront"}
        and (is_scalable(context) or has_default_vpc(context))
        and bool(context.get("resource_name_prefix"))
    )


# ── Network ───────────────────────────────────────────────────────────────────

_DEFAULT_NETWORK = {
    "vpc": "data.aws_vpc.default.id",
    "public_subnets": "data.aws_subnets.default.ids",
    "private_subnets": "data.aws_subnets.default.ids",
    "public_ip": "true",
}

_DEFAULT_NETWORK_HCL = '''data "aws_vpc" "default" {
  default = true
}

data "aws_subnets" "default" {
  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.default.id]
  }
  filter {
    name   = "default-for-az"
    values = ["true"]
  }
}
'''


def _network(context: dict[str, Any]) -> tuple[str, list, dict[str, str]]:
    """(hcl, specs, refs). refs: vpc, public_subnets, private_subnets, public_ip."""
    if not is_scalable(context):
        return _DEFAULT_NETWORK_HCL, [], dict(_DEFAULT_NETWORK)
    prefix = context["resource_name_prefix"]
    hcl = f'''data "aws_availability_zones" "available" {{
  state = "available"
}}

resource "aws_vpc" "main" {{
  cidr_block           = "10.0.0.0/16"
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags = {{
    Name = "{prefix}-vpc"
  }}
}}

resource "aws_internet_gateway" "main" {{
  vpc_id = aws_vpc.main.id
  tags = {{
    Name = "{prefix}-igw"
  }}
}}

resource "aws_subnet" "public" {{
  count                   = 2
  vpc_id                  = aws_vpc.main.id
  cidr_block              = cidrsubnet(aws_vpc.main.cidr_block, 8, count.index)
  availability_zone       = data.aws_availability_zones.available.names[count.index]
  map_public_ip_on_launch = true
  tags = {{
    Name = "{prefix}-public-${{count.index + 1}}"
  }}
}}

resource "aws_subnet" "private" {{
  count             = 2
  vpc_id            = aws_vpc.main.id
  cidr_block        = cidrsubnet(aws_vpc.main.cidr_block, 8, count.index + 10)
  availability_zone = data.aws_availability_zones.available.names[count.index]
  tags = {{
    Name = "{prefix}-private-${{count.index + 1}}"
  }}
}}

resource "aws_eip" "nat" {{
  domain = "vpc"
  tags = {{
    Name = "{prefix}-nat"
  }}
}}

resource "aws_nat_gateway" "main" {{
  allocation_id = aws_eip.nat.id
  subnet_id     = aws_subnet.public[0].id
  depends_on    = [aws_internet_gateway.main]
  tags = {{
    Name = "{prefix}-nat"
  }}
}}

resource "aws_route_table" "public" {{
  vpc_id = aws_vpc.main.id
  route {{
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.main.id
  }}
  tags = {{
    Name = "{prefix}-public"
  }}
}}

resource "aws_route_table_association" "public" {{
  count          = 2
  subnet_id      = aws_subnet.public[count.index].id
  route_table_id = aws_route_table.public.id
}}

resource "aws_route_table" "private" {{
  vpc_id = aws_vpc.main.id
  route {{
    cidr_block     = "0.0.0.0/0"
    nat_gateway_id = aws_nat_gateway.main.id
  }}
  tags = {{
    Name = "{prefix}-private"
  }}
}}

resource "aws_route_table_association" "private" {{
  count          = 2
  subnet_id      = aws_subnet.private[count.index].id
  route_table_id = aws_route_table.private.id
}}

resource "aws_vpc_endpoint" "s3" {{
  vpc_id            = aws_vpc.main.id
  service_name      = "com.amazonaws.${{data.aws_region.current.name}}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = [aws_route_table.private.id]
}}
'''
    specs = [
        _spec("aws_vpc", "main", ["network"], "Dedicated VPC"),
        _spec("aws_internet_gateway", "main", ["network"], "Internet access for public subnets"),
        _spec("aws_subnet", "public", ["network"], "Public subnets in 2 AZs (load balancer, NAT)"),
        _spec("aws_subnet", "private", ["network"], "Private subnets in 2 AZs (application, data)"),
        _spec("aws_eip", "nat", ["network"], "NAT gateway address"),
        _spec("aws_nat_gateway", "main", ["network"], "Outbound internet for private subnets"),
        _spec("aws_route_table", "public", ["network"], "Public routing"),
        _spec("aws_route_table_association", "public", ["network"], "Public subnet routing"),
        _spec("aws_route_table", "private", ["network"], "Private routing through NAT"),
        _spec("aws_route_table_association", "private", ["network"], "Private subnet routing"),
        _spec("aws_vpc_endpoint", "s3", ["network"], "S3 gateway endpoint (image layers bypass NAT)"),
    ]
    return hcl, specs, {
        "vpc": "aws_vpc.main.id",
        "public_subnets": "aws_subnet.public[*].id",
        "private_subnets": "aws_subnet.private[*].id",
        "public_ip": "false",
    }


# ── Static site ───────────────────────────────────────────────────────────────

# Serves index.html for the app's own pages ("/gigs/12"), which are not files.
# CloudFront's error pages could do that too, but they apply to the backend's
# answers as well and would turn its 404 into a web page.
_SPA_FUNCTION = (
    "function handler(event) { var r = event.request; var f = r.uri.split('/').pop(); var i = f.lastIndexOf('.'); "
    "var known = ' html htm js mjs css map json txt xml ico png jpg jpeg gif svg webp avif woff woff2 ttf otf eot "
    "mp4 webm mp3 pdf wasm webmanifest zip csv '; "
    "if (i < 0 || known.indexOf(' ' + f.slice(i + 1).toLowerCase() + ' ') < 0) { r.uri = '/index.html'; } return r; }"
)


def _cloudfront_function(name: str, label: str, code: str) -> str:
    return f'''
resource "aws_cloudfront_function" "{name}" {{
  name    = "{label}"
  runtime = "cloudfront-js-2.0"
  publish = true
  code    = {json.dumps(code)}
}}
'''


def _cloudfront_api_routes(prefix: str, api_paths: list[dict[str, Any]], components: list[str]) -> tuple[str, str, list]:
    """Backend paths inside the site's distribution: (functions, origin and behaviors, specs)."""
    functions, specs = "", []
    routes = '''
  origin {
    domain_name = aws_lb.app.dns_name
    origin_id   = "backend"
    custom_origin_config {
      http_port              = 80
      https_port             = 443
      origin_protocol_policy = "http-only"
      origin_ssl_protocols   = ["TLSv1.2"]
    }
  }
'''
    for number, entry in enumerate(api_paths, 1):
        path, association = entry["path"], ""
        if entry.get("strip"):
            name = f"strip{number}"
            code = (f"function handler(event) {{ var r = event.request; "
                    f"r.uri = r.uri.slice({len(path)}) || '/'; return r; }}")
            functions += _cloudfront_function(name, f"{prefix}-strip{number}", code)
            specs.append(_spec("aws_cloudfront_function", name, components, f"Removes {path} before the backend"))
            association = f'''

    function_association {{
      event_type   = "viewer-request"
      function_arn = aws_cloudfront_function.{name}.arn
    }}'''
        for pattern in (path, f"{path}/*"):
            routes += f'''
  ordered_cache_behavior {{
    path_pattern             = "{pattern}"
    target_origin_id         = "backend"
    viewer_protocol_policy   = "redirect-to-https"
    allowed_methods          = ["GET", "HEAD", "OPTIONS", "PUT", "POST", "PATCH", "DELETE"]
    cached_methods           = ["GET", "HEAD"]
    cache_policy_id          = "{_CACHING_DISABLED}"
    origin_request_policy_id = "{_ALL_VIEWER_EXCEPT_HOST}"{association}
  }}
'''
    return functions, routes, specs


def _gateway(name: str, label: str, routes: list[tuple[str, str]], components: list[str],
             purpose: str) -> tuple[str, list, str]:
    """An HTTPS address (API Gateway) that passes each (route, target URL) on."""
    hcl = f'''
resource "aws_apigatewayv2_api" "{name}" {{
  name          = "{label}"
  protocol_type = "HTTP"
}}

resource "aws_apigatewayv2_stage" "{name}" {{
  api_id      = aws_apigatewayv2_api.{name}.id
  name        = "$default"
  auto_deploy = true
}}
'''
    specs = [_spec("aws_apigatewayv2_api", name, components, purpose),
             _spec("aws_apigatewayv2_stage", name, components, "Publishes the address")]
    for number, (route, target) in enumerate(routes, 1):
        item = f"{name}{number}"
        hcl += f'''
resource "aws_apigatewayv2_integration" "{item}" {{
  api_id             = aws_apigatewayv2_api.{name}.id
  integration_type   = "HTTP_PROXY"
  integration_method = "ANY"
  integration_uri    = "{target}"
}}

resource "aws_apigatewayv2_route" "{item}" {{
  api_id    = aws_apigatewayv2_api.{name}.id
  route_key = "{route}"
  target    = "integrations/${{aws_apigatewayv2_integration.{item}.id}}"
}}
'''
        specs += [_spec("aws_apigatewayv2_integration", item, components, f"Target of {route}"),
                  _spec("aws_apigatewayv2_route", item, components, f"Route {route}")]
    return hcl, specs, f"${{aws_apigatewayv2_api.{name}.api_endpoint}}"


def _site_gateway(prefix: str, api_paths: list[dict[str, Any]], components: list[str]) -> tuple[str, list, str]:
    """S3 website and backend behind one HTTPS address, without CloudFront."""
    backend = "http://${aws_lb.app.dns_name}"
    routes = []
    for entry in api_paths:
        kept = "" if entry.get("strip") else entry["path"]
        routes += [(f"ANY {entry['path']}", f"{backend}{kept or '/'}"),
                   (f"ANY {entry['path']}/{{proxy+}}", f"{backend}{kept}/{{proxy}}")]
    # $default receives everything else and keeps the full path.
    routes.append(("$default", "http://${aws_s3_bucket_website_configuration.site.website_endpoint}"))
    return _gateway("site", f"{prefix}-site", routes, components, "One HTTPS address for the site and its API")


def _site_block(prefix: str, hosting: str, components: list[str], scalable: bool = False,
                api_paths: Optional[list[dict[str, Any]]] = None) -> tuple[str, list, dict, str]:
    """Bucket + hosting resources. Returns (hcl, specs, outputs, site_url_expr).

    `api_paths` are served by the backend (aws_lb.app) under the site's address.

    Both modes use the same bucket address and name prefix, so switching
    modes keeps the existing bucket and only swaps the hosting resources.
    """
    hcl = f'''resource "aws_s3_bucket" "site" {{
  bucket_prefix = "{prefix}-site-"
  force_destroy = true
}}

resource "aws_s3_bucket_ownership_controls" "site" {{
  bucket = aws_s3_bucket.site.id
  rule {{
    object_ownership = "BucketOwnerEnforced"
  }}
}}
'''
    specs = [
        _spec("aws_s3_bucket", "site", components, "Static site files"),
        _spec("aws_s3_bucket_ownership_controls", "site", components, "Disable ACLs"),
        _spec("aws_s3_bucket_public_access_block", "site", components, "Bucket public access settings"),
        _spec("aws_s3_bucket_policy", "site", components, "Read access for the site"),
    ]
    outputs = {"s3_bucket_name": "aws_s3_bucket.site.bucket"}
    if scalable:
        hcl += '''
resource "aws_s3_bucket_versioning" "site" {
  bucket = aws_s3_bucket.site.id
  versioning_configuration {
    status = "Enabled"
  }
}
'''
        specs.append(_spec("aws_s3_bucket_versioning", "site", components, "Keep previous site versions"))

    if hosting == STATIC_HOSTING_S3_WEBSITE:
        hcl += '''
resource "aws_s3_bucket_public_access_block" "site" {
  bucket                  = aws_s3_bucket.site.id
  block_public_acls       = true
  ignore_public_acls      = true
  block_public_policy     = false
  restrict_public_buckets = false
}

resource "aws_s3_bucket_website_configuration" "site" {
  bucket = aws_s3_bucket.site.id
  index_document {
    suffix = "index.html"
  }
  error_document {
    key = "index.html"
  }
}

resource "aws_s3_bucket_policy" "site" {
  bucket     = aws_s3_bucket.site.id
  depends_on = [aws_s3_bucket_public_access_block.site]
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "PublicRead"
      Effect    = "Allow"
      Principal = "*"
      Action    = "s3:GetObject"
      Resource  = "${aws_s3_bucket.site.arn}/*"
    }]
  })
}
'''
        specs.append(_spec("aws_s3_bucket_website_configuration", "site", components, "S3 website hosting"))
        site_url = "http://${aws_s3_bucket_website_configuration.site.website_endpoint}"
        outputs["website_url"] = f'"{site_url}"'
        if api_paths:
            gateway_hcl, gateway_specs, site_url = _site_gateway(prefix, api_paths, components)
            return hcl + gateway_hcl, specs + gateway_specs, outputs, site_url
        return hcl, specs, outputs, site_url

    api_routes, spa_association = "", ""
    page_fallback = '''
  custom_error_response {
    error_code         = 403
    response_code      = 200
    response_page_path = "/index.html"
  }

  custom_error_response {
    error_code         = 404
    response_code      = 200
    response_page_path = "/index.html"
  }
'''
    if api_paths:
        functions, api_routes, api_specs = _cloudfront_api_routes(prefix, api_paths, components)
        hcl += _cloudfront_function("pages", f"{prefix}-pages", _SPA_FUNCTION) + functions
        specs += [_spec("aws_cloudfront_function", "pages", components, "Serves the app for its page addresses"), *api_specs]
        page_fallback = ""
        spa_association = '''

    function_association {
      event_type   = "viewer-request"
      function_arn = aws_cloudfront_function.pages.arn
    }'''

    hcl += f'''
resource "aws_s3_bucket_public_access_block" "site" {{
  bucket                  = aws_s3_bucket.site.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}}

resource "aws_cloudfront_origin_access_control" "site" {{
  name                              = "{prefix}-oac"
  origin_access_control_origin_type = "s3"
  signing_behavior                  = "always"
  signing_protocol                  = "sigv4"
}}

resource "aws_cloudfront_distribution" "site" {{
  enabled             = true
  default_root_object = "index.html"
  price_class         = "PriceClass_200"
  wait_for_deployment = false
  comment             = "{prefix} static site"

  origin {{
    domain_name              = aws_s3_bucket.site.bucket_regional_domain_name
    origin_id                = "s3-site"
    origin_access_control_id = aws_cloudfront_origin_access_control.site.id
  }}
{api_routes}
  default_cache_behavior {{
    target_origin_id       = "s3-site"
    viewer_protocol_policy = "redirect-to-https"
    allowed_methods        = ["GET", "HEAD", "OPTIONS"]
    cached_methods         = ["GET", "HEAD"]
    compress               = true
    cache_policy_id        = "{_CACHING_OPTIMIZED}"{spa_association}
  }}
{page_fallback}
  restrictions {{
    geo_restriction {{
      restriction_type = "none"
    }}
  }}

  viewer_certificate {{
    cloudfront_default_certificate = true
  }}
}}

resource "aws_s3_bucket_policy" "site" {{
  bucket     = aws_s3_bucket.site.id
  depends_on = [aws_s3_bucket_public_access_block.site]
  policy = jsonencode({{
    Version = "2012-10-17"
    Statement = [{{
      Sid       = "AllowCloudFrontRead"
      Effect    = "Allow"
      Principal = {{ Service = "cloudfront.amazonaws.com" }}
      Action    = "s3:GetObject"
      Resource  = "${{aws_s3_bucket.site.arn}}/*"
      Condition = {{
        StringEquals = {{ "AWS:SourceArn" = aws_cloudfront_distribution.site.arn }}
      }}
    }}]
  }})
}}
'''
    specs += [
        _spec("aws_cloudfront_origin_access_control", "site", components, "CloudFront access to the bucket"),
        _spec("aws_cloudfront_distribution", "site", components, "HTTPS CDN in front of the bucket"),
    ]
    outputs["cloudfront_distribution_id"] = "aws_cloudfront_distribution.site.id"
    outputs["cloudfront_domain_name"] = "aws_cloudfront_distribution.site.domain_name"
    return hcl, specs, outputs, "https://${aws_cloudfront_distribution.site.domain_name}"


def render_static_site(context: dict[str, Any]) -> dict[str, Any]:
    prefix = context["resource_name_prefix"]
    hosting = context.get("static_hosting") or STATIC_HOSTING_CLOUDFRONT
    hcl, specs, outputs, site_url = _site_block(
        prefix, hosting, _components(context, "frontend"), is_scalable(context),
    )
    outputs["frontend_url"] = f'"{site_url}"'
    return {
        "files": {"main.tf": hcl + _outputs(outputs), "providers.tf": _providers(context)},
        "resource_specifications": specs,
    }


# ── Shared: managed database ──────────────────────────────────────────────────

def _database_block(prefix: str, database: dict[str, Any], production: bool,
                    client_sg: str, net: dict[str, str],
                    scalable: bool = False) -> tuple[str, list, dict]:
    """RDS instance reachable only from security group `client_sg`.

    Scalable: Multi-AZ standby, 7-day backups, encrypted storage that grows
    automatically up to 100 GB.
    """
    if scalable:
        sizing = '''  instance_class               = "db.t4g.small"
  allocated_storage            = 20
  max_allocated_storage        = 100
  storage_type                 = "gp3"
  storage_encrypted            = true
  multi_az                     = true
  backup_retention_period      = 7
  copy_tags_to_snapshot        = true'''
    else:
        sizing = f'''  instance_class               = "db.t4g.micro"
  allocated_storage            = 20
  storage_type                 = "gp3"
  multi_az                     = false
  backup_retention_period      = {1 if production else 0}'''
    hcl = f'''
variable "db_username" {{
  type = string
}}

variable "db_password" {{
  type      = string
  sensitive = true
}}

variable "db_name" {{
  type = string
}}

resource "aws_db_subnet_group" "db" {{
  name       = "{prefix}-db"
  subnet_ids = {net["private_subnets"]}
}}

resource "aws_security_group" "db" {{
  name        = "{prefix}-db"
  description = "Database, reachable only from the application"
  vpc_id      = {net["vpc"]}

  ingress {{
    from_port       = {database["port"]}
    to_port         = {database["port"]}
    protocol        = "tcp"
    security_groups = [aws_security_group.{client_sg}.id]
  }}
}}

resource "aws_db_instance" "db" {{
  identifier                   = "{prefix}-db"
  engine                       = "{database["engine"]}"
  engine_version               = "{database["version"]}"
{sizing}
  db_name                      = var.db_name
  username                     = var.db_username
  password                     = var.db_password
  db_subnet_group_name         = aws_db_subnet_group.db.name
  vpc_security_group_ids       = [aws_security_group.db.id]
  publicly_accessible          = false
  performance_insights_enabled = false
  monitoring_interval          = 0
  apply_immediately            = true
  auto_minor_version_upgrade   = true
  skip_final_snapshot          = true
  deletion_protection          = false
}}
'''
    specs = [
        _spec("aws_db_subnet_group", "db", ["database"], "Database subnets"),
        _spec("aws_security_group", "db", ["database"], "Database ingress from the application"),
        _spec("aws_db_instance", "db", ["database"],
              f"Managed {database['engine']}" + (" (Multi-AZ)" if scalable else "")),
    ]
    return hcl, specs, {"db_endpoint": "aws_db_instance.db.address"}


# ── Shared: secrets of the app itself (JWT_SECRET, SESSION_SECRET, ...) ──────

APP_SECRET_PREFIX = "app_secret_"  # Terraform variable: app_secret_jwt_secret


def _app_secret_variables(context: dict[str, Any]) -> str:
    """Variables for the app's own secrets; the platform supplies random values."""
    return "".join(f'''
variable "{APP_SECRET_PREFIX}{name.lower()}" {{
  type      = string
  sensitive = true
}}
''' for name in context.get("app_secret_names") or [])


# ── Shared: MongoDB (Amazon DocumentDB) ───────────────────────────────────────

# Env names apps commonly read their MongoDB connection string from.
MONGO_ENV_NAMES = ("MONGODB_URI", "MONGO_URI", "MONGO_URL", "MONGODB_URL")
# DocumentDB specifics: one replica set "rs0", no retryable writes, users live
# in the admin database. TLS is disabled by the cluster parameter group.
# No readPreference: drivers refuse a transaction that does not read from the
# primary, and apps expect to read what they have just written.
MONGO_URI_OPTIONS = "replicaSet=rs0&retryWrites=false&authSource=admin"


def _documentdb_block(prefix: str, production: bool, client_sg: str,
                      net: dict[str, str], scalable: bool = False) -> tuple[str, list, dict, str]:
    """MongoDB-compatible DocumentDB cluster reachable only from `client_sg`.

    TLS is turned off (parameter group) so any MongoDB driver connects without
    AWS's CA bundle; the cluster is private and admits only the app's
    security group. Scalable runs two instances in different AZs.
    Returns (hcl, specs, outputs, connection_uri_expression).
    """
    instances = 2 if scalable else 1
    retention = 7 if (production or scalable) else 1
    hcl = f'''
variable "docdb_username" {{
  type = string
}}

variable "docdb_password" {{
  type      = string
  sensitive = true
}}

variable "docdb_name" {{
  type = string
}}

resource "aws_docdb_subnet_group" "mongo" {{
  name       = "{prefix}-mongo"
  subnet_ids = {net["private_subnets"]}
}}

resource "aws_security_group" "mongo" {{
  name        = "{prefix}-mongo"
  description = "DocumentDB, reachable only from the application"
  vpc_id      = {net["vpc"]}

  ingress {{
    from_port       = 27017
    to_port         = 27017
    protocol        = "tcp"
    security_groups = [aws_security_group.{client_sg}.id]
  }}
}}

resource "aws_docdb_cluster_parameter_group" "mongo" {{
  name   = "{prefix}-mongo"
  family = "docdb5.0"

  parameter {{
    name  = "tls"
    value = "disabled"
  }}
}}

resource "aws_docdb_cluster" "mongo" {{
  cluster_identifier              = "{prefix}-mongo"
  engine                          = "docdb"
  engine_version                  = "5.0.0"
  master_username                 = var.docdb_username
  master_password                 = var.docdb_password
  db_subnet_group_name            = aws_docdb_subnet_group.mongo.name
  vpc_security_group_ids          = [aws_security_group.mongo.id]
  db_cluster_parameter_group_name = aws_docdb_cluster_parameter_group.mongo.name
  storage_encrypted               = true
  backup_retention_period         = {retention}
  skip_final_snapshot             = true
  deletion_protection             = false
  apply_immediately               = true
}}

resource "aws_docdb_cluster_instance" "mongo" {{
  count              = {instances}
  identifier         = "{prefix}-mongo-${{count.index + 1}}"
  cluster_identifier = aws_docdb_cluster.mongo.id
  instance_class     = "db.t4g.medium"
  apply_immediately  = true
}}
'''
    specs = [
        _spec("aws_docdb_subnet_group", "mongo", ["database"], "DocumentDB subnets"),
        _spec("aws_security_group", "mongo", ["database"], "DocumentDB ingress from the application"),
        _spec("aws_docdb_cluster_parameter_group", "mongo", ["database"], "DocumentDB settings (TLS off, private)"),
        _spec("aws_docdb_cluster", "mongo", ["database"], "MongoDB-compatible database cluster"),
        _spec("aws_docdb_cluster_instance", "mongo", ["database"], f"DocumentDB instances ({instances})"),
    ]
    uri = ("mongodb://${var.docdb_username}:${var.docdb_password}@${aws_docdb_cluster.mongo.endpoint}:27017/"
           "${var.docdb_name}?" + MONGO_URI_OPTIONS)
    return hcl, specs, {"mongodb_endpoint": "aws_docdb_cluster.mongo.endpoint"}, uri


# ── Shared: Redis (ElastiCache) ───────────────────────────────────────────────

def _redis_block(prefix: str, client_sg: str, net: dict[str, str],
                 scalable: bool) -> tuple[str, list, dict, str]:
    """Redis reachable only from `client_sg`. Returns (hcl, specs, outputs, url).

    Basic: one cache node. Scalable: primary + replica in different AZs with
    automatic failover (in-transit encryption stays off so redis:// works).
    """
    hcl = f'''
resource "aws_elasticache_subnet_group" "cache" {{
  name       = "{prefix}-cache"
  subnet_ids = {net["private_subnets"]}
}}

resource "aws_security_group" "cache" {{
  name        = "{prefix}-cache"
  description = "Redis, reachable only from the application"
  vpc_id      = {net["vpc"]}

  ingress {{
    from_port       = 6379
    to_port         = 6379
    protocol        = "tcp"
    security_groups = [aws_security_group.{client_sg}.id]
  }}
}}
'''
    specs = [
        _spec("aws_elasticache_subnet_group", "cache", ["cache"], "Cache subnets"),
        _spec("aws_security_group", "cache", ["cache"], "Cache ingress from app"),
    ]
    if scalable:
        hcl += f'''
resource "aws_elasticache_replication_group" "cache" {{
  replication_group_id       = "{prefix}-cache"
  description                = "{prefix} Redis"
  engine                     = "redis"
  node_type                  = "cache.t4g.small"
  num_cache_clusters         = 2
  automatic_failover_enabled = true
  multi_az_enabled           = true
  port                       = 6379
  subnet_group_name          = aws_elasticache_subnet_group.cache.name
  security_group_ids         = [aws_security_group.cache.id]
  at_rest_encryption_enabled = true
  snapshot_retention_limit   = 3
  apply_immediately          = true
}}
'''
        specs.append(_spec("aws_elasticache_replication_group", "cache", ["cache"],
                           "Managed Redis with a replica and automatic failover"))
        address = "aws_elasticache_replication_group.cache.primary_endpoint_address"
    else:
        hcl += f'''
resource "aws_elasticache_cluster" "cache" {{
  cluster_id         = "{prefix}-cache"
  engine             = "redis"
  node_type          = "cache.t4g.micro"
  num_cache_nodes    = 1
  port               = 6379
  subnet_group_name  = aws_elasticache_subnet_group.cache.name
  security_group_ids = [aws_security_group.cache.id]
  apply_immediately  = true
}}
'''
        specs.append(_spec("aws_elasticache_cluster", "cache", ["cache"], "Managed Redis"))
        address = "aws_elasticache_cluster.cache.cache_nodes[0].address"
    return hcl, specs, {"redis_endpoint": address}, "redis://${" + address + "}:6379/0"


# ── Server (EC2, configured by Ansible) ───────────────────────────────────────

def render_ec2(context: dict[str, Any]) -> dict[str, Any]:
    """One Ubuntu server for apps that are configured with Ansible.

    Terraform only creates the machine; ansible_engine installs the runtime,
    the app, systemd and nginx. SSH is opened only to the worker's IP
    (var.admin_cidr) with a per-deployment key (var.ssh_public_key); both
    are supplied by the platform in terraform.tfvars. The server always runs
    in the default VPC; the scalable profile still makes its data services
    highly available.
    """
    prefix = context["resource_name_prefix"]
    services = set(context.get("required_data_services") or [])
    database = next((_RDS_ENGINES[s] for s in ("postgres", "mysql") if s in services), None)
    production = _production(context)
    scalable = is_scalable(context)
    components = _components(context, "app")
    net = dict(_DEFAULT_NETWORK)

    main_tf = f'''variable "ssh_public_key" {{
  type = string
}}

variable "admin_cidr" {{
  type = string
}}

{_DEFAULT_NETWORK_HCL}
data "aws_ssm_parameter" "ubuntu" {{
  name = "/aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id"
}}

resource "aws_key_pair" "server" {{
  key_name   = "{prefix}-key"
  public_key = var.ssh_public_key
}}

resource "aws_security_group" "server" {{
  name        = "{prefix}-server"
  description = "HTTP from anywhere, SSH only from the InfraGenie worker"
  vpc_id      = data.aws_vpc.default.id

  ingress {{
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }}

  ingress {{
    from_port   = 22
    to_port     = 22
    protocol    = "tcp"
    cidr_blocks = [var.admin_cidr]
  }}

  egress {{
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }}
}}

resource "aws_instance" "server" {{
  ami                         = data.aws_ssm_parameter.ubuntu.value
  instance_type               = "{"t3.medium" if scalable else "t3.small"}"
  subnet_id                   = data.aws_subnets.default.ids[0]
  vpc_security_group_ids      = [aws_security_group.server.id]
  key_name                    = aws_key_pair.server.key_name
  associate_public_ip_address = true

  root_block_device {{
    volume_type = "gp3"
    volume_size = {30 if scalable else 20}
    encrypted   = true
  }}

  metadata_options {{
    http_tokens = "required"
  }}

  tags = {{
    Name = "{prefix}-server"
  }}

  lifecycle {{
    ignore_changes = [ami]
  }}
}}

resource "aws_eip" "server" {{
  instance = aws_instance.server.id
  domain   = "vpc"
}}
'''
    specs = [
        _spec("aws_key_pair", "server", components, "SSH key for Ansible"),
        _spec("aws_security_group", "server", components, "HTTP in, SSH from the worker only"),
        _spec("aws_instance", "server", components, "Application server"),
        _spec("aws_eip", "server", components, "Stable public IP"),
    ]
    outputs = {
        "instance_id": "aws_instance.server.id",
        "instance_public_ip": "aws_eip.server.public_ip",
    }
    if database:
        db_hcl, db_specs, db_outputs = _database_block(prefix, database, production, "server", net, scalable)
        main_tf += db_hcl
        specs += db_specs
        outputs.update(db_outputs)
    if "mongodb" in services:
        # The connection string is written to the app environment by Ansible.
        mongo_hcl, mongo_specs, mongo_outputs, _ = _documentdb_block(prefix, production, "server", net, scalable)
        main_tf += mongo_hcl
        specs += mongo_specs
        outputs.update(mongo_outputs)
    main_tf += _app_secret_variables(context)  # written to the app environment by Ansible
    return {
        "files": {"main.tf": main_tf + _outputs(outputs), "providers.tf": _providers(context)},
        "resource_specifications": specs,
    }


# ── Containerized backend (+ optional frontend) ───────────────────────────────

def _api_front(prefix: str, components: list[str]) -> tuple[str, list, str]:
    """HTTPS CloudFront in front of the ALB (no caching), so an HTTPS frontend
    can call the API without mixed-content errors."""
    hcl = f'''
resource "aws_cloudfront_distribution" "api" {{
  enabled             = true
  price_class         = "PriceClass_200"
  wait_for_deployment = false
  comment             = "{prefix} API"

  origin {{
    domain_name = aws_lb.app.dns_name
    origin_id   = "alb"
    custom_origin_config {{
      http_port              = 80
      https_port             = 443
      origin_protocol_policy = "http-only"
      origin_ssl_protocols   = ["TLSv1.2"]
    }}
  }}

  default_cache_behavior {{
    target_origin_id         = "alb"
    viewer_protocol_policy   = "allow-all"
    allowed_methods          = ["GET", "HEAD", "OPTIONS", "PUT", "POST", "PATCH", "DELETE"]
    cached_methods           = ["GET", "HEAD"]
    cache_policy_id          = "{_CACHING_DISABLED}"
    origin_request_policy_id = "{_ALL_VIEWER_EXCEPT_HOST}"
  }}

  restrictions {{
    geo_restriction {{
      restriction_type = "none"
    }}
  }}

  viewer_certificate {{
    cloudfront_default_certificate = true
  }}
}}
'''
    return (hcl, [_spec("aws_cloudfront_distribution", "api", components, "HTTPS endpoint for the API")],
            "https://${aws_cloudfront_distribution.api.domain_name}")


def _ecs_scaling_block(prefix: str, components: list[str], database: bool) -> tuple[str, list]:
    """Target-tracking autoscaling for the ECS service plus CloudWatch alarms."""
    hcl = f'''
resource "aws_appautoscaling_target" "app" {{
  service_namespace  = "ecs"
  resource_id        = "service/${{aws_ecs_cluster.app.name}}/${{aws_ecs_service.app.name}}"
  scalable_dimension = "ecs:service:DesiredCount"
  min_capacity       = {SCALABLE_MIN_TASKS}
  max_capacity       = {SCALABLE_MAX_TASKS}
}}

resource "aws_appautoscaling_policy" "cpu" {{
  name               = "{prefix}-cpu"
  policy_type        = "TargetTrackingScaling"
  service_namespace  = aws_appautoscaling_target.app.service_namespace
  resource_id        = aws_appautoscaling_target.app.resource_id
  scalable_dimension = aws_appautoscaling_target.app.scalable_dimension

  target_tracking_scaling_policy_configuration {{
    target_value       = 60
    scale_in_cooldown  = 120
    scale_out_cooldown = 60
    predefined_metric_specification {{
      predefined_metric_type = "ECSServiceAverageCPUUtilization"
    }}
  }}
}}

resource "aws_appautoscaling_policy" "memory" {{
  name               = "{prefix}-memory"
  policy_type        = "TargetTrackingScaling"
  service_namespace  = aws_appautoscaling_target.app.service_namespace
  resource_id        = aws_appautoscaling_target.app.resource_id
  scalable_dimension = aws_appautoscaling_target.app.scalable_dimension

  target_tracking_scaling_policy_configuration {{
    target_value       = 75
    scale_in_cooldown  = 120
    scale_out_cooldown = 60
    predefined_metric_specification {{
      predefined_metric_type = "ECSServiceAverageMemoryUtilization"
    }}
  }}
}}

resource "aws_cloudwatch_metric_alarm" "alb_5xx" {{
  alarm_name          = "{prefix}-alb-5xx"
  alarm_description   = "Application returned more than 10 5xx responses in 5 minutes"
  namespace           = "AWS/ApplicationELB"
  metric_name         = "HTTPCode_Target_5XX_Count"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 10
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  dimensions = {{
    LoadBalancer = aws_lb.app.arn_suffix
  }}
}}

resource "aws_cloudwatch_metric_alarm" "unhealthy_targets" {{
  alarm_name          = "{prefix}-unhealthy-targets"
  alarm_description   = "At least one application task failed its health check for 3 minutes"
  namespace           = "AWS/ApplicationELB"
  metric_name         = "UnHealthyHostCount"
  statistic           = "Maximum"
  period              = 60
  evaluation_periods  = 3
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  dimensions = {{
    LoadBalancer = aws_lb.app.arn_suffix
    TargetGroup  = aws_lb_target_group.app.arn_suffix
  }}
}}

resource "aws_cloudwatch_metric_alarm" "ecs_cpu" {{
  alarm_name          = "{prefix}-ecs-cpu-high"
  alarm_description   = "Service CPU above 85% for 10 minutes even with autoscaling"
  namespace           = "AWS/ECS"
  metric_name         = "CPUUtilization"
  statistic           = "Average"
  period              = 300
  evaluation_periods  = 2
  threshold           = 85
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  dimensions = {{
    ClusterName = aws_ecs_cluster.app.name
    ServiceName = aws_ecs_service.app.name
  }}
}}
'''
    specs = [
        _spec("aws_appautoscaling_target", "app", components,
              f"Autoscale the service between {SCALABLE_MIN_TASKS} and {SCALABLE_MAX_TASKS} tasks"),
        _spec("aws_appautoscaling_policy", "cpu", components, "Scale on CPU (target 60%)"),
        _spec("aws_appautoscaling_policy", "memory", components, "Scale on memory (target 75%)"),
        _spec("aws_cloudwatch_metric_alarm", "alb_5xx", components, "Alarm on server errors"),
        _spec("aws_cloudwatch_metric_alarm", "unhealthy_targets", components, "Alarm on failing tasks"),
        _spec("aws_cloudwatch_metric_alarm", "ecs_cpu", components, "Alarm on sustained high CPU"),
    ]
    if database:
        hcl += f'''
resource "aws_cloudwatch_metric_alarm" "db_cpu" {{
  alarm_name          = "{prefix}-db-cpu-high"
  alarm_description   = "Database CPU above 80% for 15 minutes"
  namespace           = "AWS/RDS"
  metric_name         = "CPUUtilization"
  statistic           = "Average"
  period              = 300
  evaluation_periods  = 3
  threshold           = 80
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  dimensions = {{
    DBInstanceIdentifier = aws_db_instance.db.identifier
  }}
}}
'''
        specs.append(_spec("aws_cloudwatch_metric_alarm", "db_cpu", ["database"], "Alarm on database CPU"))
    return hcl, specs


def render_ecs_fargate(context: dict[str, Any]) -> Optional[dict[str, Any]]:
    if not template_applies(context):
        return None
    prefix = context["resource_name_prefix"]
    port = int(context.get("container_port") or 8000)
    health_path = str(context.get("health_check_path") or "/")
    services = set(context.get("required_data_services") or [])
    database = next((_RDS_ENGINES[s] for s in ("postgres", "mysql") if s in services), None)
    redis = "redis" in services
    production = _production(context)
    scalable = is_scalable(context)
    components = _components(context, "app")
    with_frontend = "s3_cloudfront" in _targets(context)
    hosting = context.get("static_hosting") or STATIC_HOSTING_CLOUDFRONT
    net_hcl, net_specs, net = _network(context)

    site_hcl, site_specs, site_outputs, site_url = ("", [], {}, "")
    # The listener below has replace_triggered_by: AWS refuses to delete a target
    # group a listener still uses, so when the group has to be replaced (port
    # change) the listener must go first.
    api_hcl, api_specs, api_url = "", [], "http://${aws_lb.app.dns_name}"
    if with_frontend:
        api_paths = context.get("same_origin_paths") or []
        site_hcl, site_specs, site_outputs, site_url = _site_block(prefix, hosting, components, scalable, api_paths)
        if api_paths and hosting == STATIC_HOSTING_S3_WEBSITE:
            # The site is now HTTPS, and browsers block HTTP requests from it.
            api_hcl, api_specs, api_url = _gateway(
                "api", f"{prefix}-api", [("$default", "http://${aws_lb.app.dns_name}")], components,
                "HTTPS endpoint for the API")
    if hosting == STATIC_HOSTING_CLOUDFRONT and (scalable or with_frontend):
        api_hcl, api_specs, api_url = _api_front(prefix, components)

    env_vars = [f'{{ name = "PORT", value = "{port}" }}']
    if with_frontend:
        # Common names backends read their allowed browser origin(s) from.
        env_vars += [
            f'{{ name = "{name}", value = "{site_url}" }}'
            for name in ("FRONTEND_URL", "ALLOWED_ORIGINS", "CORS_ORIGINS")
        ]
    if database:
        env_vars.append(
            '{ name = "DATABASE_URL", value = "' + database["scheme"]
            + '://${var.db_username}:${var.db_password}@${aws_db_instance.db.endpoint}/${var.db_name}" }'
        )
    redis_hcl, redis_specs, redis_outputs = "", [], {}
    if redis:
        redis_hcl, redis_specs, redis_outputs, redis_url = _redis_block(prefix, "app", net, scalable)
        env_vars.append(f'{{ name = "REDIS_URL", value = "{redis_url}" }}')
    mongo = "mongodb" in services
    if mongo:
        mongo_hcl, mongo_specs, mongo_outputs, mongo_uri = _documentdb_block(prefix, production, "app", net, scalable)
        env_vars += [f'{{ name = "{name}", value = "{mongo_uri}" }}' for name in MONGO_ENV_NAMES]
    env_vars += [
        f'{{ name = "{name}", value = "${{var.{APP_SECRET_PREFIX}{name.lower()}}}" }}'
        for name in context.get("app_secret_names") or []
    ]
    env_block = ",\n        ".join(env_vars)

    ecr_extra = ""
    cluster_extra = ""
    service_extra = ""
    alb_extra = ""
    if scalable:
        ecr_extra = '''

  image_scanning_configuration {
    scan_on_push = true
  }'''
        cluster_extra = '''

  setting {
    name  = "containerInsights"
    value = "enabled"
  }'''
        service_extra = '''

  deployment_circuit_breaker {
    enable   = true
    rollback = false
  }'''
        alb_extra = "\n  drop_invalid_header_fields = true"

    main_tf = net_hcl + f'''
resource "aws_ecr_repository" "app" {{
  name                 = "{prefix}-app"
  image_tag_mutability = "MUTABLE"
  force_delete         = true{ecr_extra}
}}

resource "aws_cloudwatch_log_group" "app" {{
  name              = "/ecs/{prefix}"
  retention_in_days = {30 if scalable else 7}
}}

resource "aws_iam_role" "execution" {{
  name = "{prefix}-ecs-exec"
  assume_role_policy = jsonencode({{
    Version = "2012-10-17"
    Statement = [{{
      Effect    = "Allow"
      Principal = {{ Service = "ecs-tasks.amazonaws.com" }}
      Action    = "sts:AssumeRole"
    }}]
  }})
}}

resource "aws_iam_role_policy_attachment" "execution" {{
  role       = aws_iam_role.execution.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}}

resource "aws_security_group" "alb" {{
  name        = "{prefix}-alb"
  description = "Public HTTP to the load balancer"
  vpc_id      = {net["vpc"]}

  ingress {{
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }}

  egress {{
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }}
}}

resource "aws_security_group" "app" {{
  name        = "{prefix}-app"
  description = "Application tasks, reachable only from the load balancer"
  vpc_id      = {net["vpc"]}

  ingress {{
    from_port       = {port}
    to_port         = {port}
    protocol        = "tcp"
    security_groups = [aws_security_group.alb.id]
  }}

  egress {{
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }}
}}

resource "aws_lb" "app" {{
  name               = "{prefix}-alb"
  load_balancer_type = "application"
  security_groups    = [aws_security_group.alb.id]
  subnets            = {net["public_subnets"]}{alb_extra}
}}

resource "aws_lb_target_group" "app" {{
  name                 = "{prefix}-tg"
  port                 = {port}
  protocol             = "HTTP"
  target_type          = "ip"
  vpc_id               = {net["vpc"]}
  deregistration_delay = {30 if scalable else 10}

  health_check {{
    path                = "{health_path}"
    matcher             = "200-499"
    interval            = 10
    timeout             = 5
    healthy_threshold   = 2
    unhealthy_threshold = 3
  }}
}}

resource "aws_lb_listener" "http" {{
  load_balancer_arn = aws_lb.app.arn
  port              = 80
  protocol          = "HTTP"

  default_action {{
    type             = "forward"
    target_group_arn = aws_lb_target_group.app.arn
  }}

  lifecycle {{
    replace_triggered_by = [aws_lb_target_group.app.id]
  }}
}}

resource "aws_ecs_cluster" "app" {{
  name = "{prefix}-cluster"{cluster_extra}
}}

resource "aws_ecs_task_definition" "app" {{
  family                   = "{prefix}-app"
  network_mode             = "awsvpc"
  requires_compatibilities = ["FARGATE"]
  cpu                      = 512
  memory                   = 1024
  execution_role_arn       = aws_iam_role.execution.arn

  container_definitions = jsonencode([{{
    name         = "app"
    image        = "${{aws_ecr_repository.app.repository_url}}:latest"
    essential    = true
    portMappings = [{{ containerPort = {port}, protocol = "tcp" }}]
    environment = [
        {env_block}
    ]
    logConfiguration = {{
      logDriver = "awslogs"
      options = {{
        awslogs-group         = aws_cloudwatch_log_group.app.name
        awslogs-region        = data.aws_region.current.name
        awslogs-stream-prefix = "app"
      }}
    }}
  }}])
}}

resource "aws_ecs_service" "app" {{
  name                               = "{prefix}-svc"
  cluster                            = aws_ecs_cluster.app.id
  task_definition                    = aws_ecs_task_definition.app.arn
  launch_type                        = "FARGATE"
  desired_count                      = 0
  health_check_grace_period_seconds  = 60
  deployment_minimum_healthy_percent = {100 if scalable else 0}
  deployment_maximum_percent         = 200

  network_configuration {{
    subnets          = {net["private_subnets"]}
    security_groups  = [aws_security_group.app.id]
    assign_public_ip = {net["public_ip"]}
  }}

  load_balancer {{
    target_group_arn = aws_lb_target_group.app.arn
    container_name   = "app"
    container_port   = {port}
  }}{service_extra}

  lifecycle {{
    ignore_changes = [desired_count]
  }}

  depends_on = [aws_lb_listener.http]
}}
'''
    specs: list[dict[str, Any]] = net_specs + [
        _spec("aws_ecr_repository", "app", ["registry"], "Container image registry"),
        _spec("aws_cloudwatch_log_group", "app", components, "Container logs"),
        _spec("aws_iam_role", "execution", components, "ECS task execution role"),
        _spec("aws_security_group", "alb", components, "Load balancer ingress"),
        _spec("aws_security_group", "app", components, "Task ingress from ALB"),
        _spec("aws_lb", "app", components, "Public load balancer"),
        _spec("aws_lb_target_group", "app", components, "ECS task targets"),
        _spec("aws_lb_listener", "http", components, "HTTP listener"),
        _spec("aws_ecs_cluster", "app", components, "ECS cluster"),
        _spec("aws_ecs_task_definition", "app", components, "Container definition"),
        _spec("aws_ecs_service", "app", components, "Runs the application"),
    ]
    outputs = {
        "ecs_cluster_name": "aws_ecs_cluster.app.name",
        "ecs_service_name": "aws_ecs_service.app.name",
        "ecs_min_tasks": str(SCALABLE_MIN_TASKS if scalable else 1),
        "alb_dns_name": "aws_lb.app.dns_name",
        "ecr_repository_url": "aws_ecr_repository.app.repository_url",
        "api_url": f'"{api_url}"',
    }

    if scalable:
        main_tf += '''
resource "aws_ecr_lifecycle_policy" "app" {
  repository = aws_ecr_repository.app.name
  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "Keep the 20 most recent images"
      selection = {
        tagStatus   = "any"
        countType   = "imageCountMoreThan"
        countNumber = 20
      }
      action = { type = "expire" }
    }]
  })
}
'''
        specs.append(_spec("aws_ecr_lifecycle_policy", "app", ["registry"], "Expire old images"))
        scaling_hcl, scaling_specs = _ecs_scaling_block(prefix, components, bool(database))
        main_tf += scaling_hcl
        specs += scaling_specs

    if database:
        db_hcl, db_specs, db_outputs = _database_block(prefix, database, production, "app", net, scalable)
        main_tf += db_hcl
        specs += db_specs
        outputs.update(db_outputs)

    if redis:
        main_tf += redis_hcl
        specs += redis_specs
        outputs.update(redis_outputs)

    if mongo:
        main_tf += mongo_hcl
        specs += mongo_specs
        outputs.update(mongo_outputs)

    main_tf += _app_secret_variables(context)
    main_tf += api_hcl
    specs += api_specs
    if with_frontend:
        main_tf += "\n" + site_hcl
        specs += site_specs
        outputs.update(site_outputs)
        outputs["frontend_url"] = f'"{site_url}"'

    return {
        "files": {"main.tf": main_tf + _outputs(outputs), "providers.tf": _providers(context)},
        "resource_specifications": specs,
    }
