"""把 pytest 的 JUnit XML 汇总成用例级计数。"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path


def _int(value: str | None) -> int:
    try:
        return int(value or 0)
    except ValueError:
        return 0


def parse_junit(path: Path) -> dict[str, int]:
    """返回 total / passed / failed / skipped；文件缺失或坏 XML 返回空字典。"""
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return {}

    suites = root.findall("testsuite") if root.tag == "testsuites" else [root]
    total = failures = errors = skipped = 0
    for suite in suites:
        total += _int(suite.get("tests"))
        failures += _int(suite.get("failures"))
        errors += _int(suite.get("errors"))
        skipped += _int(suite.get("skipped"))

    if total == 0:
        cases = list(root.iter("testcase"))
        if not cases:
            return {}
        total = len(cases)
        failures = sum(1 for case in cases if case.find("failure") is not None)
        errors = sum(1 for case in cases if case.find("error") is not None)
        skipped = sum(1 for case in cases if case.find("skipped") is not None)

    failed = failures + errors
    passed = max(0, total - failed - skipped)
    return {"total": total, "passed": passed, "failed": failed, "skipped": skipped}
