"""On-device face tracking, corner-webcam detection and 9:16 shot planning."""
from __future__ import annotations

import math
import subprocess
from statistics import median

import numpy as np

from .config import ffmpeg_exe

SAMPLE_FPS = 2.0


def _load_cascade():
    import cv2
    from pathlib import Path

    try:
        path = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
    except Exception:
        path = None
    if path and path.exists():
        c = cv2.CascadeClassifier(str(path))
        if not c.empty():
            return c
    return None


def compute_face_track(
    video_path: str,
    src_w: int,
    src_h: int,
    duration: float = 0.0,
    progress_cb=None,
    fps_sample: float = SAMPLE_FPS,
) -> dict:
    """Return {samples:[{t, f:[{x,y,w,h,m}]}], webcam: {corner, rect} | None}."""
    import cv2

    cascade = _load_cascade()
    if cascade is None or src_w <= 0 or src_h <= 0:
        return {"samples": [], "webcam": None}
    fps_sample = max(0.5, float(fps_sample))

    sw = 480
    sh = max(2, int(round(sw * src_h / src_w / 2.0)) * 2)
    framesize = sw * sh * 3
    cmd = [
        ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-i", video_path,
        "-vf", f"fps={fps_sample},scale={sw}:{sh}",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=framesize * 4)
    samples: list[dict] = []
    prev_gray = None
    idx = 0
    try:
        while True:
            buf = proc.stdout.read(framesize)
            if len(buf) < framesize:
                break
            frame = np.frombuffer(buf, dtype=np.uint8).reshape((sh, sw, 3))
            gray = cv2.cvtColor(frame, cv2.COLOR_RGB2GRAY)
            gray = cv2.equalizeHist(gray)
            boxes = cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5, minSize=(26, 26))
            faces = []
            for (x, y, w, h) in boxes:
                x, y, w, h = int(x), int(y), int(w), int(h)
                motion = 0.0
                if prev_gray is not None:
                    my0 = y + int(h * 0.58)
                    mx0 = x + int(w * 0.15)
                    mx1 = x + int(w * 0.85)
                    my1 = min(sh, y + h)
                    mx0, mx1 = max(0, mx0), min(sw, mx1)
                    if my1 > my0 + 2 and mx1 > mx0 + 2:
                        region = gray[my0:my1, mx0:mx1].astype(np.float32)
                        prev = prev_gray[my0:my1, mx0:mx1].astype(np.float32)
                        if region.shape == prev.shape and region.size:
                            motion = float(np.mean(np.abs(region - prev)) / 22.0)
                faces.append(
                    {
                        "x": round(x / sw, 4),
                        "y": round(y / sh, 4),
                        "w": round(w / sw, 4),
                        "h": round(h / sh, 4),
                        "m": round(min(1.0, motion), 3),
                    }
                )
            faces.sort(key=lambda f: f["w"] * f["h"], reverse=True)
            samples.append({"t": round(idx / fps_sample, 3), "f": faces[:4]})
            prev_gray = gray
            idx += 1
            if progress_cb and duration > 0 and idx % 20 == 0:
                progress_cb(min(0.99, (idx / fps_sample) / duration))
    finally:
        try:
            proc.stdout.close()
            proc.wait(timeout=10)
        except Exception:
            proc.kill()

    webcam = detect_webcam(samples)
    return {"samples": samples, "webcam": webcam}


def detect_webcam(samples: list[dict]) -> dict | None:
    """Detect a persistent small face pinned to a corner of the frame (stream facecam)."""
    if len(samples) < 10:
        return None
    corner_counts: dict[str, int] = {"tl": 0, "tr": 0, "bl": 0, "br": 0}
    corner_boxes: dict[str, list[dict]] = {k: [] for k in corner_counts}
    for s in samples:
        seen = set()
        for f in s["f"]:
            area = f["w"] * f["h"]
            if area > 0.07 or area < 0.0015:
                continue
            cx = f["x"] + f["w"] / 2
            cy = f["y"] + f["h"] / 2
            corner = None
            if cx < 0.36 and cy < 0.36:
                corner = "tl"
            elif cx > 0.64 and cy < 0.36:
                corner = "tr"
            elif cx < 0.36 and cy > 0.64:
                corner = "bl"
            elif cx > 0.64 and cy > 0.64:
                corner = "br"
            if corner and corner not in seen:
                seen.add(corner)
                corner_counts[corner] += 1
                corner_boxes[corner].append(f)
    total = len(samples)
    best = max(corner_counts, key=lambda k: corner_counts[k])
    if corner_counts[best] < total * 0.5:
        return None
    boxes = corner_boxes[best]
    mx = median(f["x"] + f["w"] / 2 for f in boxes)
    my = median(f["y"] + f["h"] / 2 for f in boxes)
    mw = median(f["w"] for f in boxes)
    mh = median(f["h"] for f in boxes)
    # the webcam box is a bit larger than the face inside it; use 4:3-ish framing
    cw = min(1.0, max(mw * 2.6, mh * 3.0))
    ch = min(1.0, max(mh * 2.6, mw * 2.2))
    x = min(max(0.0, mx - cw / 2), 1.0 - cw)
    y = min(max(0.0, my - ch / 2), 1.0 - ch)
    return {"corner": best, "rect": [round(x, 4), round(y, 4), round(cw, 4), round(ch, 4)]}


