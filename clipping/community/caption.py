"""Our own caption for a community post (owner 2026-12-08): line 1 caption, line 2 blank, line 3 'handle (yt)'.
With an LLM key the line is written fresh from the post; without one it's built from a small set of our own
phrasings around the post's topic, never the original sentence."""

from __future__ import annotations

import hashlib
import re

from clipping.packaging.write import similar, source_credit

_EMOJI = re.compile("[\U0001f000-\U0001faff\U00002600-\U000027bf\U0001f900-\U0001f9ff‍️←-⇿⬀-⯿]+")
_GTA = re.compile(r"\b(in|for|of)?\s*(grand theft auto|gta)\s*(vi|6)\b\??", re.I)
_TAIL = re.compile(
    r"\s*(,|\band\b|-|—|:|\()\s*(exactly |also )?(where|how|the \d+|what|which|why|when|plus)\b.*$", re.I
)


def topic(text: str) -> tuple[str, str]:
    """(kind, topic): kind is howto | question | list | statement."""
    t = _EMOJI.sub("", text or "").strip()
    t = re.sub(r"https?://\S+|#\w+|@\w+", "", t)
    t = t.split("\n")[0].strip()
    question = t.endswith("?")
    howto = bool(re.match(r"how to\b", t, re.I))
    t = _GTA.sub(" ", t)
    t = _TAIL.sub("", t)
    t = re.sub(r"\s+", " ", t).strip(" ,.!?-:")
    listy = bool(re.match(r"(every|all|the best|best|top)?\s*\d+\b|(every|all)\b", t, re.I))
    if howto:
        t = re.sub(r"^how to\s+", "", t, flags=re.I)
        kind = "howto"
    elif question:
        kind = "question"
    elif listy:
        t = re.sub(r"^(every|all|the best|best|top)\s+", "", t, flags=re.I)
        t = re.sub(r"^\d+\s+", "", t)
        t = re.sub(r"^(every|all)\s+", "", t, flags=re.I)
        kind = "list"
    else:
        kind = "statement"
    t = re.sub(r"\s+", " ", t).strip(" ,.!?-:")
    if t.isupper():
        t = t.lower()
    if kind == "list":
        t = pluralize_head(t)
    first = t.split(" ")[0].lower() if t else ""
    if len(t) > 1 and t[0].isupper() and t[1].islower() and first not in _PROPER:
        t = t[0].lower() + t[1:]  # 'Dogs mourn…' reads mid-sentence; acronyms and proper caps stay
    return kind, t


_PROPER = {
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
    "jason",
    "lucia",
    "vice",
    "leonida",
    "rockstar",
    "port",
    "miami",
    "easter",
}
_HEAD_END = re.compile(r"\s(ranked|by|for|to|that|with|you|from|on|at|near|worth)\b", re.I)


def _plural(w: str) -> str:
    lw = w.lower()
    if lw.endswith("s") or not lw.isalpha():
        return w
    if lw.endswith("y") and len(lw) > 1 and lw[-2] not in "aeiou":
        return w[:-1] + ("IES" if w.isupper() else "ies")
    if lw.endswith(("x", "ch", "sh")):
        return w + ("ES" if w.isupper() else "es")
    return w + ("S" if w.isupper() else "s")


def pluralize_head(t: str) -> str:
    """'permanent stat boost' -> 'permanent stat boosts'; 'mission ranked by difficulty' -> 'missions ranked by…'."""
    m = _HEAD_END.search(t)
    head, rest = (t[: m.start()], t[m.start() :]) if m else (t, "")
    words = head.split()
    if words:
        words[-1] = _plural(words[-1])
    return " ".join(words) + rest


TEMPLATES = {
    "list": [
        "Save this one: {topic} in GTA 6 📌",
        "{Topic} in GTA 6, all {n} in one place 🗺️",
        "Don't miss these {topic} in GTA 6 👀",
        "Quick GTA 6 guide: {topic} ➡️",
        "{Topic} in GTA 6, swipe through all {n} ➡️",
    ],
    "howto": [
        "Here's how to {topic} in GTA 6 👇",
        "GTA 6 tip: how to {topic} ➡️",
        "Step by step: how to {topic} in GTA 6 📌",
    ],
    "question": [
        "{Topic} in GTA 6? Swipe to see 👀",
        "Is it real? {topic} in GTA 6 👇",
    ],
    "statement": [
        "{Topic} in GTA 6 👀",
        "Did you know? {topic} in GTA 6",
        "GTA 6 detail most players miss: {topic} 👀",
    ],
}


def our_line(text: str, n: int, seed: str = "") -> str:
    kind, t = topic(text)
    if not t:
        t, kind = "this one", "statement"
    opts = TEMPLATES[kind]
    if n < 2:
        opts = [o for o in opts if "{n}" not in o] or opts
    start = int(hashlib.sha256((seed or text).encode()).hexdigest()[:8], 16)
    best = None
    for k in range(len(opts)):
        o = opts[(start + k) % len(opts)]
        line = o.format(topic=t, Topic=t[:1].upper() + t[1:], n=n)
        line = re.sub(r"\s+", " ", line).strip()
        if similar(line.lower(), (text or "").lower()) < 0.6:  # never close to their own wording
            return line
        best = best or line
    return best


def llm_line(text: str, n: int, c=None) -> str | None:
    from clipping.llm import client as llm

    if not llm.available():
        return None
    d = llm.call_json(
        "Write a fresh one-line social caption (max 90 characters, at most one emoji) for a GTA 6 guide/gameplay "
        f"carousel of {n} slides. The original poster wrote: {text!r}. Say what the slides show in your own words; "
        "do not reuse their sentence, no hashtags, no @handles, no channel names. "
        'Return {"caption": str}.',
        system="You write short, natural captions for a GTA 6 fan page.",
        max_tokens=200,
        c=c,
    )
    cap = ((d or {}).get("caption") or "").strip().strip('"')
    if not cap or "@" in cap or "#" in cap or similar(cap.lower(), (text or "").lower()) >= 0.6:
        return None
    return cap[:150]


def caption(text: str, handle: str, n: int, c=None, seed: str = "") -> str:
    line = llm_line(text, n, c) or our_line(text, n, seed)
    return f"{line}\n\n{source_credit(handle, 'youtube')}"
