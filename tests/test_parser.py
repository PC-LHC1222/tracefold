"""Tests for multi-line streaming log parser."""

from __future__ import annotations

import gzip
import io
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tracefold.models import LogFormat, LogLevel, TracefoldError
from tracefold.parser import parse_file, parse_lines


def test_parse_jsonl_and_aliases() -> None:
    lines = [
        '{"timestamp":"2026-12-14T10:00:00Z","level":"info","message":"Server started","logger":"api","port":8080}',
        '{"@timestamp":"2026-12-14T10:01:00+02:00","severity":"warn","msg":"High latency","service":"gateway","ms":420}',
        '{"ts":1765706520,"lvl":40,"error":"DB timeout","component":"db","stack":"Traceback...\\nTimeoutError: db"}',
        '{"time":1765706580000,"level":"FATAL","text":"OOM killed","app":"worker"}',
    ]
    records = list(parse_lines(lines))
    assert len(records) == 4

    assert records[0].format is LogFormat.JSONL
    assert records[0].level is LogLevel.INFO
    assert records[0].logger == "api"
    assert records[0].message == "Server started"
    assert records[0].fields["port"] == "8080"
    assert records[0].timestamp == datetime(2026, 12, 14, 10, 0, 0, tzinfo=UTC)

    assert records[1].level is LogLevel.WARNING
    assert records[1].logger == "gateway"
    assert records[1].timestamp == datetime(2026, 12, 14, 8, 1, 0, tzinfo=UTC)

    assert records[2].level is LogLevel.ERROR
    assert records[2].logger == "db"
    assert records[2].exception_type == "TimeoutError"
    assert records[2].stack_trace is not None

    assert records[3].level is LogLevel.CRITICAL
    assert records[3].logger == "worker"
    assert records[3].timestamp is not None


def test_parse_logfmt_and_non_logfmt_guard() -> None:
    lines = [
        'time=2026-12-14T10:05:00Z level=error service=billing msg="charge failed for \\"order-1\\"" retries=3',
        "ts=2026-12-14T10:06:00Z lvl=warn component=cache msg=eviction_spike count=99",
        "plain text line with key=val inside a sentence",
    ]
    records = list(parse_lines(lines))
    assert len(records) == 3

    assert records[0].format is LogFormat.LOGFMT
    assert records[0].level is LogLevel.ERROR
    assert records[0].logger == "billing"
    assert records[0].message == 'charge failed for "order-1"'
    assert records[0].fields["retries"] == "3"

    assert records[1].format is LogFormat.LOGFMT
    assert records[1].level is LogLevel.WARNING
    assert records[1].logger == "cache"

    assert records[2].format is LogFormat.TEXT
    assert records[2].level is LogLevel.UNKNOWN


def test_parse_timestamped_text_and_syslog() -> None:
    lines = [
        "2026-12-14 10:00:00,123 ERROR [auth.service] Invalid token for user_42",
        "2026/12/14 10:00:05 WARN api: Rate limit approaching",
        "[2026-12-14T10:00:10Z] [worker] INFO Job completed",
        "Dec 14 10:00:15 prod-web-01 nginx[2048]: ERROR upstream timed out",
        "WARNING: Running with default config",
    ]
    records = list(parse_lines(lines))
    assert len(records) == 5

    assert records[0].level is LogLevel.ERROR
    assert records[0].logger == "auth.service"
    assert records[0].message == "Invalid token for user_42"
    assert records[0].timestamp == datetime(2026, 12, 14, 10, 0, 0, 123000, tzinfo=UTC)

    assert records[1].level is LogLevel.WARNING
    assert records[1].logger == "api"
    assert records[1].message == "Rate limit approaching"

    assert records[2].level is LogLevel.INFO
    assert records[2].logger == "worker"
    assert records[2].message == "Job completed"

    assert records[3].level is LogLevel.ERROR
    assert records[3].logger == "nginx"
    assert records[3].fields["host"] == "prod-web-01"
    assert records[3].message == "upstream timed out"

    assert records[4].level is LogLevel.WARNING
    assert records[4].message == "Running with default config"


