"""Monitoring tables. All times are naive UTC, like the rest of the database."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Optional

from sqlalchemy import JSON, BigInteger, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from core.models import Base


class ProjectMonitor(Base):
    """Settings and latest state of one project's monitoring."""
    __tablename__ = "project_monitors"

    project_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    # The live deployment the state below describes; None when nothing is live.
    deployment_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    # Health addresses the client chose, by part: {"backend": "/status"}.
    paths: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    # Latest state by part, see checker.advance().
    parts: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON, nullable=True)
    last_checked_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class MonitorCheck(Base):
    """One outside check. All parts of a project checked together share `checked_at`."""
    __tablename__ = "monitor_checks"
    __table_args__ = (Index("ix_monitor_checks_project_time", "project_id", "checked_at"),
                      Index("ix_monitor_checks_time", "checked_at"))

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    project_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    part: Mapped[str] = mapped_column(String(32), nullable=False)
    checked_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    result: Mapped[str] = mapped_column(String(10), nullable=False)  # up | down | unknown
    status_code: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    response_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


class MonitorOutage(Base):
    """A confirmed outage of one part. Kept after the checks it came from are purged."""
    __tablename__ = "monitor_outages"
    __table_args__ = (Index("ix_monitor_outages_project_start", "project_id", "started_at"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    deployment_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    part: Mapped[str] = mapped_column(String(32), nullable=False)
    label: Mapped[str] = mapped_column(String(64), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    ended_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    # recovered | stopped (the deployment was removed or replaced while down)
    end_reason: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


TABLES = [ProjectMonitor.__table__, MonitorCheck.__table__, MonitorOutage.__table__]
