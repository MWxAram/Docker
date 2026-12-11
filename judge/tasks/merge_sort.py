#!/usr/bin/env python3
"""
tasks/merge_sort.py - task-specific test suite and CLI entrypoint for merge sort.

I/O protocol of the solution under test:
  stdin : line 1 -> N ; line 2 -> N space-separated integers (empty line when N == 0)
  stdout: one line  -> N integers sorted in non-decreasing order

Usage (from the merge_sort_tester folder):
  python tasks/merge_sort.py --cmd "python3 solution.py"
  python tasks/merge_sort.py --cmd "./solution_cpp"
  python tasks/merge_sort.py --solution path/to/solution.cpp
    (--solution: language is detected by lang_detector.py, compiled languages are
     built into a temporary directory; a build failure yields FAIL with "CE: ...")

Final stdout output is a single-line JSON object.
Exit code: 0 on PASS, 1 on FAIL.
"""

from __future__ import annotations

import argparse
import json
import random
import shlex
import sys
import tempfile
from pathlib import Path
from typing import Optional

# Make the parent folder (with lang_detector.py and runner.py) importable when this
# file is executed directly as tasks/merge_sort.py.
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from lang_detector import (  # noqa: E402
    CompileError,
    LangDetectError,
    build_solution,
    detect_language,
)
from runner import (  # noqa: E402
    TestCase,
    build_report,
    preview,
    run_test_suite,
)

TEST_NAME = "merge_sort"
TOTAL_TESTS = 8
TIME_LIMIT_S = 2.0
MEMORY_LIMIT_MB = 256.0


def format_input(values: list[int]) -> str:
    return f"{len(values)}\n{' '.join(str(v) for v in values)}\n"


def validate_output(stdout: str, expected: list[int]) -> Optional[str]:
    """Return a short description of the mismatch, or None if the output is correct."""
    text = stdout.strip()
    if len(text.splitlines()) > 1:
        return "output must be a single line"

    tokens = text.split()
    got: list[int] = []
    for token in tokens:
        try:
            got.append(int(token))
        except ValueError:
            return f"non-integer token {preview(token, 30)!r} in output"

    if len(got) != len(expected):
        return f"expected {len(expected)} integers, got {len(got)}"

    for index, (g, e) in enumerate(zip(got, expected)):
        if g != e:
            return f"first mismatch at index {index}: expected {e}, got {g}"
    return None


def build_test_cases() -> list[TestCase]:
    random.seed(42)
    stress_values = [random.randint(-10**9, 10**9) for _ in range(100_000)]

    raw_cases = [
        ("empty", []),
        ("single", [42]),
        ("already_sorted", list(range(1, 21))),
        ("reverse_sorted", list(range(20, 0, -1))),
        ("all_equal", [7] * 50),
        ("negatives_and_duplicates", [-5, 0, 3, -5, 0, 0, 12, -1, 3, -10, 7, 7, 0, -5, 12, 3]),
        ("int32_extremes", [-2147483648, 2147483647, 0, -1, 1]),
        ("stress_100k", stress_values),
    ]
    cases = [
        TestCase(name=name, data=values, expected=sorted(values), info=f"N={len(values)}")
        for name, values in raw_cases
    ]
    if len(cases) != TOTAL_TESTS:
        raise RuntimeError(f"expected {TOTAL_TESTS} test cases, got {len(cases)}")
    return cases


def _invalid(message: str, language: Optional[str] = None) -> dict:
    return build_report(TEST_NAME, TOTAL_TESTS, 0, [], [], message, language)


def run_solution_file(solution: str) -> dict:
    """Detect the language of a source file, build it in a temp dir if needed, then test it."""
    try:
        detection = detect_language(solution)
    except LangDetectError as exc:
        return _invalid(f"invalid --solution: {exc}")

    with tempfile.TemporaryDirectory(prefix="merge_sort_build_") as workdir:
        try:
            run_argv = build_solution(detection, workdir)
        except CompileError as exc:
            return _invalid(f"CE: {exc}", detection.language)
        return run_test_suite(
            run_argv,
            build_test_cases(),
            format_input,
            validate_output,
            TEST_NAME,
            TIME_LIMIT_S,
            MEMORY_LIMIT_MB,
            detection.language,
        )


def run_cmd(cmd: str) -> dict:
    """Run the suite against an arbitrary launch command (language is unknown)."""
    try:
        cmd_argv = shlex.split(cmd)
    except ValueError as exc:
        return _invalid(f"invalid --cmd: {exc}")
    if not cmd_argv:
        return _invalid("invalid --cmd: empty command")
    return run_test_suite(
        cmd_argv,
        build_test_cases(),
        format_input,
        validate_output,
        TEST_NAME,
        TIME_LIMIT_S,
        MEMORY_LIMIT_MB,
    )


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Unit test and benchmark for a merge sort solution over stdin/stdout."
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--cmd",
        help='Command that launches the solution, e.g. "python3 solution.py"',
    )
    source.add_argument(
        "--solution",
        metavar="PATH",
        help="Path to the solution source file; language is detected by lang_detector.py",
    )
    args = parser.parse_args(argv)

    if args.solution is not None:
        report = run_solution_file(args.solution)
    else:
        report = run_cmd(args.cmd)

    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
