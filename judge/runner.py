#!/usr/bin/env python3
"""
runner.py - generic sandbox execution and resource monitoring layer.

Knows nothing about any concrete problem. It starts a process, feeds it stdin,
enforces time and memory limits, delegates output checking to a validator
supplied by the caller and builds a standardized JSON-ready report.

Platform behavior:
  Linux       : process tree is discovered via /proc; peak RSS is summed from VmHWM.
  Windows     : process tree is killed via "taskkill /T /F"; memory is not sampled,
                so MLE is never reported.
  Other POSIX : process group is killed via SIGKILL; memory is not sampled.

Standard library only.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

DEFAULT_TIME_LIMIT_S = 2.0
DEFAULT_MEMORY_LIMIT_MB = 256.0
ERROR_PREVIEW_CHARS = 300
SAMPLE_INTERVAL_S = 0.01
DRAIN_TIMEOUT_S = 1.0

IS_POSIX = os.name == "posix"
IS_LINUX = sys.platform.startswith("linux")


@dataclass(frozen=True)
class TestCase:
    """One test case. `data` goes to the formatter, `expected` goes to the validator.
    `info` is an optional hint (e.g. "N=50") that is added to error messages."""
    name: str
    data: Any
    expected: Any
    info: str = ""


@dataclass
class RunResult:
    status: str  # "OK" | "TLE" | "MLE" | "RE"
    stdout: str = ""
    stderr: str = ""
    returncode: Optional[int] = None
    elapsed_ms: float = 0.0
    peak_mb: float = 0.0
    detail: str = ""


def preview(text: str, limit: int = ERROR_PREVIEW_CHARS) -> str:
    """Shorten arbitrary text so that error messages never contain huge payloads."""
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[:limit] + "...(truncated)"


# ---------------------------------------------------------------------------
# Process tree management
# ---------------------------------------------------------------------------

def _linux_children_map() -> dict[int, list[int]]:
    """Build a ppid -> [child pids] map by scanning /proc/<pid>/stat."""
    children: dict[int, list[int]] = {}
    try:
        entries = os.listdir("/proc")
    except OSError:
        return children

    for entry in entries:
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/stat", "r", encoding="utf-8", errors="replace") as fh:
                stat = fh.read()
        except OSError:
            continue
        # Format: "pid (comm) state ppid ..." - comm may contain spaces/parentheses,
        # so parse everything after the LAST ')'.
        rpar = stat.rfind(")")
        fields = stat[rpar + 2:].split()
        if len(fields) < 2:
            continue
        try:
            ppid = int(fields[1])
        except ValueError:
            continue
        children.setdefault(ppid, []).append(int(entry))
    return children


def process_tree_pids(root_pid: int) -> list[int]:
    """Return root_pid and all of its descendants (Linux only; otherwise just root)."""
    if not IS_LINUX:
        return [root_pid]

    children = _linux_children_map()
    result: list[int] = []
    seen: set[int] = set()
    stack = [root_pid]
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        result.append(pid)
        stack.extend(children.get(pid, []))
    return result


def kill_process_tree(root_pid: int) -> None:
    """Forcefully kill the process and all its descendants."""
    if IS_POSIX:
        # Collect descendants first, while the parent links are still intact.
        pids = process_tree_pids(root_pid)
        for pid in reversed(pids):
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        # The child was started with start_new_session=True, so its pgid == root_pid.
        try:
            os.killpg(root_pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    else:
        subprocess.run(
            ["taskkill", "/PID", str(root_pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )


def _kill_leftover_group(pgid: int) -> None:
    """Kill orphaned grandchildren that outlived the direct child (POSIX only)."""
    if IS_POSIX:
        try:
            os.killpg(pgid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


# ---------------------------------------------------------------------------
# Memory measurement
# ---------------------------------------------------------------------------

def _read_vmhwm_kb(pid: int) -> int:
    """Read peak RSS (VmHWM, kB) of a process from /proc/<pid>/status."""
    try:
        with open(f"/proc/{pid}/status", "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if line.startswith("VmHWM:"):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return 0


def sample_tree_rss_mb(root_pid: int) -> float:
    """Sum of current peak RSS over the process tree, in MB (Linux only)."""
    if not IS_LINUX:
        return 0.0
    total_kb = sum(_read_vmhwm_kb(pid) for pid in process_tree_pids(root_pid))
    return total_kb / 1024.0


# ---------------------------------------------------------------------------
# Solution runner
# ---------------------------------------------------------------------------

def _drain(proc: subprocess.Popen) -> tuple[bytes, bytes]:
    """Collect output of an already killed process without hanging."""
    try:
        return proc.communicate(timeout=DRAIN_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            return proc.communicate(timeout=DRAIN_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            return (b"", b"")


def run_solution(
    argv: list[str],
    stdin_text: str,
    time_limit_s: float = DEFAULT_TIME_LIMIT_S,
    memory_limit_mb: float = DEFAULT_MEMORY_LIMIT_MB,
) -> RunResult:
    popen_kwargs: dict = {}
    if IS_POSIX:
        popen_kwargs["start_new_session"] = True

    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            **popen_kwargs,
        )
    except FileNotFoundError:
        return RunResult("RE", detail=f"command not found: {argv[0]!r}")
    except OSError as exc:
        return RunResult("RE", detail=f"failed to start process: {exc}")

    stop_event = threading.Event()
    monitor_state = {"mle": False, "peak_mb": 0.0}

    def monitor() -> None:
        while not stop_event.is_set():
            rss_mb = sample_tree_rss_mb(proc.pid)
            if rss_mb > monitor_state["peak_mb"]:
                monitor_state["peak_mb"] = rss_mb
            if rss_mb > memory_limit_mb:
                monitor_state["mle"] = True
                kill_process_tree(proc.pid)
                break
            stop_event.wait(SAMPLE_INTERVAL_S)

    monitor_thread = threading.Thread(target=monitor, daemon=True)
    payload = stdin_text.encode("utf-8")
    timed_out = False
    start = time.perf_counter()
    monitor_thread.start()
    try:
        try:
            out_b, err_b = proc.communicate(input=payload, timeout=time_limit_s)
            elapsed_ms = (time.perf_counter() - start) * 1000.0
        except subprocess.TimeoutExpired:
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            timed_out = True
            kill_process_tree(proc.pid)
            out_b, err_b = _drain(proc)
    finally:
        stop_event.set()
        monitor_thread.join()
        if proc.poll() is None:
            kill_process_tree(proc.pid)
            _drain(proc)
        _kill_leftover_group(proc.pid)

    stdout = out_b.decode("utf-8", errors="replace")
    stderr = err_b.decode("utf-8", errors="replace")
    peak_mb = monitor_state["peak_mb"]

    if monitor_state["mle"]:
        return RunResult("MLE", stdout, stderr, proc.returncode, elapsed_ms, peak_mb,
                         detail=f"peak memory exceeded {memory_limit_mb} MB")
    if timed_out:
        return RunResult("TLE", stdout, stderr, proc.returncode, elapsed_ms, peak_mb,
                         detail=f"exceeded {time_limit_s} s limit")
    if proc.returncode != 0:
        return RunResult("RE", stdout, stderr, proc.returncode, elapsed_ms, peak_mb,
                         detail=f"exit code {proc.returncode}, stderr: {preview(stderr)!r}")
    return RunResult("OK", stdout, stderr, proc.returncode, elapsed_ms, peak_mb)


# ---------------------------------------------------------------------------
# Evaluation and suite
# ---------------------------------------------------------------------------

def evaluate(
    result: RunResult,
    validator: Callable[[str, Any], Optional[str]],
    expected: Any,
) -> Optional[str]:
    """Return an error string (prefixed with verdict) or None on success."""
    if result.status == "TLE":
        return f"TLE: {result.detail} (took {result.elapsed_ms:.1f} ms)"
    if result.status == "MLE":
        return f"MLE: {result.detail} (peak {result.peak_mb:.1f} MB)"
    if result.status == "RE":
        return f"RE: {result.detail}"
    mismatch = validator(result.stdout, expected)
    if mismatch is not None:
        return f"WA: {mismatch}"
    return None


def build_report(
    test_name: str,
    total_tests: int,
    passed: int,
    timings: list[float],
    peaks: list[float],
    error: Optional[str],
    language: Optional[str] = None,
) -> dict:
    status = "PASS" if error is None and passed == total_tests else "FAIL"
    avg_ms = sum(timings) / len(timings) if timings else 0.0
    return {
        "test_name": test_name,
        "status": status,
        "passed_tests": passed,
        "total_tests": total_tests,
        "avg_time_ms": round(avg_ms, 3),
        "max_time_ms": round(max(timings), 3) if timings else 0.0,
        "peak_memory_mb": round(max(peaks), 3) if peaks else 0.0,
        "error": error,
        "language": language,
    }


def run_test_suite(
    argv: list[str],
    cases: list[TestCase],
    formatter: Callable[[Any], str],
    validator: Callable[[str, Any], Optional[str]],
    test_name: str,
    time_limit_s: float,
    memory_limit_mb: float,
    language: Optional[str] = None,
    executor: Optional[Callable[..., RunResult]] = None,
) -> dict:
    """Run every case against the solution; stop at the first failure and build the report."""
    timings: list[float] = []
    peaks: list[float] = []
    passed = 0
    error: Optional[str] = None

    for case in cases:
        result = (executor or run_solution)(argv, formatter(case.data), time_limit_s, memory_limit_mb)
        timings.append(result.elapsed_ms)
        peaks.append(result.peak_mb)

        failure = evaluate(result, validator, case.expected)
        if failure is not None:
            location = f" ({case.info})" if case.info else ""
            error = f"test '{case.name}'{location} failed - {failure}"
            break
        passed += 1

    return build_report(test_name, len(cases), passed, timings, peaks, error, language)
