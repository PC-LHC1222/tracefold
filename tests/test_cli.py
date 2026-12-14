"""End-to-end CLI tests for tracefold."""

from __future__ import annotations

import gzip
import io
import json
import subprocess
import sys
from pathlib import Path

from tracefold import __version__
from tracefold.cli import EXIT_NO_MATCH_OR_ERROR, EXIT_OK, EXIT_USAGE_OR_IO, main

MIXED_LOG = """\
2026-12-14 09:00:00 INFO [gateway] Request id=101 ok
{"ts":"2026-12-14T09:15:00Z","level":"WARN","msg":"Slow upstream 10.0.0.1","service":"gateway","env":"prod"}
2026-12-14 09:30:00 ERROR [orders] Unhandled exception
Traceback (most recent call last):
  File "orders.py", line 55, in create_order
    raise KeyError('item_12345')
KeyError: 'item_12345'
2026-12-14 09:40:00 ERROR [orders] Unhandled exception
Traceback (most recent call last):
  File "orders.py", line 55, in create_order
    raise KeyError('item_99999')
KeyError: 'item_99999'
time=2026-12-14T10:00:00Z level=info service=gateway msg="Shutdown complete"
"""


def _run_cli(argv: list[str], *, stdin_text: str = "") -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    code = main(argv, stdin=io.StringIO(stdin_text), stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


def test_cli_summary_json_markdown_and_fail_on_error(tmp_path: Path) -> None:
    log_path = tmp_path / "app.log"
    log_path.write_text(MIXED_LOG, encoding="utf-8")

    code, out, err = _run_cli(["summary", str(log_path), "--format", "json"])
    assert code == EXIT_OK
    assert err == ""
    data = json.loads(out)
    assert data["total_clusters"] == 2
    assert data["clusters"][0]["count"] == 2
    assert data["clusters"][0]["exception_type"] == "KeyError"

    # --fail-on-error returns exit code 1 when errors are present
    code_fail, _, _ = _run_cli(
        ["summary", str(log_path), "--format", "markdown", "--fail-on-error"]
    )
    assert code_fail == EXIT_NO_MATCH_OR_ERROR

    # With --level =WARNING, no ERROR clusters -> exit 0 even with --fail-on-error
    code_ok, md_out, _ = _run_cli(
        ["summary", str(log_path), "--level", "=WARNING", "--format", "markdown", "--fail-on-error"]
    )
    assert code_ok == EXIT_OK
    assert "Slow upstream" in md_out


def test_cli_filter_multiline_context_fields_and_stdin() -> None:
    code, out, err = _run_cli(
        [
            "filter",
            "-",
            "--level",
            "ERROR",
            "--before",
            "1",
            "--format",
            "raw",
        ],
        stdin_text=MIXED_LOG,
    )
    assert code == EXIT_OK
    assert err == ""
    assert "Slow upstream" in out
    assert "KeyError: 'item_12345'" in out
    assert "KeyError: 'item_99999'" in out

    # Structured field filter + json output
    code_f, out_f, _ = _run_cli(
        ["filter", "-", "--field", "env=prod", "--format", "json"],
        stdin_text=MIXED_LOG,
    )
    assert code_f == EXIT_OK
    parsed = json.loads(out_f)
    assert len(parsed) == 1
    assert parsed[0]["logger"] == "gateway"

    # No matches -> exit code 1
    code_none, _, _ = _run_cli(
        ["filter", "-", "--match", "DOES_NOT_EXIST"],
        stdin_text=MIXED_LOG,
    )
    assert code_none == EXIT_NO_MATCH_OR_ERROR

    # --fail-on-error on matched error -> exit code 1
    code_err, _, _ = _run_cli(
        ["filter", "-", "--level", "ERROR", "--fail-on-error", "--no-color"],
        stdin_text=MIXED_LOG,
    )
    assert code_err == EXIT_NO_MATCH_OR_ERROR


def test_cli_stats_and_tail_and_gz(tmp_path: Path) -> None:
    gz_path = tmp_path / "app.log.gz"
    with gzip.open(gz_path, "wt", encoding="utf-8") as handle:
        handle.write(MIXED_LOG)

    code, out, err = _run_cli(["stats", str(gz_path), "--format", "json"])
    assert code == EXIT_OK
    assert err == ""
    stats = json.loads(out)
    assert stats["total_records"] == 5
    assert stats["error_count"] == 2
    assert stats["warning_count"] == 1

    code_fail, _, _ = _run_cli(["stats", str(gz_path), "--fail-on-error", "--no-color"])
    assert code_fail == EXIT_NO_MATCH_OR_ERROR

    log_path = tmp_path / "app.log"
    log_path.write_text(MIXED_LOG, encoding="utf-8")
    code_t, out_t, _ = _run_cli(
        ["tail", str(log_path), "-n", "2", "--format", "json", "--no-color"]
    )
    assert code_t == EXIT_OK
    lines = [json.loads(line) for line in out_t.strip().splitlines()]
    assert len(lines) == 2
    assert lines[-1]["message"] == "Shutdown complete"


def test_cli_error_exit_codes(tmp_path: Path) -> None:
    code, _, err = _run_cli(["summary", str(tmp_path / "nope.log")])
    assert code == EXIT_USAGE_OR_IO
    assert "not found" in err

    code_re, _, err_re = _run_cli(["filter", "-", "--match", "(invalid"], stdin_text=MIXED_LOG)
    assert code_re == EXIT_USAGE_OR_IO
    assert "Invalid regex" in err_re

    code_lvl, _, err_lvl = _run_cli(["summary", "-", "--level", "NOPE"], stdin_text=MIXED_LOG)
    assert code_lvl == EXIT_USAGE_OR_IO
    assert "Invalid log level" in err_lvl

    code_fld, _, err_fld = _run_cli(["filter", "-", "--field", "bad"], stdin_text=MIXED_LOG)
    assert code_fld == EXIT_USAGE_OR_IO
    assert "key=value" in err_fld


def test_cli_subprocess_module_and_version() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "tracefold", "--version"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert __version__ in proc.stdout
