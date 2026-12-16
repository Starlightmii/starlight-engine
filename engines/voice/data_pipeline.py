"""Data pipeline — manage data collection (GOAL.md Workstream A).

"Manage data collection pipeline" + "Save ALL data here efficiently."

Orchestrates the three collection stages so nothing Starlight says or does
is lost, and her model of him keeps improving:

  1. MINE   — starlight_profile.mine_profile() re-mines facts, favorites,
              topics, active hours from the conversation log → saves to the
              vault's starlight_profile.json.
  2. INDEX  — vault_index rebuilds the fast recall index from catalog.jsonl.
  3. COMMIT — git add/commit/push the vault so the data survives any crash
              (GOAL.md: "no data or code loss").

Run on demand (voice tool "collect data") or from a scheduler. Stdlib only.
Each stage is isolated — one failing never blocks the others.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import time
from pathlib import Path

logger = logging.getLogger("moonlight.data_pipeline")

VAULT = Path(os.path.expanduser("~/Documents/Starlight Memories"))
STATE = VAULT / "Wiki" / "pipeline_state.json"


def _run(cmd: str, timeout: int = 60) -> "tuple[int, str]":
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                           timeout=timeout, cwd=str(VAULT))
        return r.returncode, (r.stdout + r.stderr).strip()
    except Exception as e:
        return 1, str(e)


def stage_mine() -> dict:
    """Re-mine Starlight's profile from conversations."""
    out = {"stage": "mine", "ok": False}
    try:
        import starlight_profile as sp
        profile = sp.mine_profile()
        path = sp.save_profile(profile)
        out["ok"] = True
        out["turns_analyzed"] = profile.get("turns_analyzed", 0)
        out["facts"] = sum(len(v) for k, v in profile.get("mined_facts", {}).items()
                           if isinstance(v, (list, dict)))
        out["favorites"] = len(profile.get("favorite_songs", []))
        out["saved_to"] = str(path)
    except Exception as e:
        out["error"] = str(e)
        logger.warning(f"[PIPELINE] mine failed: {e}")
    return out


def stage_index() -> dict:
    """Rebuild the fast vault recall index."""
    out = {"stage": "index", "ok": False}
    try:
        import vault_index
        vault_index._ensure_loaded()
        s = vault_index.stats()
        out["ok"] = True
        out["entries"] = s["entries"]
        out["tokens"] = s["tokens"]
        try:
            import hybrid_memory
            memory_stats = hybrid_memory.stats()
            out["hybrid_memories"] = memory_stats.get("active_memories", 0)
            out["hybrid_episodes"] = memory_stats.get("episodes", 0)
        except Exception as exc:
            logger.debug(f"[PIPELINE] hybrid memory stats unavailable: {exc}")
    except Exception as e:
        out["error"] = str(e)
        logger.warning(f"[PIPELINE] index failed: {e}")
    return out


def stage_self_build() -> dict:
    """Draft self-build proposals from unmet intents (GOAL.md L)."""
    out = {"stage": "self_build", "ok": False}
    try:
        import self_build
        fresh = self_build.propose(max_new=5)
        out["ok"] = True
        out["new_proposals"] = len(fresh)
        if fresh:
            out["proposals"] = [p["slug"] for p in fresh]
    except Exception as e:
        out["error"] = str(e)
        logger.warning(f"[PIPELINE] self_build failed: {e}")
    return out


def stage_forge() -> dict:
    """Autonomous self-build pass: forge safe tools from unmet intents (North Star)."""
    out = {"stage": "forge", "ok": False}
    try:
        import forge
        import tool_engine
        core_names = set(tool_engine.TOOLS.keys())
        core_trigs = set()
        for _, (_, _, trigs) in tool_engine.TOOLS.items():
            core_trigs.update(t.strip().lower() for t in trigs)
        msg = forge.self_build_pass(core_names, core_trigs)
        out["ok"] = True
        out["result"] = msg
        # Hot-load into this process's registry too.
        tool_engine.TOOLS.update(forge.load_forged())
    except Exception as e:
        out["error"] = str(e)
        logger.warning(f"[PIPELINE] forge failed: {e}")
    return out


def stage_commit() -> dict:
    """Commit + push the vault so no data is lost."""
    out = {"stage": "commit", "ok": False}
    try:
        # Only commit if there are changes
        rc, status = _run("git status --porcelain", timeout=20)
        if rc != 0:
            out["error"] = f"git status failed: {status[:120]}"
            return out
        if not status.strip():
            out["ok"] = True
            out["changed"] = False
            out["note"] = "vault clean, nothing to commit"
            return out
        _run("git add -A", timeout=30)
        stamp = time.strftime("%Y-%m-%d %H:%M")
        rc, msg = _run(f'git commit -m "data pipeline: auto-collect {stamp}"', timeout=30)
        out["committed"] = rc == 0
        rc2, push = _run("git push -q", timeout=60)
        out["pushed"] = rc2 == 0
        out["ok"] = out["committed"]
        out["changed"] = True
        out["files"] = len(status.strip().splitlines())
    except Exception as e:
        out["error"] = str(e)
        logger.warning(f"[PIPELINE] commit failed: {e}")
    return out


def run_pipeline(commit: bool = True) -> dict:
    """Run all collection stages. Returns a summary dict."""
    t0 = time.time()
    results = [stage_mine(), stage_index(), stage_self_build(), stage_forge()]
    if commit:
        results.append(stage_commit())
    summary = {
        "ts": time.time(),
        "duration_s": round(time.time() - t0, 2),
        "stages": results,
        "all_ok": all(r.get("ok") for r in results),
    }
    try:
        STATE.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    except Exception as e:
        logger.warning(f"[PIPELINE] state save failed: {e}")
    logger.info(f"[PIPELINE] run complete in {summary['duration_s']}s, "
                f"all_ok={summary['all_ok']}")
    return summary


def pipeline_report() -> str:
    """Spoken summary of the last collection run (voice tool)."""
    try:
        if not STATE.exists():
            return "I haven't run a data collection yet. Say 'collect data' and I will."
        s = json.loads(STATE.read_text(encoding="utf-8"))
        when = time.strftime("%I:%M %p", time.localtime(s.get("ts", 0)))
        parts = [f"My last data collection ran at {when} and took {s.get('duration_s')} seconds."]
        for st in s.get("stages", []):
            name = st.get("stage")
            if st.get("ok"):
                if name == "mine":
                    parts.append(f"I analyzed {st.get('turns_analyzed', 0)} of our conversations "
                                 f"and know {st.get('favorites', 0)} of your favorite songs.")
                elif name == "index":
                    parts.append(f"My memory index holds {st.get('entries', 0)} notes.")
                elif name == "commit":
                    if st.get("changed"):
                        parts.append(f"I saved {st.get('files', 0)} changed files to the vault "
                                     f"and {'pushed' if st.get('pushed') else 'staged'} them.")
                    else:
                        parts.append("The vault was already up to date.")
            else:
                parts.append(f"The {name} stage had a problem.")
        return " ".join(parts)
    except Exception as e:
        return f"I couldn't read my collection status: {e}"


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    s = run_pipeline()
    print(json.dumps(s, indent=2))
    print("\nREPORT:", pipeline_report())
