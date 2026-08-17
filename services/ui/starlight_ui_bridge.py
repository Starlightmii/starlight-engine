#!/usr/bin/env python3
"""Starlight UI Bridge — thin browser UI over the existing Starlight Memories stack.

Single-writer rule: this bridge NEVER writes to the vault. It only:
  - searches memory via scripts/wiki_tool.py search-catalog (read-only)
  - streams chat completions from the machine's real LLM endpoint (omniroute :20128/v1)
Serves a minimal web UI on the same port.
"""
import os
import subprocess
from pathlib import Path

import httpx
from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

HOME = Path.home()
VAULT = HOME / "Documents" / "Starlight Memories"
WIKI_TOOL = VAULT / "scripts" / "wiki_tool.py"
BRIDGE = VAULT / "scripts" / "memory_bridge.sh"

LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "http://localhost:20128/v1")
LLM_MODEL = os.environ.get("LLM_MODEL", "auto/best-reasoning")

app = FastAPI(title="Starlight UI Bridge")


class ChatRequest(BaseModel):
    message: str
    use_memory: bool = True


class SearchRequest(BaseModel):
    query: str


def search_memory(query: str) -> str:
    """Read-only catalog search through the vault's own tool."""
    try:
        r = subprocess.run(
            ["python3", str(WIKI_TOOL), "search-catalog", "--query", query],
            capture_output=True, text=True, timeout=30,
            cwd=str(VAULT),
        )
        return r.stdout.strip() or r.stderr.strip()
    except Exception as e:  # noqa: BLE001
        return f"[memory search failed: {e}]"


@app.get("/")
def index():
    return FileResponse(Path(__file__).parent / "index.html")


@app.get("/health")
def health():
    llm_ok = False
    try:
        r = httpx.get(f"{LLM_BASE_URL}/models", timeout=5)
        llm_ok = r.status_code == 200
    except Exception:  # noqa: BLE001
        pass
    return {
        "status": "ok",
        "llm_base_url": LLM_BASE_URL,
        "model": LLM_MODEL,
        "llm_reachable": llm_ok,
        "vault": str(VAULT),
        "vault_exists": VAULT.exists(),
    }


@app.post("/memory/search")
def memory_search(req: SearchRequest):
    return {"query": req.query, "result": search_memory(req.query)}


@app.post("/chat")
async def chat(req: ChatRequest):
    system = (
        "You are Starlight's local agent. You have access to the Starlight Memories "
        "knowledge vault. Be concise and direct. Do not invent file writes."
    )
    messages = [{"role": "system", "content": system}]
    if req.use_memory:
        ctx = search_memory(req.message)
        if ctx and "failed" not in ctx:
            messages.append({
                "role": "system",
                "content": f"Relevant vault notes (read-only):\n{ctx}",
            })
    messages.append({"role": "user", "content": req.message})

    async with httpx.AsyncClient(timeout=180) as client:
        resp = await client.post(
            f"{LLM_BASE_URL}/chat/completions",
            json={"model": LLM_MODEL, "messages": messages, "stream": False},
            headers={"Content-Type": "application/json"},
        )
        resp.raise_for_status()
        data = resp.json()

    try:
        answer = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError):
        answer = f"[unexpected LLM response: {str(data)[:500]}]"
    return {"answer": answer}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("PORT", "4100")))
