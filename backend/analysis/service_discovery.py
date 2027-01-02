"""Find every runnable service of a repository, folder by folder.

Three steps, so neither a missed pattern nor a careless LLM answer hides one:

  1. detect_services()      services provable from manifests and code
  2. build_llm_evidence()   file tree, manifests and entry code for the LLM,
                            which decides the full list
  3. reconcile_services()   the LLM's list, checked: services proven in step 1
                            are never dropped, unprovable ones never added

A service is {name, type, tech, port, path, entry}. `path` is the folder
relative to the repository root ("." for the root itself).
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Iterable, Optional

SERVICE_TYPES = ("backend", "frontend", "static", "worker", "mobile", "desktop",
                 "database", "cache", "queue")
_INFRA_TYPES = {"database", "cache", "queue"}

_SKIP_DIRS = {
    ".git", "node_modules", "dist", "build", ".next", ".nuxt", ".output", "__pycache__", ".venv",
    "venv", "env", ".idea", ".vscode", ".cache", "coverage", "target", "vendor", "Pods", "obj",
    ".gradle", "site-packages", ".terraform", "out", "tmp", "logs", "test", "tests", "__tests__",
    "e2e", "fixtures", "examples", "example",
}
_MAX_FILES = 6000
_MAX_DEPTH = 7
_SOURCE_EXT = {".py", ".js", ".mjs", ".cjs", ".ts", ".go"}

# dependency → display name
_SSR = {"next": "Next.js", "nuxt": "Nuxt", "@remix-run/react": "Remix", "@sveltejs/kit": "SvelteKit",
        "astro": "Astro", "gatsby": "Gatsby"}
_UI = {"react": "React", "vue": "Vue.js", "@angular/core": "Angular", "svelte": "Svelte",
       "solid-js": "Solid.js", "preact": "Preact"}
_UI_TOOLS = {"react-scripts", "@angular/cli", "@vue/cli-service", "parcel"}
_NODE_SERVERS = {"@nestjs/core": "NestJS", "express": "Express.js", "fastify": "Fastify", "koa": "Koa",
                 "@hapi/hapi": "Hapi", "hono": "Hono", "sails": "Sails.js", "apollo-server": "Apollo Server",
                 "@apollo/server": "Apollo Server", "socket.io": "Socket.IO", "ws": "WebSocket (ws)"}
_NODE_QUEUES = {"bullmq": "BullMQ", "bull": "Bull", "agenda": "Agenda"}
_DEV_PORTS = {"Next.js": 3000, "Nuxt": 3000, "Remix": 3000, "Astro": 4321, "Gatsby": 8000}

# (evidence in dependencies / compose images, display name, type, port)
_INFRA = (
    (r"\b(mongoose|mongodb|pymongo|motor|mongoengine|mongo)\b", "MongoDB", "database", 27017),
    (r"\b(pg|postgres|postgresql|asyncpg|psycopg2?(-binary)?|pgx|postgis)\b", "PostgreSQL", "database", 5432),
    (r"\b(mysql2?|mysqlclient|pymysql|mariadb|aiomysql)\b", "MySQL", "database", 3306),
    (r"\b(redis|ioredis|bullmq|bull|django-redis|aioredis|valkey)\b", "Redis", "cache", 6379),
    (r"\b(amqplib|pika|aio-pika|rabbitmq)\b", "RabbitMQ", "queue", 5672),
    (r"\b(kafkajs|kafka-python|aiokafka|confluent-kafka|kafka)\b", "Kafka", "queue", 9092),
    (r"\b(elasticsearch|@elastic/elasticsearch|opensearch)\b", "Elasticsearch", "database", 9200),
)


def _read(path: Path, limit: int = 100_000) -> str:
    try:
        with path.open(encoding="utf-8", errors="ignore") as f:
            return f.read(limit)
    except OSError:
        return ""


def _list_files(root: Path) -> list[str]:
    files: list[str] = []
    for folder, dirs, names in os.walk(root):
        rel = Path(folder).relative_to(root)
        dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS) if len(rel.parts) < _MAX_DEPTH else []
        files += [(rel / n).as_posix() for n in sorted(names)]
        if len(files) >= _MAX_FILES:
            break
    return files[:_MAX_FILES]


def _parent(rel: str) -> str:
    return Path(rel).parent.as_posix()


def _within(rel: str, folder: str) -> bool:
    return folder == "." or rel == folder or rel.startswith(folder + "/")


def _port(text: str) -> Optional[int]:
    """Port written in code, scripts or a Dockerfile."""
    for pattern in (r"PORT\b[^\n]{0,30}?(?:\|\||\?\?|,|:-)\s*['\"]?(\d{4,5})\b",
                    r"\.listen\(\s*(\d{2,5})\b", r"--port[= ](\d{2,5})\b", r"\bport\s*[=:]\s*(\d{2,5})\b",
                    r"^EXPOSE\s+(\d{2,5})\b", r"ListenAndServe\(\s*\"[^\"]*:(\d{2,5})\""):
        match = re.search(pattern, text, re.MULTILINE)
        if match and 0 < int(match.group(1)) < 65536:
            return int(match.group(1))
    return None


class _Repo:
    def __init__(self, root: Path):
        self.root = root
        self.files = _list_files(root)
        self.fileset = set(self.files)
        self.dirs = {"."} | {p.as_posix() for f in self.files for p in Path(f).parents}
        self.name = root.name

    def text(self, rel: str, limit: int = 100_000) -> str:
        return _read(self.root / rel, limit) if rel in self.fileset else ""

    def named(self, *names: str) -> list[str]:
        return [f for f in self.files if Path(f).name in names]

    def join(self, folder: str, name: str) -> str:
        return name if folder == "." else f"{folder}/{name}"

    def package(self, rel: str) -> dict[str, Any]:
        try:
            data = json.loads(self.text(rel).lstrip("\ufeff"))
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _service(path: str, kind: str, tech: str, port: Optional[int], entry: str, name: str = "") -> dict[str, Any]:
    folder = Path(path).name
    return {"name": name or (folder if path != "." else kind), "type": kind, "tech": tech,
            "port": port, "path": path, "entry": entry}


# ── Step 1: provable services ────────────────────────────────────────────────

def _node_services(repo: _Repo) -> Iterable[dict[str, Any]]:
    for rel in repo.named("package.json"):
        pkg = repo.package(rel)
        folder = _parent(rel)
        deps = _dict(pkg.get("dependencies"))
        every = {**_dict(pkg.get("devDependencies")), **deps}
        scripts = {k: str(v) for k, v in _dict(pkg.get("scripts")).items()}
        run = " ".join(scripts.get(s, "") for s in ("start", "dev", "serve", "start:prod", "develop"))
        name = str(pkg.get("name") or "")

        if "react-native" in deps or "expo" in deps:
            yield _service(folder, "mobile", "Expo" if "expo" in deps else "React Native", None, rel, name)
            continue
        if "electron" in every or "@tauri-apps/api" in every:
            yield _service(folder, "desktop", "Electron" if "electron" in every else "Tauri", None, rel, name)

        ssr = next((label for dep, label in _SSR.items() if dep in every), None)
        ui = ssr or next((label for dep, label in _UI.items() if dep in every), None)
        page = next((p for p in ("index.html", "public/index.html", "src/index.html")
                     if repo.join(folder, p) in repo.fileset), None)
        # A UI library also depends on React: a page or an app toolchain is
        # what makes it an application.
        if ssr or (page and (ui or "vite" in every or "webpack" in every or "build" in scripts)) \
                or (ui and _UI_TOOLS & set(every)):
            config = "\n".join(repo.text(repo.join(folder, f"vite.config.{ext}")) for ext in ("js", "ts", "mjs"))
            tool = "Vite" if "vite" in every else "Create React App" if "react-scripts" in every else ""
            tech = ui if ssr else " + ".join(t for t in (ui, tool) if t) or "JavaScript"
            port = _port(run) or _port(config) or _DEV_PORTS.get(ssr or "") or (
                5173 if "vite" in every else 4200 if ui == "Angular" else 3000 if "react-scripts" in every else None)
            yield _service(folder, "frontend", tech, port, repo.join(folder, page) if page else rel, name)

        server = next((label for dep, label in _NODE_SERVERS.items() if dep in deps), None)
        started = re.search(r"(?:node|nodemon|ts-node|tsx|bun)\s+(?:-\S+\s+|watch\s+)*([\w./-]+\.[cm]?[jt]s)\b", run)
        entry = next((e for e in (
            repo.join(folder, started.group(1).removeprefix("./")) if started else "",
            repo.join(folder, str(pkg.get("main") or "").removeprefix("./")),
            *(repo.join(folder, d + n + x) for d in ("", "src/") for n in ("server", "main", "app", "index")
              for x in (".js", ".ts", ".mjs")),
        ) if e in repo.fileset), "")
        code = repo.text(entry)
        listens = bool(re.search(r"\.listen\(|createServer\(|NestFactory|serve\(", code))
        if (server and (started or listens or "nest" in run)) or (not ui and listens):
            yield _service(folder, "backend", server or "Node.js", _port(code) or _port(run), entry or rel,
                           "" if ui else name)

        queue = next((label for dep, label in _NODE_QUEUES.items() if dep in deps), None)
        worker_script = next((k for k in scripts if re.search(r"\b(worker|consumer|queue)\b", k)), None)
        worker_file = next((f for f in repo.files if _within(f, folder) and "/node_modules/" not in f
                            and re.search(r"(^|/)(worker|consumer)s?(/index)?\.[cm]?[jt]s$", f)), None)
        if worker_script or (queue and worker_file):
            yield _service(folder, "worker", queue or "Node.js", None, worker_file or rel,
                           f"{name or Path(folder).name or 'app'}-worker")


_PY_MANIFESTS = ("requirements.txt", "pyproject.toml", "Pipfile", "setup.py")


def _python_services(repo: _Repo) -> Iterable[dict[str, Any]]:
    homes = {_parent(f) for f in repo.named(*_PY_MANIFESTS)}

    def home(rel: str) -> str:
        return next((p.as_posix() for p in Path(rel).parents if p.as_posix() in homes), _parent(rel))

    patterns = (
        ("backend", "FastAPI", r"^\s*\w+\s*(?::[^=\n]+)?=\s*(?:fastapi\.)?FastAPI\(", 8000),
        ("backend", "Flask", r"^\s*\w+\s*=\s*(?:flask\.)?Flask\(", 5000),
        ("backend", "Sanic", r"^\s*\w+\s*=\s*Sanic\(", 8000),
        ("backend", "aiohttp", r"\bweb\.run_app\(", 8080),
        ("frontend", "Streamlit", r"^\s*import streamlit\b", 8501),
        ("frontend", "Gradio", r"^\s*import gradio\b", 7860),
        ("worker", "Celery", r"^\s*\w+\s*=\s*(?:celery\.)?Celery\(", None),
        ("worker", "RQ", r"^\s*from rq(?:\.worker)? import [^\n]*Worker", None),
        ("worker", "Dramatiq", r"^\s*@dramatiq\.actor", None),
    )
    found: dict[tuple[str, str], dict[str, Any]] = {}
    for rel in sorted((f for f in repo.files if f.endswith(".py")), key=lambda f: (f.count("/"), f)):
        if Path(rel).name.startswith("test_"):
            continue
        folder = home(rel)
        if Path(rel).name == "manage.py":
            found[(folder, "backend")] = _service(folder, "backend", "Django", 8000, rel)
            continue
        code = repo.text(rel)
        for kind, tech, pattern, default in patterns:
            if (folder, kind) not in found and re.search(pattern, code, re.MULTILINE):
                item = _service(folder, kind, tech, (_port(code) or default) if default else None, rel)
                if kind == "worker" and folder != ".":
                    item["name"] += "-worker"
                found[(folder, kind)] = item
    yield from found.values()


def _other_backends(repo: _Repo) -> Iterable[dict[str, Any]]:
    """Go, Java/Kotlin, Ruby, PHP, Rust, .NET, Elixir: manifest + web framework."""
    checks = (
        (("pom.xml", "build.gradle", "build.gradle.kts"),
         (("spring-boot", "Spring Boot"), ("quarkus", "Quarkus"), ("micronaut", "Micronaut"), ("ktor", "Ktor")), 8080),
        (("Gemfile",), (("rails", "Ruby on Rails"), ("sinatra", "Sinatra")), 3000),
        (("composer.json",), (("laravel/framework", "Laravel"), ("symfony/", "Symfony"), ("slim/slim", "Slim")), 8000),
        (("Cargo.toml",), (("axum", "Axum"), ("actix-web", "Actix Web"), ("rocket", "Rocket"), ("warp", "Warp")), 8080),
        (("mix.exs",), ((":phoenix", "Phoenix"),), 4000),
    )
    for names, frameworks, port in checks:
        for rel in repo.named(*names):
            text = repo.text(rel)
            tech = next((label for needle, label in frameworks if needle in text), None)
            # A multi-module parent only lists its modules.
            if tech and not re.search(r"<modules>|^\[workspace\]", text, re.MULTILINE):
                yield _service(_parent(rel), "backend", tech, port, rel)
    for rel in (f for f in repo.files if f.endswith((".csproj", ".fsproj"))):
        if "Microsoft.NET.Sdk.Web" in repo.text(rel):
            yield _service(_parent(rel), "backend", "ASP.NET Core", 8080, rel)
    modules = [_parent(f) for f in repo.named("go.mod")]
    for rel in (f for f in repo.files if f.endswith(".go") and not f.endswith("_test.go")):
        code = repo.text(rel)
        if not re.search(r"^package main\b", code, re.MULTILINE) or "func main()" not in code:
            continue
        tech = next((label for needle, label in (("gin-gonic/gin", "Gin"), ("labstack/echo", "Echo"),
                                                 ("gofiber/fiber", "Fiber"), ("go-chi/chi", "Chi"),
                                                 ("net/http", "Go net/http"), ("google.golang.org/grpc", "gRPC"))
                     if needle in code), None)
        if tech is None and not any(_within(rel, m) for m in modules):
            continue
        folder = _parent(rel)
        kind = "worker" if re.search(r"worker|consumer", folder) else "backend"
        if tech or kind == "worker" or "/cmd/" in f"/{rel}":
            yield _service(folder, kind, tech or "Go", _port(code), rel)


def _compose(repo: _Repo) -> Iterable[tuple[str, str, dict[str, Any]]]:
    """(compose file, service name, definition) of every compose service."""
    try:
        import yaml
    except ImportError:  # optional: the other detectors still work
        return
    for rel in repo.files:
        if not re.match(r"(docker-)?compose[\w.-]*\.ya?ml$", Path(rel).name):
            continue
        try:
            data = yaml.safe_load(repo.text(rel))
        except yaml.YAMLError:
            continue
        for name, definition in _dict(_dict(data).get("services")).items():
            if isinstance(definition, dict):
                yield rel, str(name), definition


def _infra_match(text: str) -> Optional[tuple[str, str, int]]:
    return next(((n, k, p) for pattern, n, k, p in _INFRA if re.search(pattern, text, re.IGNORECASE)), None)


def _infra_services(repo: _Repo) -> Iterable[dict[str, Any]]:
    for rel, name, definition in _compose(repo):
        image = str(definition.get("image") or "")
        match = _infra_match(image.split(":")[0].replace("/", " ").replace("_", " ")) if image else None
        if match and "build" not in definition:
            yield {**_service(".", match[1], match[0], match[2], rel, name)}
    for rel in repo.named("package.json", *_PY_MANIFESTS, "go.mod", "Gemfile", "pom.xml", "composer.json"):
        if rel.endswith("package.json"):
            names = list(_dict(repo.package(rel).get("dependencies")))
        else:
            names = [line.split("#")[0] for line in repo.text(rel).splitlines()]
        for pattern, name, kind, port in _INFRA:
            if any(re.search(pattern, n, re.IGNORECASE) for n in names):
                yield _service(".", kind, name, port, rel, name)
    for rel in (f for f in repo.files if f.endswith("schema.prisma")):
        provider = re.search(r"datasource\s+\w+\s*\{[^}]*provider\s*=\s*\"(\w+)\"", repo.text(rel))
        match = _infra_match(provider.group(1)) if provider else None
        if match:
            yield _service(".", match[1], match[0], match[2], rel, match[0])


def _group(kind: str) -> str:
    return "frontend" if kind == "static" else kind


def detect_services(source: str | Path) -> list[dict[str, Any]]:
    """Every service provable from the repository's files."""
    repo = _Repo(Path(source))
    found: list[dict[str, Any]] = []
    seen: set[tuple[str, ...]] = set()

    def add(item: dict[str, Any]) -> None:
        kind = item["type"]
        key = (kind, item["tech"]) if kind in _INFRA_TYPES else (_group(kind), item["path"])
        if key not in seen:
            seen.add(key)
            found.append(item)

    for detector in (_node_services, _python_services, _other_backends):
        for item in detector(repo):
            add(item)

    # Plain HTML sites: a page no detected application already owns.
    owners = [s["path"] for s in found if s["type"] in ("frontend", "mobile", "desktop")]
    servers = [s["path"] for s in found if s["type"] == "backend"]
    pages = sorted((_parent(f) for f in repo.named("index.html")), key=lambda d: d.count("/"))
    for folder in pages:
        inside_server = any(_within(folder, s) for s in servers) and re.search(
            r"(^|/)(templates|static|public|views|resources|wwwroot|assets)(/|$)", folder)
        if inside_server or any(_within(folder, o) for o in owners):
            continue
        owners.append(folder)
        name = Path(folder).name if folder != "." else "website"
        add(_service(folder, "static", "HTML/CSS/JS", None, repo.join(folder, "index.html"), name))

    # Compose services built from a folder nothing above recognised.
    for rel, name, definition in _compose(repo):
        build = definition.get("build")
        context = str(build.get("context") or ".") if isinstance(build, dict) else str(build or "")
        if not context or "$" in context or "://" in context:
            continue
        folder = os.path.normpath(os.path.join(_parent(rel), context)).replace("\\", "/")
        if folder not in repo.dirs or any(s["path"] == folder for s in found if s["type"] not in _INFRA_TYPES):
            continue
        kind = ("worker" if re.search(r"worker|consumer|celery|cron", name) else
                "frontend" if re.search(r"front|web|client|\bui\b", name) else "backend")
        ports = re.search(r"(\d+)(?:/\w+)?['\"]?\]?$", str((definition.get("ports") or [""])[0]))
        add(_service(folder, kind, "Docker", int(ports.group(1)) if ports else None, rel, name))

    for item in _infra_services(repo):
        add(item)
    order = {kind: i for i, kind in enumerate(SERVICE_TYPES)}
    found.sort(key=lambda s: (order[s["type"]], s["path"].count("/"), s["path"]))
    _unique_names(found)
    return found


