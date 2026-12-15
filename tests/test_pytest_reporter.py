import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from qa_python_lab.pytest_reporter import QaReporter
from qa_python_lab.qa_report import QaTestResult, build_summary, render_markdown


def _run_reporter(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "qa_python_lab.pytest_reporter", *args],
        cwd=root,
        env=os.environ | {
            "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        },
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_collection_error_blocks_saved_reports_even_when_collected_tests_pass(
    tmp_path: Path,
) -> None:
    (tmp_path / "test_valid.py").write_text("def test_ok():\n    pass\n", encoding="utf-8")
    (tmp_path / "test_broken.py").write_text(
        'raise RuntimeError("cannot collect tests")\n', encoding="utf-8"
    )

    completed = _run_reporter(tmp_path, "--continue-on-collection-errors")

    assert completed.returncode == 1, completed.stdout + completed.stderr
    output = tmp_path / "qa-report"
    summary = json.loads((output / "qa-summary.json").read_text(encoding="utf-8"))
    assert summary["total"] == summary["executed"] == summary["passed"] == 1
    assert summary["failed"] == summary["interrupted"] == 0
    assert summary["pass_rate"] == 100.0
    assert summary["quality_gate"] == {
        "status": "blocked",
        "reasons": ["pytest exited with code 1"],
    }
    markdown = (output / "qa-summary.md").read_text(encoding="utf-8")
    assert "**passed** `test_valid.py::test_ok`" in markdown
    assert "Quality gate: **blocked**" in markdown
    assert "pytest exited with code 1" in markdown


def test_all_skipped_run_blocks_saved_reports_even_with_successful_exit(tmp_path: Path) -> None:
    (tmp_path / "test_unavailable.py").write_text(
        """import pytest

@pytest.fixture
def unavailable():
    pytest.skip("data unavailable")

def test_requires_data(unavailable):
    pytest.fail("the test body should not run")
""",
        encoding="utf-8",
    )

    completed = _run_reporter(tmp_path)

    assert completed.returncode == 0, completed.stdout + completed.stderr
    output = tmp_path / "qa-report"
    summary = json.loads((output / "qa-summary.json").read_text(encoding="utf-8"))
    assert summary["total"] == summary["skipped"] == 1
    assert summary["executed"] == 0
    assert summary["quality_gate"] == {"status": "blocked", "reasons": ["No tests executed"]}
    markdown = (output / "qa-summary.md").read_text(encoding="utf-8")
    assert "Quality gate: **blocked**" in markdown
    assert "No tests executed" in markdown
    assert "**skipped** `test_unavailable.py::test_requires_data`" in markdown


def test_expected_failures_and_strict_unexpected_passes_are_reported(tmp_path: Path) -> None:
    (tmp_path / "test_outcomes.py").write_text(
        """import pytest

def test_pass():
    pass

@pytest.mark.skip(reason="unavailable fixture")
def test_skip():
    pass

@pytest.mark.xfail(reason="known defect", strict=True)
def test_expected_failure():
    assert False

@pytest.mark.xfail(reason="fixed defect", strict=True)
def test_unexpected_pass():
    pass
""",
        encoding="utf-8",
    )

    completed = _run_reporter(tmp_path)

    assert completed.returncode == 1, completed.stdout + completed.stderr
    output = tmp_path / "qa-report"
    summary = json.loads((output / "qa-summary.json").read_text(encoding="utf-8"))
    assert summary["executed"] == 2
    assert summary["passed"] == summary["failed"] == 1
    assert summary["skipped"] == 2
    assert summary["pass_rate"] == 50.0
    assert summary["quality_gate"] == {"status": "blocked", "reasons": ["1 failed test(s)"]}
    results = {test["nodeid"]: test for test in summary["tests"]}
    assert results["test_outcomes.py::test_skip"]["status"] == "skipped"
    assert results["test_outcomes.py::test_expected_failure"]["status"] == "skipped"
    unexpected = results["test_outcomes.py::test_unexpected_pass"]
    assert unexpected["status"] == "failed"
    assert "fixed defect" in unexpected["error"]
    markdown = (output / "qa-summary.md").read_text(encoding="utf-8")
    assert "Quality gate: **blocked**" in markdown
    assert "fixed defect" in markdown


@pytest.mark.parametrize("context", ["", "Traceback context\n" * 100], ids=["short", "long"])
def test_failure_excerpt_preserves_final_error(tmp_path: Path, context: str) -> None:
    reporter = QaReporter(tmp_path)
    message = "AssertionError: expected status 200, got 500"
    report = pytest.TestReport(
        nodeid="test_response",
        location=("test_response.py", 0, "test_response"),
        keywords={},
        outcome="failed",
        longrepr=context + message,
        when="call",
    )

    reporter.pytest_runtest_logreport(report)

    excerpt = reporter.errors[report.nodeid]
    assert len(excerpt) <= 1000
    assert excerpt.endswith(message)
    if not context:
        assert excerpt == message
    summary = build_summary([
        QaTestResult(report.nodeid, "failed", 0, error=excerpt),
    ], exit_code=1)
    assert f"Failure: {message}" in render_markdown(summary)


@pytest.mark.parametrize(
    "phase",
    [
        "setup", "call", "teardown", "skip_teardown", "call_skip_teardown",
        "call_teardown", "setup_teardown",
    ],
)
def test_real_pytest_failure_blocks_saved_reports(tmp_path: Path, phase: str) -> None:
    (tmp_path / "test_scenario.py").write_text(
        f"""import pytest

phase = {phase!r}

@pytest.fixture
def resource(request):
    if phase == "setup_teardown":
        def cleanup():
            raise RuntimeError("teardown failure")
        request.addfinalizer(cleanup)
    if phase in ("setup", "setup_teardown"):
        raise RuntimeError("setup failure")
    yield
    if phase == "call_skip_teardown":
        pytest.skip("cleanup unavailable")
    if phase in ("teardown", "skip_teardown", "call_teardown"):
        raise RuntimeError("teardown failure")

def test_case(resource):
    if phase == "skip_teardown":
        pytest.skip("test data unavailable")
    if phase in ("call", "call_skip_teardown", "call_teardown"):
        raise AssertionError("call failure")
""",
        encoding="utf-8",
    )
    completed = _run_reporter(tmp_path)

    assert completed.returncode == 1, completed.stdout + completed.stderr
    output = tmp_path / "qa-report"
    summary = json.loads((output / "qa-summary.json").read_text(encoding="utf-8"))
    assert summary["total"] == summary["executed"] == summary["failed"] == 1
    assert summary["passed"] == summary["skipped"] == summary["interrupted"] == 0
    assert summary["pass_rate"] == 0.0
    assert summary["quality_gate"] == {"status": "blocked", "reasons": ["1 failed test(s)"]}
    assert len(summary["tests"]) == 1
    result = summary["tests"][0]
    assert result["nodeid"] == "test_scenario.py::test_case"
    assert result["status"] == "failed"
    expected_phase = {
        "skip_teardown": "teardown",
        "call_skip_teardown": "call",
        "call_teardown": "call",
        "setup_teardown": "setup",
    }.get(phase, phase)
    if phase in ("call_teardown", "setup_teardown"):
        assert "ERROR at teardown" in completed.stdout
    if phase == "setup_teardown":
        assert "ERROR at setup" in completed.stdout
    expected_error = f"{expected_phase} failure"
    assert expected_error in result["error"]
    markdown = (output / "qa-summary.md").read_text(encoding="utf-8")
    assert "Quality gate: **blocked**" in markdown
    assert expected_error in markdown


def test_selected_test_reports_inherited_markers_once(tmp_path: Path) -> None:
    (tmp_path / "pytest.ini").write_text(
        "[pytest]\nmarkers =\n    api: API checks\n    smoke: critical checks\n"
        "    slow: longer checks\n",
        encoding="utf-8",
    )
    (tmp_path / "test_markers.py").write_text(
        """import pytest

pytestmark = pytest.mark.api

@pytest.mark.api
class TestUsers:
    @pytest.mark.api
    @pytest.mark.smoke
    @pytest.mark.slow
    def test_selected(self):
        pass

def test_deselected():
    raise AssertionError("must not run")
""",
        encoding="utf-8",
    )

    completed = _run_reporter(tmp_path, "-m", "smoke", "--strict-markers")

    assert completed.returncode == 0, completed.stdout + completed.stderr
    output = tmp_path / "qa-report"
    summary = json.loads((output / "qa-summary.json").read_text(encoding="utf-8"))
    assert summary["total"] == summary["executed"] == summary["passed"] == 1
    assert summary["quality_gate"] == {"status": "ready", "reasons": []}
    assert summary["tag_counts"] == {"api": 1, "smoke": 1}
    assert len(summary["tests"]) == 1
    assert summary["tests"][0]["nodeid"] == "test_markers.py::TestUsers::test_selected"
    assert summary["tests"][0]["tags"] == ["api", "smoke"]
    markdown = (output / "qa-summary.md").read_text(encoding="utf-8")
    assert "tags: api, smoke)" in markdown
    assert "test_deselected" not in markdown


def test_fail_fast_keeps_unrun_selected_tests_in_saved_reports(tmp_path: Path) -> None:
    (tmp_path / "test_fail_fast.py").write_text(
        """from pathlib import Path

def test_first_failure():
    raise AssertionError("stop this run")

def test_remaining():
    Path("unexpected-execution.txt").write_text("ran", encoding="utf-8")
""",
        encoding="utf-8",
    )

    completed = _run_reporter(tmp_path, "-x")

    assert completed.returncode == 1, completed.stdout + completed.stderr
    assert not (tmp_path / "unexpected-execution.txt").exists()
    output = tmp_path / "qa-report"
    summary = json.loads((output / "qa-summary.json").read_text(encoding="utf-8"))
    assert summary["total"] == 2
    assert summary["failed"] == summary["interrupted"] == 1
    assert summary["passed"] == summary["skipped"] == 0
    assert summary["quality_gate"] == {
        "status": "blocked",
        "reasons": ["1 failed test(s)", "1 interrupted test(s)"],
    }
    results = {result["nodeid"]: result for result in summary["tests"]}
    failed = results["test_fail_fast.py::test_first_failure"]
    assert failed["status"] == "failed"
    assert "stop this run" in failed["error"]
    remaining = results["test_fail_fast.py::test_remaining"]
    assert remaining["status"] == "interrupted"
    assert remaining["duration_ms"] == 0
    assert remaining["error"] is None
    markdown = (output / "qa-summary.md").read_text(encoding="utf-8")
    assert "Quality gate: **blocked**" in markdown
    assert "Interrupted: 1" in markdown
    assert "1 interrupted test(s)" in markdown
    assert "**failed** `test_fail_fast.py::test_first_failure`" in markdown
    assert "**interrupted** `test_fail_fast.py::test_remaining`" in markdown


@pytest.mark.parametrize("deselect", [False, True], ids=["empty-directory", "deselected"])
def test_no_selected_tests_replaces_stale_success_report(tmp_path: Path, deselect: bool) -> None:
    output = tmp_path / "qa-report"
    output.mkdir()
    for name in ("qa-summary.json", "qa-summary.md"):
        (output / name).write_text("stale successful run", encoding="utf-8")
    if deselect:
        (tmp_path / "test_available.py").write_text(
            "def test_ok():\n    pass\n", encoding="utf-8"
        )

    completed = _run_reporter(tmp_path, "-k", "no_matching_test")

    assert completed.returncode == 5, completed.stdout + completed.stderr
    summary = json.loads((output / "qa-summary.json").read_text(encoding="utf-8"))
    assert summary["total"] == summary["executed"] == 0
    assert summary["tests"] == []
    assert summary["quality_gate"] == {
        "status": "blocked",
        "reasons": ["No tests executed", "pytest exited with code 5"],
    }
    markdown = (output / "qa-summary.md").read_text(encoding="utf-8")
    assert "Quality gate: **blocked**" in markdown
    assert "No tests executed" in markdown
    assert "pytest exited with code 5" in markdown
    assert "stale successful run" not in markdown


def test_successful_rerun_removes_previous_failure_from_saved_reports(tmp_path: Path) -> None:
    (tmp_path / "test_rerun.py").write_text(
        'def test_old_failure():\n    raise AssertionError("previous run failed")\n'
        'def test_new_success():\n    pass\n',
        encoding="utf-8",
    )
    output = tmp_path / "qa-report"
    failed = _run_reporter(tmp_path, "-k", "old_failure")
    assert failed.returncode == 1, failed.stdout + failed.stderr
    before = json.loads((output / "qa-summary.json").read_text(encoding="utf-8"))
    assert before["failed"] == 1
    assert before["quality_gate"]["status"] == "blocked"
    assert "previous run failed" in (output / "qa-summary.md").read_text(encoding="utf-8")

    passed = _run_reporter(tmp_path, "-k", "new_success")

    assert passed.returncode == 0, passed.stdout + passed.stderr
    summary = json.loads((output / "qa-summary.json").read_text(encoding="utf-8"))
    assert summary["total"] == summary["executed"] == summary["passed"] == 1
    assert summary["failed"] == summary["interrupted"] == 0
    assert summary["quality_gate"] == {"status": "ready", "reasons": []}
    assert len(summary["tests"]) == 1
    assert summary["tests"][0]["nodeid"] == "test_rerun.py::test_new_success"
    assert summary["tests"][0]["error"] is None
    markdown = (output / "qa-summary.md").read_text(encoding="utf-8")
    assert "Quality gate: **ready**" in markdown
    assert "test_new_success" in markdown
    assert "test_old_failure" not in markdown
    assert "previous run failed" not in markdown


def test_non_ascii_failure_is_readable_in_saved_reports(tmp_path: Path) -> None:
    message = "Ошибка: заказ не найден"
    (tmp_path / "test_localized.py").write_text(
        f"def test_order():\n    raise AssertionError({message!r})\n", encoding="utf-8"
    )

    completed = _run_reporter(tmp_path)

    assert completed.returncode == 1, completed.stdout + completed.stderr
    output = tmp_path / "qa-report"
    raw_json = (output / "qa-summary.json").read_text(encoding="utf-8")
    summary = json.loads(raw_json)
    assert summary["failed"] == 1
    assert summary["quality_gate"]["status"] == "blocked"
    assert message in summary["tests"][0]["error"]
    assert message in raw_json
    markdown = (output / "qa-summary.md").read_text(encoding="utf-8")
    assert f"Failure: AssertionError: {message}" in markdown


def test_collection_abort_replaces_previous_success_report(tmp_path: Path) -> None:
    (tmp_path / "test_valid.py").write_text("def test_ok():\n    pass\n", encoding="utf-8")
    output = tmp_path / "qa-report"
    successful = _run_reporter(tmp_path)
    assert successful.returncode == 0, successful.stdout + successful.stderr
    before = json.loads((output / "qa-summary.json").read_text(encoding="utf-8"))
    assert before["quality_gate"] == {"status": "ready", "reasons": []}

    (tmp_path / "test_broken.py").write_text("def test_broken(:\n    pass\n", encoding="utf-8")

    completed = _run_reporter(tmp_path)

    assert completed.returncode == 2, completed.stdout + completed.stderr
    summary = json.loads((output / "qa-summary.json").read_text(encoding="utf-8"))
    assert summary["total"] == summary["interrupted"] == 1
    assert summary["passed"] == summary["failed"] == summary["skipped"] == 0
    assert summary["pass_rate"] == 0.0
    assert summary["quality_gate"] == {
        "status": "blocked", "reasons": ["1 interrupted test(s)"],
    }
    assert len(summary["tests"]) == 1
    result = summary["tests"][0]
    assert result["nodeid"] == "test_valid.py::test_ok"
    assert result["status"] == "interrupted"
    assert result["duration_ms"] == 0
    assert result["error"] is None
    markdown = (output / "qa-summary.md").read_text(encoding="utf-8")
    assert "Quality gate: **blocked**" in markdown
    assert "Quality gate: **ready**" not in markdown
    assert "**interrupted** `test_valid.py::test_ok`" in markdown
    assert "1 interrupted test(s)" in markdown


def test_keyboard_interrupt_preserves_completed_and_unrun_results(tmp_path: Path) -> None:
    (tmp_path / "test_interrupt.py").write_text(
        "def test_completed():\n    pass\n"
        "def test_interrupt():\n    raise KeyboardInterrupt()\n"
        'def test_remaining():\n    raise AssertionError("must not run")\n',
        encoding="utf-8",
    )

    completed = _run_reporter(tmp_path)

    assert completed.returncode == 2, completed.stdout + completed.stderr
    output = tmp_path / "qa-report"
    summary = json.loads((output / "qa-summary.json").read_text(encoding="utf-8"))
    assert summary["total"] == 3
    assert summary["passed"] == 1
    assert summary["interrupted"] == 2
    assert summary["failed"] == summary["skipped"] == 0
    assert summary["pass_rate"] == 33.33
    assert summary["quality_gate"] == {
        "status": "blocked", "reasons": ["2 interrupted test(s)"],
    }
    results = {test["nodeid"]: test for test in summary["tests"]}
    assert results["test_interrupt.py::test_completed"]["status"] == "passed"
    assert results["test_interrupt.py::test_interrupt"]["status"] == "interrupted"
    remaining = results["test_interrupt.py::test_remaining"]
    assert remaining["status"] == "interrupted"
    assert remaining["duration_ms"] == 0
    assert remaining["error"] is None
    markdown = (output / "qa-summary.md").read_text(encoding="utf-8")
    assert "Quality gate: **blocked**" in markdown
    assert "2 interrupted test(s)" in markdown
    assert "**passed** `test_interrupt.py::test_completed`" in markdown
    assert "**interrupted** `test_interrupt.py::test_interrupt`" in markdown
    assert "**interrupted** `test_interrupt.py::test_remaining`" in markdown


@pytest.mark.parametrize("mode", ["--collect-only", "--setup-only"])
def test_debug_run_without_test_bodies_cannot_pass_quality_gate(tmp_path: Path, mode: str) -> None:
    (tmp_path / "test_probe.py").write_text(
        "from pathlib import Path\n"
        'def test_probe():\n    Path("body-ran.txt").write_text("ran", encoding="utf-8")\n',
        encoding="utf-8",
    )

    completed = _run_reporter(tmp_path, mode)

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert not (tmp_path / "body-ran.txt").exists()
    output = tmp_path / "qa-report"
    summary = json.loads((output / "qa-summary.json").read_text(encoding="utf-8"))
    assert summary["total"] == summary["interrupted"] == 1
    assert summary["passed"] == summary["failed"] == summary["skipped"] == 0
    assert summary["pass_rate"] == 0.0
    assert summary["quality_gate"] == {
        "status": "blocked", "reasons": ["1 interrupted test(s)"],
    }
    assert len(summary["tests"]) == 1
    assert summary["tests"][0]["nodeid"] == "test_probe.py::test_probe"
    assert summary["tests"][0]["status"] == "interrupted"
    markdown = (output / "qa-summary.md").read_text(encoding="utf-8")
    assert "Quality gate: **blocked**" in markdown
    assert "Quality gate: **ready**" not in markdown
    assert "**interrupted** `test_probe.py::test_probe`" in markdown


@pytest.mark.parametrize("unrun_selected", [True, False], ids=["unrun-test", "all-passed"])
def test_internal_error_preserves_completed_results_and_blocks_reports(
    tmp_path: Path, unrun_selected: bool,
) -> None:
    (tmp_path / "conftest.py").write_text(
        "import pytest\n"
        "@pytest.hookimpl(hookwrapper=True)\n"
        "def pytest_runtest_protocol(item, nextitem):\n"
        "    yield\n"
        '    raise RuntimeError("runner plugin failed")\n',
        encoding="utf-8",
    )
    (tmp_path / "test_internal.py").write_text(
        "from pathlib import Path\n"
        "def test_completed():\n    pass\n"
        'def test_remaining():\n    Path("remaining-ran.txt").write_text("ran")\n',
        encoding="utf-8",
    )

    completed = _run_reporter(tmp_path, *([] if unrun_selected else ["-k", "completed"]))

    assert completed.returncode == 3, completed.stdout + completed.stderr
    assert "runner plugin failed" in completed.stdout
    assert not (tmp_path / "remaining-ran.txt").exists()
    output = tmp_path / "qa-report"
    summary = json.loads((output / "qa-summary.json").read_text(encoding="utf-8"))
    assert summary["total"] == summary["executed"] == 1 + int(unrun_selected)
    assert summary["passed"] == 1
    assert summary["interrupted"] == int(unrun_selected)
    assert summary["failed"] == summary["skipped"] == 0
    assert summary["pass_rate"] == (50.0 if unrun_selected else 100.0)
    reason = "1 interrupted test(s)" if unrun_selected else "pytest exited with code 3"
    assert summary["quality_gate"] == {
        "status": "blocked", "reasons": [reason],
    }
    results = {test["nodeid"]: test for test in summary["tests"]}
    assert results["test_internal.py::test_completed"]["status"] == "passed"
    if unrun_selected:
        remaining = results["test_internal.py::test_remaining"]
        assert remaining["status"] == "interrupted"
        assert remaining["duration_ms"] == 0
        assert remaining["error"] is None
    else:
        assert list(results) == ["test_internal.py::test_completed"]
    markdown = (output / "qa-summary.md").read_text(encoding="utf-8")
    assert "Quality gate: **blocked**" in markdown
    assert "**passed** `test_internal.py::test_completed`" in markdown
    assert reason in markdown
    if unrun_selected:
        assert "**interrupted** `test_internal.py::test_remaining`" in markdown
    else:
        assert "test_remaining" not in markdown
        assert "Quality gate: **ready**" not in markdown
