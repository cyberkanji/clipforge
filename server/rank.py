"""Clip ranking: heuristic AI-editor pass + optional local/OAI LLM refinement."""
from __future__ import annotations

import json
import math
import re
from typing import Any

import httpx

from .textutils import (
    BAD_OPENERS,
    GREETING_RES,
    INTRO_RES,
    PAYOFF_RES,
    SPONSOR_RES,
    clean_word,
    fmt_clock,
    join_words,
)

ENERGY_HOP = 0.25

STRONG_WORDS = {
    "never", "always", "biggest", "worst", "best", "secret", "truth", "mistake",
    "crazy", "insane", "shocking", "unbelievable", "actually", "really", "literally",
    "nobody", "everyone", "everything", "money", "rich", "free", "million", "billion",
    "thousand", "percent", "stop", "warning", "important", "dangerous", "problem",
    "solution", "hack", "trick", "wrong", "right", "hard", "impossible", "changed",
    "learned", "failed", "success", "win", "lose", "fear", "love", "hate", "regret",
    "why", "how", "what", "if", "imagine", "listen", "honestly", "finally", "proven",
}
QUESTION_STARTERS = {
    "what", "why", "how", "when", "where", "who", "which", "do", "did", "does",
    "have", "has", "can", "could", "is", "are", "was", "were", "would", "should",
    "will", "am",
}
TRAILING_STOP = {
    "and", "but", "or", "so", "because", "of", "to", "with", "for", "the", "a",
    "an", "that", "which", "if", "when", "as", "in", "on", "at", "by", "from",
}
PROMPT_STOP = {
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "with", "about",
    "that", "this", "what", "when", "where", "how", "find", "clips", "clip",
    "moments", "moment", "best", "top", "most", "from", "me", "my", "is", "are",
    "be", "it", "as", "at", "by", "any", "some", "video", "videos", "parts",
}

_SPONSOR_RE = SPONSOR_RES
_GREET_RE = GREETING_RES
_INTRO_RE = INTRO_RES
_PAYOFF_RE = PAYOFF_RES
_WORD_RE = re.compile(r"[a-z0-9']+")
_NUM_RE = re.compile(r"\b\d[\d,.]*%?\b|\$\s?\d|\b(one|two|three|four|five|six|seven|eight|nine|ten|hundred|thousand|million|billion)\b", re.I)


def _energy_mean(energy: list[float], s: float, e: float) -> float:
    if not energy:
        return 0.5
    i0 = max(0, int(s / ENERGY_HOP))
    i1 = min(len(energy), max(i0 + 1, int(math.ceil(e / ENERGY_HOP))))
    chunk = energy[i0:i1]
    return sum(chunk) / max(1, len(chunk))


def _any_match(patterns, text: str) -> bool:
    return any(p.search(text) for p in patterns)


def _prompt_tokens(prompt: str) -> list[str]:
    toks = [t for t in _WORD_RE.findall((prompt or "").lower()) if len(t) >= 3 and t not in PROMPT_STOP]
    return list(dict.fromkeys(toks))


def _title_from(text: str, max_words: int = 8, max_chars: int = 56) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    words = text.split()
    while words and clean_word(words[0]) in {"so", "and", "but", "well", "okay", "ok", "yeah", "um", "uh", "like", "right", "now", "basically", "actually", "honestly"}:
        if len(words) <= 3:
            break
        words = words[1:]
    out: list[str] = []
    for w in words:
        if len(out) >= max_words:
            break
        if len(" ".join(out + [w])) > max_chars and out:
            break
        out.append(w)
    title = " ".join(out).rstrip(",;:- ")
    title = re.sub(r"[.?!]+$", "", title).strip(" ,;:-")
    if title:
        title = title[0].upper() + title[1:]
    return title or (text[:max_chars] or "Untitled moment")


def _compose_reason(f: dict, prompt: str) -> str:
    parts = []
    if f["question_open"]:
        parts.append("opens on a question")
    elif f["hook"] >= 0.5:
        parts.append("strong hook in the first line")
    if f["energy_z"] >= 0.45:
        parts.append("high vocal energy")
    if f["numbers"] >= 2:
        parts.append("concrete numbers")
    if f["payoff"] >= 0.5:
        parts.append("clean payoff")
    if prompt and f["topic"] > 0:
        parts.append("matches your brief")
    if not parts:
        parts.append("self-contained story with a clear point")
    return " - ".join(parts[:4]).capitalize() + "."


