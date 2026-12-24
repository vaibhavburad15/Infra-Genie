
import os
import subprocess
import sys
import time

from rq import Queue
from rq.worker import SimpleWorker, Worker
from rq.timeouts import BaseDeathPenalty

from core.config import settings
from jobs.tasks import get_redis_conn

# ──────────────────────────────────────────────
# Config
# ──────────────────────────────────────────────
REDIS_HOST         = "localhost"
REDIS_PORT         = 6379
DOCKER_DESKTOP_EXE = r"C:\Program Files\Docker\Docker\Docker Desktop.exe"


# ──────────────────────────────────────────────
# Helpers
# ──────────────────────────────────────────────
def get_redis_container_name() -> str:
    """
    Resolve the Redis container name in priority order:
      1. settings.redis_container (.env via Pydantic) — recommended for teams
      2. REDIS_CONTAINER shell env var               — set directly in terminal
      3. Auto-detect: first container whose image is redis (any tag)
      4. Raise a clear error telling the dev what to do
    """
    # 1 — Pydantic settings (.env file)
    if settings.redis_container.strip():
        return settings.redis_container.strip()

    # 2 — raw shell env var (set directly in terminal, not via .env)
    name = os.getenv("REDIS_CONTAINER", "").strip()
    if name:
        return name

    # 3 — auto-detect from image name (covers redis:7, redis:latest, etc.)
    result = subprocess.run(
        [
            "docker", "ps", "-a",
            "--filter", "ancestor=redis",
            "--format", "{{.Names}}"
        ],
        capture_output=True, text=True
    )
    containers = [c.strip() for c in result.stdout.splitlines() if c.strip()]
    if containers:
        detected = containers[0]
        print(
            f"[worker] REDIS_CONTAINER not set — auto-detected container: '{detected}'\n"
            f"[worker] Tip: add REDIS_CONTAINER={detected} to your .env to skip detection."
        )
        return detected

    # 4 — nothing found
    raise RuntimeError(
        "[worker] Could not find a Redis Docker container.\n"
        "  Fix: add REDIS_CONTAINER=<your-container-name> to your .env file.\n"
        "  To list all containers: docker ps -a"
    )


def is_docker_running() -> bool:
    """Return True if the Docker daemon is reachable (docker info exits 0)."""
    result = subprocess.run(
        ["docker", "info"],
        capture_output=True, text=True
    )
    return result.returncode == 0


def is_container_running(container_name: str) -> bool:
    """
    Ask Docker directly whether the container is in 'running' state.
    More reliable than a port check — something else could be on :6379.
    """
    result = subprocess.run(
        ["docker", "inspect", "--format", "{{.State.Running}}", container_name],
        capture_output=True, text=True
    )
    return result.returncode == 0 and result.stdout.strip() == "true"


# ──────────────────────────────────────────────
# Three-step guard
# ──────────────────────────────────────────────
def ensure_redis():
    """
    Step 1 — ensure Docker Desktop is running      (daemon check)
    Step 2 — ensure the Redis container is running (docker inspect)
    Step 3 — ensure Redis is accepting connections (socket check, always runs)
    """

    # ── Step 1: Docker Desktop ─────────────────────────────────────────────
    if is_docker_running():
        print("[worker] Docker daemon is running.")
    else:
        print("[worker] Docker Desktop is not running — launching it...")

        if not os.path.exists(DOCKER_DESKTOP_EXE):
            raise RuntimeError(
                f"[worker] Docker Desktop not found at:\n  {DOCKER_DESKTOP_EXE}\n"
                "Please start Docker Desktop manually and retry."
            )

        # Popen — don't block; Docker Desktop is a GUI app
        subprocess.Popen([DOCKER_DESKTOP_EXE])

        print("[worker] Waiting for Docker daemon to be ready (this may take ~30s)...")
        for attempt in range(1, 61):
            time.sleep(1)
            if is_docker_running():
                print(f"[worker] Docker daemon is ready (took {attempt}s).")
                break
            print(f"[worker] Still waiting for Docker... ({attempt}/60)")
        else:
            raise RuntimeError(
                "[worker] Docker Desktop launched but the daemon never became "
                "ready after 60s. Try starting it manually."
            )

    # ── Step 2: Container state ────────────────────────────────────────────
    # Resolved here — after Docker is confirmed up — so auto-detect works
    redis_container = get_redis_container_name()

    if is_container_running(redis_container):
        print(f"[worker] Container '{redis_container}' is already running.")
    else:
        print(f"[worker] Container '{redis_container}' is stopped — starting it...")
        result = subprocess.run(
            ["docker", "start", redis_container],
            capture_output=True, text=True
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"[worker] Failed to start container '{redis_container}':\n"
                f"{result.stderr}"
            )
        print(f"[worker] Container '{redis_container}' started.")

    # ── Step 3: Redis readiness (always checked) ───────────────────────────
    # Runs whether the container was just started OR was already up.
    # Catches: container up but Redis still initializing / process crashed.
    # A TCP connect is not enough: Docker Desktop's port proxy accepts
    # connections before Redis listens, and Redis refuses commands while it
    # loads its dataset. Only a successful PING means it is ready.
    from redis import Redis
    from redis.exceptions import BusyLoadingError, ConnectionError as RedisConnectionError
    for attempt in range(1, 31):
        try:
            Redis(host=REDIS_HOST, port=REDIS_PORT, socket_connect_timeout=2).ping()
            print("[worker] Redis is ready.")
            return
        except (RedisConnectionError, BusyLoadingError):
            print(f"[worker] Waiting for Redis to accept commands... ({attempt}/30)")
            time.sleep(1)

    raise RuntimeError(
        f"[worker] Redis never became ready on {REDIS_HOST}:{REDIS_PORT} after 30s.\n"
        f"Check container logs with:  docker logs {redis_container}"
    )


# ──────────────────────────────────────────────
# Windows SIGALRM fix
# ──────────────────────────────────────────────
if sys.platform == "win32":
    class _NoopDeathPenalty(BaseDeathPenalty):
        """No-op death penalty for Windows — jobs won't be killed on timeout."""

        def setup_death_penalty(self):
            pass

        def cancel_death_penalty(self):
            pass

    # RQ's stubs type this class attribute too narrowly; the subclass is the
    # intended runtime replacement for Windows workers.
    setattr(Worker, "death_penalty_class", _NoopDeathPenalty)
    setattr(SimpleWorker, "death_penalty_class", _NoopDeathPenalty)


# ──────────────────────────────────────────────
# Entry point
# ──────────────────────────────────────────────
def ensure_ansible_image():
    """Build the Ansible runner image at startup (if missing) so the first
    playbook run does not wait for it. A failure is reported but does not
    stop the worker: only server (EC2) deployments need the image."""
    from deployment.ansible_engine import IMAGE, AnsibleError, ensure_image
    try:
        print(f"[worker] Checking Ansible runner image '{IMAGE}' (built on first start)...")
        ensure_image()
        print(f"[worker] Ansible runner image '{IMAGE}' is ready.")
    except (AnsibleError, OSError) as exc:
        print(f"[worker] WARNING: Ansible runner image is not available: {exc}")


if __name__ == "__main__":
    ensure_redis()
    ensure_ansible_image()

    conn = get_redis_conn()
    queue = Queue("infragenie", connection=conn)

    if sys.platform == "win32":
        worker = SimpleWorker([queue], connection=conn)
    else:
        worker = Worker([queue], connection=conn)

    print("InfraGenie worker started, listening on queue: infragenie")
    worker.work()
