"""Word-by-word caption rendering: ASS for burned-in captions + SRT generation."""
from __future__ import annotations

import math

from .textutils import RTL_LANGS, time_to_ass, time_to_srt

STYLES: dict[str, dict] = {
    "bold": {
        "font": "Arial Black", "bold": True, "upper": True,
        "max_words": 3, "max_chars": 18, "max_dur": 2.6,
        "size_k": 1.0, "outline": 7.0, "shadow": 0.0, "border_style": 1,
        "active_scale": 1.08, "char_w": 0.70,
    },
    "box": {
        "font": "Arial Black", "bold": True, "upper": True,
        "max_words": 3, "max_chars": 17, "max_dur": 2.6,
        "size_k": 0.90, "outline": 15.0, "shadow": 0.0, "border_style": 3,
        "active_scale": 1.06, "char_w": 0.70, "box_alpha": "55",
    },
    "glow": {
        "font": "Arial Black", "bold": True, "upper": True,
        "max_words": 3, "max_chars": 18, "max_dur": 2.6,
        "size_k": 1.0, "outline": 5.0, "shadow": 0.0, "border_style": 1,
        "active_scale": 1.06, "char_w": 0.70, "glow": True,
    },
    "karaoke": {
        "font": "Arial Black", "bold": True, "upper": True,
        "max_words": 4, "max_chars": 22, "max_dur": 3.0,
        "size_k": 0.95, "outline": 6.0, "shadow": 0.0, "border_style": 1,
        "active_scale": 1.0, "char_w": 0.70, "karaoke": True,
    },
    "clean": {
        "font": "Arial", "bold": True, "upper": False,
        "max_words": 5, "max_chars": 26, "max_dur": 3.0,
        "size_k": 0.86, "outline": 3.0, "shadow": 1.2, "border_style": 1,
        "active_scale": 1.0, "char_w": 0.52,
    },
    "pop": {
        "font": "Arial Black", "bold": True, "upper": True,
        "max_words": 3, "max_chars": 18, "max_dur": 2.6,
        "size_k": 1.0, "outline": 7.0, "shadow": 0.0, "border_style": 1,
        "active_scale": 1.32, "char_w": 0.70, "pop": True,
    },
}

FONT_BY_LANG = {
    "ar": "Tahoma", "he": "Tahoma", "fa": "Tahoma", "ur": "Tahoma", "ps": "Tahoma", "yi": "Tahoma",
    "th": "Leelawadee UI",
    "zh": "Microsoft YaHei", "ja": "Microsoft YaHei", "ko": "Microsoft YaHei",
    "hi": "Nirmala UI", "mr": "Nirmala UI", "ne": "Nirmala UI",
}


def hex_to_ass(hex_color: str, alpha: str = "00") -> str:
    c = (hex_color or "#FF5A1F").strip().lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    if len(c) != 6:
        c = "FF5A1F"
    r, g, b = c[0:2], c[2:4], c[4:6]
    return f"&H{alpha}{b}{g}{r}".upper()


def _is_cjk(lang: str | None) -> bool:
    return (lang or "") in ("zh", "ja", "ko")


def word_display(w: dict, upper: bool, lang: str | None = None) -> str:
    text = (w.get("t") if w.get("t") is not None else w.get("w")) or ""
    text = text.strip()
    if upper and not _is_cjk(lang) and (lang or "") not in RTL_LANGS:
        text = text.upper()
    return text


def esc(text: str) -> str:
    return (
        text.replace("\\", "/")
        .replace("{", "(")
        .replace("}", ")")
        .replace("\r", " ")
        .replace("\n", " ")
    )


