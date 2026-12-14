"""Terminal, JSON, Markdown, and raw output formatters for tracefold."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Sequence
from datetime import datetime
from typing import TextIO

from tracefold.models import ErrorCluster, LogLevel, LogRecord, LogStats

_RESET = "\033[0m"
_BOLD = "\033[1m"
_DIM = "\033[2m"
_RED = "\033[31m"
_BOLD_RED = "\033[1;31m"
_YELLOW = "\033[33m"
_GREEN = "\033[32m"
_CYAN = "\033[36m"
_MAGENTA = "\033[35m"

_LEVEL_COLORS: dict[LogLevel, str] = {
    LogLevel.CRITICAL: _BOLD_RED,
    LogLevel.ERROR: _RED,
    LogLevel.WARNING: _YELLOW,
    LogLevel.INFO: _GREEN,
    LogLevel.DEBUG: _CYAN,
    LogLevel.TRACE: _DIM,
    LogLevel.UNKNOWN: _DIM,
}


def should_use_color(*, no_color: bool = False, stream: TextIO | None = None) -> bool:
    """Determine whether ANSI color sequences should be emitted."""
    if no_color:
        return False
    if os.environ.get("NO_COLOR", "") != "":
        return False
    if os.environ.get("FORCE_COLOR", "") not in ("", "0"):
        return True
    target = stream if stream is not None else sys.stdout
    isatty = getattr(target, "isatty", None)
    return bool(isatty and isatty())


def supports_unicode(stream: TextIO | None = None) -> bool:
    """Return True if the output stream encoding supports UTF-8 box/bar characters."""
    target = stream if stream is not None else sys.stdout
    encoding = getattr(target, "encoding", None) or ""
    return "utf" in encoding.lower()


def _style(text: str, code: str, *, color: bool) -> str:
    if not color:
        return text
    return f"{code}{text}{_RESET}"


def _format_ts(dt: datetime | None) -> str:
    if dt is None:
        return "-"
    return dt.strftime("%Y-%m-%d %H:%M:%S UTC")


def _format_duration(first: datetime | None, last: datetime | None) -> str:
    if first is None or last is None:
        return "n/a"
    seconds = max(0.0, (last - first).total_seconds())
    if seconds < 60:
        return f"{seconds:.1f}s"
    if seconds < 3600:
        mins, rem = divmod(int(seconds), 60)
        return f"{mins}m {rem}s"
    hours, rem = divmod(int(seconds), 3600)
    mins = rem // 60
    if hours < 24:
        return f"{hours}h {mins}m"
    days, rem_hours = divmod(hours, 24)
    return f"{days}d {rem_hours}h"


def _escape_md_cell(text: str) -> str:
    return text.replace("|", r"\|").replace("\n", " ").strip()


def format_record_terminal(
    record: LogRecord, *, color: bool = False, ascii_only: bool = False
) -> str:
    """Render a single LogRecord (including any folded stack trace) for terminal display."""
    pipe = "|" if ascii_only else "│"
    lvl_label = f"{record.level.name:<8}"
    lvl_styled = _style(lvl_label, _LEVEL_COLORS.get(record.level, _DIM), color=color)

    parts: list[str] = []
    if record.timestamp is not None:
        ts_str = record.timestamp.strftime("%Y-%m-%d %H:%M:%S")
        parts.append(_style(ts_str, _DIM, color=color))
    parts.append(lvl_styled)
    if record.logger:
        parts.append(_style(f"[{record.logger}]", _CYAN, color=color))

    first_msg_line, *rest_msg_lines = record.message.splitlines() or [""]
    parts.append(first_msg_line)

    line_ref = (
        f"L{record.line_number}"
        if record.line_number == record.end_line_number
        else f"L{record.line_number}-{record.end_line_number}"
    )
    header = f"{_style(line_ref, _DIM, color=color)} " + " ".join(parts)
    output_lines = [header]

    for extra_line in rest_msg_lines:
        output_lines.append(f"  {_style(pipe, _DIM, color=color)} {extra_line}")

    if record.stack_trace:
        for trace_line in record.stack_trace.splitlines():
            output_lines.append(
                f"  {_style(pipe, _DIM, color=color)} {_style(trace_line, _DIM, color=color)}"
            )

    return "\n".join(output_lines)


def format_record_json(record: LogRecord) -> str:
    """Render a single LogRecord as a compact JSONL line."""
    return json.dumps(record.to_dict(), ensure_ascii=False)


def format_record_raw(record: LogRecord) -> str:
    """Render the verbatim raw lines of a LogRecord."""
    return record.raw


def format_records(
    records: Sequence[LogRecord],
    *,
    fmt: str,
    color: bool = False,
    ascii_only: bool = False,
) -> str:
    """Format a sequence of filtered LogRecords as terminal, json, or raw."""
    if fmt == "json":
        payload = [record.to_dict() for record in records]
        return json.dumps(payload, indent=2, ensure_ascii=False)
    if fmt == "raw":
        return "\n".join(record.raw for record in records)
    return "\n".join(
        format_record_terminal(record, color=color, ascii_only=ascii_only) for record in records
    )


def format_summary(
    clusters: Sequence[ErrorCluster],
    *,
    fmt: str,
    color: bool = False,
    ascii_only: bool = False,
) -> str:
    """Format ranked ErrorClusters as terminal, json, or markdown."""
    if fmt == "json":
        payload = {
            "total_clusters": len(clusters),
            "total_occurrences": sum(c.count for c in clusters),
            "clusters": [c.to_dict() for c in clusters],
        }
        return json.dumps(payload, indent=2, ensure_ascii=False)

    if fmt == "markdown":
        if not clusters:
            return "## tracefold summary\n\nNo matching clusters found."
        lines = [
            "## tracefold summary",
            "",
            f"- **Clusters**: {len(clusters)}",
            f"- **Occurrences**: {sum(c.count for c in clusters)}",
            "",
            "| Rank | Count | Level | Exception | Fingerprint | Signature | Loggers |",
            "| ---: | ----: | ----- | --------- | ----------- | --------- | ------- |",
        ]
        for idx, cluster in enumerate(clusters, start=1):
            exc = cluster.exception_type or "-"
            loggers = ", ".join(cluster.loggers) if cluster.loggers else "-"
            lines.append(
                f"| {idx} | {cluster.count} | {cluster.level.name} | "
                f"`{_escape_md_cell(exc)}` | `{cluster.fingerprint}` | "
                f"{_escape_md_cell(cluster.signature)} | {_escape_md_cell(loggers)} |"
            )
        return "\n".join(lines)

    # Terminal format
    rule_char = "-" if ascii_only else "─"
    arrow = "->" if ascii_only else "→"
    if not clusters:
        return _style("No matching clusters found.", _DIM, color=color)

    total_occ = sum(c.count for c in clusters)
    title = f"tracefold summary ({len(clusters)} clusters, {total_occ} occurrences)"
    out: list[str] = [_style(title, _BOLD, color=color), rule_char * min(len(title), 76)]

    for idx, cluster in enumerate(clusters, start=1):
        lvl_str = _style(
            f"{cluster.level.name:<8}", _LEVEL_COLORS.get(cluster.level, _DIM), color=color
        )
        count_str = _style(f"{cluster.count}x", _BOLD, color=color)
        fp_str = _style(f"[{cluster.fingerprint}]", _MAGENTA, color=color)
        out.append(f"#{idx:<2} {count_str:<6} {lvl_str} {fp_str} {cluster.signature}")

        meta_parts: list[str] = []
        if cluster.exception_type:
            meta_parts.append(f"exception={cluster.exception_type}")
        if cluster.loggers:
            meta_parts.append(f"loggers={', '.join(cluster.loggers)}")
        if cluster.first_seen is not None and cluster.last_seen is not None:
            meta_parts.append(
                f"window={_format_ts(cluster.first_seen)} {arrow} {_format_ts(cluster.last_seen)}"
            )
        meta_parts.append(f"sample=L{cluster.sample.line_number}")
        out.append("    " + _style(" | ".join(meta_parts), _DIM, color=color))

    return "\n".join(out)


def _render_bar(count: int, maximum: int, *, width: int = 24, ascii_only: bool = False) -> str:
    if maximum <= 0 or count <= 0:
        return ""
    filled = max(1, round((count / maximum) * width))
    block = "#" if ascii_only else "█"
    return block * filled


def format_stats(
    stats: LogStats,
    *,
    fmt: str,
    color: bool = False,
    ascii_only: bool = False,
) -> str:
    """Format LogStats overview as terminal, json, or markdown."""
    if fmt == "json":
        return json.dumps(stats.to_dict(), indent=2, ensure_ascii=False)

    if fmt == "markdown":
        lines = [
            "## tracefold stats",
            "",
            f"- **Total records**: {stats.total_records}",
            f"- **Total lines**: {stats.total_lines}",
            f"- **Stack traces**: {stats.stack_trace_count}",
            f"- **Errors**: {stats.error_count} ({stats.error_rate * 100:.2f}%)",
            f"- **Warnings**: {stats.warning_count}",
            f"- **Time span**: {_format_ts(stats.first_seen)} to {_format_ts(stats.last_seen)} "
            f"({_format_duration(stats.first_seen, stats.last_seen)})",
        ]
        if stats.format_counts:
            lines.extend(["", "### Formats", "", "| Format | Records |", "| ------ | ------: |"])
            for name, count in stats.format_counts.items():
                lines.append(f"| `{name}` | {count} |")
        if stats.level_counts:
            lines.extend(
                [
                    "",
                    "### Severity",
                    "",
                    "| Level | Records | Share |",
                    "| ----- | ------: | ----: |",
                ]
            )
            for name, count in stats.level_counts.items():
                pct = (count / stats.total_records * 100.0) if stats.total_records else 0.0
                lines.append(f"| {name} | {count} | {pct:.1f}% |")
        if stats.top_loggers:
            lines.extend(
                ["", "### Top Loggers", "", "| Logger | Records |", "| ------ | ------: |"]
            )
            for name, count in stats.top_loggers:
                lines.append(f"| `{_escape_md_cell(name)}` | {count} |")
        return "\n".join(lines)

    # Terminal format with ASCII/Unicode bar chart
    rule_char = "-" if ascii_only else "─"
    arrow = "->" if ascii_only else "→"
    out: list[str] = [
        _style("tracefold stats", _BOLD, color=color),
        rule_char * 48,
        f"Records      : {stats.total_records} ({stats.total_lines} lines, {stats.stack_trace_count} stack traces)",
        f"Errors       : {stats.error_count} ({stats.error_rate * 100:.2f}%) | Warnings: {stats.warning_count}",
        f"Time span    : {_format_ts(stats.first_seen)} {arrow} {_format_ts(stats.last_seen)} "
        f"({_format_duration(stats.first_seen, stats.last_seen)})",
    ]

    if stats.format_counts:
        fmt_summary = ", ".join(f"{name}={count}" for name, count in stats.format_counts.items())
        out.append(f"Formats      : {fmt_summary}")

    if stats.level_counts:
        out.append("")
        out.append(_style("Severity breakdown", _BOLD, color=color))
        max_count = max(stats.level_counts.values())
        for name, count in stats.level_counts.items():
            lvl = LogLevel.parse(name)
            pct = (count / stats.total_records * 100.0) if stats.total_records else 0.0
            bar = _render_bar(count, max_count, width=24, ascii_only=ascii_only)
            styled_level = _style(f"{name:<9}", _LEVEL_COLORS.get(lvl, _DIM), color=color)
            styled_bar = _style(bar, _LEVEL_COLORS.get(lvl, _DIM), color=color)
            out.append(f"  {styled_level} {count:>6} ({pct:5.1f}%) {styled_bar}")

    if stats.top_loggers:
        out.append("")
        out.append(_style("Top loggers / components", _BOLD, color=color))
        for name, count in stats.top_loggers:
            out.append(f"  {name:<28} {count:>6}")

    return "\n".join(out)