def _coerce_config(settings: dict | None) -> dict:
    s = settings or {}
    return {
        "provider": s.get("ai_provider") or "offline",
        "base_url": (s.get("ai_base_url") or "").rstrip("/"),
        "model": s.get("ai_model") or "",
        "api_key": s.get("ai_api_key") or "",
    }


# ---------------------------------------------------------------------------
# Heuristic editor
# ---------------------------------------------------------------------------

def heuristic_clips(
    words: list[dict],
    sentences: list[dict],
    energy: list[float],
    duration: float,
    prompt: str = "",
    max_clips: int = 15,
    lang: str | None = None,
) -> list[dict]:
    if not words or not sentences:
        return []
    n = len(sentences)
    ptokens = _prompt_tokens(prompt)

    global_energy = sum(energy) / len(energy) if energy else 0.5
    e_sorted = sorted(energy) if energy else [0.5]
    e_p90 = e_sorted[min(len(e_sorted) - 1, int(len(e_sorted) * 0.9))] or 0.5

    # per-sentence pre-computed features
    feats = []
    for sen in sentences:
        text = sen["text"]
        low = text.lower()
        ws = [clean_word(w) for w in text.split()]
        first = ws[0] if ws else ""
        wc = max(1, len(ws))
        numbers = len(_NUM_RE.findall(text))
        strong = sum(1 for w in ws if w in STRONG_WORDS)
        fillers = sum(1 for w in ws if w in {"um", "uh", "umm", "uhh", "uhm", "erm", "er", "like", "hmm"})
        topic = 0
        if ptokens:
            tl = low
            topic = sum(1 for t in ptokens if t in tl)
            # stem-ish: match prefix for words ending in common suffixes
            if topic == 0:
                topic = sum(1 for t in ptokens if len(t) >= 5 and t[:5] in tl)
        feats.append(
            {
                "wc": wc,
                "dur": max(0.3, sen["e"] - sen["s"]),
                "first": first,
                "question": ("?" in text) or (first in QUESTION_STARTERS and wc <= 14),
                "exclaim": "!" in text,
                "numbers": numbers,
                "strong": strong,
                "fillers": fillers,
                "sponsor": _any_match(_SPONSOR_RE, low),
                "greet": _any_match(_GREET_RE, low) or _any_match(_INTRO_RE, low),
                "payoff_hint": _any_match(_PAYOFF_RE, low),
                "topic": topic,
                "bad_open": first in BAD_OPENERS,
            }
        )

    # prefix sums
    def pref(vals):
        out = [0.0]
        for v in vals:
            out.append(out[-1] + v)
        return out

    p_wc = pref([f["wc"] for f in feats])
    p_dur = pref([f["dur"] for f in feats])
    p_num = pref([f["numbers"] for f in feats])
    p_strong = pref([f["strong"] for f in feats])
    p_fill = pref([f["fillers"] for f in feats])
    p_topic = pref([f["topic"] for f in feats])
    p_sponsor = pref([1 if f["sponsor"] else 0 for f in feats])
    p_greet = pref([1 if f["greet"] else 0 for f in feats])

    candidates: list[dict] = []
    for a in range(n):
        # a window must not start deep inside a sponsor read
        if feats[a]["sponsor"] and a + 1 < n and feats[a + 1]["sponsor"]:
            continue
        b = a
        while b < n:
            dur = p_dur[b + 1] - p_dur[a]
            if dur > 125:
                break
            scount = b - a + 1
            if dur >= 11 and des_count_ok(scount, p_wc, a, b):
                cand = _score_window(
                    a, b, sentences, feats, p_wc, p_dur, p_num, p_strong,
                    p_fill, p_topic, p_sponsor, p_greet, energy,
                    global_energy, e_p90, ptokens,
                )
                if cand:
                    candidates.append(cand)
            if scount >= 22:
                break
            b += 1
        if dur_exceeded(p_dur, a, n):
            pass

    if not candidates:
        return []

    candidates.sort(key=lambda c: c["raw"], reverse=True)
    chosen: list[dict] = []
    occupied: list[tuple[int, int]] = []
    for c in candidates:
        if len(chosen) >= max_clips:
            break
        if c["raw"] < 0.27 and len(chosen) >= 3:
            break
        if any(not (c["b"] < x or c["a"] > y) for x, y in occupied):
            continue
        # skip near-duplicate starts
        if any(abs(c["a"] - o) <= 0 and abs(c["b"] - o2) <= 1 for o, o2 in occupied):
            continue
        chosen.append(c)
        occupied.append((c["a"], c["b"]))

    if len(chosen) < min(3, max_clips):
        for c in candidates:
            if len(chosen) >= min(3, max_clips):
                break
            if any(not (c["b"] < x or c["a"] > y) for x, y in occupied):
                continue
            chosen.append(c)
            occupied.append((c["a"], c["b"]))

    chosen.sort(key=lambda c: c["raw"], reverse=True)
    raw_top = chosen[0]["raw"] if chosen else 1.0
    clips = []
    for rank, c in enumerate(chosen):
        a, b = c["a"], c["b"]
        w0 = sentences[a]["w0"]
        w1 = sentences[b]["w1"]
        start = round(max(0.0, words[w0]["s"] - 0.04), 3)
        end = round(min(duration or words[-1]["e"], words[w1 - 1]["e"] + 0.10), 3)
        if end - start < 4:
            continue
        raw = c["raw"]
        # calibrate 0-100: top clips sit in the high 80s / low 90s
        rel = raw / max(raw_top, 1e-6)
        score = int(round(max(42, min(97, 38 + 58 * (0.55 * raw + 0.45 * rel)))))
        if rank == 0 and score < 88:
            score = min(96, score + 6)
        # title selection: prefer a vivid sentence in the window
        title_src = sentences[a]["text"]
        best_t = -1
        for i in range(a, min(b + 1, a + 4)):
            f = feats[i]
            tval = f["strong"] * 0.6 + f["numbers"] * 0.5 + (0.8 if f["question"] else 0) + (0.3 if f["exclaim"] else 0) - (1.5 if f["greet"] or f["sponsor"] else 0)
            if tval > best_t:
                best_t = tval
                title_src = sentences[i]["text"]
        title = _title_from(title_src)
        if len(title) < 10:
            title = _title_from(sentences[b]["text"])
        clips.append(
            {
                "id": f"c{rank + 1}",
                "start": start,
                "end": end,
                "score": score,
                "title": title,
                "reason": _compose_reason(c["feats"], prompt),
                "hook": _title_from(sentences[a]["text"], max_words=12, max_chars=80),
                "w0": w0,
                "w1": w1,
                "s0": a,
                "s1": b,
                "duration": round(end - start, 2),
                "engine": "builtin",
            }
        )
    return clips


