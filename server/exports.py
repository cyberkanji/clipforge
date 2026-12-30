"""Extra export artifacts: FCP7 XML / FCPXML timelines and post captions."""
from __future__ import annotations

from pathlib import Path
from urllib.parse import quote
from xml.sax.saxutils import escape

from .render import suggest_caption
from .textutils import fmt_clock


def xml_for_plan(project: dict, plan: dict, title: str = "") -> str:
    """Premiere Pro / DaVinci Resolve importable FCP7 XML timeline with baked cuts."""
    fps = int(plan.get("fps") or 30)
    src_fps = float(project.get("fps") or fps)
    sw = int(project.get("width") or 1920)
    sh = int(project.get("height") or 1080)
    W, H = int(plan["W"]), int(plan["H"])
    src_abs = Path(project.get("video_path") or "source.mp4")
    if not src_abs.is_absolute():
        src_abs = Path(__file__).resolve().parent.parent / src_abs
    src_name = src_abs.name
    pathurl = "file://localhost/" + quote(str(src_abs).replace("\\", "/"))
    source_frames = max(1, int(round(float(project.get("duration") or 0) * fps)))
    total_frames = max(1, int(round(float(plan["duration"]) * fps)))
    rate = f"<rate><timebase>{fps}</timebase><ntsc>FALSE</ntsc></rate>"
    name = escape(title or "Clip")

    def f(t: float) -> int:
        return max(0, int(round(t * fps)))

    v_items = []
    a_items = []
    for i, seg in enumerate(plan["segments"], start=1):
        start_f, end_f = f(seg["out_start"]), f(seg["out_end"])
        in_f, out_f = f(seg["src_start"]), f(seg["src_end"])
        file_ref = (
            f'<file id="file-1"><name>{escape(src_name)}</name><pathurl>{escape(pathurl)}</pathurl>{rate}'
            f"<duration>{source_frames}</duration><media><video><samplecharacteristics>{rate}"
            f"<width>{sw}</width><height>{sh}</height><anamorphic>FALSE</anamorphic>"
            f"<pixelaspectratio>square</pixelaspectratio><fielddominance>none</fielddominance>"
            f"</samplecharacteristics></video></media></file>"
            if i == 1
            else '<file id="file-1"/>'
        )
        common = (
            f"<name>{escape(src_name)}</name><enabled>TRUE</enabled><duration>{source_frames}</duration>{rate}"
            f"<start>{start_f}</start><end>{end_f}</end><in>{in_f}</in><out>{out_f}</out>{file_ref}"
        )
        v_items.append(
            f'<clipitem id="clipitem-v{i}"><masterclipid>masterclip-1</masterclipid>{common}'
            f"<sourcetrack><mediatype>video</mediatype><trackindex>1</trackindex></sourcetrack></clipitem>"
        )
        a_items.append(
            f'<clipitem id="clipitem-a{i}"><masterclipid>masterclip-1</masterclipid>{common}'
            f"<sourcetrack><mediatype>audio</mediatype><trackindex>1</trackindex></sourcetrack></clipitem>"
        )

    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE xmeml>
<xmeml version="5">
  <sequence id="sequence-1">
    <name>{name}</name>
    <duration>{total_frames}</duration>
    {rate}
    <timecode>{rate}<string>00:00:00:00</string><frame>0</frame><displayformat>NDF</displayformat></timecode>
    <media>
      <video>
        <format>
          <samplecharacteristics>
            {rate}
            <width>{W}</width>
            <height>{H}</height>
            <anamorphic>FALSE</anamorphic>
            <pixelaspectratio>square</pixelaspectratio>
            <fielddominance>none</fielddominance>
          </samplecharacteristics>
        </format>
        <track>
          {"".join(v_items)}
        </track>
      </video>
      <audio>
        <format>
          <samplecharacteristics>
            <depth>16</depth>
            <samplerate>48000</samplerate>
          </samplecharacteristics>
        </format>
        <track>
          {"".join(a_items)}
        </track>
      </audio>
    </media>
  </sequence>
</xmeml>
"""
    return xml


def post_caption(plan: dict, title: str = "") -> str:
    return suggest_caption(plan, title)


def clip_list_text(project: dict) -> str:
    """Plain-text clip list (times + titles) for the whole project."""
    rows = [f"# {project.get('name') or 'video'} — suggested clips", ""]
    for c in project.get("clips") or []:
        rows.append(
            f"{c['id']} | {fmt_clock(c['start'])} - {fmt_clock(c['end'])} | score {c['score']} | {c['title']}"
        )
        if c.get("reason"):
            rows.append(f"    {c['reason']}")
    return "\n".join(rows) + "\n"
