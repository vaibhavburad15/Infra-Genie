"""The monitoring loop: every 30 seconds, check every project that is live.

Which projects are live is read from the deployments on every round, so
monitoring starts by itself after a deployment and stops when a rollback begins.
Projects are checked and saved independently: a slow or broken one cannot hold
up or fail the others.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timedelta
from typing import Any, Optional

import httpx
from sqlalchemy import delete, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from core.models import AsyncSessionLocal, Base, async_engine
from monitoring import checker
from monitoring.checker import CheckResult
from monitoring.models import TABLES, MonitorCheck, MonitorOutage, ProjectMonitor
from monitoring.targets import Part, find_parts, live_deployments

logger = logging.getLogger("monitor")

KEEP_CHECKS = timedelta(days=7)
MAX_PARALLEL_CHECKS = 100
MAX_PARALLEL_SAVES = 5
_LOCK_KEY = 4_918_273_001  # any fixed number; identifies "the monitor" to PostgreSQL


class Round:
    """One pass over all live projects."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self.client = client
        self.checks = asyncio.Semaphore(MAX_PARALLEL_CHECKS)
        self.saves = asyncio.Semaphore(MAX_PARALLEL_SAVES)
        self._internet: Optional[asyncio.Task[bool]] = None

    async def internet_works(self) -> bool:
        if self._internet is None:  # asked once per round, only when something failed
            self._internet = asyncio.create_task(checker.internet_works())
        return await self._internet

    async def check(self, part: Part) -> CheckResult:
        async with self.checks:
            result = await checker.check(self.client, part.url, part.strict)
        # An HTTP answer proves the connection works; anything else may be our fault.
        if result.result == checker.DOWN and result.status_code is None and not await self.internet_works():
            return CheckResult(checker.UNKNOWN, error="The monitoring server has no internet connection.")
        return result

    async def run(self) -> int:
        async with AsyncSessionLocal() as db:
            live = await live_deployments(db)
            settings = {row.project_id: row.paths for row in (await db.execute(
                select(ProjectMonitor.project_id, ProjectMonitor.paths))).all()}
        results = await asyncio.gather(
            *(self._project(d, find_parts(d, settings.get(pid))) for pid, d in live.items()),
            self._stop_others(set(live)), return_exceptions=True)
        for result in results:
            if isinstance(result, Exception):
                logger.error("A project could not be monitored this round", exc_info=result)
        return len(live)

    async def _project(self, deployment: Any, parts: list[Part]) -> None:
        at = datetime.utcnow()
        results = await asyncio.gather(*(self.check(part) for part in parts))
        async with self.saves:
            await save(deployment.project_id, deployment.id, parts, list(results), at)

    async def _stop_others(self, live: set[uuid.UUID]) -> None:
        """Close what is left of projects that are no longer live."""
        async with AsyncSessionLocal() as db:
            stopped = (await db.execute(select(ProjectMonitor.project_id).where(
                ProjectMonitor.deployment_id.is_not(None),
                ProjectMonitor.project_id.not_in(live)))).scalars().all()
            if not stopped:
                return
            await db.execute(update(ProjectMonitor).where(ProjectMonitor.project_id.in_(stopped)).values(
                deployment_id=None, parts=None, last_checked_at=None))
            await db.execute(update(MonitorOutage).where(
                MonitorOutage.project_id.in_(stopped), MonitorOutage.ended_at.is_(None),
            ).values(ended_at=datetime.utcnow(), end_reason="stopped"))
            await db.commit()
        logger.info("Stopped monitoring %d project(s) that are no longer deployed", len(stopped))


async def save(project_id: uuid.UUID, deployment_id: uuid.UUID, parts: list[Part],
               results: list[CheckResult], at: datetime) -> None:
    async with AsyncSessionLocal() as db:
        await db.execute(insert(ProjectMonitor).values(project_id=project_id).on_conflict_do_nothing())
        monitor = (await db.execute(select(ProjectMonitor).where(
            ProjectMonitor.project_id == project_id).with_for_update())).scalar_one()
        same = monitor.deployment_id == deployment_id
        old = (monitor.parts or {}) if same else {}
        outages = {o.part: o for o in (await db.execute(select(MonitorOutage).where(
            MonitorOutage.project_id == project_id, MonitorOutage.ended_at.is_(None)))).scalars()}
        for key, outage in list(outages.items()):
            if outage.deployment_id != deployment_id or key not in {p.key for p in parts}:
                outage.ended_at, outage.end_reason = at, "stopped"
                del outages[key]

        states = {}
        for part, result in zip(parts, results):
            outage = outages.get(part.key)
            state = checker.advance(old.get(part.key), result, at, outage is not None)
            states[part.key] = state
            if state["status"] == checker.DOWN and outage is None:
                db.add(MonitorOutage(
                    project_id=project_id, deployment_id=deployment_id, part=part.key, label=part.label,
                    started_at=checker._parse(state["failing_since"]), error=result.error))
                logger.warning("DOWN | project=%s | part=%s | %s", project_id, part.key, result.error)
            elif state["status"] == checker.UP and outage is not None:
                outage.ended_at, outage.end_reason = at, "recovered"
                logger.info("RECOVERED | project=%s | part=%s", project_id, part.key)
            db.add(MonitorCheck(project_id=project_id, part=part.key, checked_at=at, result=result.result,
                                status_code=result.status_code, response_ms=result.response_ms, error=result.error))
        monitor.deployment_id, monitor.parts, monitor.last_checked_at = deployment_id, states, at
        await db.commit()


async def purge() -> None:
    async with AsyncSessionLocal() as db:
        await db.execute(delete(MonitorCheck).where(MonitorCheck.checked_at < datetime.utcnow() - KEEP_CHECKS))
        await db.commit()


async def _acquire_lock(connection: AsyncConnection) -> bool:
    got = (await connection.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": _LOCK_KEY})).scalar_one()
    await connection.commit()
    return bool(got)


async def run_forever() -> None:
    """Runs until stopped. A second copy waits until the first one ends."""
    waiting = False
    while True:
        try:
            async with async_engine.connect() as connection:
                await connection.run_sync(lambda c: Base.metadata.create_all(c, tables=TABLES))
                await connection.commit()
                if not await _acquire_lock(connection):
                    if not waiting:
                        logger.warning("Another monitor is already running. Waiting for it to stop.")
                    waiting = True
                else:
                    waiting = False
                    try:
                        await _loop(connection)
                    finally:
                        # The pool keeps the connection, and the lock lives as long as it does.
                        await connection.invalidate()
        except Exception:  # e.g. the database restarted: start over, never give up
            logger.exception("Monitoring was interrupted. Trying again in %ss.", checker.CHECK_INTERVAL_SECONDS)
        await asyncio.sleep(checker.CHECK_INTERVAL_SECONDS)


async def _loop(connection: AsyncConnection) -> None:
    clock = asyncio.get_running_loop().time
    next_purge = 0.0
    count = -1
    async with checker.new_client() as client:
        while True:
            started = clock()
            await connection.execute(text("SELECT 1"))  # still connected, so still holding the lock
            await connection.commit()
            live = await Round(client).run()
            if live != count:
                logger.info("Monitoring %d live project(s), every %ss", live, checker.CHECK_INTERVAL_SECONDS)
                count = live
            if clock() >= next_purge:
                await purge()
                next_purge = clock() + 3600
            await asyncio.sleep(max(0.0, started + checker.CHECK_INTERVAL_SECONDS - clock()))
