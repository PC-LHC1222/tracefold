"""Command-line interface for tracefold."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from typing import TextIO

from tracefold import __version__
from tracefold.engine import (
    FilterOptions,
    compute_stats,
    filter_records,
    follow_file,
    parse_field_filters,
    summarize_records,
)
from tracefold.formatters import (
    format_record_json,
    format_record_raw,
    format_record_terminal,
    format_records,
    format_stats,
    format_summary,
    should_use_color,
    supports_unicode,
)
from tracefold.models import LogLevel, LogRecord, TracefoldError
from tracefold.parser import parse_file

EXIT_OK = 0
EXIT_NO_MATCH_OR_ERROR = 1
EXIT_USAGE_OR_IO = 2


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tracefold",
        description="Zero-dependency CLI for multi-line log and stack-trace triage.",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    # summary
    summary_p = subparsers.add_parser(
        "summary",
        help="Rank top recurring error and warning clusters by fingerprint.",
    )
    summary_p.add_argument("source", help="Path to log file (.log, .gz) or '-' for stdin.")
    summary_p.add_argument(
        "--top", type=int, default=10, help="Maximum clusters to show (default: 10)."
    )
    summary_p.add_argument(
        "--level",
        default="WARNING",
        help="Minimum severity level (default: WARNING). Prefix with '=' for exact match.",
    )
    summary_p.add_argument(
        "--exact-level",
        action="store_true",
        help="Match only the exact severity given to --level.",
    )
    summary_p.add_argument(
        "--since",
        default=None,
        help="Start time (ISO-8601 or relative duration like 30m, 2h, 7d).",
    )
    summary_p.add_argument(
        "--until",
        default=None,
        help="End time (ISO-8601 or relative duration like 30m, 2h, 7d).",
    )
    summary_p.add_argument(
        "--min-count",
        type=int,
        default=1,
        help="Only include clusters occurring at least N times (default: 1).",
    )
    summary_p.add_argument(
        "--format",
        choices=("terminal", "json", "markdown"),
        default="terminal",
        help="Output format (default: terminal).",
    )
    summary_p.add_argument("--no-color", action="store_true", help="Disable ANSI color output.")
    summary_p.add_argument(
        "--fail-on-error",
        action="store_true",
        help="Exit with code 1 if any ERROR or CRITICAL cluster is present.",
    )

    # filter
    filter_p = subparsers.add_parser(
        "filter",
        help="Filter multi-line log records while keeping stack traces intact.",
    )
    filter_p.add_argument("source", help="Path to log file (.log, .gz) or '-' for stdin.")
    filter_p.add_argument(
        "--level",
        default=None,
        help="Minimum severity level (or '=LEVEL' for exact match).",
    )
    filter_p.add_argument(
        "--exact-level",
        action="store_true",
        help="Match only the exact severity given to --level.",
    )
    filter_p.add_argument(
        "--since",
        default=None,
        help="Start time (ISO-8601 or relative duration like 30m, 2h, 7d).",
    )
    filter_p.add_argument(
        "--until",
        default=None,
        help="End time (ISO-8601 or relative duration like 30m, 2h, 7d).",
    )
    filter_p.add_argument("--match", default=None, help="Include records matching regex.")
    filter_p.add_argument("--exclude", default=None, help="Exclude records matching regex.")
    filter_p.add_argument(
        "--field",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="Filter by structured field (repeatable).",
    )
    filter_p.add_argument(
        "-B",
        "--before",
        type=int,
        default=0,
        help="Include N preceding records as context (default: 0).",
    )
    filter_p.add_argument(
        "-A",
        "--after",
        type=int,
        default=0,
        help="Include N following records as context (default: 0).",
    )
    filter_p.add_argument(
        "--format",
        choices=("terminal", "json", "raw"),
        default="terminal",
        help="Output format (default: terminal).",
    )
    filter_p.add_argument("--no-color", action="store_true", help="Disable ANSI color output.")
    filter_p.add_argument(
        "--fail-on-error",
        action="store_true",
        help="Exit with code 1 if any matched record is ERROR or CRITICAL.",
    )

    # stats
    stats_p = subparsers.add_parser(
        "stats",
        help="Display log health overview, format mix, severity chart, and top loggers.",
    )
    stats_p.add_argument("source", help="Path to log file (.log, .gz) or '-' for stdin.")
    stats_p.add_argument(
        "--since",
        default=None,
        help="Start time (ISO-8601 or relative duration like 30m, 2h, 7d).",
    )
    stats_p.add_argument(
        "--until",
        default=None,
        help="End time (ISO-8601 or relative duration like 30m, 2h, 7d).",
    )
    stats_p.add_argument(
        "--top-loggers",
        type=int,
        default=8,
        help="Maximum top loggers/components to list (default: 8).",
    )
    stats_p.add_argument(
        "--format",
        choices=("terminal", "json", "markdown"),
        default="terminal",
        help="Output format (default: terminal).",
    )
    stats_p.add_argument("--no-color", action="store_true", help="Disable ANSI color output.")
    stats_p.add_argument(
        "--fail-on-error",
        action="store_true",
        help="Exit with code 1 if any ERROR or CRITICAL records are found.",
    )

    # tail
    tail_p = subparsers.add_parser(
        "tail",
        help="Show the last N log records and optionally follow new entries.",
    )
    tail_p.add_argument("source", help="Path to log file.")
    tail_p.add_argument(
        "-n",
        "--lines",
        type=int,
        default=20,
        help="Number of trailing records to display (default: 20).",
    )
    tail_p.add_argument(
        "-f",
        "--follow",
        action="store_true",
        help="Follow appended log records as the file grows.",
    )
    tail_p.add_argument(
        "--poll-interval",
        type=float,
        default=0.25,
        help="Polling interval in seconds when following (default: 0.25).",
    )
    tail_p.add_argument(
        "--level",
        default=None,
        help="Minimum severity level (or '=LEVEL' for exact match).",
    )
    tail_p.add_argument(
        "--exact-level",
        action="store_true",
        help="Match only the exact severity given to --level.",
    )
    tail_p.add_argument("--match", default=None, help="Include records matching regex.")
    tail_p.add_argument("--exclude", default=None, help="Exclude records matching regex.")
    tail_p.add_argument(
        "--format",
        choices=("terminal", "json", "raw"),
        default="terminal",
        help="Output format (default: terminal).",
    )
    tail_p.add_argument("--no-color", action="store_true", help="Disable ANSI color output.")

    return parser


def _resolve_level_arg(level_arg: str | None, exact_flag: bool) -> tuple[LogLevel | None, bool]:
    if level_arg is None:
        return None, exact_flag
    parsed_level, prefix_exact = LogLevel.from_cli(level_arg)
    return parsed_level, (exact_flag or prefix_exact)


def _write_line(stream: TextIO, text: str) -> None:
    if text:
        stream.write(text + "\n")
    stream.flush()


def main(
    argv: Sequence[str] | None = None,
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Execute the tracefold CLI and return a stable exit code."""
    out = stdout if stdout is not None else sys.stdout
    err = stderr if stderr is not None else sys.stderr
    inp = stdin if stdin is not None else sys.stdin

    parser = _build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else EXIT_USAGE_OR_IO
        return code

    color = should_use_color(no_color=bool(getattr(args, "no_color", False)), stream=out)
    ascii_only = not supports_unicode(out)

    try:
        if args.command == "summary":
            level, exact = _resolve_level_arg(args.level, args.exact_level)
            assert level is not None
            records = parse_file(args.source, stdin=inp)
            clusters = summarize_records(
                records,
                level=level,
                exact_level=exact,
                since=args.since,
                until=args.until,
                min_count=args.min_count,
                top=args.top,
            )
            rendered = format_summary(clusters, fmt=args.format, color=color, ascii_only=ascii_only)
            _write_line(out, rendered)
            if args.fail_on_error and any(c.level.is_error for c in clusters):
                return EXIT_NO_MATCH_OR_ERROR
            return EXIT_OK

        if args.command == "filter":
            level, exact = _resolve_level_arg(args.level, args.exact_level)
            fields = tuple(parse_field_filters(args.field))
            records = parse_file(args.source, stdin=inp)
            matched = filter_records(
                records,
                FilterOptions(
                    level=level,
                    exact_level=exact,
                    since=args.since,
                    until=args.until,
                    match=args.match,
                    exclude=args.exclude,
                    fields=fields,
                    before=args.before,
                    after=args.after,
                ),
            )
            rendered = format_records(matched, fmt=args.format, color=color, ascii_only=ascii_only)
            if rendered or args.format == "json":
                _write_line(out, rendered)
            if not matched:
                return EXIT_NO_MATCH_OR_ERROR
            if args.fail_on_error and any(r.level.is_error for r in matched):
                return EXIT_NO_MATCH_OR_ERROR
            return EXIT_OK

        if args.command == "stats":
            records = parse_file(args.source, stdin=inp)
            stats = compute_stats(
                records,
                since=args.since,
                until=args.until,
                top_loggers=args.top_loggers,
            )
            rendered = format_stats(stats, fmt=args.format, color=color, ascii_only=ascii_only)
            _write_line(out, rendered)
            if args.fail_on_error and stats.error_count > 0:
                return EXIT_NO_MATCH_OR_ERROR
            return EXIT_OK

        if args.command == "tail":
            level, exact = _resolve_level_arg(args.level, args.exact_level)

            def _emit(record: LogRecord) -> None:
                if args.format == "json":
                    _write_line(out, format_record_json(record))
                elif args.format == "raw":
                    _write_line(out, format_record_raw(record))
                else:
                    _write_line(
                        out,
                        format_record_terminal(record, color=color, ascii_only=ascii_only),
                    )

            follow_file(
                args.source,
                on_record=_emit,
                lines=args.lines,
                follow=args.follow,
                poll_interval=args.poll_interval,
                level=level,
                exact_level=exact,
                match=args.match,
                exclude=args.exclude,
            )
            return EXIT_OK

        raise TracefoldError(f"Unknown command: {args.command}")
    except TracefoldError as exc:
        err.write(f"tracefold: error: {exc}\n")
        err.flush()
        return EXIT_USAGE_OR_IO


def entrypoint() -> None:
    """Console script entrypoint registered in pyproject.toml."""
    raise SystemExit(main())
