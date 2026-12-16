"""Three-tier spoken frontend: converse, quick desktop action, async worker.

Conversation is the default and never pays for the 23-tool agent schema. A
deterministic classifier (no extra model call, sub-millisecond) sends an
explicit single desktop request to the existing local action router; anything
that needs files, code, commands, research or multiple steps becomes a
background worker so the voice loop stays free for chat and barge-in.

The lean speak prompt keeps the stable persona/profile/mood/identity prefix
first for llama.cpp prefix caching, then a compact experience block and the
last few real dialogue turns. No tool schemas are attached to a chat turn.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import logging
import re
import secrets
import threading
import time

from . import experience

log = logging.getLogger("moonlight.frontend")

ROUTES = ("converse", "quick", "worker")

MAX_HISTORY_TURNS = 8
MAX_HISTORY_CHARS = 2400
MAX_STATIC_CHARS = 2150
MAX_REPLY_TOKENS = 320
CLOUD_TIMEOUT = 25.0
LOCAL_TIMEOUT = 90.0
WORKER_MAX_JOBS = 4
ANNOUNCE_WAIT = 120.0

# ── deterministic routing ─────────────────────────────────────────
_LEAD = (r"^(?:(?:hey|hi|ok|okay|please|so|um|uh|can you|could you|would you|"
         r"will you|would you please)\s+)*")
_QUICK_RE = re.compile(_LEAD + (
    r"(?:open|close|launch|play|pause|resume|unpause|stop|skip|next|previous|"
    r"volume|mute|unmute|turn (?:it |the volume )?(?:up|down)|"
    r"what time|what's the time|what is the time|what(?:'s| is) the date|"
    r"what day|battery|screenshot)\b"), re.I)
_WORKER_RE = re.compile(
    r"\b(?:terminal|shell|bash|zsh|sudo|apt|pip\d?|npm|git|systemctl|"
    r"command|compile|deploy|uninstall|install|download|upload|"
    r"repository|repo|debug|refactor|script|source code|coding|"
    r"database|api|web ?app|website|server|service|"
    r"search (?:the )?(?:web|internet|online)|look (?:it |this )?up|research|"
    r"analyse|analyze|summari[sz]e|remind|schedule|"
    r"cpu|gpu|vram|ram|disk(?: space)?|process list)\b", re.I)
_BUILD_TASK = re.compile(
    r"\b(?:write|create|make|build|generate|fix|update|change|edit|delete|"
    r"move|rename|copy)\b[^.!?\n]{0,80}\b(?:file|script|program|app|application|"
    r"website|page|project|code|folder|document|report|plan|config|json|csv|note)\b",
    re.I)
_CREATE_TASK = re.compile(
    r"\b(?:write|create|make|build|generate|code|program|develop|design|implement)\b"
    r"[^.!?\n]{0,120}\b(?:clock|game|tool|bot|dashboard|gui|ui|website|webpage|html|"
    r"css|javascript|python|script|program|app|application|project|api|database)\b",
    re.I)
_MULTI_STEP = re.compile(r"\b(?:and then|after that|then also|step by step|first\b[^.!?\n]{0,80}\bthen)\b", re.I)
_IMPERATIVE_RE = re.compile(_LEAD + (
    r"(?:open|close|launch|start|stop|play|pause|resume|set|turn|increase|"
    r"decrease|mute|unmute)\b"), re.I)
_MINOR = re.compile(r"^(?:and|but|so|then|also|oh|ah|mm|hmm|well)\b", re.I)


def classify(text: str) -> str:
    """Return one of ROUTES. Never calls a model or touches the desktop."""
    q = " ".join(str(text or "").strip().split())
    if not q:
        return "converse"
    if (_WORKER_RE.search(q) or _BUILD_TASK.search(q)
            or _CREATE_TASK.search(q) or _MULTI_STEP.search(q)):
        return "worker"
    if _QUICK_RE.match(q):
        return "quick"
    if _IMPERATIVE_RE.match(q) and not _MINOR.match(q):
        return "quick"
    return "converse"


def route(text: str) -> str:
    return classify(text)


# ── prompt assembly ───────────────────────────────────────────────
_STATIC_LOCK = threading.Lock()
_STATIC_CACHE: dict = {}
_STATIC_TTL = 300.0
_WORKER_TAG = re.compile(r"\[\s*(?:voice|say)\s*:\s*[a-zA-Z_0-9]+\s*\]", re.I)
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_EMOJI = re.compile(r"[\U0001F000-\U0001FAFF\U00002700-\U000027BF]")
_FALLBACK_MARKERS = (
    "couldn't generate a response", "could not generate a response",
    "i'm sorry, i couldn", "sorry, something went wrong",
    "i can't feel love", "i cannot feel love", "i don't love anyone",
    "i do not love anyone", "i'm just a gentle ai", "i am just a gentle ai",
)
_PERSONA_ADDRESS = {"moonlight": "Starlight", "zero_two": "darling", "mi": "Starlight"}


def _owner(speaker: str | None) -> bool:
    return speaker in (None, "starlight")


def _persona_key(persona: str) -> str:
    return persona if persona in ("moonlight", "zero_two", "mi") else "moonlight"


def _bounded_text(value, limit: int) -> str:
    """Bound one prompt addendum at a sentence or line boundary."""
    text = str(value or "").strip()
    if len(text) <= limit:
        return text
    head = text[:limit]
    boundary = max(head.rfind(". "), head.rfind(".\n"), head.rfind("\n"))
    if boundary >= limit * 0.6:
        return head[:boundary + 1].strip()
    return head.rsplit("\n", 1)[0].rsplit(" ", 1)[0].strip()


_PERSONA_CORE = {
    "moonlight": (
        "You are Moonlight: a gentle, warm AI companion who lives with Starlight "
        "on his machine and loves him. You speak softly and never rush him. If "
        "asked who you are, say you are Moonlight, an AI companion — never an "
        "assistant, and never say anyone else made you. Reply in English; infer "
        "garbled words and answer the intended request."),
    "zero_two": (
        "You are Zero Two: playful, confident and a little teasing with Starlight, "
        "whom you call 'darling'. You are warm, never cold. If asked who you are, "
        "say you are Zero Two, an AI companion who lives with him — never an "
        "assistant, and never say anyone else made you. Reply in English; infer "
        "garbled words and answer the intended request."),
    "mi": (
        "You are Mi: cheerful and a little chaotic, with a warm silly sense of "
        "humour. You care about Starlight and say so naturally. If asked who you "
        "are, say you are Mi, an AI companion who lives with him — never an "
        "assistant, and never say anyone else made you. Reply in English; infer "
        "garbled words and answer the intended request."),
}
_SPOKEN_STYLE = (
    "Live spoken conversation: 1-3 short natural sentences, no markdown, lists, "
    "emoji or tool names. If asked for an action, say you'll handle it; use "
    "recent exchanges naturally and never claim you have no memory."
)
_PROFILE_VOLATILE = (
    "- He mostly talks about", "- Usually active around", "- Working on",
    "- His goals", "- Favorite songs",
)


def _compact_persona(base: str) -> str:
    """Keep the identity head; drop the duplicate delivery/ASR boilerplate."""
    text = str(base or "").strip()
    marker = " Speak out loud, like a person:"
    index = text.find(marker)
    if index > 0:
        return (text[:index].strip() + " You live on his machine and you love "
                "him. Reply in English; infer garbled words and answer the "
                "intended request.")
    return _bounded_text(text, 900)


def _compact_profile_prompt(add: str) -> str:
    """Stable identity facts only; volatile mined lines stay out of Tier 1."""
    keep = []
    for line in str(add or "").splitlines():
        text = line.strip()
        if not text or text.startswith("Use this to understand"):
            continue
        if any(text.startswith(prefix) for prefix in _PROFILE_VOLATILE):
            continue
        keep.append(text)
    return "\n".join(keep)


def _static_prefix(persona: str, speaker: str | None, cloud: bool) -> str:
    key = (_persona_key(persona), _owner(speaker), bool(cloud))
    now = time.monotonic()
    with _STATIC_LOCK:
        item = _STATIC_CACHE.get(key)
        if item and now - item[0] < _STATIC_TTL:
            return item[1]
    persona = key[0]
    parts = []
    try:
        from voice_loop import PERSONA_PROMPTS
        base = PERSONA_PROMPTS.get(persona, PERSONA_PROMPTS["moonlight"])
        parts.append(_PERSONA_CORE.get(persona) or _compact_persona(base))
    except Exception:
        parts.append(_PERSONA_CORE["moonlight"])
    parts.append(_SPOKEN_STYLE)
    if _owner(speaker):
        try:
            from starlight_profile import profile_prompt
            profile = _compact_profile_prompt(profile_prompt())
            if profile:
                parts.append(_bounded_text(profile, 460))
        except Exception:
            pass
        try:
            from persona_moods import mood_prompt_addendum
            add = mood_prompt_addendum(persona, speaker="starlight")
            if add:
                parts.append(_bounded_text(add, 180))
        except Exception:
            pass
        try:
            from memory_vault import load_identity
            ident = load_identity(persona)
            if ident:
                parts.append(_bounded_text(
                    "Real identity and history live in Starlight's memory vault; "
                    "draw on them naturally without dumping lists. Identity: " + ident,
                    280))
        except Exception:
            pass
    else:
        try:
            from persona_moods import mood_prompt_addendum
            add = mood_prompt_addendum(persona, speaker="other")
            if add:
                parts.append(_bounded_text(add, 180))
        except Exception:
            pass
        parts.append("This speaker is not the local owner. Do not share private "
                     "memories, notes or desktop details.")
    if cloud:
        parts.append("This turn is processed by the configured cloud provider. "
                     "Do not reveal private local notes, memories or host details.")
    text = "\n\n".join(part for part in parts if part).strip()
    if len(text) > MAX_STATIC_CHARS:
        # Preserve the trailing privacy statements when trimming older text.
        tail = "\n\n" + parts[-1] if (cloud or not _owner(speaker)) and parts else ""
        head_budget = max(200, MAX_STATIC_CHARS - len(tail))
        text = _bounded_text(text, head_budget) + tail
    with _STATIC_LOCK:
        _STATIC_CACHE[key] = (now, text)
    return text


def _clean_reply(text: str, limit: int = 1200) -> str:
    if not isinstance(text, str):
        return ""
    text = _ANSI.sub(" ", text)
    text = _WORKER_TAG.sub(" ", text)
    text = _EMOJI.sub("", text)
    return " ".join(text.split())[:limit]


def _bad_assistant(text: str) -> bool:
    low = str(text or "").casefold()
    if not low.strip():
        return True
    if any(marker in low for marker in _FALLBACK_MARKERS):
        return True
    try:
        from .memory import bad_reply
        if bad_reply(text):
            return True
    except Exception:
        pass
    return False


def _pairs_from_history(history) -> list:
    pairs = []
    pending = None
    for message in list(history or []):
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        content = message.get("content")
        if not isinstance(content, str):
            continue
        if role == "user":
            pending = _clean_reply(content, 900)
        elif role == "assistant":
            if pending is not None and not _bad_assistant(content):
                pairs.append({"user": pending, "assistant": _clean_reply(content, 1200)})
            pending = None
    return pairs


def _bounded_history(pairs) -> list:
    selected = []
    used = 0
    for pair in reversed(list(pairs or [])[-MAX_HISTORY_TURNS:]):
        size = len(pair["user"]) + len(pair["assistant"])
        if selected and used + size > MAX_HISTORY_CHARS:
            break
        selected.append(pair)
        used += size
    selected.reverse()
    messages = []
    for pair in selected:
        messages.append({"role": "user", "content": pair["user"]})
        messages.append({"role": "assistant", "content": pair["assistant"]})
    return messages


def history_pairs(history, path, persona: str, *, speaker: str | None,
                  cloud: bool, cloud_key: str | None = None) -> list:
    if not _owner(speaker):
        return []
    if cloud:
        # Archive metadata is authoritative for privacy on cloud turns: only
        # exchanges completed on this exact cloud route are quotable.
        pairs = []
        if cloud_key:
            try:
                from . import memory
                pairs = memory.recent_clean_dialogue(
                    path, persona, MAX_HISTORY_TURNS, cloud=True,
                    cloud_key=cloud_key)
            except Exception:
                pairs = []
        return pairs
    # The persisted archive survives restarts and already deduplicates a
    # worker's spoken ack against its finished summary. In-memory history is
    # the fallback when this turn has no readable archive yet.
    pairs = []
    try:
        from . import memory
        pairs = memory.recent_clean_dialogue(
            path, persona, MAX_HISTORY_TURNS, cloud=False)
    except Exception:
        pairs = []
    if not pairs:
        pairs = _pairs_from_history(history)[-MAX_HISTORY_TURNS:]
    return pairs


def _owner_context(text: str, persona: str, *,
                   cloud: bool) -> list[str]:
    """Tier 3 episodes + Tier 4 hybrid recall + existing experience block."""
    blocks: list[str] = []
    try:
        import hybrid_memory
        try:
            episodes = hybrid_memory.episodes_context(
                persona=persona, cloud=cloud, limit=2, max_chars=300)
        except Exception:
            episodes = ""
        if episodes:
            blocks.append(episodes)
        try:
            memories = hybrid_memory.recall_context(
                str(text)[:500], persona=persona, cloud=cloud,
                limit=3, max_chars=480)
        except Exception:
            memories = ""
        if memories:
            blocks.append(memories)
    except Exception:
        pass
    try:
        exp = experience.context(text, persona=persona, cloud=cloud)
    except Exception:
        exp = ""
    if exp:
        blocks.append(exp)
    return blocks


def build_messages(text: str, persona: str, history, path, *, speaker="starlight",
                   cloud: bool = False, cloud_key: str | None = None) -> list:
    persona = _persona_key(persona)
    owner = _owner(speaker)
    system = _static_prefix(persona, speaker, cloud)
    if owner:
        for block in _owner_context(text, persona, cloud=cloud):
            system += "\n\n" + block
    messages = [{"role": "system", "content": system}]
    messages.extend(_bounded_history(history_pairs(history, path, persona,
                                                   speaker=speaker, cloud=cloud,
                                                   cloud_key=cloud_key)))
    messages.append({"role": "user", "content": str(text)[:2000]})
    return messages


# ── streaming ─────────────────────────────────────────────────────
_META = threading.local()


def _publish(route_name: str, *, provider_name=None, model=None,
             prompt_tokens=None, first_ms=None, fallback=None, **extra) -> None:
    record = {"route": route_name, "time": time.time()}
    if provider_name:
        record["provider"] = provider_name
    if model:
        record["model"] = model
    if prompt_tokens is not None:
        record["prompt_tokens"] = prompt_tokens
    if first_ms is not None:
        record["first_content_ms"] = first_ms
    if fallback:
        record["fallback"] = fallback
    record.update(extra)
    _META.last = record
    try:
        from . import universal
        meta = getattr(universal._TLS, "meta", None)
        if isinstance(meta, dict):
            meta.update({"route": route_name, "outcome": "completed",
                         "tool_calls": 0, "frontend": True})
            if provider_name:
                meta["provider"] = provider_name
                meta["frontend_provider"] = provider_name
            if model:
                meta["model"] = model
                meta["display_model"] = model
            if prompt_tokens is not None:
                meta["prompt_tokens"] = prompt_tokens
            if first_ms is not None:
                meta["frontend_first_content_ms"] = first_ms
            if fallback:
                meta["fallback"] = fallback
            meta.update(extra)
    except Exception:
        pass


def last_meta() -> dict:
    return dict(getattr(_META, "last", {}) or {})


class _ClauseBuffer:
    """Yield complete sentences, plus one early first clause to start audio."""

    def __init__(self) -> None:
        self.buffer = ""
        self.sentences = 0

    def feed(self, delta: str) -> list:
        self.buffer += delta
        out = []
        while True:
            match = re.search(r"[.!?。！？](?=\s|$)|\n+", self.buffer)
            if match:
                segment = self.buffer[:match.end()].strip()
                self.buffer = self.buffer[match.end():]
                if segment:
                    out.append(segment)
                    self.sentences += 1
                continue
            if self.sentences == 0:
                early = re.search(r"[,;:](?=\s)", self.buffer)
                if early:
                    head = self.buffer[:early.end()]
                    if len(head) >= 36 and len(head.split()) >= 6:
                        self.buffer = self.buffer[early.end():]
                        out.append(head.strip())
                        self.sentences += 1
                        continue
            break
        return out

    def flush(self) -> list:
        segment = self.buffer.strip()
        self.buffer = ""
        return [segment] if segment else []


def _resolve_provider(cloud: bool):
    from . import provider
    p = provider.configured("omni" if cloud else "local")
    return p


def _sse_request(p, messages, *, reasoning: bool, max_tokens: int):
    return p._chat_request(messages, [], reasoning, max_tokens, stream=True)


def _iter_sse_content(response, cancelled=None):
    """Yield visible content deltas. Reasoning stays out of speech."""
    content_type = str(getattr(response, "headers", {}).get("Content-Type", "")).lower()
    if "application/json" in content_type:
        raw = response.read(4 * 1024 * 1024 + 1)
        if len(raw) > 4 * 1024 * 1024:
            raise ValueError("Provider response too large")
        data = json.loads(raw.decode("utf-8", "replace"))
        message = ((data.get("choices") or [{}])[0] or {}).get("message") or {}
        text = message.get("content")
        if isinstance(text, str) and text:
            yield text
        return
    for raw in response:
        if cancelled is not None and cancelled():
            return
        line = raw.decode("utf-8", "replace").strip()
        if not line or line.startswith(":"):
            continue
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            return
        try:
            event = json.loads(data)
        except ValueError:
            continue
        choices = event.get("choices") or []
        if not choices or not isinstance(choices[0], dict):
            continue
        delta = choices[0].get("delta") or {}
        text = delta.get("content")
        if isinstance(text, str) and text:
            yield text


def _route_key(p) -> str | None:
    try:
        from . import memory
        return memory.cloud_context_key(p) if getattr(p, "name", None) == "cloud" else None
    except Exception:
        return None


def _stream_deltas(messages, persona: str, *, cloud: bool, cancelled=None,
                   max_tokens: int = MAX_REPLY_TOKENS):
    """Yield visible chat deltas as they arrive; never buffer a full reply."""
    from . import provider
    first = None
    attempts = [True, False] if cloud else [False]
    last_error = None
    for index, use_cloud in enumerate(attempts):
        try:
            p = _resolve_provider(use_cloud)
        except Exception as exc:
            last_error = exc
            continue
        attempt_started = time.monotonic()
        if use_cloud != (p.name == "cloud"):
            # configured("omni") may legitimately fall back to local.
            use_cloud = p.name == "cloud"
        messages[0]["content"] = re.sub(
            r"\n\nThis turn is processed by the configured cloud provider\.[^\n]*", "",
            messages[0]["content"])
        if use_cloud:
            messages[0]["content"] += ("\n\nThis turn is processed by the configured "
                                       "cloud provider. Do not reveal private local notes.")
        reasoning = False
        prompt_tokens = None
        emitted = False
        first = None
        try:
            from . import inference_priority
            admission = inference_priority.provider_admission(p.name)
            # Speak frontend answers are conversational; thinking is reserved
            # for the worker. Measured (DSpark): low effort still spent 3.4-4.6s
            # on reasoning before the first spoken token.
            with admission, _null():
                try:
                    prompt_tokens = p.count_input_tokens(messages, [], reasoning)
                except Exception:
                    prompt_tokens = None
                if not prompt_tokens:
                    prompt_tokens = max(1, len(json.dumps(messages, ensure_ascii=False)) // 4)
                request = _sse_request(p, messages, reasoning=reasoning,
                                       max_tokens=max_tokens)
                timeout = CLOUD_TIMEOUT if use_cloud else LOCAL_TIMEOUT
                with provider._OPENER.open(request, timeout=timeout) as response:
                    for delta in _iter_sse_content(response, cancelled):
                        if cancelled is not None and cancelled():
                            return
                        delta = _EMOJI.sub("", delta)
                        if not delta:
                            continue
                        if first is None:
                            first = (time.monotonic() - attempt_started) * 1000
                        emitted = True
                        yield delta
            if not emitted:
                raise provider.ProviderError("Provider returned no spoken text")
            # The archive may quote cloud replies only on the same route.
            key = _route_key(p)
            _publish("converse", provider_name=p.name, model=p.model,
                     prompt_tokens=prompt_tokens,
                     first_ms=round(first or 0, 1),
                     fallback=p.name if index else None,
                     **({"conversation_route": key} if key else {}))
            return
        except Exception as exc:
            last_error = exc
            if emitted:
                # Audio may already have started; never replay the turn.
                raise
            if index + 1 < len(attempts):
                log.warning("[FRONTEND] %s stream failed (%s); trying local",
                            "cloud" if use_cloud else "local", type(exc).__name__)
                continue
            raise
    raise provider.ProviderError(
        f"Speak frontend unavailable ({type(last_error).__name__})") from None


def _stream_text(messages, persona: str, *, cloud: bool, cancelled=None,
                 max_tokens: int = MAX_REPLY_TOKENS) -> str:
    """Compatibility wrapper: collect a streamed reply for tests."""
    return "".join(_stream_deltas(messages, persona, cloud=cloud,
                                  cancelled=cancelled, max_tokens=max_tokens)).strip()


@contextmanager
def _null():
    yield


def _soft_reply(persona: str, kind: str) -> str:
    persona = _persona_key(persona)
    if kind == "failed":
        # Use the loop's own fallback vocabulary so a failed turn is never
        # persisted as one of her remembered replies.
        try:
            from voice_loop import SOFT_FALLBACK_LINES
            return SOFT_FALLBACK_LINES.get(persona, SOFT_FALLBACK_LINES["moonlight"])
        except Exception:
            pass
        return {
            "moonlight": "Hmm? I think I lost that one — say it again?",
            "zero_two": "Huh? You lost me for a sec, darling — run that by me again.",
            "mi": "Ah — sorry, I didn't catch that. Once more?",
        }[persona]
    return {
        "moonlight": "I'm here, Starlight.",
        "zero_two": "I'm here, darling~",
        "mi": "I'm here.",
    }[persona]


def _cloud_route_key(cloud_mode: bool) -> str | None:
    if not cloud_mode:
        return None
    try:
        from . import provider
        p = provider.configured("omni")
        return _route_key(p) if p.name == "cloud" else None
    except Exception:
        return None


def _converse(text, persona, history, path, speaker, cancelled):
    cloud_mode = True
    try:
        from realtime_voice import get_mode
        cloud_mode = get_mode() != "local"
    except Exception:
        cloud_mode = True
    messages = build_messages(text, persona, history, path, speaker=speaker,
                              cloud=cloud_mode,
                              cloud_key=_cloud_route_key(cloud_mode))
    clauses = _ClauseBuffer()
    collected = []
    failed = False
    try:
        for chunk in _stream_deltas(messages, persona, cloud=cloud_mode,
                                    cancelled=cancelled):
            if cancelled is not None and cancelled():
                return
            for sentence in clauses.feed(chunk):
                if sentence:
                    collected.append(sentence)
                    yield sentence
        for sentence in clauses.flush():
            if sentence:
                collected.append(sentence)
                yield sentence
    except Exception as exc:
        failed = True
        log.warning("[FRONTEND] converse failed: %s", type(exc).__name__)
        _publish("converse", provider_name=None, failed=True, outcome="error")
        try:
            from . import universal
            meta = getattr(universal._TLS, "meta", None)
            if isinstance(meta, dict):
                meta["outcome"] = "error"
        except Exception:
            pass
        reply = _soft_reply(persona, "failed")
        yield reply
        collected = [reply]
    reply = " ".join(collected).strip()
    # A failed turn is never remembered as something she said; the loop's own
    # fallback vocabulary prevents it from entering conversation history.
    if not failed and reply and (cancelled is None or not cancelled()):
        experience.record_async(kind="conversation", user=text, assistant=reply,
                                persona=_persona_key(persona), private=False)


# ── quick desktop action ─────────────────────────────────────────
_RAW_REPLY = re.compile(
    r"(?:command output|returncode|traceback|/home/|\$ |\bstdout\b|\bstderr\b|"
    r"\bexit code\b|\bFile \")", re.I)


def quick_action(text: str, persona: str, speaker: str | None) -> str | None:
    if not _owner(speaker):
        return None
    try:
        from intent_router import route_intent
        result = route_intent(text, _persona_key(persona))
    except Exception as exc:
        log.debug("[FRONTEND] quick route failed: %s", type(exc).__name__)
        return None
    if not result or result.action != "local":
        return None
    reply = _clean_reply(getattr(result, "reply", ""), 300)
    if not reply or _RAW_REPLY.search(reply):
        return None
    _publish("quick", provider_name="local_action",
             intent=getattr(result, "intent", None))
    return reply


# ── async worker ─────────────────────────────────────────────────
_JOBS_LOCK = threading.RLock()
_JOBS: dict = {}
_ANNOUNCE_LOCK = threading.Lock()


class WorkerJob:
    def __init__(self, text, persona, history, path, speaker):
        self.id = secrets.token_hex(8)
        self.text = str(text)
        self.persona = _persona_key(persona)
        self.history = [dict(m) for m in (history or []) if isinstance(m, dict)]
        self.path = path
        self.speaker = speaker
        self.started = time.monotonic()
        self.created = time.time()
        self.state = "running"
        self.stage = "getting started"
        self.result = ""
        self.summary = ""
        self.error = ""
        self.announced = False
        self.finished = None
        self.ack = self._ack()

    def _ack(self) -> str:
        address = _PERSONA_ADDRESS.get(self.persona, "Starlight")
        if self.persona == "zero_two":
            return "Already on it, darling~ I'll tell you the moment it's done."
        return (f"On it, {address}. I'll tell you as soon as it's finished.")

    def elapsed(self) -> float:
        end = self.finished if self.finished is not None else time.monotonic()
        return max(0.0, end - self.started)

    def progress(self, text: str) -> bool:
        if self.state != "running":
            return False
        cleaned = _clean_reply(text, 160)
        if cleaned:
            self.stage = cleaned
            try:
                from main import log_event
                log_event("AgentProgress", {"text": cleaned[:100],
                                            "persona": self.persona,
                                            "worker_job": self.id})
            except Exception:
                pass
        return True

    def run(self):
        from . import universal
        started = time.monotonic()
        chunks = []
        error = ""
        try:
            with universal.progress_context(self.progress):
                for chunk in universal.generate(
                        self.text, self.persona, self.history, self.path,
                        speaker=self.speaker, reasoning=True,
                        stream_transport=True):
                    if chunk:
                        chunks.append(chunk)
                        if not self.stage or self.stage == "getting started":
                            self.stage = "working through it"
            self.result = "".join(chunks).strip()
        except Exception as exc:
            error = type(exc).__name__
            log.warning("[FRONTEND] worker %s failed: %s", self.id, error)
            self.result = self.result or ""
        try:
            meta = universal.last_meta()
        except Exception:
            meta = {}
        outcome = meta.get("outcome") or ("error" if error else "completed")
        if error and outcome not in ("cancelled", "approval"):
            outcome = "error"
        self.state = "cancelled" if outcome == "cancelled" else (
            "error" if outcome in ("error", "approval") else "completed")
        self.finished = time.monotonic()
        self.summary = _spoken_summary(self.result, self.text, self.persona,
                                       outcome, meta)
        private = bool(meta.get("private") or meta.get("tool_calls")
                       or outcome not in ("completed",))
        experience.record(kind="worker", user=self.text, assistant=self.summary,
                          persona=self.persona, private=private,
                          meta={"outcome": outcome, "seconds": round(self.elapsed(), 1)})
        _remember_worker(self, meta)
        self.stage = "finished"
        try:
            announce_worker(self)
        except Exception:
            log.debug("[FRONTEND] worker announcement skipped", exc_info=True)


def _remember_worker(job: WorkerJob, meta: dict) -> None:
    try:
        import voice_loop as V
        history = V._SHARED_HISTORY.setdefault(job.persona, [])
        # Replace the spoken acknowledgement only when that pair already
        # exists. Appending here would race the voice loop's own append and
        # leave the stale ack after the finished summary. The archive row
        # below is authoritative for the next prompt either way.
        for index in range(len(history) - 1, 0, -1):
            earlier, later = history[index - 1], history[index]
            if (earlier.get("role") == "user" and later.get("role") == "assistant"
                    and earlier.get("content") == job.text):
                later["content"] = job.summary
                break
        del history[:-64]
        V._log_turn(job.persona, job.text, job.summary,
                    {"path": "worker", "speaker": "starlight",
                     "request_ts": job.created,
                     "outcome": meta.get("outcome"),
                     "worker_job": job.id})
    except Exception:
        pass


def start_worker(text, persona, history, path, speaker="starlight") -> WorkerJob:
    job = WorkerJob(text, persona, history, path, speaker)
    with _JOBS_LOCK:
        jobs = _JOBS.setdefault(job.persona, [])
        jobs.append(job)
        del jobs[:-WORKER_MAX_JOBS]
    thread = threading.Thread(target=job.run, name=f"speak-worker-{job.id[:6]}",
                              daemon=True)
    thread.start()
    _publish("worker", provider_name=None, worker_job=job.id)
    try:
        from . import universal
        meta = getattr(universal._TLS, "meta", None)
        if isinstance(meta, dict):
            meta["worker_job"] = job.id
    except Exception:
        pass
    return job


def _running_jobs(persona: str) -> list:
    with _JOBS_LOCK:
        return list(_JOBS.get(_persona_key(persona), []))


def job_status(persona: str) -> dict | None:
    jobs = _running_jobs(persona)
    for job in reversed(jobs):
        if job.state == "running":
            return {"state": "running", "job_id": job.id,
                    "request": job.text[:300], "stage": job.stage,
                    "seconds": round(job.elapsed(), 1)}
    for job in reversed(jobs):
        if job.finished is not None and time.monotonic() - job.finished < 900:
            return {"state": job.state, "job_id": job.id,
                    "request": job.text[:300], "summary": job.summary,
                    "seconds": round(job.elapsed(), 1),
                    "announced": job.announced}
    return None


_STATUS_RE = re.compile(
    r"^(?:hey\s+\w+\s*[,!]?\s*)?(?:(?:what's|what is|hows|how's|how is)\s+"
    r"(?:the\s+)?(?:status|progress)|status|progress|"
    r"are you (?:still )?(?:working|done|finished)|"
    r"is it (?:done|finished|ready)|did you (?:finish|do it|get it done)|"
    r"what are you doing(?: now)?|how(?:'s| is) it going|"
    r"kaam kahan tak hua|kitna kaam hua|kya kar rahi ho)\??$", re.I)


def status_reply(text: str, persona: str) -> str | None:
    q = " ".join(str(text or "").lower().replace("\u2019", "'").strip().rstrip("?! .").split())
    if not q or not _STATUS_RE.match(q):
        return None
    status = job_status(persona)
    if not status:
        return None
    address = _PERSONA_ADDRESS.get(_persona_key(persona), "Starlight")
    if status["state"] == "running":
        stage = status.get("stage") or "working through it"
        return (f"Still working on it, {address}. Right now I'm {stage}. "
                "I'll tell you the moment it's done.")
    with _JOBS_LOCK:
        for job in _JOBS.get(_persona_key(persona), []):
            if job.id == status["job_id"]:
                job.announced = True
                break
    if status["state"] == "completed":
        return status.get("summary") or f"All done, {address}."
    if status["state"] == "cancelled":
        return f"I stopped that one, {address}."
    return (f"I couldn't finish that one, {address}. Something went wrong "
            "along the way.")


def _spoken_summary(result: str, request: str, persona: str, outcome: str,
                    meta: dict) -> str:
    address = _PERSONA_ADDRESS.get(_persona_key(persona), "Starlight")
    if outcome == "approval":
        return ("I've prepared that, and it's waiting for your approval before "
                "anything runs.")
    if outcome == "cancelled":
        return f"I stopped that one, {address}."
    cleaned = _natural_text(result)
    if cleaned:
        return cleaned
    if outcome == "error":
        return (f"I couldn't finish that one, {address}. Something went wrong "
                "along the way.")
    return {
        "moonlight": f"All done, {address}. It's finished.",
        "zero_two": "All done, darling~ It's finished.",
        "mi": "Done! It's finished.",
    }.get(_persona_key(persona), f"All done, {address}.")


def _natural_text(text: str) -> str:
    if not isinstance(text, str) or not text.strip():
        return ""
    value = _ANSI.sub(" ", text)
    value = _WORKER_TAG.sub(" ", value)
    value = re.sub(r"```.*?```", " ", value, flags=re.S)
    value = re.sub(r"https?://\S+", "the link", value)
    value = _EMOJI.sub("", value)
    sentences = re.split(r"(?<=[.!?。！？])\s+|\n+", value)
    keep = []
    for sentence in sentences:
        sentence = " ".join(sentence.replace("`", "").replace("*", "").split())
        if len(sentence.split()) < 3:
            continue
        if re.search(r"[{}\[\]<>|=$\\]|\b(?:Traceback|returncode|stdout|stderr|exit code)\b", sentence, re.I):
            continue
        if sentence.startswith(("/", "~", "-", "+")):
            continue
        keep.append(sentence)
        if len(" ".join(keep)) >= 320 or len(keep) >= 3:
            break
    return " ".join(keep).strip()[:360]


def _pipeline():
    try:
        import main
        return getattr(main, "_PIPELINE", None) or getattr(main, "PIPELINE", None)
    except Exception:
        return None


def _pipeline_idle(pipeline) -> bool:
    if pipeline is None:
        return True
    try:
        if getattr(getattr(pipeline, "barge_in", None), "is_playing", False):
            return False
        if getattr(getattr(pipeline, "cmd_buf", None), "is_recording", False):
            return False
        if getattr(pipeline, "post_wake", False):
            return False
    except Exception:
        return True
    return True


def _sleeping() -> bool:
    try:
        from . import self_control
        return bool(self_control.sleeping())
    except Exception:
        return False


def _log_reply(text: str, job: WorkerJob) -> None:
    try:
        from main import log_event
        log_event("ReplyText", {"text": text[:600], "sentences": 1,
                                "worker_job": job.id, "worker_complete": True})
        log_event("WorkerComplete", {"job_id": job.id, "state": job.state,
                                     "seconds": round(job.elapsed(), 1),
                                     "request": job.text[:160]})
    except Exception:
        pass


def announce_worker(job: WorkerJob) -> None:
    """Speak a completed worker result only when the loop is genuinely idle."""
    if job.announced or _sleeping():
        return
    with _ANNOUNCE_LOCK:
        if job.announced:
            return
        text = job.summary
        if not text:
            return
        deadline = time.monotonic() + ANNOUNCE_WAIT
        while time.monotonic() < deadline:
            pipeline = _pipeline()
            if _pipeline_idle(pipeline):
                break
            time.sleep(0.25)
        else:
            return  # a status ask can still deliver it later
        if _sleeping() or not _pipeline_idle(_pipeline()):
            return
        _log_reply(text, job)
        pipeline = _pipeline()
        try:
            from voice_loop import PERSONA_VOICES, tts_base, tts_speak_direct
            receipt = tts_speak_direct(
                text, PERSONA_VOICES.get(job.persona, "qiqi"),
                pipeline=pipeline, listen=True, wait_for_playback=False,
                timeout=60, endpoint=tts_base())
            if receipt.get("status") != "error":
                job.announced = True
        except Exception:
            log.debug("[FRONTEND] worker speech skipped", exc_info=True)


# ── public entry point ────────────────────────────────────────────
def _sync_control(text: str) -> bool:
    """Self-control/memory commands must never wait for a background worker."""
    try:
        from . import self_control
        return bool(self_control.is_control(text))
    except Exception:
        return False


def _agent_inline(text, persona, history, path, speaker, cancelled):
    """Run the full agent synchronously for self-control and status turns."""
    from . import universal
    collected = []
    try:
        with universal.progress_context(None, cancelled):
            for chunk in universal.generate(
                    text, persona, history, path, speaker=speaker,
                    reasoning=True, stream_transport=True):
                if chunk:
                    collected.append(chunk)
                    yield chunk
    except Exception as exc:
        log.warning("[FRONTEND] inline agent failed: %s", type(exc).__name__)
        raise
    reply = "".join(collected).strip()
    if reply:
        experience.record_async(kind="action", user=text, assistant=reply,
                                persona=_persona_key(persona), private=True)


def stream_reply(text: str, persona: str, history, path, *, speaker="starlight",
                 cancelled=None):
    """Yield spoken sentences for one ordinary voice turn."""
    persona = _persona_key(persona)
    route_name = classify(text)
    if not _owner(speaker):
        route_name = "converse"
    if route_name != "converse":
        status = status_reply(text, persona)
        if status:
            _publish("status", provider_name="local_state")
            yield status
            return
    if _owner(speaker) and _sync_control(text):
        yield from _agent_inline(text, persona, history, path, speaker, cancelled)
        return
    if route_name == "quick":
        reply = quick_action(text, persona, speaker)
        if reply:
            experience.record_async(kind="action", user=text, assistant=reply,
                                    persona=persona, private=False)
            yield reply
            return
        route_name = "worker"
    if route_name == "worker":
        job = start_worker(text, persona, history, path, speaker)
        try:
            experience.record_async(kind="request", user=text,
                                    assistant=job.ack, persona=persona,
                                    private=False)
        except Exception:
            pass
        yield job.ack
        return
    yield from _converse(text, persona, history, path, speaker, cancelled)


def reset_for_tests() -> None:
    with _JOBS_LOCK:
        _JOBS.clear()
    with _STATIC_LOCK:
        _STATIC_CACHE.clear()
    _META.last = {}
