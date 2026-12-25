"""One analysis normalizes each distinct text once and keeps no contract text afterwards."""
from collections import Counter
from pathlib import Path

import pytest

from backend.workbench import engine
from backend.workbench.main import parse_playbook
from backend.workbench.parsing import extract

PLAYBOOK = parse_playbook((Path(__file__).parents[1] / "playbooks/commercial.yaml").read_text())
DOCUMENT = extract(b"This Agreement has a term of twelve months.\n"
                   b"The aggregate liability of either party shall not exceed the fees paid in the preceding twelve months.\n"
                   b"Section 9. Notices must be in writing.")


def test_each_text_is_normalized_once_per_analysis(monkeypatch):
    calls, original = Counter(), engine._normalize
    monkeypatch.setattr(engine, "_normalize", lambda text: calls.update([text]) or original(text))
    engine.analyze(DOCUMENT, PLAYBOOK)
    assert {b["text"] for b in DOCUMENT["blocks"]} <= set(calls)
    assert max(calls.values()) == 1
    engine.analyze(DOCUMENT, PLAYBOOK)  # A second review starts from an empty cache.
    assert max(calls.values()) == 2


def test_normalized_text_is_dropped_after_success_and_failure(monkeypatch):
    engine.analyze(DOCUMENT, PLAYBOOK)
    assert engine.NORMALIZED.get() is None
    monkeypatch.setattr(engine, "analyze_relations", lambda *args: (_ for _ in ()).throw(TimeoutError("limit")))
    with pytest.raises(TimeoutError):
        engine.analyze(DOCUMENT, PLAYBOOK)
    assert engine.NORMALIZED.get() is None
