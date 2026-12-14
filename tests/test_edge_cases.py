"""Additional edge-case tests for models, formatters, parser, and CLI."""

from __future__ import annotations

import io
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tracefold.cli import EXIT_OK, EXIT_USAGE_OR_IO, main
from tracefold.engine import compute_stats, summarize_records, tail_records
from tracefold.formatters import format_stats
from tracefold.models import LogLevel, LogRecord, TracefoldError
from tracefold.parser import parse_lines, parse_timestamp_value


def test_log_level_numeric_and_alias_parsing() -> None:
    assert LogLevel.parse(None) is LogLevel.UNKNOWN
    assert LogLevel.parse(True) is LogLevel.UNKNOWN
    assert LogLevel.parse(0) is LogLevel.UNKNOWN
    assert LogLevel.parse(5) is LogLevel.TRACE
    assert LogLevel.parse(10) is LogLevel.DEBUG
    assert LogLevel.parse(20) is LogLevel.INFO
    assert LogLevel.parse(30) is LogLevel.WARNING
    assert LogLevel.parse(40) is LogLevel.ERROR
    assert LogLevel.parse(50) is LogLevel.CRITICAL
    assert LogLevel.parse(" [warn]: ") is LogLevel.WARNING
    assert LogLevel.parse("unknown") is LogLevel.UNKNOWN

    lvl, exact = LogLevel.from_cli("=ERROR")
    assert lvl is LogLevel.ERROR
    assert exact is True
    lvl2, exact2 = LogLevel.from_cli("UNKNOWN")
    assert lvl2 is LogLevel.UNKNOWN
    assert exact2 is False


def test_parser_edge_cases() -> None:
    assert parse_timestamp_value(None) is None
    assert parse_timestamp_value(True) is None
    assert parse_timestamp_value("") is None
    assert parse_timestamp_value(object()) is None
    assert parse_timestamp_value(1e30) is None

    lines = [
        '{"not":"valid_json',
        "[1, 2, 3]",
        '{"msg":null,"flag":true,"meta":{"a":1},"ts":"2026-12-14T10:00:00Z"}',
        "2026-12-14 10:00:01 [mycomp] plain message without explicit level",
        "  indented continuation detail line",
        "2026-12-14 10:00:02 ValueError: direct exception message",
        "a=1 b=2",
        "ERROR",
        "Plain line mentioning RuntimeError in text",
    ]
    records = list(parse_lines(lines))
    assert len(records) >= 6
    json_rec = next(r for r in records if r.fields.get("flag") == "true")
    assert json_rec.fields["meta"] == '{"a": 1}'
    cont_rec = next(r for r in records if r.logger == "mycomp")
    assert "indented continuation detail line" in cont_rec.message


def test_stats_duration_units_and_validation_errors(tmp_path: Path) -> None:
    base = datetime(2026, 12, 10, 0, 0, 0, tzinfo=UTC)
    for delta, expected_unit in [
        (timedelta(seconds=42), "42.0s"),
        (timedelta(minutes=5, seconds=10), "5m 10s"),
        (timedelta(hours=3, minutes=15), "3h 15m"),
        (timedelta(days=2, hours=4), "2d 4h"),
    ]:
        recs = [
            LogRecord(1, 1, "a", "a", LogLevel.INFO, base),
            LogRecord(2, 2, "b", "b", LogLevel.INFO, base + delta),
        ]
        rendered = format_stats(compute_stats(recs), fmt="terminal", ascii_only=True)
        assert expected_unit in rendered

    with pytest.raises(TracefoldError):
        summarize_records([], min_count=0)
    with pytest.raises(TracefoldError):
        summarize_records([], top=0)
    with pytest.raises(TracefoldError):
        compute_stats([], top_loggers=0)
    with pytest.raises(TracefoldError):
        tail_records(tmp_path / "any.log", lines=-1)


def test_cli_tail_formats_and_usage_errors(tmp_path: Path) -> None:
    log_path = tmp_path / "t.log"
    log_path.write_text("2026-12-14 10:00:00 INFO [app] hello\n", encoding="utf-8")

    for fmt in ("terminal", "raw", "json"):
        out = io.StringIO()
        err = io.StringIO()
        code = main(
            ["tail", str(log_path), "-n", "1", "--format", fmt, "--no-color"],
            stdout=out,
            stderr=err,
        )
        assert code == EXIT_OK
        assert "hello" in out.getvalue()

    # Invalid CLI arguments return exit code 2
    code_bad = main(["--unknown-flag"], stdout=io.StringIO(), stderr=io.StringIO())
    assert code_bad == EXIT_USAGE_OR_IO
