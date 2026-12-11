#!/usr/bin/env python3
"""
lang_detector.py - detects the programming language of a solution and describes
how to compile (if needed) and run it.

Supported languages: python, cpp, c, java, go, javascript, rust.

Detection:
  1. File mode: if the argument is an existing file, its extension decides the language.
     Unknown extension -> language is guessed from the file content (signatures).
  2. Code mode: the argument is a code string; language is guessed from signatures.

Command templates use placeholders:
  {src} - absolute path of the source copy inside the work directory
  {out} - path of the produced executable (compiled languages)
  {dir} - the work directory
  {cls} - Java main class name

API:
  detect_language(source) -> Detection              (raises LangDetectError)
  build_solution(detection, workdir) -> list[str]   (writes source, compiles if needed,
                                                     returns run argv; raises CompileError)

CLI:
  python lang_detector.py <path-or-code>            (prints JSON)

Limitations: the compiler/interpreter must be available in PATH (python uses the current
interpreter). Language detection by signatures is heuristic.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Optional

SUPPORTED_LANGUAGES = ("python", "cpp", "c", "java", "go", "javascript", "rust")
MIN_SIGNATURE_SCORE = 3
COMPILE_TIMEOUT_S = 60.0
LOG_CHARS = 2000
OUT_NAME = "solution.exe" if os.name == "nt" else "solution"
DEFAULT_JAVA_CLASS = "Main"

EXTENSION_MAP = {
    ".py": "python",
    ".pyw": "python",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".cxx": "cpp",
    ".c": "c",
    ".java": "java",
    ".go": "go",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".rs": "rust",
}

EXTENSION_FOR = {
    "python": ".py",
    "cpp": ".cpp",
    "c": ".c",
    "java": ".java",
    "go": ".go",
    "javascript": ".js",
    "rust": ".rs",
}

COMPILE_CMDS = {
    "cpp": ("g++", "-O2", "-std=c++17", "-o", "{out}", "{src}"),
    "c": ("gcc", "-O2", "-std=c11", "-o", "{out}", "{src}", "-lm"),
    "java": ("javac", "-d", "{dir}", "{src}"),
    "go": ("go", "build", "-o", "{out}", "{src}"),
    "rust": ("rustc", "-O", "-o", "{out}", "{src}"),
}

RUN_CMDS = {
    "python": (sys.executable, "{src}"),
    "javascript": ("node", "{src}"),
    "java": ("java", "-cp", "{dir}", "{cls}"),
    "cpp": ("{out}",),
    "c": ("{out}",),
    "go": ("{out}",),
    "rust": ("{out}",),
}

JAVA_CLASS_RE = re.compile(r"\bpublic\s+(?:final\s+|abstract\s+)?class\s+(\w+)")

_M = re.MULTILINE

# (regex, weight) pairs per language. The language with the highest total score wins.
SIGNATURES: dict[str, list[tuple[str, int]]] = {
    "python": [
        (r"^#!.*\bpython", 5),
        (r"__name__\s*==\s*['\"]__main__['\"]", 5),
        (r"^\s*def\s+\w+\s*\([^)]*\)\s*(->[^:]+)?:\s*$", 3),
        (r"^\s*class\s+\w+\s*(\([^)]*\))?\s*:\s*$", 3),
        (r"^\s*(from\s+[\w.]+\s+import\s+[\w*, ]+|import\s+[\w.]+)\s*$", 2),
        (r"^\s*(elif|except|with)\b.*:\s*$", 2),
        (r"\bself\.\w+", 2),
        (r"\bprint\(", 1),
        (r"\binput\(", 1),
    ],
    "cpp": [
        (r"#include\s*<(iostream|vector|string|algorithm|map|set|queue|stack|memory|"
         r"functional|utility|sstream|cstdio|cstdlib|cstring|cmath|cstdint|climits|"
         r"unordered_map|unordered_set)>", 4),
        (r"\bstd::", 4),
        (r"\busing\s+namespace\s+std\b", 4),
        (r"\b(std::)?(cout|cin|cerr)\s*(<<|>>)", 3),
        (r"\btemplate\s*<", 3),
        (r"\bnullptr\b", 3),
        (r"\b(public|private|protected):", 3),
        (r"\bvector\s*<", 2),
        (r"\bnamespace\s+\w+\s*\{", 2),
    ],
    "c": [
        (r"#include\s*<\w+\.h>", 2),
        (r"\b(printf|scanf|fprintf|malloc|calloc|realloc|free|puts|getchar)\s*\(", 2),
        (r"\bint\s+main\s*\(\s*(void)?\s*\)", 1),
        (r"\btypedef\b", 1),
        (r"\bstruct\s+\w+\s*\{", 1),
        (r"\bNULL\b", 1),
        (r"\bsizeof\b", 1),
        (r"\bchar\s*\*", 1),
    ],
    "java": [
        (r"\bpublic\s+static\s+void\s+main\s*\(\s*(final\s+)?String\s*(\[\]|\.\.\.)", 6),
        (r"^\s*import\s+java\.[\w.*]+\s*;", 5),
        (r"\bSystem\.(out|err|in)\b", 4),
        (r"\bpublic\s+(final\s+|abstract\s+)?class\s+\w+", 4),
        (r"@Override\b", 3),
        (r"\bnew\s+(ArrayList|HashMap|Scanner|BufferedReader)\b", 3),
        (r"\b(private|protected)\s+(static\s+)?(final\s+)?[\w<>\[\]]+\s+\w+\s*[;=(]", 2),
        (r"\bString\s*\[\]", 2),
    ],
    "go": [
        (r"^\s*package\s+\w+\s*$", 3),
        (r"\bfunc\s+(\([^)]*\)\s*)?\w+\s*\(", 4),
        (r"\bfmt\.\w+\(", 4),
        (r"^\s*import\s+\(", 4),
        (r"^\s*import\s+\"[\w./-]+\"", 4),
        (r"\bos\.Stdin\b|\bbufio\.", 2),
        (r"\w+\s*:=\s*", 3),
    ],
    "javascript": [
        (r"^#!.*\bnode\b", 5),
        (r"\bmodule\.exports\b|\bexports\.\w+\s*=", 4),
        (r"\bprocess\.(stdin|stdout|argv|exit)\b", 4),
        (r"\bconsole\.(log|error|warn|info)\s*\(", 3),
        (r"\brequire\s*\(\s*['\"]", 3),
        (r"\bfunction\s*\w*\s*\(", 3),
        (r"\bdocument\.|\bwindow\.", 3),
        (r"=>", 2),
        (r"\b(const|let|var)\s+[\w{}\[\], ]+\s*=", 2),
    ],
    "rust": [
        (r"\bfn\s+main\s*\(\s*\)", 4),
        (r"\bfn\s+\w+\s*(<[^>]*>)?\s*\(", 3),
        (r"\buse\s+std::", 5),
        (r"\b(println|print|eprintln|format|vec|panic|assert|assert_eq)!\s*[(\[]", 5),
        (r"\blet\s+mut\s+\w+", 3),
        (r"\blet\s+\w+\s*:\s*[\w&<\[(]", 3),
        (r"\bimpl\b|\bpub\s+fn\b|\bpub\s+struct\b", 3),
        (r"\bOption<|\bResult<|\bVec<", 2),
        (r"\bmatch\s+[^{]+\{", 2),
    ],
}


class LangDetectError(Exception):
    """Raised when the language cannot be determined or the input is invalid."""


class CompileError(Exception):
    """Raised when compilation fails (message contains the compiler log)."""


@dataclass(frozen=True)
class Detection:
    language: str
    compiled: bool
    source_name: str
    source_text: str = field(repr=False)
    compile_cmd: Optional[tuple[str, ...]]
    run_cmd: tuple[str, ...]
    class_name: str = ""


def _is_existing_file(source: str) -> bool:
    try:
        return os.path.isfile(source)
    except (OSError, ValueError):
        return False


def _score_signatures(text: str) -> dict[str, int]:
    scores: dict[str, int] = {}
    for language, patterns in SIGNATURES.items():
        total = 0
        for pattern, weight in patterns:
            if re.search(pattern, text, _M):
                total += weight
        scores[language] = total
    return scores


def _detect_by_signature(text: str) -> str:
    scores = _score_signatures(text)
    best = max(SUPPORTED_LANGUAGES, key=lambda name: scores[name])
    if scores[best] < MIN_SIGNATURE_SCORE:
        raise LangDetectError("cannot determine language from code signatures")
    return best


def _make_detection(language: str, text: str) -> Detection:
    class_name = ""
    if language == "java":
        match = JAVA_CLASS_RE.search(text)
        class_name = match.group(1) if match else DEFAULT_JAVA_CLASS
        source_name = f"{class_name}.java"
    else:
        source_name = f"solution{EXTENSION_FOR[language]}"
    return Detection(
        language=language,
        compiled=language in COMPILE_CMDS,
        source_name=source_name,
        source_text=text,
        compile_cmd=COMPILE_CMDS.get(language),
        run_cmd=RUN_CMDS[language],
        class_name=class_name,
    )


def detect_language(source: str) -> Detection:
    """Detect the language of a file path or of a code string."""
    if not isinstance(source, str) or not source.strip():
        raise LangDetectError("empty source")

    if _is_existing_file(source):
        with open(source, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        extension = os.path.splitext(source)[1].lower()
        language = EXTENSION_MAP.get(extension) or _detect_by_signature(text)
    else:
        candidate = source.strip()
        if "\n" not in candidate and os.path.splitext(candidate)[1].lower() in EXTENSION_MAP:
            raise LangDetectError(f"file not found: {source!r}")
        text = source
        language = _detect_by_signature(text)

    return _make_detection(language, text)


def _fill(template: tuple[str, ...], mapping: dict[str, str]) -> list[str]:
    result = []
    for part in template:
        for key, value in mapping.items():
            part = part.replace(key, value)
        result.append(part)
    return result


def _run_compiler(argv: list[str], workdir: str) -> None:
    try:
        proc = subprocess.run(
            argv,
            cwd=workdir,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=COMPILE_TIMEOUT_S,
            check=False,
        )
    except FileNotFoundError:
        raise CompileError(f"compiler not found: {argv[0]!r}") from None
    except subprocess.TimeoutExpired:
        raise CompileError(f"compilation timed out after {COMPILE_TIMEOUT_S} s") from None

    if proc.returncode != 0:
        log = (proc.stderr or proc.stdout).decode("utf-8", errors="replace").strip()
        if not log:
            log = f"exit code {proc.returncode}"
        if len(log) > LOG_CHARS:
            log = log[:LOG_CHARS] + "...(truncated)"
        raise CompileError(log)


def build_solution(detection: Detection, workdir: str) -> list[str]:
    """Write the source into workdir, compile it if needed and return the run argv."""
    src = os.path.join(workdir, detection.source_name)
    with open(src, "w", encoding="utf-8") as fh:
        fh.write(detection.source_text)

    mapping = {
        "{src}": src,
        "{out}": os.path.join(workdir, OUT_NAME),
        "{dir}": workdir,
        "{cls}": detection.class_name,
    }
    if detection.compile_cmd is not None:
        _run_compiler(_fill(detection.compile_cmd, mapping), workdir)
    return _fill(detection.run_cmd, mapping)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Detect the programming language of a file or code snippet."
    )
    parser.add_argument("source", help="path to a source file or a code string")
    args = parser.parse_args(argv)

    try:
        detection = detect_language(args.source)
    except LangDetectError as exc:
        print(json.dumps({"status": "FAIL", "error": str(exc)}, ensure_ascii=False))
        return 1

    print(json.dumps({
        "language": detection.language,
        "compiled": detection.compiled,
        "compile_cmd": detection.compile_cmd,
        "run_cmd": detection.run_cmd,
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
