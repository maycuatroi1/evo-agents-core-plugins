"""What a plugin logs never fails the work it logs: the keys of an ``extra`` of a logging call name no attribute of
``logging.LogRecord``. ``Logger.makeRecord`` raises ``KeyError("Attempt to overwrite ...")`` for such a key, and only
when the logger is enabled for the call's level: a hub that logs at INFO failed every try of a telegram bridge event
whose ``log.info`` passed ``extra={"thread": ...}``, while the tests, at the default WARNING, never made the record.
Reads every ``.py`` of evo_core_plugins with ``ast``, without importing it; standard library only."""

from __future__ import annotations

import ast
import logging
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parent.parent / "evo_core_plugins"
TAKEN = frozenset(vars(logging.LogRecord("name", logging.INFO, "path", 1, "msg", (), None))) | {"message", "asctime"}


def clashes(source: str) -> list[tuple[int, str]]:
    """(line, key) of each key of a literal ``extra={...}`` in ``source`` that names a LogRecord attribute."""
    found = []
    for node in ast.walk(ast.parse(source)):
        for keyword in node.keywords if isinstance(node, ast.Call) else ():
            if keyword.arg == "extra" and isinstance(keyword.value, ast.Dict):
                found += [
                    (key.lineno, key.value)
                    for key in keyword.value.keys
                    if isinstance(key, ast.Constant) and key.value in TAKEN
                ]
    return found


def test_no_logging_extra_overwrites_an_attribute_of_the_log_record():
    found = [
        f"{path.relative_to(PACKAGE.parent)}:{line}: {key!r}"
        for path in sorted(PACKAGE.rglob("*.py"))
        for line, key in clashes(path.read_text(encoding="utf-8"))
    ]
    assert found == [], "these keys of extra overwrite a LogRecord attribute: " + ", ".join(found)


def test_the_check_finds_a_key_that_logging_refuses():
    assert clashes('log.info("done", extra={"bridge": 1, "thread": 2})\n') == [(1, "thread")]
    logger = logging.getLogger("plugin_tests.log_extra")
    logger.setLevel(logging.INFO)
    with pytest.raises(KeyError, match="thread"):
        logger.info("done", extra={"thread": 2})
