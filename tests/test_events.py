"""Test the EventManager class."""

from __future__ import annotations

import logging
from io import StringIO
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from sphinx.errors import ExtensionError
from sphinx.events import EventManager
from sphinx.util.logging import LogCollector

if TYPE_CHECKING:
    from typing import NoReturn

    from sphinx.application import Sphinx


def test_event_priority() -> None:
    result = []
    app = SimpleNamespace(pdb=False)  # pass a dummy object as an app
    events = EventManager(app)  # type: ignore[arg-type]
    events.connect('builder-inited', lambda app: result.append(1), priority=500)
    events.connect('builder-inited', lambda app: result.append(2), priority=500)
    # earlier
    events.connect('builder-inited', lambda app: result.append(3), priority=200)
    # later
    events.connect('builder-inited', lambda app: result.append(4), priority=700)
    events.connect('builder-inited', lambda app: result.append(5), priority=500)

    events.emit('builder-inited')
    assert result == [3, 1, 2, 5, 4]


def test_event_allowed_exceptions() -> None:
    def raise_error(app: Sphinx) -> NoReturn:
        raise RuntimeError

    app = SimpleNamespace(pdb=False)  # pass a dummy object as an app
    events = EventManager(app)  # type: ignore[arg-type]
    events.connect('builder-inited', raise_error, priority=500)

    # all errors are converted to ExtensionError
    with pytest.raises(ExtensionError):
        events.emit('builder-inited')

    # Allow RuntimeError (pass-through)
    with pytest.raises(RuntimeError):
        events.emit('builder-inited', allowed_exceptions=(RuntimeError,))


def test_event_pdb() -> None:
    def raise_error(app: Sphinx) -> NoReturn:
        raise RuntimeError

    app = SimpleNamespace(pdb=True)  # pass a dummy object as an app
    events = EventManager(app)  # type: ignore[arg-type]
    events.connect('builder-inited', raise_error, priority=500)

    # errors aren't converted
    with pytest.raises(RuntimeError):
        events.emit('builder-inited')

    # Allow RuntimeError (pass-through)
    with pytest.raises(RuntimeError):
        events.emit('builder-inited', allowed_exceptions=(RuntimeError,))


def test_event_debug_arguments(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class Argument:
        calls = 0

        def __repr__(self) -> str:
            self.calls += 1
            return 'argument'

    app = SimpleNamespace(pdb=False)
    events = EventManager(app)  # type: ignore[arg-type]
    arg = Argument()
    events.add('sample')
    events.connect('sample', lambda _app, value: value, priority=500)

    output = StringIO()
    handler = logging.StreamHandler(output)
    handler.setLevel(logging.INFO)
    logger = logging.getLogger('sphinx')
    monkeypatch.setattr(logger, 'handlers', [handler])
    monkeypatch.setattr(logger, 'propagate', False)
    caplog.set_level(logging.DEBUG, logger=logger.name)
    assert events.emit_firstresult('sample', arg) is arg
    assert arg.calls == 0

    collector = LogCollector()
    with collector.collect():
        assert events.emit_firstresult('sample', arg) is arg
    message = "[app] emitting event: 'sample'(argument,)"
    assert [record.getMessage() for record in collector.logs] == [message]
    assert arg.calls == 1
    assert not output.getvalue()

    handler.setLevel(logging.DEBUG)
    assert events.emit_firstresult('sample', arg) is arg
    assert output.getvalue() == message + '\n'
    assert arg.calls == 2
