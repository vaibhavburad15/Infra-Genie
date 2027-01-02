"""Facts about an application that only its source code shows.

  secret_names  secrets the app uses only for itself (signing logins, sessions).
                Nobody else has to know them, so the platform can create them.
                Keys of other companies (Stripe, Google, ...) are never included.
  api_paths     paths the frontend requests from its own address ("/api/login"),
                relying on the development server to pass them to the backend.
                They only work when the site and the backend share one address.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterator, Optional

_CODE = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".svelte", ".py", ".rb", ".go", ".java", ".kt", ".php"}
_SKIP_DIRS = {"node_modules", ".git", "venv", ".venv", "__pycache__", "dist", "build", "out", ".next", "coverage",
              "test", "tests", "__tests__", "vendor"}
_MAX_FILE_BYTES = 500_000
_MAX_API_PATHS = 5  # each one becomes routing rules in AWS

_ENV_READ = re.compile(
    r"""process\.env\.([A-Z][A-Z0-9_]+)"""
    r"""|process\.env\[\s*['"]([A-Z][A-Z0-9_]+)['"]"""
    r"""|(?:environ\.get|environ|getenv|Getenv|ENV\.fetch|ENV|\benv|\bconfig)\s*[\[(]\s*['"]([A-Z][A-Z0-9_]+)['"]""")
_OWN_SECRET = re.compile(
    r"JWT(?:_[A-Z]+)*_(?:SECRET|KEY)"
    r"|(?:ACCESS|REFRESH)(?:_TOKEN)?_SECRET(?:_KEY)?"
    r"|(?:SESSION|EXPRESS_SESSION|COOKIE|TOKEN|CSRF|AUTH|NEXTAUTH|BETTER_AUTH|APP|FLASK|DJANGO)_SECRET(?:_KEY)?"
    r"|(?:SESSION|COOKIE)_KEY|SECRET_KEY(?:_BASE)?|SECRET")

_RELATIVE_API = re.compile(r"""["'`](/(?:api|graphql))(?=[/"'`?])""")
_READS_API_URL = re.compile(r"(?:VITE|REACT_APP|NEXT_PUBLIC)_[A-Z_]*(?:API|BACKEND|SERVER)[A-Z_]*")
_LOCAL_HOST = re.compile(r"localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\]|[A-Za-z0-9_-]+")  # the last: a compose service


def _code_files(root: Path) -> Iterator[Path]:
    for path in root.rglob("*"):
        rel = path.relative_to(root)
        if (path.suffix.lower() in _CODE and not _SKIP_DIRS.intersection(rel.parts[:-1])
                and not re.search(r"\.(?:test|spec|d)\.", path.name) and path.is_file()
                and path.stat().st_size <= _MAX_FILE_BYTES):
            yield path


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def find_secret_names(source_dir: Path) -> list[str]:
    names = {
        name for path in _code_files(source_dir) for match in _ENV_READ.findall(_read(path)) for name in match
        # Public/private key pairs are not random text and cannot be made up.
        if name and _OWN_SECRET.fullmatch(name) and not re.search(r"PUBLIC|PRIVATE", name)
    }
    return sorted(names)


def _object_entries(source: str, start: int) -> Iterator[tuple[str, str]]:
    """(key, value text) of the JavaScript object whose "{" is at `start`."""
    depth, quote, token, key, value_from = 0, "", 0, None, 0
    index = start
    while index < len(source):
        char = source[index]
        if quote:
            if char == "\\":
                index += 1
            elif char == quote:
                quote = ""
                if depth == 1 and key is None and re.match(r"\s*:", source[index + 1:]):
                    key, value_from = source[token + 1:index], index + 1
        elif char in "\"'`":
            quote, token = char, index
        elif char in "{[(":
            depth += 1
        elif char in "}])":
            depth -= 1
        if not quote and key is not None and ((char == "," and depth == 1) or depth == 0):
            yield key, source[value_from:index]
            key = None
        if depth == 0:
            return
        index += 1


def _vite_proxy_paths(frontend_dir: Path) -> list[dict[str, Any]]:
    """What the Vite development server passes on to a local backend."""
    found = []
    for config in sorted(frontend_dir.glob("vite.config.*")):
        source = re.sub(r"/\*.*?\*/|^\s*//[^\n]*", "", _read(config), flags=re.DOTALL | re.MULTILINE)
        block = re.search(r"\bproxy\s*:\s*\{", source)
        if not block:
            continue
        for key, value in _object_entries(source, block.end() - 1):
            path = re.match(r"\^?((?:/[A-Za-z0-9_~-][A-Za-z0-9._~-]*)+)", key)
            host = re.search(r"(?:https?|wss?)://([^/:'\"`]+)", value)
            if not path or (host and not _LOCAL_HOST.fullmatch(host.group(1)) and "${" not in host.group(1)):
                continue  # "/", or a proxy to another company's API
            path_text = path.group(1)
            last = re.escape(path_text.split("/")[-1])
            strip = re.search(r"\brewrite\b.*?replace\([^,]*" + last + r"[^,]*,\s*(['\"`])/?\1\s*\)", value, re.DOTALL)
            found.append({"path": path_text, "strip": bool(strip)})
    return found


def find_api_paths(frontend_dir: Path) -> list[dict[str, Any]]:
    """[{"path": "/api", "strip": False}]; strip: the backend does not expect the prefix."""
    found = _vite_proxy_paths(frontend_dir)
    package: dict[str, Any] = {}
    try:
        package = json.loads(_read(frontend_dir / "package.json"))
    except ValueError:
        pass
    sources = [_read(path) for path in _code_files(frontend_dir)]
    if not found and (package.get("proxy") or not any(_READS_API_URL.search(s) for s in sources)):
        found = [{"path": p, "strip": False} for p in sorted({m for s in sources for m in _RELATIVE_API.findall(s)})]
    if found and "socket.io-client" in (package.get("dependencies") or {}):
        found.append({"path": "/socket.io", "strip": False})
    unique = {entry["path"]: entry for entry in reversed(found)}
    return sorted(unique.values(), key=lambda entry: entry["path"])[:_MAX_API_PATHS]


def read_source_facts(source_dir: Path, frontend_dir: Optional[Path]) -> dict[str, Any]:
    return {
        "secret_names": find_secret_names(source_dir),
        "api_paths": find_api_paths(frontend_dir) if frontend_dir else [],
    }
