import uuid

import chromadb
from conftest import ScriptedModel, calls, make_run

from app import memory
from app.loop import run_agent


def embed(texts):
    """Texts that share words are close."""
    vectors = []
    for text in texts:
        vector = [0.01] * 64
        for word in text.lower().split():
            vector[sum(word.encode()) % 64] += 1
        vectors.append(vector)
    return vectors


async def test_notes_are_found_by_meaning_and_kept_apart_by_user(monkeypatch):
    monkeypatch.setattr(memory, "COLLECTION", f"notes-{uuid.uuid4().hex}")
    notes = memory.ChromaNotes(chromadb.EphemeralClient(), embed)
    assert await notes.recall("ana", "hotel limit") == []
    await notes.add("ana", "1", "asked about the hotel limit")
    await notes.add("ana", "1", "asked about the hotel limit")
    await notes.add("ana", "2", "wrote poems for lee")
    await notes.add("ben", "3", "asked about the hotel limit")
    assert await notes.recall("ana", "the hotel limit") == ["asked about the hotel limit"]
    assert len(await notes.all("ana")) == 2
    # Only the owner can delete a note.
    assert not await notes.delete("ben", "2")
    assert await notes.delete("ana", "2")
    assert await notes.all("ana") == [{"id": "1", "text": "asked about the hotel limit"}]


async def test_a_preference_needs_a_plain_key():
    store = memory.MemoryPreferences()
    save = memory.save_preference(store)
    model = ScriptedModel(
        calls(("save_preference", {"key": "Reply length!", "value": "short"})),
        calls(("save_preference", {"key": "reply_length", "value": "short"})),
    )
    ends = frozenset({"save_preference"})
    await run_agent(make_run(model), "memory", "", "", [save], ends_with=ends)
    assert store.values == {"demo": {"reply_length": "short"}}