# ---------------------------------------------------------------------------
# Shot planning
# ---------------------------------------------------------------------------

def clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def face_crop(face: dict, target_ar: float, ar: float, offset: float = 0.0) -> list[float]:
    """Compute a normalized crop rect around a face for the target aspect ratio."""
    k = target_ar / max(ar, 1e-6)  # crop_w / crop_h in normalized frame units
    fh = max(0.05, face["h"])
    crop_h = fh / 0.30
    crop_h = clamp(crop_h, 0.55, 1.0)
    if k > 1.0:
        # wider than the frame allows at crop_h=1 -> height must shrink
        crop_h = min(crop_h, 1.0 / k) if k > 1 else crop_h
        crop_h = min(1.0, crop_h)
        crop_w = crop_h * k
        if crop_w > 1.0:
            crop_w = 1.0
            crop_h = min(1.0, 1.0 / k)
    else:
        crop_w = crop_h * k
        if crop_w > 1.0:
            crop_w = 1.0
            crop_h = crop_w / k
    fx = face["x"] + face["w"] / 2
    fy = face["y"] + face["h"] / 2
    cx = fx + offset * crop_w
    # keep face centre slightly above the vertical middle (headroom)
    cy = fy - 0.10 * crop_h
    x = clamp(cx - crop_w / 2, 0.0, max(0.0, 1.0 - crop_w))
    y = clamp(cy - crop_h / 2, 0.0, max(0.0, 1.0 - crop_h))
    return [round(x, 4), round(y, 4), round(crop_w, 4), round(crop_h, 4)]


def center_crop(target_ar: float, ar: float) -> list[float]:
    k = target_ar / max(ar, 1e-6)
    if k <= 1.0:
        crop_h = 1.0
        crop_w = k
    else:
        crop_w = 1.0
        crop_h = 1.0 / k
    x = (1.0 - crop_w) / 2
    y = (1.0 - crop_h) / 2
    return [round(x, 4), round(y, 4), round(crop_w, 4), round(crop_h, 4)]


def _full_crop_adjusted(target_ar: float, ar: float, region: list[float], max_h: float = 1.0) -> list[float]:
    """Crop `region` (normalized x,y,w,h) to the largest box of aspect target_ar inside it."""
    rx, ry, rw, rh = region
    region_ar = (rw * ar) / max(rh, 1e-6)
    if region_ar >= target_ar:
        # region wider than needed -> limit width
        nw = rh * target_ar / ar
        nh = rh
    else:
        nw = rw
        nh = rw * ar / target_ar
    nh = min(nh, max_h)
    nw = nh * target_ar / ar if region_ar >= target_ar else nw
    if nw > rw:
        nw = rw
        nh = nw * ar / target_ar
    cx = rx + rw / 2
    cy = ry + rh / 2
    x = clamp(cx - nw / 2, 0.0, max(0.0, 1.0 - nw))
    y = clamp(cy - nh / 2, 0.0, max(0.0, 1.0 - nh))
    return [round(x, 4), round(y, 4), round(nw, 4), round(nh, 4)]


def _cluster_faces(samples: list[dict]) -> list[dict]:
    """Return the 2 most persistent face clusters (median boxes), left-to-right."""
    if not samples:
        return []
    all_faces = [f for s in samples for f in s["f"]]
    if len(all_faces) < 4:
        return []
    # simple 2-means on x-center
    left = [f for f in all_faces if f["x"] + f["w"] / 2 < 0.5]
    right = [f for f in all_faces if f["x"] + f["w"] / 2 >= 0.5]
    clusters = []
    for group in (left, right):
        if len(group) >= 3:
            clusters.append(_median_face(group))
    if len(clusters) < 2:
        # try splitting by k-means on x when both faces sit on the same side
        xs = np.array([f["x"] + f["w"] / 2 for f in all_faces], dtype=np.float32)
        med = float(np.median(xs))
        a = [f for f in all_faces if f["x"] + f["w"] / 2 < med]
        b = [f for f in all_faces if f["x"] + f["w"] / 2 >= med]
        if len(a) >= 3 and len(b) >= 3 and abs(np.mean([f["x"] for f in a]) - np.mean([f["x"] for f in b])) > 0.12:
            clusters = [_median_face(a), _median_face(b)]
        else:
            return []
    clusters.sort(key=lambda f: f["x"])
    return clusters