def group_lines(words: list[dict], style: str, lang: str | None = None) -> list[dict]:
    """Group output-timeline words into short caption lines."""
    spec = STYLES.get(style) or STYLES["bold"]
    upper = spec["upper"]
    lines: list[dict] = []
    cur: list[dict] = []

    def flush() -> None:
        nonlocal cur
        if cur:
            lines.append(
                {
                    "words": cur,
                    "start": cur[0]["s"],
                    "end": cur[-1]["e"],
                }
            )
            cur = []

    for w in words:
        text = word_display(w, upper, lang)
        if not text:
            continue
        if cur:
            prev = cur[-1]
            gap = w["s"] - prev["e"]
            chars = sum(len(word_display(x, upper, lang)) for x in cur) + len(cur) + len(text)
            dur = w["e"] - cur[0]["s"]
            prev_ends_sentence = word_display(prev, False, lang).rstrip("\"')]”’")[-1:] in ".!?…。？！"
            if (
                len(cur) >= spec["max_words"]
                or chars > spec["max_chars"]
                or dur > spec["max_dur"]
                or gap > 0.7
                or (prev_ends_sentence and len(cur) >= 2)
            ):
                flush()
        cur.append(w)
    flush()

    # line end times: hold the last line briefly, never overlap the next line
    for i, line in enumerate(lines):
        natural = line["end"] + (0.28 if i == len(lines) - 1 else 0.18)
        if i + 1 < len(lines):
            nxt = lines[i + 1]["start"]
            line["end"] = max(line["end"] + 0.05, min(natural, nxt))
        else:
            line["end"] = max(line["end"] + 0.05, natural)
    return lines


def _line_font_size(line: dict, spec: dict, W: int, H: int, base_size: float, lang: str | None) -> float:
    text = " ".join(word_display(w, spec["upper"], lang) for w in line["words"])
    chars = max(1, len(text))
    cjk = _is_cjk(lang)
    if cjk:
        char_w = 0.95 if spec["upper"] else 0.85
    elif spec.get("upper"):
        char_w = spec["char_w"]
    else:
        char_w = spec["char_w"]
    max_w = W * 0.86
    fit = max_w / (chars * char_w)
    size = min(base_size * spec["size_k"], fit)
    return max(24.0, round(size, 1))


