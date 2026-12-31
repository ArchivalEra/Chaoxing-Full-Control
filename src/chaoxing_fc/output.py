"""Compact JSON emitter, structured stderr errors, and exit-code mapping."""

from __future__ import annotations

import json
import sys

from .errors import AUTH_ERROR_CODES, INVALID_INPUT, ChaoxingError


def exit_code_for(exc: ChaoxingError) -> int:
    """Map ChaoxingError codes to CLI exit codes: 1=error, 2=input, 3=auth."""
    if exc.code in AUTH_ERROR_CODES:
        return 3
    if exc.code in (INVALID_INPUT,):
        return 2
    return 1


def emit_json(data: object) -> None:
    """Emit compact single-line JSON to stdout with BrokenPipe safety."""
    try:
        sys.stdout.write(json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n")
        sys.stdout.flush()
    except BrokenPipeError:
        pass


def emit_text(text: str) -> None:
    """Emit plain text to stdout with BrokenPipe safety."""
    try:
        sys.stdout.write(text if text.endswith("\n") else text + "\n")
        sys.stdout.flush()
    except BrokenPipeError:
        pass


def emit_error(exc: ChaoxingError) -> int:
    """Write structured error JSON to stderr (leaving stdout clean) and return exit code."""
    try:
        sys.stderr.write(
            json.dumps(exc.to_error_dict(), ensure_ascii=False, separators=(",", ":")) + "\n"
        )
        sys.stderr.flush()
    except BrokenPipeError:
        pass
    return exit_code_for(exc)
