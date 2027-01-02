"""A deployment report as a PDF. Takes what GET /api/reports/{id} returns."""
from __future__ import annotations

import io
from datetime import timedelta
from typing import Any, Optional
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from deployment.cost_overview import parse_time

_INK, _MUTED, _LINE, _SOFT = "#18243a", "#667085", "#e3e8f0", "#f7f9fc"
_BRAND, _GREEN, _AMBER, _RED, _GRAY = "#293b7a", "#067647", "#b54708", "#b42318", "#4d586b"
OUTCOME = {
    "deployed": ("Deployed", _GREEN), "checks_failed": ("Deployed, check failed", _AMBER),
    "failed": ("Failed", _RED), "rolled_back": ("Rolled back", _GRAY), "rollback_failed": ("Rollback failed", _RED),
}
_LEVEL = {"high": ("Fix now", _RED), "medium": ("Plan it", _AMBER), "low": ("Good to have", _GRAY)}
_WIDTH = A4[0] - 36 * mm


def _style(name: str, size: float, **more: Any) -> ParagraphStyle:
    return ParagraphStyle(name, **{"fontName": "Helvetica", "fontSize": size, "leading": size * 1.42,
                                   "textColor": colors.HexColor(_INK), **more})


_BODY = _style("body", 9.5)
_SMALL = _style("small", 8.5, textColor=colors.HexColor(_MUTED))
_H1 = _style("h1", 20, fontName="Helvetica-Bold")
_H2 = _style("h2", 12, fontName="Helvetica-Bold", textColor=colors.HexColor(_BRAND), spaceBefore=13, spaceAfter=5, keepWithNext=1)
_BIG = _style("big", 14, fontName="Helvetica-Bold")


def _text(value: Any) -> str:
    """Escaped for reportlab, in the characters its built-in fonts have."""
    return escape(str(value)).encode("cp1252", "replace").decode("cp1252")


def _p(value: Any, style: ParagraphStyle = _BODY) -> Paragraph:
    return Paragraph(_text(value), style)


def _titled(title: Any, detail: Any, color: str = _INK) -> Paragraph:
    return Paragraph(f'<font color="{color}"><b>{_text(title)}</b></font>'
                     + (f'<br/><font color="{_MUTED}">{_text(detail)}</font>' if detail else ""), _BODY)


def _link(url: str) -> Paragraph:
    return Paragraph(f'<link href="{_text(url)}"><font color="#175cd3">{_text(url)}</font></link>', _BODY)


def duration(seconds: Optional[float]) -> str:
    if seconds is None:
        return "Not recorded"
    minutes, rest = divmod(int(seconds), 60)
    if minutes < 60:
        return f"{minutes} min {rest} s" if minutes else f"{rest} s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min" if hours < 48 else f"{hours // 24} days"