def des_count_ok(scount: int, p_wc, a: int, b: int) -> bool:
    return True


def dur_exceeded(p_dur, a: int, n: int) -> bool:
    return False


def _score_window(
    a, b, sentences, feats, p_wc, p_dur, p_num, p_strong, p_fill, p_topic,
    p_sponsor, p_greet, energy, global_mean, e_p90, ptokens,
) -> dict | None:
    dur = p_dur[b + 1] - p_dur[a]
    wc = max(1, int(p_wc[b + 1] - p_wc[a]))
    open_f = feats[a]
    close_f = feats[b]
    open_txt = sentences[a]["text"].lower()
    close_txt = sentences[b]["text"].lower()

    # --- hook ---
    hook = 0.12
    if open_f["question"]:
        hook += 0.34
    if open_f["numbers"] > 0:
        hook += 0.18
    if open_f["strong"] > 0:
        hook += min(0.22, 0.10 * open_f["strong"])
    if open_f["exclaim"]:
        hook += 0.06
    if re.search(r"\b(you|your|you're|you've)\b", open_txt):
        hook += 0.07
    if open_f["bad_open"]:
        hook -= 0.32
    if open_f["greet"]:
        hook -= 0.22
    if open_f["sponsor"]:
        hook -= 0.45
    if 5 <= open_f["wc"] <= 22:
        hook += 0.06
    hook = max(0.0, min(1.0, hook))

    # --- payoff ---
    payoff = 0.18
    if close_f["payoff_hint"]:
        payoff += 0.28
    last_clean = clean_word(close_txt.split()[-1]) if close_txt.split() else ""
    if last_clean and last_clean not in TRAILING_STOP:
        payoff += 0.16
    if close_f["strong"] > 0:
        payoff += 0.12
    if close_f["exclaim"]:
        payoff += 0.08
    if close_f["sponsor"] or close_f["greet"]:
        payoff -= 0.35
    if close_f["question"]and b == a:
        payoff -= 0.1
    if 4 <= close_f["wc"] <= 24:
        payoff += 0.08
    payoff = max(0.0, min(1.0, payoff))

    # --- self-contained / shape ---
    contained = 0.35
    if not open_f["bad_open"]:
        contained += 0.18
    else:
        contained -= 0.22
    if 18 <= dur <= 75:
        contained += 0.34
    elif 12 <= dur < 18 or 75 < dur <= 100:
        contained += 0.2
    elif dur > 100:
        contained += 0.04
    if open_f["question"] and b > a:
        contained += 0.12
    contained = max(0.0, min(1.0, contained))

    # --- energy ---
    emean = _energy_mean(energy, sentences[a]["s"], sentences[b]["e"])
    e_den = max(0.15, e_p90 - global_mean)
    e_z = (emean - global_mean) / e_den
    energy_s = max(0.0, min(1.0, 0.45 + 0.45 * e_z))

    # --- specificity ---
    numbers = int(p_num[b + 1] - p_num[a])
    strong = int(p_strong[b + 1] - p_strong[a])
    spec = min(1.0, 0.18 + numbers * 0.14 + strong * 0.07)

    # --- pacing ---
    wps = wc / max(1.0, dur)
    filler_ratio = (p_fill[b + 1] - p_fill[a]) / wc
    pacing = 0.55
    if 2.0 <= wps <= 4.0:
        pacing += 0.25
    elif 1.5 <= wps < 2.0 or 4.0 < wps <= 4.8:
        pacing += 0.1
    else:
        pacing -= 0.2
    pacing -= min(0.4, filler_ratio * 4.0)
    pacing = max(0.0, min(1.0, pacing))

    # --- prompt topic ---
    topic_hits = int(p_topic[b + 1] - p_topic[a])
    topic = 0.0
    if ptokens:
        topic = min(1.0, topic_hits / max(1.0, len(ptokens) * 0.6))
        if topic_hits == 0:
            topic = 0.0

    # --- penalties ---
    sponsors = int(p_sponsor[b + 1] - p_sponsor[a])
    greets = int(p_greet[b + 1] - p_greet[a])
    penalty = 0.0
    if sponsors:
        penalty += min(0.55, 0.3 * sponsors)
    if greets and (b - a + 1) <= 3:
        penalty += min(0.25, 0.12 * greets)

    raw = (
        0.22 * hook + 0.16 * payoff + 0.16 * contained + 0.14 * energy_s
        + 0.12 * spec + 0.10 * pacing + 0.10 * (0.5 if not ptokens else topic)
    )
    if ptokens:
        raw = raw * (0.55 + 0.75 * topic) if topic > 0 else raw * 0.62
    raw = max(0.0, raw - penalty)

    return {
        "a": a, "b": b, "raw": raw,
        "feats": {
            "hook": hook, "payoff": payoff, "contained": contained,
            "energy_z": e_z, "numbers": numbers, "topic": topic,
            "question_open": open_f["question"],
        },
    }


