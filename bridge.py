"""
Мост между Docker-песочницей (main.py) и системой проверки из judge/.

Логика проверки (тесты, валидатор, вердикты OK/TLE/MLE/RE/WA, формат отчёта) целиком берётся
из judge/runner.py и judge/tasks/*. Здесь заменён только способ запуска: вместо локального
subprocess каждая программа запускается в Docker-контейнере.
"""
import importlib
import pkgutil
import sys
from pathlib import Path

JUDGE_DIR = Path(__file__).resolve().parent / "judge"
if str(JUDGE_DIR) not in sys.path:
    sys.path.insert(0, str(JUDGE_DIR))

import tasks as _tasks_pkg                                  # noqa: E402  (judge/tasks)
from runner import RunResult, preview, run_test_suite       # noqa: E402


def list_tasks() -> list:
    """Задачи = модули в judge/tasks/ (достаточно положить туда файл по образцу merge_sort.py)."""
    return sorted(m.name for m in pkgutil.iter_modules(_tasks_pkg.__path__) if not m.name.startswith("_"))


def _load(name: str):
    if name not in list_tasks():
        raise KeyError(name)
    return importlib.import_module(f"tasks.{name}")


def make_executor(exec_fn, write_stdin):
    """Возвращает замену runner.run_solution: тот же вход и тот же RunResult, но запуск в Docker."""
    def executor(argv, stdin_text, time_limit_s, memory_limit_mb):
        write_stdin(stdin_text)
        r = exec_fn(argv, memory_limit_mb, time_limit_s)
        run_time = r.get("run_time", r["time"])
        elapsed_ms = run_time * 1000.0
        out, err, code = r["stdout"], r["stderr"], r["exit_code"]
        if r["oom"] or (code == 137 and not r["timed_out"]):
            return RunResult("MLE", out, err, code, elapsed_ms, 0.0,
                             detail=f"peak memory exceeded {memory_limit_mb} MB")
        if r["timed_out"] or run_time > time_limit_s:
            return RunResult("TLE", out, err, code, elapsed_ms, 0.0,
                             detail=f"exceeded {time_limit_s} s limit")
        if code != 0:
            return RunResult("RE", out, err, code, elapsed_ms, 0.0,
                             detail=f"exit code {code}, stderr: {preview(err)!r}")
        return RunResult("OK", out, err, code, elapsed_ms, 0.0)
    return executor


def run_task(task_name, language, run_argv, exec_fn, write_stdin) -> dict:
    task = _load(task_name)
    return run_test_suite(
        run_argv, task.build_test_cases(), task.format_input, task.validate_output,
        task.TEST_NAME, task.TIME_LIMIT_S, task.MEMORY_LIMIT_MB, language,
        executor=make_executor(exec_fn, write_stdin),
    )


def error_report(task_name, message, language) -> dict:
    """Отчёт FAIL без запуска тестов (например, ошибка компиляции): формат как у исходного проекта."""
    return _load(task_name)._invalid(message, language)
