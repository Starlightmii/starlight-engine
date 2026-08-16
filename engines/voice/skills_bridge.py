#!/usr/bin/env python3
"""
Skills Bridge — use Hermes skills from the Starlight engine, dependency-free.
==============================================================================
Reads ~/.hermes/skills/**/SKILL.md directly (YAML frontmatter + markdown body).
No Hermes process, no imports from Hermes — just files. The engine can:

  - list_skills()            → all skills (name + description)
  - search_skills("voice")   → skills matching a query
  - get_skill("name")        → full SKILL.md content
  - skill_answer("how do I …") → best-matching skill's guidance, summarized

Skills are knowledge/procedure documents. The engine treats them as a local
reference library it can consult before (or instead of) asking an LLM.
"""
import os
import re
import glob
import logging

logger = logging.getLogger("moonlight.skills")

SKILLS_ROOT = os.path.expanduser("~/.hermes/skills")
_INDEX_CACHE = None  # list of {name, path, description, category, body}


def _parse_frontmatter(text):
    """Extract YAML frontmatter fields (name, description) + body."""
    meta = {}
    body = text
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n(.*)$", text, re.S)
    if m:
        fm, body = m.group(1), m.group(2)
        for line in fm.splitlines():
            kv = re.match(r"^(\w[\w-]*):\s*(.*)$", line)
            if kv:
                key, val = kv.group(1), kv.group(2).strip().strip('"').strip("'")
                meta[key] = val
    return meta, body


def _build_index():
    """Scan all SKILL.md files once, cache the result."""
    global _INDEX_CACHE
    if _INDEX_CACHE is not None:
        return _INDEX_CACHE
    index = []
    for path in glob.glob(os.path.join(SKILLS_ROOT, "**", "SKILL.md"), recursive=True):
        if "/.archive/" in path:
            continue
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
        except Exception:
            continue
        meta, body = _parse_frontmatter(text)
        name = meta.get("name") or os.path.basename(os.path.dirname(path))
        # Category = first dir under skills root
        rel = os.path.relpath(path, SKILLS_ROOT)
        parts = rel.split(os.sep)
        category = parts[0] if len(parts) > 1 else ""
        index.append({
            "name": name,
            "path": path,
            "description": meta.get("description", ""),
            "category": category,
            "body": body,
        })
    _INDEX_CACHE = index
    logger.info(f"[SKILLS] indexed {len(index)} skills from {SKILLS_ROOT}")
    return index


def list_skills(category=None):
    """All skills: [{name, description, category}]."""
    idx = _build_index()
    out = []
    for s in idx:
        if category and s["category"] != category:
            continue
        out.append({"name": s["name"], "description": s["description"][:120],
                    "category": s["category"]})
    return out


def search_skills(query, limit=5):
    """Skills whose name/description/body match the query (simple scoring)."""
    idx = _build_index()
    q = query.lower()
    terms = [t for t in re.split(r"\W+", q) if len(t) > 2]
    if not terms:
        return []
    scored = []
    for s in idx:
        hay_name = s["name"].lower()
        hay_desc = s["description"].lower()
        hay_body = s["body"].lower()[:4000]
        score = 0
        for t in terms:
            if t in hay_name:
                score += 5
            if t in hay_desc:
                score += 3
            if t in hay_body:
                score += 1
        if score:
            scored.append((score, s))
    scored.sort(key=lambda x: -x[0])
    return [{"name": s["name"], "description": s["description"][:120],
             "category": s["category"], "score": sc} for sc, s in scored[:limit]]


def get_skill(name):
    """Full SKILL.md body for a named skill (or None)."""
    idx = _build_index()
    for s in idx:
        if s["name"] == name:
            return {"name": s["name"], "description": s["description"],
                    "category": s["category"], "content": s["body"]}
    return None


def skill_answer(query, max_chars=600):
    """Best-effort answer from the skill library for a how-to question.

    Returns (skill_name, excerpt) or (None, None) if nothing relevant.
    The excerpt is the first meaningful chunk of the best skill's body.
    """
    hits = search_skills(query, limit=1)
    if not hits or hits[0]["score"] < 4:
        return None, None
    skill = get_skill(hits[0]["name"])
    if not skill:
        return None, None
    body = skill["content"].strip()
    # Strip markdown headers/emoji noise for a speakable excerpt
    lines = []
    for line in body.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or line.startswith("---"):
            continue
        lines.append(re.sub(r"[*_`]", "", line))
        if sum(len(l) for l in lines) > max_chars:
            break
    excerpt = " ".join(lines)[:max_chars]
    return skill["name"], excerpt


def refresh():
    """Force re-scan of the skills directory."""
    global _INDEX_CACHE
    _INDEX_CACHE = None
    return len(_build_index())


if __name__ == "__main__":
    import sys
    q = " ".join(sys.argv[1:])
    if not q:
        skills = list_skills()
        print(f"{len(skills)} skills indexed")
        for s in skills[:10]:
            print(f"  [{s['category']}] {s['name']}: {s['description'][:60]}")
    else:
        name, excerpt = skill_answer(q)
        if name:
            print(f"BEST SKILL: {name}\n{excerpt}")
        else:
            hits = search_skills(q)
            print("MATCHES:" if hits else "NO MATCH")
            for h in hits:
                print(f"  {h['name']} ({h['score']}): {h['description'][:60]}")