# ---------------------------------------------------------------------------
# Optional LLM editor (Ollama / OpenAI-compatible)
# ---------------------------------------------------------------------------

def _llm_chat(cfg: dict, system: str, user: str) -> str:
    provider = cfg["provider"]
    if provider == "ollama":
        base = cfg["base_url"] or "http://localhost:11434"
        model = cfg["model"]
        if not model:
            tags = httpx.get(base + "/api/tags", timeout=5).json()
            models = [m.get("name") for m in tags.get("models", []) if m.get("name")]
            if not models:
                raise RuntimeError("no Ollama models installed")
            model = models[0]
        r = httpx.post(
            base + "/api/chat",
            json={
                "model": model,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "stream": False,
                "format": "json",
                "options": {"temperature": 0.2},
            },
            timeout=180,
        )
        r.raise_for_status()
        return r.json().get("message", {}).get("content", "")

    base = cfg["base_url"] or "https://api.openai.com/v1"
    headers = {"Content-Type": "application/json"}
    if cfg["api_key"]:
        headers["Authorization"] = f"Bearer {cfg['api_key']}"
    model = cfg["model"] or "gpt-4o-mini"
    r = httpx.post(
        base + "/chat/completions",
        headers=headers,
        json={
            "model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
        },
        timeout=180,
    )
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"]


