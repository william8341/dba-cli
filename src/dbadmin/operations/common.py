"""Shared helpers for health reports and table rendering."""

from __future__ import annotations

from datetime import datetime
from typing import Any

_STATUS_ORDER = {"OK": 0, "WARNING": 1, "CRITICAL": 2, "ERROR": 3}


def render_table(
    cols: list[str], rows: list[tuple[Any, ...]], max_rows: int | None = None
) -> str:
    if not cols:
        return "(no rows)"
    display = rows if max_rows is None else rows[:max_rows]
    widths = [len(str(c)) for c in cols]
    for r in display:
        for i, cell in enumerate(r):
            widths[i] = max(widths[i], len(str(cell)))
    sep = " | "
    header = sep.join(str(cols[i]).ljust(widths[i]) for i in range(len(cols)))
    line = "-+-".join("-" * widths[i] for i in range(len(cols)))
    body = "\n".join(
        sep.join(str(cell).ljust(widths[i]) for i, cell in enumerate(r)) for r in display
    )
    suffix = ""
    if max_rows is not None and len(rows) > max_rows:
        suffix = f"\n... ({len(rows) - max_rows} more rows)"
    return header + "\n" + line + "\n" + body + suffix


def overall_and_issue_count(checks: list[dict[str, Any]]) -> tuple[str, int]:
    overall = "OK"
    for item in checks:
        if _STATUS_ORDER.get(item["status"], 0) > _STATUS_ORDER.get(overall, 0):
            overall = item["status"]
    issues = sum(1 for c in checks if c["status"] in ("WARNING", "CRITICAL", "ERROR"))
    return overall, issues


def format_health_report_markdown(
    title: str,
    target_line: str,
    checks: list[dict[str, Any]],
    *,
    fixes: list[dict[str, str]] | None = None,
    do_fix: bool = False,
    fix_mode_label: str = "off",
    note_lines: list[str] | None = None,
) -> str:
    """Same structure as Oracle: header, Check Results, Fixes Applied, Details."""
    overall, issues = overall_and_issue_count(checks)
    lines = [
        title,
        "",
        f"Time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"Target: {target_line}",
        f"Overall: {overall}",
        f"Issues Found: {issues}",
        f"Fix Mode: {fix_mode_label}",
        "",
    ]
    if note_lines:
        for nl in note_lines:
            lines.append(nl)
        lines.append("")
    lines.append("## Check Results")
    for c in checks:
        lines.append(f"- [{c['id']}] {c['name']}: {c['status']} - {c['message']}")
    if do_fix:
        lines.append("")
        lines.append("## Fixes Applied")
        fx = fixes or []
        if not fx:
            lines.append("- none")
        else:
            for f in fx:
                lines.append(f"- [{f['id']}] {f['status']} - {f['message']}")
    lines.append("")
    lines.append("## Details")
    for c in checks:
        if not c["details"]:
            continue
        lines.append(f"### {c['id']} {c['name']}")
        keys = sorted(c["details"][0].keys())
        cols = [str(k) for k in keys]
        rows = [tuple(d.get(k) for k in keys) for d in c["details"]]
        lines.append(render_table(cols, rows, max_rows=20))
        lines.append("")
    return "\n".join(lines).strip()


def default_target_line(profile: Any) -> str:
    return f"{profile.alias} ({profile.host}:{profile.port})"