def _unique_names(services: list[dict[str, Any]]) -> None:
    used: set[str] = set()
    for item in services:
        base = re.sub(r"[^\w .@/-]", "", str(item.get("name") or "")).strip()[:60] or item["type"]
        name, n = base, 2
        if name.lower() in used:
            name = f"{base}-{item['type']}"
        while name.lower() in used:
            name, n = f"{base}-{item['type']}-{n}", n + 1
        used.add(name.lower())
        item["name"] = name


# ── Step 2: evidence for the LLM ─────────────────────────────────────────────

_SECRET = re.compile(
    r"""(?ix)( [\w-]*(?:password|passwd|secret|token|api_?key|access_?key|private_?key|credential)[\w-]*
        ["']?\s*[:=]\s*["']? ) (?!process\.env|os\.|import\.meta|\$\{) [^\s"',;]{4,}""")
_URL_LOGIN = re.compile(r"(\w+://[^\s:/@]+:)[^\s@/]+@")

_MANIFESTS = ("Dockerfile", "Procfile", "requirements.txt", "pyproject.toml", "Pipfile", "go.mod", "pom.xml",
              "build.gradle", "build.gradle.kts", "Gemfile", "composer.json", "Cargo.toml", "mix.exs",
              "vercel.json", "netlify.toml", "serverless.yml", "turbo.json", "nx.json", "pnpm-workspace.yaml",
              "lerna.json", "ecosystem.config.js")