def _extract_json(text: str) -> Any:
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
    try:
        return json.loads(text)
    except Exception:
        pass
    m = re.search(r"\{.*\}|\[.*\]", text, re.S)
    if m:
        return json.loads(m.group(0))
    raise ValueError("no JSON in LLM response")


def llm_clips(
    words: list[dict],
    sentences: list[dict],
    energy: list[float],
    duration: float,
    prompt: str,
    max_clips: int,
    settings: dict | None,
    lang: str | None = None,
) -> list[dict] | None:
    cfg = _coerce_config(settings)
    if cfg["provider"] not in ("ollama", "openai"):
        return None
    listing = "\n".join(
        f"[{s['i']}] {fmt_clock(s['s'])}-{fmt_clock(s['e'])}: {s['text']}" for s in sentences
    )
    # keep prompt within reasonable context windows for small local models
    if len(listing) > 42000:
        listing = listing[:42000]
    system = (
        "You are an expert short-form video editor for TikTok, Reels and YouTube Shorts. "
        "You read a full transcript split into numbered sentences and pick the strongest "
        "self-contained clips. A great clip has a hook in its first line (bold claim, number, "
        "question, tension), a payoff at the end, stands on its own, has energy and specifics, "
        "and avoids intros, outros, sponsor reads and housekeeping. "
        "Cuts must start and end on whole sentence indexes. Answer with JSON only."
    )
    user = (
        f"Pick up to {max_clips} non-overlapping clips from this transcript."
        + (f" The creator wants moments about: {prompt}." if prompt else "")
        + " Each clip should be 15-90 seconds. "
        "Return JSON: {\"clips\":[{\"start_sentence\":int,\"end_sentence\":int,"
        "\"title\":\"short punchy post title\",\"reason\":\"one line why it works\","
        "\"score\":0-100}]}\n\nTRANSCRIPT:\n" + listing
    )
    try:
        content = _llm_chat(cfg, system, user)
        data = _extract_json(content)
    except Exception:
        return None
    items = data.get("clips") if isinstance(data, dict) else data
    if not isinstance(items, list) or not items:
        return None

    n = len(sentences)
    picked: list[dict] = []
    taken: list[tuple[int, int]] = []
    for it in items:
        try:
            a = int(it.get("start_sentence", it.get("start", -1)))
            b = int(it.get("end_sentence", it.get("end", -1)))
        except Exception:
            continue
        if a < 0 or b < a or b >= n:
            continue
        if any(not (b < x or a > y) for x, y in taken):
            continue
        w0 = sentences[a]["w0"]
        w1 = sentences[b]["w1"]
        start = round(max(0.0, words[w0]["s"] - 0.04), 3)
        end = round(min(duration or words[-1]["e"], words[w1 - 1]["e"] + 0.10), 3)
        if end - start < 6 or end - start > 160:
            continue
        try:
            score = int(round(float(it.get("score", 75))))
        except Exception:
            score = 75
        score = max(35, min(98, score))
        title = str(it.get("title") or "").strip() or _title_from(sentences[a]["text"])
        reason = str(it.get("reason") or "").strip() or "Picked by the AI editor."
        picked.append(
            {
                "start": start, "end": end, "score": score,
                "title": title[:90], "reason": reason[:160],
                "hook": _title_from(sentences[a]["text"], max_words=12, max_chars=80),
                "w0": w0, "w1": w1, "s0": a, "s1": b,
                "duration": round(end - start, 2), "engine": cfg["provider"],
            }
        )
        taken.append((a, b))
        if len(picked) >= max_clips:
            break
    if not picked:
        return None
    picked.sort(key=lambda c: c["score"], reverse=True)
    for i, c in enumerate(picked):
        c["id"] = f"c{i + 1}"
    return picked


def rank_clips(
    words: list[dict],
    sentences: list[dict],
    energy: list[float],
    duration: float,
    prompt: str = "",
    max_clips: int = 15,
    lang: str | None = None,
    settings: dict | None = None,
) -> tuple[list[dict], str]:
    """Return (clips, engine_used). LLM result is used when configured and it responds."""
    llm = llm_clips(words, sentences, energy, duration, prompt, max_clips, settings, lang)
    if llm:
        return llm, "llm"
    clips = heuristic_clips(words, sentences, energy, duration, prompt, max_clips, lang)
    return clips, "builtin"
