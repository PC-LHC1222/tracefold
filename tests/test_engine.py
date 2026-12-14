"""Tests for filtering, time windows, stats, and tailing engine."""

from __future__ import annotations

import gzip
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tracefold.engine import (
    FilterOptions,
    compute_stats,
    filter_records,
    follow_file,
    parse_duration,
    parse_field_filters,
    resolve_time_bound,
    summarize_records,
    tail_records,
)
from tracefold.models import LogLevel, LogRecord, TracefoldError
from tracefold.parser import parse_lines

SAMPLE_LOG = """\
2026-12-14 08:00:00 INFO [api] Healthcheck ok
{"ts":"2026-12-14T09:00:00Z","level":"WARN","msg":"Slow query","service":"billing","env":"prod"}
2026-12-14 09:30:00 ERROR [billing] Payment failed
Traceback (most recent call last):
  File "pay.py", line 22, in charge
    gateway.send()
TimeoutError: gateway timeout
2026-12-14 09:45:00 INFO [billing] Retried successfully
time=2026-12-14T10:00:00Z level=error service=auth msg="Token expired" env=staging
"""


def test_parse_duration_and_time_bounds() -> None:
    assert parse_duration("30m") == timedelta(minutes=30)
    assert parse_duration("2h") == timedelta(hours=2)
    assert parse_duration("7d") == timedelta(days=7)
    assert parse_duration("1h30m") == timedelta(hours=1, minutes=30)
    assert parse_duration("500ms") == timedelta(milliseconds=500)

    ref = datetime(2026, 12, 14, 10, 0, 0, tzinfo=UTC)
    assert resolve_time_bound("30m", ref) == datetime(2026, 12, 14, 9, 30, 0, tzinfo=UTC)
    assert resolve_time_bound("2026-12-14T09:00:00Z", ref) == datetime(
        2026, 12, 14, 9, 0, 0, tzinfo=UTC
    )

    with pytest.raises(TracefoldError):
        parse_duration("abc")
    with pytest.raises(TracefoldError):
        resolve_time_bound("not-a-time", ref)


def test_filter_level_time_regex_fields_and_context() -> None:
    records = list(parse_lines(SAMPLE_LOG.splitlines()))
    assert len(records) == 5

    # Relative --since 30m resolved against latest record (10:00:00 -> >= 09:30:00)
    recent = filter_records(records, FilterOptions(since="30m"))
    assert len(recent) == 3

    # Exact level match
    only_warn = filter_records(records, FilterOptions(level=LogLevel.WARNING, exact_level=True))
    assert len(only_warn) == 1
    assert only_warn[0].message == "Slow query"

    # Match across multi-line stack trace + exclude
    timeout_recs = filter_records(
        records,
        FilterOptions(match=r"gateway\.send", exclude=r"Healthcheck"),
    )
    assert len(timeout_recs) == 1
    assert timeout_recs[0].stack_trace is not None

    # Structured fields + pseudo-fields
    prod_billing = filter_records(
        records,
        FilterOptions(fields=tuple(parse_field_filters(["service=billing", "env=prod"]))),
    )
    assert len(prod_billing) == 1
    assert prod_billing[0].message == "Slow query"

    exc_field = filter_records(
        records,
        FilterOptions(fields=tuple(parse_field_filters(["exception=TimeoutError"]))),
    )
    assert len(exc_field) == 1

    # Record-level context (--before 1 --after 1) keeps entire multi-line traceback intact
    ctx = filter_records(
        records,
        FilterOptions(match="TimeoutError", before=1, after=1),
    )
    assert len(ctx) == 3
    assert ctx[0].message == "Slow query"
    assert ctx[1].exception_type == "TimeoutError"
    assert ctx[2].message == "Retried successfully"


def test_filter_validation_errors() -> None:
    records = list(parse_lines(SAMPLE_LOG.splitlines()))
    with pytest.raises(TracefoldError, match="Invalid regex"):
        filter_records(records, FilterOptions(match="[unclosed"))
    with pytest.raises(TracefoldError, match="non-negative"):
        filter_records(records, FilterOptions(before=-1))
    with pytest.raises(TracefoldError, match="later than"):
        filter_records(
            records,
            FilterOptions(since="2026-12-14T10:00:00Z", until="2026-12-14T09:00:00Z"),
        )
    with pytest.raises(TracefoldError, match="key=value"):
        parse_field_filters(["missing_equals"])
    with pytest.raises(TracefoldError, match="cannot be empty"):
        parse_field_filters(["=value"])


def test_summarize_and_stats() -> None:
    records = list(parse_lines(SAMPLE_LOG.splitlines()))
    clusters = summarize_records(records, level=LogLevel.WARNING, top=5)
    assert len(clusters) == 3

    stats = compute_stats(records)
    assert stats.total_records == 5
    assert stats.total_lines == 9
    assert stats.error_count == 2
    assert stats.warning_count == 1
    assert stats.stack_trace_count == 1
    assert stats.error_rate == pytest.approx(2 / 5)
    assert stats.format_counts == {"text": 3, "jsonl": 1, "logfmt": 1}
    assert stats.top_loggers[0] == ("billing", 3)

    # Empty stats edge case
    empty_stats = compute_stats([])
    assert empty_stats.total_records == 0
    assert empty_stats.error_rate == 0.0


def test_tail_and_follow_file_with_append_and_truncation(tmp_path: Path) -> None:
    log_file = tmp_path / "live.log"
    log_file.write_text(
        "2026-12-14 10:00:00 INFO [app] boot\n"
        "2026-12-14 10:00:01 ERROR [app] fail 1\n"
        "2026-12-14 10:00:02 WARN [app] warn 1\n",
        encoding="utf-8",
    )

    last_two = tail_records(log_file, lines=2)
    assert len(last_two) == 2
    assert last_two[0].message == "fail 1"
    assert last_two[1].message == "warn 1"

    # Follow with live append and truncation
    seen: list[LogRecord] = []

    def _writer() -> None:
        time.sleep(0.05)
        with log_file.open("a", encoding="utf-8") as handle:
            handle.write("2026-12-14 10:00:03 ERROR [app] fail 2\n")
            handle.flush()
        time.sleep(0.08)
        # Simulate log rotation / truncation
        log_file.write_text("2026-12-14 10:00:04 ERROR [app] rotated error\n", encoding="utf-8")

    writer_thread = threading.Thread(target=_writer)
    writer_thread.start()
    count = follow_file(
        log_file,
        on_record=seen.append,
        lines=1,
        follow=True,
        poll_interval=0.02,
        level=LogLevel.ERROR,
        max_polls=15,
    )
    writer_thread.join()

    messages = [r.message for r in seen]
    assert count == len(seen)
    assert "fail 1" in messages
    assert "fail 2" in messages
    assert "rotated error" in messages

    # Gzip tail works without --follow, rejected with --follow
    gz_file = tmp_path / "old.log.gz"
    with gzip.open(gz_file, "wt", encoding="utf-8") as handle:
        handle.write("2026-12-14 10:00:00 ERROR [app] archived\n")
    gz_seen: list[LogRecord] = []
    assert follow_file(gz_file, on_record=gz_seen.append, lines=5, follow=False) == 1
    assert gz_seen[0].message == "archived"

    with pytest.raises(TracefoldError, match="gzip"):
        follow_file(gz_file, on_record=gz_seen.append, follow=True)
    with pytest.raises(TracefoldError, match="stdin"):
        follow_file("-", on_record=gz_seen.append)