def _table(rows: list[list[Any]], widths: list[float], header: bool = False) -> Table:
    table = Table(rows, colWidths=[w * _WIDTH for w in widths], repeatRows=1 if header else 0)
    style = [("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, -1), 0.5, colors.HexColor(_LINE)),
             ("LEFTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
             ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]
    if header:
        style.append(("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(_SOFT)))
    table.setStyle(TableStyle(style))
    return table


def _resources(groups: list[dict[str, Any]]) -> Table:
    return _table([[_titled(g["label"], ""), _p(g["count"]),
                    _p(", ".join(i["name"] + (f" ({i['count']})" if i["count"] > 1 else "") for i in g["items"]), _SMALL)]
                   for g in groups], [0.3, 0.08, 0.62])


def render(r: dict[str, Any], utc_offset: int = 0) -> bytes:
    sign, minutes = ("-" if utc_offset < 0 else "+"), abs(utc_offset)
    zone = f"UTC{sign}{minutes // 60:02d}:{minutes % 60:02d}" if utc_offset else "UTC"

    def when(value: Any) -> str:
        at = parse_time(value)
        if at is None:
            return "Not recorded"
        at += timedelta(minutes=utc_offset)
        return f"{at.day} {at:%b %Y, %H:%M} ({zone})"

    label, color = OUTCOME[r["outcome"]]
    rollback = r["outcome"] in ("rolled_back", "rollback_failed")
    story: list[Any] = []

    def section(title: str, *parts: Any) -> None:
        # The heading stays with the start of its section.
        story.append(KeepTogether([_p(title, _H2), parts[0]]))
        story.extend(parts[1:])

    badge = Table([[Paragraph(f'<font color="white"><b>{_text(label)}</b></font>', _style("badge", 9, alignment=1))]],
                  colWidths=[0.27 * _WIDTH], hAlign="RIGHT", style=[("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(color)),
                                                    ("ROUNDEDCORNERS", [5, 5, 5, 5]), ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)])
    title = [_p("Rollback report" if rollback else "Deployment report", _SMALL), _p(r["project"], _H1)]
    story.append(Table([[title, badge]], colWidths=[0.71 * _WIDTH, 0.29 * _WIDTH],
                       style=[("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    now = r.get("now") or {}
    notice = {"rolled_back": "Since this report, the deployment was rolled back. Its link no longer works.",
              "rolling_back": "This deployment is being rolled back.",
              "rollback_failed": "Since this report, a rollback was started but did not finish.",
              "replaced": "A newer deployment of this project is live now."}.get(now.get("state"))
    if notice:
        story += [Spacer(1, 4), _p(notice, _style("notice", 9.5, textColor=colors.HexColor(_AMBER)))]

    rows = [["Finished", when(r.get("finished_at"))], ["Duration", duration(r.get("duration_seconds"))],
            ["Started by" if rollback else "Approved by", r.get("person") or "Not recorded"],
            ["Environment", f"{str(r.get('environment') or '').capitalize()}, {r.get('region') or 'region not recorded'}"]]
    if r.get("aws_account"):
        rows.append(["AWS account", r["aws_account"]])
    if not rollback:
        rows.append(["Setup", r.get("setup")])
    table = [[_p(k, _SMALL), _p(v)] for k, v in rows]
    if r.get("live_url"):
        table.insert(0, [_p("App address", _SMALL), _link(r["live_url"])])
    section("Summary", _table(table, [0.22, 0.78]))

    if r.get("problem"):
        p = r["problem"]
        section("What went wrong", _table([[_titled(p["title"], p["reason"], _RED)], [_titled("How to fix it", p["fix"])]], [1]))
    if r.get("removed"):
        gone = r["removed"]
        section(f"What was removed: {gone['count']} AWS resources",
                _resources(gone["groups"]) if gone["groups"] else _p("No removed resources were recorded."),
                *[_p(n, _SMALL) for n in gone["notes"]])
    if rollback and r["resources"]["count"]:
        section(f"Still in AWS: {r['resources']['count']} resources", _resources(r["resources"]["groups"]))
    if not rollback and r["resources"]["count"]:
        heading = "Created before it failed" if r["outcome"] == "failed" else "What was created"
        section(f"{heading}: {r['resources']['count']} AWS resources", _resources(r["resources"]["groups"]))
    if not rollback and r.get("parts"):
        section("How the app is set up", _table([[_p(h, _SMALL) for h in ("Part", "Type", "Runs on")]] + [
            [_p(x["name"]), _p(x["kind"]), _p(x["runs_on"])] for x in r["parts"]], [0.25, 0.25, 0.5], header=True))
    if r.get("cost"):
        c = r["cost"]
        section("Estimated monthly cost", _p(" to ".join(dict.fromkeys(f"${x:,.0f}" for x in (c["low"], c["high"]))) + f" {c['currency']}", _BIG),
                _p("An estimate, not your AWS bill. It is based on:", _SMALL),
                *[_p(f"•  {a}", _SMALL) for a in c["assumptions"]])
    security = r["security"]
    if security["protected"]:
        section("Security: what is protected", _table([[_titled(x["title"], x["detail"], _GREEN)] for x in security["protected"]], [1]))
    if security["attention"]:
        section("Security: what needs attention", _table([[
            _titled(_LEVEL[x["level"]][0], "", _LEVEL[x["level"]][1]), _titled(x["title"], x["detail"]), _p(x["fix"], _SMALL)]
            for x in security["attention"]], [0.16, 0.46, 0.38]))
    if r.get("checks"):
        section("Health checks after the deployment", _table([[
            _titled("Passed" if x["passed"] else "Failed", "", _GREEN if x["passed"] else _RED),
            _titled(x["name"], x["detail"]), _p(x["url"] or "", _SMALL)] for x in r["checks"]], [0.12, 0.4, 0.48]))
    if "now" in r and r["now"]:
        m = r.get("monitoring")
        if m:
            speed = ", ".join(f"{x['part']} {x['ms']} ms" for x in m["response"]) or "Not measured"
            rows = [["Measured", f"{when(m['since'])} to {when(m['until'])}"], ["Uptime", f"{m['uptime']}%"],
                    ["Typical response time", speed], ["Failed checks", f"{m['failed_checks']} of {m['checks']}"],
                    ["Outages", m["outage_count"] or "None"]]
            section("Uptime and performance", _table([[_p(k, _SMALL), _p(v)] for k, v in rows], [0.25, 0.75]),
                    *([_table([[_titled(o["label"], o["error"]), _p(f"{when(o['started_at'])} to {when(o['ended_at']) if o['ended_at'] else 'now'}", _SMALL)]
                               for o in m["outages"]], [0.55, 0.45])] if m["outages"] else []))
        else:
            section("Uptime and performance", _p("No outside checks are stored for the time this deployment was live.", _SMALL))
    if r.get("limitations"):
        section("Good to know", *[_p(x) for x in r["limitations"]])
    if r.get("next_steps"):
        section("Next steps", _table([[_p(i), _titled(x["title"], x["detail"])] for i, x in enumerate(r["next_steps"], 1)], [0.05, 0.95]))

    def footer(canvas: Any, doc: Any) -> None:
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.HexColor(_MUTED))
        canvas.drawString(18 * mm, 10 * mm, f"InfraGenie report {r['id'][:8]}")
        canvas.drawRightString(A4[0] - 18 * mm, 10 * mm, f"Page {doc.page}")
        canvas.restoreState()

    out = io.BytesIO()
    SimpleDocTemplate(out, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm, bottomMargin=18 * mm,
                      title=f"{_text(r['project'])}: {'rollback' if rollback else 'deployment'} report", author="InfraGenie",
                      ).build(story, onFirstPage=footer, onLaterPages=footer)
    return out.getvalue()