def build_ass(
    words: list[dict],
    style: str = "bold",
    accent: str = "#FF5A1F",
    W: int = 1080,
    H: int = 1920,
    font_scale: float = 1.0,
    uppercase: bool | None = None,
    aspect: str = "9:16",
    lang: str | None = None,
) -> str:
    """Render an ASS subtitle file string for output-timeline words."""
    spec = dict(STYLES.get(style) or STYLES["bold"])
    if uppercase is False:
        spec["upper"] = False
    elif uppercase is True:
        spec["upper"] = True

    font = FONT_BY_LANG.get((lang or "").lower()[:2], spec["font"])
    base_size = H * (0.042 if aspect == "9:16" else 0.055) * font_scale
    margin_v = int(H * (0.22 if aspect == "9:16" else (0.085 if aspect == "1:1" else 0.075)))
    margin_h = int(W * 0.07)
    accent_ass = hex_to_ass(accent)
    white = "&H00FFFFFF"
    black = "&H00000000"

    if spec["border_style"] == 3:
        outline_colour = f"&H{spec.get('box_alpha', '55')}000000"
        back_colour = "&H00000000"
    else:
        outline_colour = black
        back_colour = f"&H64000000"

    bold_flag = -1 if spec["bold"] else 0
    style_line = (
        f"Style: Cap,{font},{base_size:.1f},{white},{accent_ass},{outline_colour},{back_colour},"
        f"{bold_flag},0,0,0,100,100,0,0,{spec['border_style']},{spec['outline']},{spec['shadow']},2,"
        f"{margin_h},{margin_h},{margin_v},1"
    )
    out = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {W}",
        f"PlayResY: {H}",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "YCbCr Matrix: TV.709",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        style_line,
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]

    lines = group_lines(words, style, lang)
    for line in lines:
        lw = line["words"]
        if not lw:
            continue
        size = _line_font_size(line, spec, W, H, base_size, lang)
        line_end = max(line["end"], lw[-1]["e"] + 0.1)

        if spec.get("karaoke"):
            # single event, karaoke fill sweep per word
            chunks = []
            cursor = lw[0]["s"]
            total_cs = max(1, int(round((line_end - cursor) * 100)))
            used = 0
            for i, w in enumerate(lw):
                if i + 1 < len(lw):
                    dur = max(0.04, lw[i + 1]["s"] - w["s"])
                else:
                    dur = max(0.06, line_end - w["s"])
                cs = max(1, int(round(dur * 100)))
                used += cs
                chunks.append(f"{{\\kf{cs}}}{esc(word_display(w, spec['upper'], lang))}")
            if used != total_cs:
                # rebalance to exact total by adjusting the last chunk
                diff = total_cs - used
                if chunks:
                    last = chunks[-1]
                    try:
                        cnt = int(last[4:last.index("}")])
                        cnt = max(1, cnt + diff)
                        chunks[-1] = f"{{\\kf{cnt}}}" + last[last.index("}") + 1:]
                    except Exception:
                        pass
            text = " ".join(chunks)
            start_ts = time_to_ass(lw[0]["s"])
            end_ts = time_to_ass(line_end)
            out.append(f"Dialogue: 0,{start_ts},{end_ts},Cap,,0,0,0,,{{\\fs{size}}}{text}")
            continue

        # word-by-word highlighted events
        reset_tags = f"\\c{white}\\fscx100\\fscy100"
        for i, w in enumerate(lw):
            ev_start = w["s"]
            ev_end = lw[i + 1]["s"] if i + 1 < len(lw) else line_end
            if ev_end <= ev_start:
                ev_end = ev_start + 0.05

            # glow underlayer: whole line glowing in accent colour
            if spec.get("glow"):
                glow_text = " ".join(esc(word_display(x, spec["upper"], lang)) for x in lw)
                glow_line = "{" + f"\\fs{size}\\c{accent_ass}\\bord5\\blur14\\shad0" + "}" + glow_text
                out.append(
                    f"Dialogue: 0,{time_to_ass(ev_start)},{time_to_ass(ev_end)},Cap,,0,0,0,,{glow_line}"
                )

            scale = spec["active_scale"]
            if spec.get("pop"):
                active_tags = (
                    f"\\c{accent_ass}\\fscx{int(round(scale * 100))}\\fscy{int(round(scale * 100))}"
                    f"\\t(0,110,\\fscx100\\fscy100)"
                )
            elif scale != 1.0:
                active_tags = f"\\c{accent_ass}\\fscx{int(round(scale * 100))}\\fscy{int(round(scale * 100))}"
            else:
                active_tags = f"\\c{accent_ass}"

            parts: list[str] = []
            reset_pending = False
            for j, x in enumerate(lw):
                txt = esc(word_display(x, spec["upper"], lang))
                if j == i:
                    parts.append("{" + active_tags + "}" + txt)
                    reset_pending = True
                elif reset_pending:
                    parts.append("{" + reset_tags + "}" + txt)
                    reset_pending = False
                else:
                    parts.append(txt)
            text = " ".join(parts)
            out.append(
                f"Dialogue: 1,{time_to_ass(ev_start)},{time_to_ass(ev_end)},Cap,,0,0,0,,{{\\fs{size}}}{text}"
            )
    return "\n".join(out) + "\n"


def build_srt(words: list[dict], style: str = "bold", lang: str | None = None) -> str:
    spec = STYLES.get(style) or STYLES["bold"]
    lines = group_lines(words, style, lang)
    out: list[str] = []
    idx = 1
    for line in lines:
        text = " ".join(esc(word_display(w, spec["upper"], lang)) for w in line["words"])
        if not text.strip():
            continue
        out.append(str(idx))
        out.append(f"{time_to_srt(line['start'])} --> {time_to_srt(line['end'])}")
        out.append(text)
        out.append("")
        idx += 1
    return "\n".join(out)
