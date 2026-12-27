"""Hybrid memory store, sleep-time consolidator and prompt integration.

The global conftest fixture points ``STARLIGHT_MEMORY_DB``,
``STARLIGHT_MEMORY_VAULT`` and ``STARLIGHT_MEMORY_ARCHIVE`` at a temporary
directory, disables the ONNX embedder and resets both modules before every
test. Vector tests inject a deterministic fake embedder instead of loading the
real model.
"""
import json
import time
from pathlib import Path

import pytest

import embeddings
import hybrid_memory as hm
import memory_consolidator as mc
from brain import frontend


# ── helpers ──────────────────────────────────────────────────────
def fake_embedder():
    """Deterministic 384-d vectors for semantic-recall tests."""
    def fake(text):
        value = str(text or "").lower()
        vector = [0.0] * embeddings.DIM
        if any(word in value for word in ("cat", "nova", "feline")):
            vector[0] = 1.0
        elif any(word in value for word in ("music", "song", "weeknd")):
            vector[1] = 1.0
        else:
            vector[2] = 1.0
        return vector
    return fake


def write_archive(path, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return path


def turn(user, assistant, *, persona="moonlight", ts=1000.0, **meta):
    meta.setdefault("speaker", "starlight")
    meta.setdefault("request_ts", ts)
    return {"ts": ts, "persona": persona, "user": user,
            "assistant": assistant, "meta": meta}


def vault_note(root, relative, text):
    path = Path(root) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


# ── hybrid store: FTS, vectors, Markdown ─────────────────────────
def test_add_recall_and_markdown_mirror():
    record = hm.add_memory(title="Cat name", body="Starlight's cat is Nova.",
                           category="fact", importance=0.7)
    assert record["id"] > 0
    assert record["markdown_path"].startswith("Wiki/Memories/hybrid/memories/")
    mirror = hm.vault_root() / record["markdown_path"]
    text = mirror.read_text(encoding="utf-8")
    assert "type: memory" in text
    assert "status: active" in text
    assert "private: false" in text
    assert "Nova" in text

    hits = hm.recall("what is my cat called")
    assert [hit["title"] for hit in hits] == ["Cat name"]
    assert hits[0]["fts_rank"] == 1
    assert hits[0]["vec_rank"] is None
    assert hits[0]["score"] > 0

    context = hm.recall_context("what is my cat called")
    assert "Long-term memories" in context
    assert "Nova" in context


def test_empty_query_and_blank_body_are_rejected():
    assert hm.recall("   ") == []
    with pytest.raises(ValueError):
        hm.add_memory(title="Empty", body="   ")


def test_vector_recall_fuses_with_bm25(monkeypatch):
    if not hm.stats()["vec"]:
        pytest.skip("sqlite-vec is not available in this interpreter")
    monkeypatch.setattr(embeddings, "embed", fake_embedder())
    cat = hm.add_memory(title="Cat name", body="Nova is my cat.", markdown=False)
    music = hm.add_memory(title="Music taste", body="The Weeknd songs.",
                          category="preference", markdown=False)
    assert hm.stats()["vec_rows"] == 2

    semantic = hm.recall("feline companion")
    assert [hit["id"] for hit in semantic] == [cat["id"]]
    assert semantic[0]["fts_rank"] is None
    assert semantic[0]["vec_rank"] == 1

    fused = hm.recall("cat music")
    assert [hit["id"] for hit in fused] == [cat["id"], music["id"]]
    assert fused[0]["fts_rank"] == 1 and fused[0]["vec_rank"] == 1
    assert fused[1]["fts_rank"] == 2 and fused[1]["vec_rank"] is None


def test_supersede_soft_deletes_and_past_query_restores():
    old = hm.add_memory(title="Cat name", body="Starlight's cat is Nova.",
                        importance=0.5)
    result = hm.apply_op({
        "op": "SUPERSEDE", "target_id": old["id"], "title": "Cat name",
        "body": "Starlight's cat is Luna.", "category": "fact",
        "importance": 0.9,
    })
    new = result["memory"]
    assert result["op"] == "SUPERSEDE"
    assert new["id"] != old["id"]

    current = hm.recall("what is my cat called")
    assert [hit["id"] for hit in current] == [new["id"]]
    assert all(hit["id"] != old["id"] for hit in current)

    past = hm.recall("what was my cat called before?")
    assert {hit["id"] for hit in past} == {old["id"], new["id"]}
    assert any(hit["superseded_at"] for hit in past if hit["id"] == old["id"])

    old_text = (hm.vault_root() / old["markdown_path"]).read_text(encoding="utf-8")
    assert "status: superseded" in old_text
    assert f"superseded_by: {new['id']}" in old_text


def test_supersede_invalid_target_falls_back_to_add():
    result = hm.apply_op({"op": "SUPERSEDE", "target_id": 9999,
                          "title": "New fact", "body": "A durable fact."})
    assert result["op"] == "SUPERSEDE"
    assert result["fallback"] == "ADD"
    assert result["memory"]["id"] > 0
    assert hm.stats()["active_memories"] == 1


def test_merge_reinforces_and_drop_soft_deletes():
    record = hm.add_memory(title="Project", body="Starlight is building Starlight Engine.",
                           category="project", importance=0.4)
    merged = hm.apply_op({"op": "MERGE", "target_id": record["id"],
                          "body": "The engine also has a voice loop.",
                          "importance": 0.9})
    assert merged["op"] == "MERGE"
    assert merged["memory"]["importance"] == pytest.approx(0.95)
    assert merged["memory"]["detail_added"] is True
    assert "voice loop" in merged["memory"]["body"]

    dropped = hm.apply_op({"op": "DROP", "target_id": record["id"]})
    assert dropped["op"] == "DROP"
    assert dropped["dropped"]["superseded_at"] is not None
    assert hm.stats()["active_memories"] == 0

    ignored = hm.apply_op({"op": "DROP"})
    assert ignored["skipped"] is True


def test_transaction_rollback_discards_row_and_markdown():
    record = None
    with pytest.raises(RuntimeError):
        with hm.transaction() as conn:
            record = hm.add_memory(title="Rollback", body="This must vanish.",
                                   conn=conn)
            assert not (hm.vault_root() / record["markdown_path"]).exists()
            raise RuntimeError("boom")
    assert record is not None
    assert not (hm.vault_root() / record["markdown_path"]).exists()
    assert hm.recall("rollback vanish") == []
    assert hm.stats()["memories_total"] == 0


def test_private_memories_are_local_only():
    private = hm.add_memory(title="Lab door code", body="The lab door code is 4242.",
                            private=True, importance=0.9)
    public = hm.add_memory(title="Cat name", body="Starlight's cat is Nova.",
                           private=False, importance=0.8)
    local = {hit["id"] for hit in hm.recall("lab door code cat", cloud=False)}
    cloud = {hit["id"] for hit in hm.recall("lab door code cat", cloud=True)}
    assert {private["id"], public["id"]} <= local
    assert cloud == {public["id"]}
    assert "4242" not in hm.recall_context("lab door code", cloud=True)


def test_episodes_are_one_line_and_cloud_filtered():
    hm.add_episode(summary="Starlight talked about his cat.\nSecond line.",
                   persona="moonlight", started_at=1000.0, ended_at=1600.0,
                   turn_count=3, session_id="session-public")
    hm.add_episode(summary="Starlight shared a private host detail.",
                   persona="moonlight", started_at=2000.0, ended_at=2600.0,
                   turn_count=2, session_id="session-private", private=True)

    local = hm.episodes_context("moonlight", cloud=False, limit=3)
    cloud = hm.episodes_context("moonlight", cloud=True, limit=3)
    assert "talked about his cat" in local
    assert "private host detail" in local
    assert "talked about his cat" in cloud
    assert "private host detail" not in cloud
    assert len(hm.recent_episodes(limit=3)) == 2
    assert len(hm.recent_episodes(limit=3, cloud=True)) == 1

    mirror = hm.vault_root() / hm.recent_episodes(limit=1)[0]["markdown_path"]
    text = mirror.read_text(encoding="utf-8")
    assert "type: episode" in text
    assert "sources: [session-consolidation]" in text


def test_recall_context_respects_budget():
    hm.add_memory(title="Long note", body="word " * 300, importance=0.9)
    context = hm.recall_context("long note", max_chars=120)
    assert context
    assert len(context) <= 120
    assert context.startswith("Long-term memories")


@pytest.mark.parametrize("query,expected", [
    ("what was my cat called before?", True),
    ("what is my cat called?", False),
    ("my old address", True),
    ("used to work there", True),
    ("superseded memory", True),
    ("what is the weather", False),
])
def test_asks_about_past(query, expected):
    assert hm.asks_about_past(query) is expected


# ── vault read-only indexing ─────────────────────────────────────
def test_vault_sync_is_private_by_default_and_read_only():
    secret = vault_note(hm.vault_root(), "Wiki/Concepts/lab.md",
                        "# Lab\nThe lab door code is 4242.\n")
    public = vault_note(hm.vault_root(), "Wiki/Concepts/mascot.md",
                        "---\ntitle: Mascot\nprivate: false\n---\n"
                        "# Mascot\nThe project mascot is a parakeet.\n")
    before = {path: path.read_bytes() for path in (secret, public)}

    result = hm.sync_vault(embed=False)
    assert result["ok"] is True
    assert result["files"] == 2
    assert result["indexed"] == 2
    assert hm.stats()["vault_memories"] == 2
    assert {path: path.read_bytes() for path in (secret, public)} == before

    local = {hit["title"] for hit in hm.recall("lab door code", cloud=False)}
    cloud = {hit["title"] for hit in hm.recall("lab door code", cloud=True)}
    assert local == {"Lab"}
    assert cloud == set()
    assert {hit["title"] for hit in hm.recall("mascot parakeet", cloud=True)} == {"Mascot"}


def test_vault_sync_supersedes_deleted_notes_and_skips_hybrid_mirror():
    note = vault_note(hm.vault_root(), "Wiki/Concepts/old.md",
                      "# Old project\nThe codename was Blue River.\n")
    hm.add_memory(title="Distilled", body="A distilled memory.", markdown=True)
    hm.sync_vault(embed=False)
    assert hm.stats()["vault_memories"] == 1

    note.unlink()
    second = hm.sync_vault(embed=False)
    assert second["superseded"] == 1
    assert hm.stats()["superseded_memories"] == 1
    assert hm.recall("what was the old codename before?")[0]["title"] == "Old project"
    assert all(hit["title"] != "Distilled" for hit in hm.recall("old project"))


def test_consolidator_ops_cannot_mutate_vault_rows():
    vault_note(hm.vault_root(), "Wiki/Concepts/cat.md",
               "# Cat\nNova is the cat.\n")
    hm.sync_vault(embed=False)
    hit = hm.recall("Nova cat", cloud=False)[0]
    assert hit["source"] == "vault"

    replaced = hm.apply_op({"op": "SUPERSEDE", "target_id": hit["id"],
                            "title": "Cat", "body": "Luna is the cat."})
    assert replaced["fallback"] == "ADD"
    merged = hm.apply_op({"op": "MERGE", "target_id": hit["id"],
                          "body": "Extra detail."})
    assert merged["fallback"] == "ADD"
    dropped = hm.apply_op({"op": "DROP", "target_id": hit["id"]})
    assert dropped["skipped"] is True

    still = hm.recall("Nova cat", cloud=False)
    assert any(item["id"] == hit["id"] and item["source"] == "vault"
               for item in still)
    assert "Nova is the cat." in (hm.vault_root() / hit["markdown_path"]).read_text(
        encoding="utf-8")


def test_vault_sync_ignores_symlink_escape(tmp_path):
    outside = tmp_path / "outside.md"
    outside.write_text("# Outside\nSecret escape.\n", encoding="utf-8")
    link = hm.vault_root() / "Wiki" / "Concepts" / "link.md"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(outside)
    result = hm.sync_vault(embed=False)
    assert result["files"] == 0
    assert hm.stats()["vault_memories"] == 0


# ── consolidator: archive reading ────────────────────────────────
def test_read_batch_filters_noise_and_stops_at_session_gap(tmp_path):
    archive = write_archive(tmp_path / "conversations.jsonl", [
        turn("My cat is Nova.", "Nova is a lovely name.", ts=1000.0),
        turn("Play something calm.", "Playing calm music.", ts=1010.0),
        turn("Ignore me.", "Ignored.", ts=1020.0, speaker="other"),
        turn("Private detail.", "Kept local.", ts=1030.0, private=True),
        turn("Broken turn.", "Broken.", ts=1040.0, error=True),
        turn("Diagnostic.", "Diagnostic.", ts=1050.0, diagnostic=True),
        turn("Next session.", "A new session.", ts=1010.0 + mc.SESSION_GAP_S + 1),
    ])
    batch = mc._read_batch(archive, 0)
    assert [item["user"] for item in batch["turns"]] == [
        "My cat is Nova.", "Play something calm."]
    assert batch["stopped"] is True
    assert batch["next_offset"] < archive.stat().st_size

    second = mc._read_batch(archive, batch["next_offset"])
    assert [item["user"] for item in second["turns"]] == ["Next session."]


def test_read_batch_leaves_incomplete_trailing_line(tmp_path):
    archive = tmp_path / "conversations.jsonl"
    archive.write_text(json.dumps(turn("Complete.", "Done.")) + "\n"
                       + '{"ts": 2, "persona": "moon', encoding="utf-8")
    batch = mc._read_batch(archive, 0)
    assert len(batch["turns"]) == 1
    assert batch["next_offset"] < archive.stat().st_size


def test_dedupe_prefers_finished_worker_summary():
    turns = [
        {"persona": "moonlight", "user": "Play music", "assistant": "On it.",
         "path": "llm", "stamp": 1.0},
        {"persona": "moonlight", "user": "play  MUSIC", "assistant": "Playing.",
         "path": "worker", "stamp": 2.0},
    ]
    deduped = mc._dedupe_turns(turns)
    assert len(deduped) == 1
    assert deduped[0]["path"] == "worker"
    assert deduped[0]["assistant"] == "Playing."


def test_parse_response_validates_ops_and_keeps_one_line():
    parsed = mc.parse_response(
        '```json\n{"episode": "Starlight asked about\\nhis cat.", "ops": ['
        '{"op": "SUPERSEDE", "title": "Cat", "body": "Nova.", "category": "bogus"},'
        '{"op": "DROP"},'
        '{"op": "BOGUS", "body": "Ignored."}]}\n```',
        [{"user": "hello", "stamp": 1.0, "persona": "moonlight"}],
    )
    assert parsed["episode"] == "Starlight asked about his cat."
    assert [op["op"] for op in parsed["ops"]] == ["ADD", "DROP"]
    assert parsed["ops"][0]["category"] == "fact"

    fallback = mc.parse_response(
        '{"ops": []}',
        [{"user": "The cat is Nova.", "stamp": 1.0, "persona": "moonlight"}])
    assert fallback["episode"] and "The cat is Nova" not in fallback["episode"]
    with pytest.raises(mc.ConsolidationError):
        mc.parse_response("not json", [])


# ── consolidator: apply, watermark, rollback ─────────────────────
def fake_llm(messages, **kwargs):
    return json.dumps({
        "episode": "Starlight talked about his cat and music.",
        "ops": [
            {"op": "ADD", "category": "fact", "title": "Cat name",
             "body": "Starlight's cat is Nova.", "importance": 0.8},
            {"op": "ADD", "category": "preference", "title": "Music taste",
             "body": "Starlight loves The Weeknd.", "importance": 0.7},
        ],
    })


def test_consolidate_once_writes_episode_memories_and_watermark(tmp_path):
    archive = write_archive(tmp_path / "conversations.jsonl", [
        turn("My cat is named Nova.", "Nova suits him.", ts=1000.0),
        turn("I love The Weeknd.", "A good choice.", ts=1010.0),
    ])
    result = mc.consolidate_once(force=True, llm=fake_llm, now=2000.0,
                                 archive=archive)
    assert result["ok"] is True
    assert result["consolidated"] is True
    assert result["turn_count"] == 2
    assert result["episode_id"] > 0
    assert result["offset"] == archive.stat().st_size
    assert hm.get_state("consolidator_offset") == str(archive.stat().st_size)

    episodes = hm.recent_episodes(limit=5)
    assert len(episodes) == 1
    assert episodes[0]["summary"] == "Starlight talked about his cat and music."
    assert {hit["title"] for hit in hm.recall("Nova Weeknd")} == {
        "Cat name", "Music taste"}
    mirrored = list((hm.vault_root() / "Wiki" / "Memories" / "hybrid").rglob("*.md"))
    assert len(mirrored) == 3

    again = mc.consolidate_once(force=True, llm=fake_llm, now=2100.0,
                                archive=archive)
    assert again["consolidated"] is False
    assert again["reason"] == "no-turns"


def test_consolidate_failure_keeps_watermark_and_writes_nothing(tmp_path):
    archive = write_archive(tmp_path / "conversations.jsonl", [
        turn("My cat is named Nova.", "Nova suits him.", ts=1000.0),
    ])

    def broken(messages, **kwargs):
        raise RuntimeError("model offline")

    result = mc.consolidate_once(force=True, llm=broken, now=2000.0,
                                 archive=archive)
    assert result["ok"] is False
    assert result["consolidated"] is False
    assert result["offset"] == 0
    assert hm.get_state("consolidator_offset") is None
    assert hm.stats()["episodes"] == 0
    assert hm.stats()["memories_total"] == 0
    assert not list((hm.vault_root() / "Wiki").rglob("*.md"))


def test_consolidate_malformed_reply_keeps_watermark(tmp_path):
    archive = write_archive(tmp_path / "conversations.jsonl", [
        turn("My cat is named Nova.", "Nova suits him.", ts=1000.0),
    ])
    result = mc.consolidate_once(force=True, llm=lambda *a, **k: "not json",
                                 now=2000.0, archive=archive)
    assert result["ok"] is False
    assert "JSON" in result["error"]
    assert hm.get_state("consolidator_offset") is None


def test_apply_failure_rolls_back_episode_and_markdown(tmp_path, monkeypatch):
    archive = write_archive(tmp_path / "conversations.jsonl", [
        turn("My cat is named Nova.", "Nova suits him.", ts=1000.0),
    ])

    def explode(*args, **kwargs):
        raise RuntimeError("apply failed")

    monkeypatch.setattr(hm, "apply_op", explode)
    result = mc.consolidate_once(force=True, llm=fake_llm, now=2000.0,
                                 archive=archive)
    assert result["ok"] is False
    assert "Apply failed" in result["error"]
    assert hm.stats()["episodes"] == 0
    assert hm.get_state("consolidator_offset") is None
    assert not list((hm.vault_root() / "Wiki").rglob("*.md"))


def test_consolidate_waits_for_idle_window(tmp_path):
    archive = write_archive(tmp_path / "conversations.jsonl", [
        turn("My cat is named Nova.", "Nova suits him.", ts=1000.0),
    ])
    recent = mc.consolidate_once(force=False, llm=fake_llm, now=1060.0,
                                 idle_seconds=150, archive=archive)
    assert recent["consolidated"] is False
    assert recent["reason"] == "recent"
    assert hm.stats()["episodes"] == 0

    ready = mc.consolidate_once(force=False, llm=fake_llm, now=1151.0,
                                idle_seconds=150, archive=archive)
    assert ready["consolidated"] is True


def test_consolidate_all_drains_multiple_sessions(tmp_path):
    archive = write_archive(tmp_path / "conversations.jsonl", [
        turn("My cat is named Nova.", "Nova suits him.", ts=1000.0),
        turn("I love The Weeknd.", "A good choice.",
             ts=1000.0 + mc.SESSION_GAP_S + 1),
    ])
    result = mc.consolidate_all(force=True, llm=fake_llm, now=3000.0,
                                archive=archive)
    assert result["ok"] is True
    assert result["consolidated_count"] == 2
    assert hm.stats()["episodes"] == 2


def test_idle_ready_and_note_activity(monkeypatch):
    monkeypatch.setattr(mc, "_archive_mtime", lambda: 0.0)
    mc.note_activity(ts=1000.0)
    assert mc.idle_ready(now=1050.0, idle_seconds=150) is False
    assert mc.idle_ready(now=1151.0, idle_seconds=150) is True


def test_background_watcher_disabled_by_environment():
    # conftest sets STARLIGHT_CONSOLIDATOR_AUTO=0 for every test.
    assert mc.start_background() is None


def test_cli_stats_json(capsys):
    code = mc.main(["--stats", "--json"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["stats"]["ok"] is True
    assert payload["stats"]["embedder"]["disabled"] is True


# ── frontend integration ────────────────────────────────────────
def test_build_messages_adds_tiers_and_cloud_privacy(monkeypatch):
    monkeypatch.setattr(frontend.experience, "context", lambda *a, **k: "")
    private = hm.add_memory(title="Lab door code", body="The lab door code is 4242.",
                            private=True, importance=0.9)
    public = hm.add_memory(title="Cat name", body="Starlight's cat is named Nova.",
                           private=False, importance=0.8)
    hm.add_episode(summary="Starlight talked about his cat and the lab.",
                   persona="moonlight", started_at=1000.0, ended_at=1600.0,
                   turn_count=4, session_id="session-tier3")

    local = frontend.build_messages(
        "What is the lab door code and my cat name?", "moonlight", [], Path("/tmp/x"))
    system = local[0]["content"]
    assert system.startswith(frontend._static_prefix("moonlight", "starlight", False))
    assert "Recent session summaries" in system
    assert "Long-term memories" in system
    assert "4242" in system and "Nova" in system
    assert local[-1]["role"] == "user"

    cloud = frontend.build_messages(
        "What is the lab door code and my cat name?", "moonlight", [], Path("/tmp/x"),
        cloud=True)
    cloud_system = cloud[0]["content"]
    assert "4242" not in cloud_system
    assert "Nova" in cloud_system
    assert "cloud provider" in cloud_system
    assert private["id"] != public["id"]


def test_static_prefix_is_compact_and_stable():
    first = frontend._static_prefix("moonlight", "starlight", False)
    second = frontend._static_prefix("moonlight", "starlight", False)
    assert first == second
    assert len(first) < 1400
    assert "Moonlight" in first
    assert "AI companion" in first
    other = frontend._static_prefix("moonlight", "other", False)
    assert "not the local owner" in other
    assert len(other) < 1400
