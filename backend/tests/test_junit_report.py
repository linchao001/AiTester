from pathlib import Path

from aitester.services.autotest_run import _with_junit
from aitester.services.junit_report import parse_junit


def test_parse_junit_aggregates_suites(tmp_path: Path):
    path = tmp_path / "junit.xml"
    path.write_text(
        """<?xml version="1.0" encoding="utf-8"?>
<testsuites>
  <testsuite tests="3" failures="1" errors="0" skipped="1"/>
  <testsuite tests="2" failures="0" errors="1" skipped="0"/>
</testsuites>
""",
        encoding="utf-8",
    )
    assert parse_junit(path) == {
        "total": 5, "passed": 2, "failed": 2, "skipped": 1,
    }


def test_parse_junit_counts_testcases_when_attributes_missing(tmp_path: Path):
    path = tmp_path / "junit.xml"
    path.write_text(
        """<testsuite>
  <testcase name="a"/>
  <testcase name="b"><failure/></testcase>
  <testcase name="c"><skipped/></testcase>
</testsuite>
""",
        encoding="utf-8",
    )
    assert parse_junit(path) == {
        "total": 3, "passed": 1, "failed": 1, "skipped": 1,
    }


def test_parse_junit_missing_or_invalid(tmp_path: Path):
    assert parse_junit(tmp_path / "missing.xml") == {}
    bad = tmp_path / "bad.xml"
    bad.write_text("<not xml", encoding="utf-8")
    assert parse_junit(bad) == {}


def test_with_junit_appends_for_pytest(tmp_path: Path):
    command, path = _with_junit(
        "pytest -q --ip 1.2.3.4", tmp_path, "tr_x"
    )
    assert command == 'pytest -q --ip 1.2.3.4 --junitxml="reports/junit-tr_x.xml"'
    assert path == tmp_path / "reports" / "junit-tr_x.xml"


def test_with_junit_respects_existing_flag(tmp_path: Path):
    command, path = _with_junit(
        "pytest --junitxml=out/result.xml", tmp_path, "tr_x"
    )
    assert command == "pytest --junitxml=out/result.xml"
    assert path == tmp_path / "out" / "result.xml"


def test_with_junit_does_not_touch_non_pytest(tmp_path: Path):
    command, path = _with_junit("echo hi", tmp_path, "tr_x")
    assert command == "echo hi"
    assert path is None
