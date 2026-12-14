"""Tests for error fingerprinting and clustering."""

from __future__ import annotations

from tracefold.fingerprint import (
    cluster_records,
    compute_fingerprint,
    extract_exception_type,
    normalize_text,
)
from tracefold.models import LogLevel
from tracefold.parser import parse_lines


def test_normalize_text_replaces_dynamic_tokens() -> None:
    sample = (
        "2026-12-14T10:15:30.123Z Failed request 550e8400-e29b-41d4-a716-446655440000 "
        "from 192.168.10.25 and 2001:db8::1 at 0x7fff98ab in worker.py:142 line 99 "
        "for 'user_88421' (order_id=9876543210, took 1450ms)"
    )
    normalized = normalize_text(sample)
    assert "<TIMESTAMP>" in normalized
    assert "<UUID>" in normalized
    assert "<IP>" in normalized
    assert "<HEX>" in normalized
    assert "worker.py:<NUM>" in normalized
    assert "line <NUM>" in normalized
    assert "'<STR>'" in normalized
    assert "<NUM>ms" in normalized
    assert "550e8400" not in normalized
    assert "192.168.10.25" not in normalized
    assert "0x7fff98ab" not in normalized
    assert "9876543210" not in normalized


def test_fingerprint_determinism_and_clustering() -> None:
    lines = [
        "2026-12-14 10:00:00 ERROR [api] KeyError: 'user_1001' from 10.0.0.1",
        "2026-12-14 10:01:00 ERROR [worker] KeyError: 'user_9999' from 10.0.0.2",
        "2026-12-14 10:02:00 ERROR [api] KeyError: 'user_5555' from 10.0.0.3",
        "2026-12-14 10:03:00 CRITICAL [db] TimeoutError: node 10.0.1.5 timed out after 5000ms",
        "2026-12-14 10:04:00 CRITICAL [db] TimeoutError: node 10.0.1.6 timed out after 6200ms",
        "2026-12-14 10:05:00 WARNING [cache] Cache miss ratio 82%",
    ]
    records = list(parse_lines(lines))

    fp0, sig0 = compute_fingerprint(records[0])
    fp1, sig1 = compute_fingerprint(records[1])
    fp3, _ = compute_fingerprint(records[3])
    assert fp0 == fp1
    assert sig0 == sig1
    assert fp0 != fp3

    clusters = cluster_records(records)
    assert len(clusters) == 3

    assert clusters[0].count == 3
    assert clusters[0].exception_type == "KeyError"
    assert clusters[0].loggers == ("api", "worker")
    assert clusters[0].first_seen is not None
    assert clusters[0].last_seen is not None
    assert clusters[0].first_seen < clusters[0].last_seen

    assert clusters[1].count == 2
    assert clusters[1].level is LogLevel.CRITICAL
    assert clusters[1].exception_type == "TimeoutError"

    # min_count & top limits
    filtered_clusters = cluster_records(records, min_count=2, top=1)
    assert len(filtered_clusters) == 1
    assert filtered_clusters[0].count == 3


def test_extract_exception_type_from_stack() -> None:
    lines = [
        "2026-12-14 10:00:00 ERROR [jobs] Unhandled job failure",
        "Traceback (most recent call last):",
        '  File "jobs.py", line 10, in run',
        "    raise ConnectionRefusedError('redis down')",
        "ConnectionRefusedError: redis down",
    ]
    rec = next(iter(parse_lines(lines)))
    assert extract_exception_type(rec) == "ConnectionRefusedError"
    fp, sig = compute_fingerprint(rec)
    assert len(fp) == 12
    assert "ConnectionRefusedError" in sig
