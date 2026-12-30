"""Transcript text helpers: sentence grouping, fillers, SRT / time formatting."""
from __future__ import annotations

import re

_WORD_RE = re.compile(r"[^\w']+", re.UNICODE)
SENTENCE_END = ".!?…。？！"
CLAUSE_END = ",;:，；：、"

FILLER_WORDS = {
    "um", "uh", "umm", "uhh", "uhm", "erm", "er", "ah", "ahh",
    "mm", "mmm", "hmm", "hm", "mhm", "eh",
}

# Words that make a poor opening of a self-contained clip (dangling reference / connector).
BAD_OPENERS = {
    "and", "but", "so", "because", "which", "that", "this", "these", "those",
    "it", "its", "he", "she", "they", "them", "their", "his", "her", "him",
    "then", "than", "also", "or", "nor", "yet", "while", "although", "though",
    "however", "therefore", "thus", "hence", "plus", "anyway", "anyways",
    "basically", "actually", "yeah", "yes", "right", "okay", "ok", "well",
    "like", "just", "still", "even", "again", "too", "as", "if", "when",
}

SPONSOR_PATTERNS = [
    r"\bsponsor(ed|s|ing)?\b", r"\buse (my |our |the )?(code|coupon|link)\b",
    r"\bdiscount code\b", r"\bpromo code\b", r"\bpatreon\b", r"\blink in (the )?(bio|description|show notes)\b",
    r"\bsubscribe\b", r"\bsubscribing\b", r"\blike and subscribe\b", r"\bhit the (bell|like)\b",
    r"\bnotification bell\b", r"\bcheck out the link\b", r"\baffiliate\b", r"\bbrought to you by\b",
    r"\btoday'?s episode is (sponsored|brought)\b", r"\bthanks to our sponsor\b",
    r"\bsign up (for|at|with)\b", r"\bfree trial\b", r"\bmy course\b", r"\bjoin my\b",
    r"\bmerch\b", r"\bnewsletter\b", r"\bgiveaway\b",
]

GREETING_PATTERNS = [
    r"^\s*(welcome|hello|hi|hey|good (morning|afternoon|evening))\b",
    r"\bwelcome (back )?to\b", r"\bthanks for (watching|listening|having me|coming)\b",
    r"\bthanks for tuning in\b", r"\bglad to (be here|have you)\b",
    r"\bon (the|this) (show|podcast|episode|channel)\b", r"\btoday we('re| are) (going to|gonna)?\b",
    r"\bintroduce (yourself|our guest|myself)\b", r"\blet'?s get into\b", r"\bsubscribe\b",
    r"\boutro\b", r"\bthat'?s (it|all) for\b", r"\bsee you (next|in the next)\b",
]

INTRO_STRONG = [
    r"\bdon'?t forget (to )?(like|subscribe|hit)\b", r"\blike the video\b",
    r"\bcomment below\b", r"\bdrop a comment\b", r"\bshare this video\b",
]

PAYOFF_PATTERNS = [
    r"\bthat'?s (why|the|how|what)\b", r"\bthe point is\b", r"\bthe truth is\b",
    r"\bbottom line\b", r"\bin the end\b", r"\bthe key is\b", r"\bthe real\b",
    r"\bthe reason\b", r"\bhere'?s (the|why|how|what)\b", r"\bso that'?s\b",
    r"\bthe lesson\b", r"\bthe takeaway\b",
]

SPONSOR_RES = [re.compile(p, re.I) for p in SPONSOR_PATTERNS]
GREETING_RES = [re.compile(p, re.I) for p in GREETING_PATTERNS]
INTRO_RES = [re.compile(p, re.I) for p in INTRO_STRONG]
PAYOFF_RES = [re.compile(p, re.I) for p in PAYOFF_PATTERNS]

CJK_LANGS = {"zh", "ja", "th", "lo", "km", "my"}
NO_SPACE_LANGS = {"zh", "ja"}
RTL_LANGS = {"ar", "he", "fa", "ur", "ps", "yi"}


def clean_word(w: str) -> str:
    return _WORD_RE.sub("", (w or "").lower()).strip()


def is_filler(w: str) -> bool:
    return clean_word(w) in FILLER_WORDS


def join_words(words: list[str], lang: str | None = None) -> str:
    if not words:
        return ""
    if lang in NO_SPACE_LANGS:
        return "".join(words)
    text = " ".join(words)
    # tidy punctuation spaces left by whisper
    text = re.sub(r"\s+([,.;:!?%])", r"\1", text)
    text = re.sub(r"\(\s+", "(", text)
    text = re.sub(r"\s+\)", ")", text)
    return text


def build_sentences(words: list[dict], lang: str | None = None) -> list[dict]:
    """Group word-level timestamps into sentence-like units."""
    sentences: list[dict] = []
    if not words:
        return sentences
    cur: list[int] = []

    def flush() -> None:
        nonlocal cur
        if not cur:
            return
        idx = len(sentences)
        pieces = [words[i]["w"] for i in cur]
        sentences.append(
            {
                "i": idx,
                "w0": cur[0],
                "w1": cur[-1] + 1,
                "s": round(words[cur[0]]["s"], 3),
                "e": round(words[cur[-1]]["e"], 3),
                "text": join_words(pieces, lang),
            }
        )
        cur = []

    max_words = 26
    for i, w in enumerate(words):
        cur.append(i)
        text = (w.get("w") or "").strip()
        gap_next = words[i + 1]["s"] - w["e"] if i + 1 < len(words) else 99.0
        ends = bool(text) and text[-1] in SENTENCE_END
        # break on sentence punctuation, long pauses, or an overly long run
        if ends and (len(cur) >= 2 or gap_next > 0.35):
            flush()
        elif gap_next > 1.1:
            flush()
        elif len(cur) >= max_words:
            # prefer a nearby comma if present in the last few words
            cut = None
            for j in range(len(cur) - 1, max(0, len(cur) - 8), -1):
                if words[cur[j]]["w"].rstrip()[-1:] in CLAUSE_END:
                    cut = j + 1
                    break
            if cut:
                overflow = cur[cut:]
                cur = cur[:cut]
                flush()
                cur = overflow
            else:
                flush()
    flush()
    return sentences


def time_to_srt(t: float) -> str:
    if t < 0:
        t = 0.0
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def time_to_ass(t: float) -> str:
    """ASS timestamp H:MM:SS.cc"""
    if t < 0:
        t = 0.0
    cs = int(round(t * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def fmt_clock(t: float) -> str:
    t = max(0.0, float(t or 0))
    m = int(t // 60)
    s = int(t % 60)
    if m >= 60:
        return f"{m // 60}:{m % 60:02d}:{s:02d}"
    return f"{m}:{s:02d}"
