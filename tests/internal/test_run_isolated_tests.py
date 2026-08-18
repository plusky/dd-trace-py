from pathlib import Path
import subprocess
from unittest import mock
import xml.etree.ElementTree as ET

import pytest

from scripts import run_isolated_tests


def test_strip_xdist_options_preserves_other_pytest_arguments(monkeypatch):
    monkeypatch.setenv("PYTEST_XDIST_AUTO_NUM_WORKERS", "4")

    args, workers = run_isolated_tests.strip_xdist_options(
        ["-v", "-n", "auto", "--dist=worksteal", "-k", "one or two", "tests/internal"]
    )

    assert args == ["-v", "-k", "one or two", "tests/internal"]
    assert workers == 4


def test_remove_collection_targets_keeps_options():
    args = ["-q", "tests/internal", "--ignore=tests/internal/test_slow.py"]

    assert run_isolated_tests.remove_collection_targets(args, ["tests/internal"]) == [
        "-q",
        "--ignore=tests/internal/test_slow.py",
    ]


def test_remove_collection_targets_rejects_unmatched_target():
    with pytest.raises(ValueError, match="missing.py"):
        run_isolated_tests.remove_collection_targets(["-q", "tests/internal"], ["missing.py"])


def test_merge_junit_combines_counts(tmp_path):
    first = tmp_path / "first.xml"
    second = tmp_path / "second.xml"
    output = tmp_path / "combined.xml"
    first.write_text(
        '<testsuites><testsuite name="first" tests="1" failures="0" errors="0" skipped="0" time="1.5"/></testsuites>'
    )
    second.write_text(
        '<testsuites><testsuite name="second" tests="2" failures="1" errors="0" skipped="1" time="2.0"/></testsuites>'
    )

    run_isolated_tests.merge_junit([first, Path("missing.xml"), second], output)

    root = ET.parse(output).getroot()
    assert root.attrib == {"tests": "3", "failures": "1", "errors": "0", "skipped": "1", "time": "3.5"}
    assert [suite.get("name") for suite in root] == ["first", "second"]


def test_matches_isolation_selection_uses_central_prefixes(monkeypatch):
    monkeypatch.setattr(
        run_isolated_tests,
        "_fresh_process_tests",
        lambda: ("tests/fresh.py::TestFresh",),
    )

    assert run_isolated_tests.matches_isolation_selection("tests/fresh.py::TestFresh::test_one", "fresh")
    assert run_isolated_tests.matches_isolation_selection("tests/normal.py::test_one", "not-fresh")
    assert not run_isolated_tests.matches_isolation_selection("tests/normal.py::test_one", "fresh")


def test_run_hybrid_combines_clean_exec_and_forked_tests(monkeypatch):
    isolated = mock.Mock(return_value=0)
    run = mock.Mock(return_value=subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(run_isolated_tests, "run_isolated", isolated)
    monkeypatch.setattr(run_isolated_tests.shutil, "which", lambda executable: "/test/bin/pytest")
    monkeypatch.setattr(run_isolated_tests.subprocess, "run", run)

    assert run_isolated_tests.run_hybrid(["-q", "tests/example.py"]) == 0
    isolated.assert_called_once_with(
        ["-q", "tests/example.py"],
        selection="fresh",
        allow_empty=True,
    )
    run.assert_called_once_with(
        [
            "/test/bin/pytest",
            "-q",
            "tests/example.py",
            "-p",
            "scripts.run_isolated_tests",
            "--dd-isolation-selection=not-fresh",
            "-p",
            "scripts.test_process_isolation",
            "--forked",
        ],
        cwd=run_isolated_tests.ROOT,
    )