_ENTRY = re.compile(r"(^|/)(server|app|main|index|worker|consumer|manage|wsgi|asgi)\.(py|[cm]?[jt]sx?|go)$")


def _redact(text: str) -> str:
    return _URL_LOGIN.sub(r"\1<redacted>@", _SECRET.sub(r"\1<redacted>", text))


def build_llm_evidence(source: str | Path, services: list[dict[str, Any]], budget: int = 28_000) -> dict[str, Any]:
    """What the LLM needs to judge services itself: {"text", "parts", "files", "dirs"}.

    `parts` is `text` in pieces (file tree first, then one per file), so that
    a project larger than the model's context window can be sent in batches.
    Secrets are redacted and .env files contribute variable names only.
    """
    repo = _Repo(Path(source))
    parts: list[str] = []
    used = 0

    def add(title: str, body: str, limit: int) -> None:
        nonlocal used
        body = _redact(body).strip()
        body = body if len(body) <= limit else body[:limit] + "\n…(truncated)"
        if body and used + len(body) <= budget:
            parts.append(f"--- {title} ---\n{body}")
            used += len(body) + len(title) + 10

    folders: dict[str, list[str]] = {}
    for rel in repo.files:
        folders.setdefault(_parent(rel), []).append(Path(rel).name)
    tree = [f"{folder}/: {', '.join(names[:14])}" + (f", … ({len(names)} files)" if len(names) > 14 else "")
            for folder, names in sorted(folders.items(), key=lambda kv: (kv[0].count("/"), kv[0]))]
    add("FILE TREE", "\n".join(tree), 7_000)

    for rel in repo.named("package.json"):
        pkg = repo.package(rel)
        add(rel, json.dumps({
            "name": pkg.get("name"), "main": pkg.get("main"), "workspaces": pkg.get("workspaces"),
            "scripts": pkg.get("scripts"), "dependencies": sorted(_dict(pkg.get("dependencies"))),
            "devDependencies": sorted(_dict(pkg.get("devDependencies"))),
        }), 2_000)
    for rel in repo.files:
        name = Path(rel).name
        if name in _MANIFESTS or re.match(r"((docker-)?compose[\w.-]*\.ya?ml|vite\.config\.\w+)$", name):
            add(rel, repo.text(rel, 6_000), 2_000)
        elif name.startswith(".env"):
            add(f"{rel} (variable names)", ", ".join(
                re.findall(r"^\s*(?:export\s+)?([A-Za-z_]\w*)\s*=", repo.text(rel, 20_000), re.MULTILINE)), 800)

    proven = [s["entry"] for s in services if Path(s["entry"]).suffix in _SOURCE_EXT]
    others = sorted((f for f in repo.files if _ENTRY.search(f)), key=lambda f: (f.count("/"), f))
    for rel in list(dict.fromkeys(proven + others))[:16]:
        text = repo.text(rel)
        listen = "\n".join(line for line in text[1_200:].splitlines() if re.search(r"listen\(|PORT\b|\.run\(", line))
        add(rel, text[:1_200] + (f"\n…\n{listen[:300]}" if listen else ""), 1_600)
    for rel in ("README.md", "readme.md"):
        add(rel, repo.text(rel, 6_000), 2_500)
    return {"text": "\n\n".join(parts), "parts": parts, "files": sorted(repo.fileset), "dirs": sorted(repo.dirs)}


