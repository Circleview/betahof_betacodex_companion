"""Idee 6293338a: Zufallsauswahl der ausgespielten Variante je Konversation."""
import uuid

import pytest

from app import main as main_module  # zuerst: sonst zirkulärer Import über routes_ask
from app import varianten_rollout as rollout

REAL_PICK = True  # conftest: hier nicht auf A festnageln


def cid():
    return str(uuid.uuid4())


def test_same_conversation_id_always_gives_the_same_letter():
    c = cid()
    assert len({rollout.pick(c) for _ in range(50)}) == 1


def test_3000_conversation_ids_split_roughly_into_thirds():
    counts = {k: 0 for k in "abc"}
    for _ in range(3000):
        counts[rollout.pick(cid())] += 1
    assert all(800 <= n <= 1200 for n in counts.values()), counts


@pytest.mark.parametrize("bad", [None, "", "keine-uuid", "X" * 40])
def test_invalid_conversation_id_still_gives_a_letter(bad):
    assert rollout.pick(bad) in ("a", "b", "c")


def test_letter_depends_on_the_server_secret(monkeypatch):
    from app import auth

    ids = [cid() for _ in range(200)]
    monkeypatch.setattr(auth, "_get_secret", lambda: "geheim-1")
    first = [rollout.pick(i) for i in ids]
    monkeypatch.setattr(auth, "_get_secret", lambda: "geheim-2")
    assert first != [rollout.pick(i) for i in ids]
