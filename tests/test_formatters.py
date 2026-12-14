"""Tests for terminal, JSON, Markdown, and raw formatters."""

from __future__ import annotations

import io
import json

import pytest

from tracefold.engine import compute_stats, summarize_records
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
from tracefold.parser import parse_lines

SAMPLE = """\
2026-12-14 10:00:00 INFO [api] Booted
2026-12-14 10:01:00 ERROR [api] Failed
Traceback (most recent call last):
  File "api.py", line 12, in serve
    raise ValueError("bad")
ValueError: bad
"""


class _FakeStream(io.StringIO):
    def __init__(self, *, tty: bool, encoding: str) -> None:
        super().__init__()
        self._tty = tty
        self._encoding = encoding

    def isatty(self) -> bool:
        return self._tty

    @property
    def encoding(self) -> str:
        return self._encoding


def test_color_and_unicode_detection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("FORCE_COLOR", raising=False)

    tty_utf8 = _FakeStream(tty=True, encoding="utf-8")
    non_tty_cp1252 = _FakeStream(tty=False, encoding="cp1252")

    assert should_use_color(no_color=False, stream=tty_utf8) is True
    assert should_use_color(no_color=True, stream=tty_utf8) is False
    assert should_use_color(no_color=False, stream=non_tty_cp1252) is False

    monkeypatch.setenv("NO_COLOR", "1")
    assert should_use_color(no_color=False, stream=tty_utf8) is False

    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("FORCE_COLOR", "1")
    assert should_use_color(no_color=False, stream=non_tty_cp1252) is True

    assert supports_unicode(tty_utf8) is True
    assert supports_unicode(non_tty_cp1252) is False


def test_summary_formatters() -> None:
    records = list(parse_lines(SAMPLE.splitlines()))
    clusters = summarize_records(records)

    term_uni = format_summary(clusters, fmt="terminal", color=True, ascii_only=False)
    assert "\033[" in term_uni
    assert "─" in term_uni
    assert "ValueError" in term_uni

    term_ascii = format_summary(clusters, fmt="terminal", color=False, ascii_only=True)
    assert "\033[" not in term_ascii
    assert "->" in term_ascii

    as_json = json.loads(format_summary(clusters, fmt="json"))
    assert as_json["total_clusters"] == 1
    assert as_json["clusters"][0]["exception_type"] == "ValueError"

    as_md = format_summary(clusters, fmt="markdown")
    assert "| Rank | Count |" in as_md
    assert "ValueError" in as_md

    assert "No matching clusters" in format_summary([], fmt="terminal")
    assert "No matching clusters" in format_summary([], fmt="markdown")


def test_record_and_stats_formatters() -> None:
    records = list(parse_lines(SAMPLE.splitlines()))

    term = format_records(records, fmt="terminal", color=False, ascii_only=True)
    assert "L2-6" in term
    assert "  | Traceback" in term

    single_json = json.loads(format_record_json(records[1]))
    assert single_json["exception_type"] == "ValueError"
    assert format_record_raw(records[0]) == "2026-12-14 10:00:00 INFO [api] Booted"

    all_json = json.loads(format_records(records, fmt="json"))
    assert len(all_json) == 2

    all_raw = format_records(records, fmt="raw")
    assert "Traceback (most recent call last):" in all_raw

    stats = compute_stats(records)
    stats_ascii = format_stats(stats, fmt="terminal", color=False, ascii_only=True)
    assert "#" in stats_ascii
    assert "Severity breakdown" in stats_ascii

    stats_uni = format_stats(stats, fmt="terminal", color=True, ascii_only=False)
    assert "█" in stats_uni

    stats_json = json.loads(format_stats(stats, fmt="json"))
    assert stats_json["total_records"] == 2
    assert stats_json["error_count"] == 1

    stats_md = format_stats(stats, fmt="markdown")
    assert "## tracefold stats" in stats_md
    assert "### Top Loggers" in stats_md

    colored_rec = format_record_terminal(records[1], color=True, ascii_only=False)
    assert "│" in colored_rec
    assert "\033[" in colored_rec