def _median_face(group: list[dict]) -> dict:
    return {
        "x": round(median(f["x"] for f in group), 4),
        "y": round(median(f["y"] for f in group), 4),
        "w": round(median(f["w"] for f in group), 4),
        "h": round(median(f["h"] for f in group), 4),
        "m": 0.0,
    }


def _active_face(sample: dict, prev_target: tuple | None) -> dict | None:
    faces = sample.get("f") or []
    if not faces:
        return None
    if len(faces) == 1:
        return faces[0]

    def score(f):
        s = f.get("m", 0.0) * 1.0
        if prev_target:
            dx = (f["x"] + f["w"] / 2) - prev_target[0]
            dy = (f["y"] + f["h"] / 2) - prev_target[1]
            if abs(dx) < 0.12 and abs(dy) < 0.12:
                s += 0.22
        s += min(0.1, f["w"] * f["h"] * 4)
        return s

    return max(faces, key=score)


def plan_auto_shots(
    samples: list[dict], start: float, end: float, target_ar: float, ar: float,
    offset: float = 0.0,
) -> list[dict]:
    """Active-speaker shots: clean cuts between speaker crops, min 1.2s each."""
    pts = [s for s in samples if start - 0.6 <= s["t"] <= end + 0.6]
    if not pts:
        c = center_crop(target_ar, ar)
        return [{"t0": round(start, 3), "t1": round(end, 3), "layout": "single", "rect": c, "rect2": None}]

    targets: list[tuple[str, list[float] | None]] = []
    prev_center = None
    for s in pts:
        f = _active_face(s, prev_center)
        if f is None:
            targets.append(("center", None))
        else:
            rect = face_crop(f, target_ar, ar, offset)
            prev_center = (rect[0] + rect[2] / 2, rect[1] + rect[3] / 2)
            targets.append(("face", rect))

    # smooth: 3-sample majority vote on active rect (reduces jitter)
    n = len(targets)
    smoothed: list[tuple[str, list[float] | None]] = []
    for i in range(n):
        lo, hi = max(0, i - 1), min(n, i + 2)
        candidates = [targets[j] for j in range(lo, hi) if targets[j][0] == "face"]
        if targets[i][0] == "face":
            smoothed.append(targets[i])
        elif candidates:
            smoothed.append(("face", candidates[len(candidates) // 2][1]))
        else:
            smoothed.append(("center", None))

    # run-length encode
    runs: list[dict] = []
    for i, (kind, rect) in enumerate(smoothed):
        t = pts[i]["t"]
        if runs:
            r = runs[-1]
            same = False
            if kind == r["kind"]:
                if kind == "center":
                    same = True
                elif rect and r["rect"]:
                    dx = abs((rect[0] + rect[2] / 2) - (r["rect"][0] + r["rect"][2] / 2))
                    dw = abs(rect[2] - r["rect"][2])
                    same = dx < 0.05 and dw < 0.05
            if same:
                r["t1"] = t
                r["rects"].append(rect)
                continue
        runs.append({"t0": t, "t1": t, "kind": kind, "rect": rect, "rects": [rect]})

    # initial shot bounds snapped to samples
    for i, r in enumerate(runs):
        r["t0"] = start if i == 0 else max(start, pts[0]["t"] + (r["t0"] - pts[0]["t"]))
        r["t1"] = end if i == len(runs) - 1 else r["t1"]
    if runs:
        runs[0]["t0"] = start
        runs[-1]["t1"] = end
        # extend each run to the next run's first sample time
        for i in range(len(runs) - 1):
            runs[i]["t1"] = runs[i + 1]["t0"]

    # merge short runs (< 1.3s) into the neighbour with the longer duration
    changed = True
    while changed and len(runs) > 1:
        changed = False
        for i, r in enumerate(runs):
            if r["t1"] - r["t0"] < 1.3:
                prev_r = runs[i - 1] if i > 0 else None
                next_r = runs[i + 1] if i + 1 < len(runs) else None
                if prev_r is None:
                    next_r["t0"] = r["t0"]
                elif next_r is None:
                    prev_r["t1"] = r["t1"]
                elif (prev_r["t1"] - prev_r["t0"]) >= (next_r["t1"] - next_r["t0"]):
                    prev_r["t1"] = r["t1"]
                else:
                    next_r["t0"] = r["t0"]
                runs.pop(i)
                # merge neighbouring runs that became identical
                if prev_r is not None and next_r is not None and prev_r["kind"] == next_r["kind"] == "center":
                    prev_r["t1"] = next_r["t1"]
                    runs.pop(i)
                changed = True
                break
            # drop tiny centre runs swallowed mid-conversation
    shots = []
    for r in runs:
        rects = [x for x in r["rects"] if x]
        if r["kind"] == "face" and rects:
            # median rect of the run for a stable framing
            rect = [
                round(median(x[0] for x in rects), 4),
                round(median(x[1] for x in rects), 4),
                round(median(x[2] for x in rects), 4),
                round(median(x[3] for x in rects), 4),
            ]
        else:
            rect = center_crop(target_ar, ar)
        shots.append(
            {
                "t0": round(r["t0"], 3), "t1": round(r["t1"], 3),
                "layout": "single", "rect": rect, "rect2": None,
            }
        )
    if not shots:
        shots = [{"t0": round(start, 3), "t1": round(end, 3), "layout": "single", "rect": center_crop(target_ar, ar), "rect2": None}]
    shots[0]["t0"] = round(start, 3)
    shots[-1]["t1"] = round(end, 3)
    return shots


def plan_shots(
    track: dict | None,
    start: float,
    end: float,
    mode: str,
    aspect: str,
    src_w: int,
    src_h: int,
    crop_offset: float = 0.0,
) -> list[dict]:
    """Return shots covering [start, end] in source time for the requested framing mode."""
    ar = (src_w / src_h) if src_w and src_h else 16 / 9
    target_ar = 1080 / 1920 if aspect == "9:16" else (1.0 if aspect == "1:1" else 1920 / 1080)
    samples = (track or {}).get("samples") or []
    webcam = (track or {}).get("webcam")

    if mode == "fit":
        return [{"t0": round(start, 3), "t1": round(end, 3), "layout": "fit", "rect": [0.0, 0.0, 1.0, 1.0], "rect2": None}]

    if mode == "center" or not samples:
        if mode in ("gaming", "screen", "split") and samples:
            pass
        else:
            return [{"t0": round(start, 3), "t1": round(end, 3), "layout": "single", "rect": center_crop(target_ar, ar), "rect2": None}]

    window = [s for s in samples if start - 0.6 <= s["t"] <= end + 0.6]

    if mode == "split":
        clusters = _cluster_faces(window)
        if len(clusters) >= 2:
            half_ar = target_ar * 2.0
            r1 = face_crop(clusters[0], half_ar, ar, crop_offset)
            r2 = face_crop(clusters[1], half_ar, ar, crop_offset)
            return [{"t0": round(start, 3), "t1": round(end, 3), "layout": "split", "rect": r1, "rect2": r2}]
        return plan_auto_shots(samples, start, end, target_ar, ar, crop_offset)

    if mode in ("gaming", "screen"):
        cam_rect = None
        if webcam and webcam.get("rect"):
            cam_rect = webcam["rect"]
        else:
            # look for persistent small corner face within this clip
            local = detect_webcam(window)
            if local:
                cam_rect = local["rect"]
        if not cam_rect:
            return plan_auto_shots(samples, start, end, target_ar, ar, crop_offset)
        if mode == "gaming":
            top_h = 0.40
            bottom_h = 0.60
        else:
            top_h = 0.68
            bottom_h = 0.32
        top_ar = target_ar / top_h  # width W, height H*top_h -> ar = W/(H*top_h) = target_ar/top_h
        bot_ar = target_ar / bottom_h
        top_rect = _full_crop_adjusted(top_ar, ar, cam_rect)
        bot_rect = center_crop(bot_ar, ar)
        return [{"t0": round(start, 3), "t1": round(end, 3), "layout": mode, "rect": top_rect, "rect2": bot_rect}]

    # auto (default)
    if aspect != "9:16":
        # non-vertical: keep it simple, centered framing
        if mode == "auto":
            clusters = _cluster_faces(window)
            if len(clusters) >= 1:
                r = face_crop(clusters[0], target_ar, ar, crop_offset)
                return [{"t0": round(start, 3), "t1": round(end, 3), "layout": "single", "rect": r, "rect2": None}]
            return [{"t0": round(start, 3), "t1": round(end, 3), "layout": "single", "rect": center_crop(target_ar, ar), "rect2": None}]
    return plan_auto_shots(samples, start, end, target_ar, ar, crop_offset)