def test_parse_python_traceback_attached_and_chained() -> None:
    lines = [
        "2026-12-14 10:00:00,000 INFO [app] Starting request",
        "2026-12-14 10:00:01,000 ERROR [app] Request failed",
        "Traceback (most recent call last):",
        '  File "/srv/app/db.py", line 42, in fetch',
        "    return pool.query(sql)",
        "TimeoutError: query timed out after 3000ms",
        "",
        "During handling of the above exception, another exception occurred:",
        "",
        "Traceback (most recent call last):",
        '  File "/srv/app/views.py", line 88, in handle',
        "    fetch(user_id)",
        "RuntimeError: unable to load profile",
        "2026-12-14 10:00:02,000 INFO [app] Recovered",
    ]
    records = list(parse_lines(lines))
    assert len(records) == 3

    tb_rec = records[1]
    assert tb_rec.line_number == 2
    assert tb_rec.end_line_number == 13
    assert tb_rec.line_count == 12
    assert tb_rec.level is LogLevel.ERROR
    assert tb_rec.exception_type == "RuntimeError"
    assert tb_rec.stack_trace is not None
    assert "TimeoutError: query timed out" in tb_rec.stack_trace
    assert "RuntimeError: unable to load profile" in tb_rec.stack_trace
    assert records[2].message == "Recovered"


def test_parse_standalone_python_traceback() -> None:
    lines = [
        "Traceback (most recent call last):",
        '  File "script.py", line 12, in <module>',
        "    int('abc')",
        "    ^^^^^^^^^^",
        "ValueError: invalid literal for int() with base 10: 'abc'",
    ]
    records = list(parse_lines(lines))
    assert len(records) == 1
    rec = records[0]
    assert rec.level is LogLevel.ERROR
    assert rec.exception_type == "ValueError"
    assert rec.message.startswith("ValueError:")
    assert rec.stack_trace is not None
    assert rec.line_count == 5


def test_parse_java_go_node_multiline_stacks() -> None:
    lines = [
        "2026-12-14 10:00:00 ERROR [jvm] java.lang.NullPointerException: user was null",
        "\tat com.acme.Service.run(Service.java:42)",
        "Caused by: java.sql.SQLException: connection closed",
        "\t... 8 more",
        "2026-12-14 10:00:05 ERROR [node] TypeError: Cannot read properties of undefined",
        "    at handler (/app/server.js:18:12)",
        "    at processTicksAndRejections (node:internal/process/task_queues:95:5)",
        "2026-12-14 10:00:10 CRITICAL [go] panic: runtime error: index out of range",
        "goroutine 1 [running]:",
        "\t/app/main.go:55 +0x1a4",
    ]
    records = list(parse_lines(lines))
    assert len(records) == 3

    assert records[0].line_count == 4
    assert records[0].stack_trace is not None
    assert "SQLException" in records[0].stack_trace

    assert records[1].line_count == 3
    assert records[1].exception_type == "TypeError"
    assert records[1].stack_trace is not None

    assert records[2].line_count == 3
    assert records[2].level is LogLevel.CRITICAL
    assert records[2].stack_trace is not None


def test_parse_gzip_and_stdin_and_errors(tmp_path: Path) -> None:
    gz_path = tmp_path / "sample.log.gz"
    content = (
        '{"ts":"2026-12-14T10:00:00Z","level":"ERROR","msg":"Disk full"}\n'
        "2026-12-14 10:00:05 INFO [sys] Cleanup done\n"
    )
    with gzip.open(gz_path, "wt", encoding="utf-8") as handle:
        handle.write(content)

    gz_records = list(parse_file(gz_path))
    assert len(gz_records) == 2
    assert gz_records[0].level is LogLevel.ERROR
    assert gz_records[1].level is LogLevel.INFO

    # Also test magic-bytes gzip detection without .gz extension
    raw_gz = tmp_path / "compressed.log"
    raw_gz.write_bytes(gz_path.read_bytes())
    assert len(list(parse_file(raw_gz))) == 2

    # Stdin ('-')
    stdin_records = list(parse_file("-", stdin=io.StringIO(content)))
    assert len(stdin_records) == 2

    # Error handling
    with pytest.raises(TracefoldError, match="not found"):
        list(parse_file(tmp_path / "missing.log"))

    with pytest.raises(TracefoldError, match="directory"):
        list(parse_file(tmp_path))