# ── Step 3: checked result ───────────────────────────────────────────────────

def parse_llm_services(raw: str) -> list[dict[str, Any]]:
    """The JSON array in an LLM reply, tolerating fences and prose around it."""
    text = raw or ""
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\[\s*(?=[{\]])", text):
        try:
            data, _ = decoder.raw_decode(text[match.start():])
        except ValueError:
            continue
        if isinstance(data, list):
            return [d for d in data if isinstance(d, dict)]
    raise ValueError("no JSON array of services in the reply")


def _clean_path(value: Any) -> str:
    path = str(value or "").strip().replace("\\", "/").removeprefix("./").strip("/")
    return path or "."


def reconcile_services(
    llm: list[dict[str, Any]], proven: list[dict[str, Any]], evidence: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[str], list[str]]:
    """Combine both views. Returns (services, added back, rejected) where the
    last two name what the LLM missed and what it could not back up."""
    files, dirs = set(evidence.get("files") or []), set(evidence.get("dirs") or [])
    text = str(evidence.get("text") or "")
    matched: set[int] = set()
    result: list[dict[str, Any]] = []
    rejected: list[str] = []
    taken: set[tuple[str, ...]] = set()

    for item in llm:
        kind = str(item.get("type") or "").strip().lower()
        name, tech = str(item.get("name") or kind).strip(), str(item.get("tech") or "").strip()
        if kind not in SERVICE_TYPES:
            rejected.append(f"{name} (unknown type '{kind}')")
            continue
        path = _clean_path(item.get("path"))
        infra = _infra_match(f"{tech} {name}") if kind in _INFRA_TYPES else None
        index = next((i for i, p in enumerate(proven) if (
            (infra and p["tech"] == infra[0]) if kind in _INFRA_TYPES
            else _group(p["type"]) == _group(kind) and p["path"] == path)), None)
        if index is not None:
            if index in matched:
                continue  # the same service listed twice
            matched.add(index)
            known = proven[index]
            # Names and wording from the LLM; facts read from the code win.
            result.append({**known, "name": name or known["name"],
                           "tech": tech if tech and kind not in _INFRA_TYPES else known["tech"]})
            continue
        if kind in _INFRA_TYPES:
            pattern = next((p for p, n, _, _ in _INFRA if infra and n == infra[0]), None)
            real = bool(pattern and re.search(pattern, text, re.IGNORECASE))
            path, key = ".", (kind, infra[0] if infra else name)
        else:
            entry = _clean_path(item.get("entry"))
            real = path in dirs and entry in files and _within(entry, path)
            key = (_group(kind), path)
        if not real or key in taken:
            rejected.append(f"{name} ({kind} in {path}: no such code found)" if not real else f"{name} (duplicate)")
            continue
        taken.add(key)
        port = str(item.get("port") or "")
        result.append({
            "name": name, "type": kind, "tech": infra[0] if infra else tech or "unknown", "path": path,
            "port": int(port) if port.isdigit() and 0 < int(port) < 65536 else None,
            "entry": "" if kind in _INFRA_TYPES else _clean_path(item.get("entry")),
        })

    missed = [p for i, p in enumerate(proven) if i not in matched]
    result += [dict(p) for p in missed]
    order = {kind: i for i, kind in enumerate(SERVICE_TYPES)}
    result.sort(key=lambda s: (order[s["type"]], s["path"].count("/"), s["path"]))
    _unique_names(result)
    return result, [p["name"] for p in missed], rejected
