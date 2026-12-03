"""Assemble the final video with FFmpeg.

Per shot: image -> sub-pixel Ken Burns (Pillow frames piped into ffmpeg),
video -> scaled/cropped/trimmed. Quote segments get a verse card overlay.
All shots share codec settings, so the final join is a lossless concat,
then narration + optional music are muxed and loudness-normalised.
"""
from __future__ import annotations

import logging
import random
import subprocess
import textwrap
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from . import ROOT

log = logging.getLogger(__name__)
FONT_SERIF = str(ROOT / "assets/fonts/EBGaramond.ttf")
FONT_TITLE = str(ROOT / "assets/fonts/Cinzel.ttf")
GRADE = "eq=contrast=1.08:saturation=0.82:brightness=-0.035,colorbalance=rs=0.04:gs=0.01:bs=-0.05,vignette=PI/4.5"
X264 = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-r", "25"]


def _run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {' '.join(cmd[:6])}...\n{r.stderr[-1500:]}")


# ---------------------------------------------------------------- shots
def render_image_shot(img_path: str, frames: int, out: str, W=1920, H=1080, fps=25, overlay: str | None = None, darken=False):
    src = Image.open(img_path).convert("RGB")
    if darken:
        src = src.filter(ImageFilter.GaussianBlur(6))
        src = Image.blend(src, Image.new("RGB", src.size, (0, 0, 0)), 0.55)
    s = max(W / src.width, H / src.height) * 1.15
    src = src.resize((max(W, round(src.width * s)), max(H, round(src.height * s))), Image.LANCZOS)
    # base window at zoom 1 (largest W:H box inside the image)
    bw, bh = (src.height * W / H, src.height) if src.width / src.height > W / H else (src.width, src.width * H / W)
    move = random.choice(["in", "out", "left", "right", "up"] if src.height / src.width < 0.9 else ["in", "out", "up", "down"])
    ov = Image.open(overlay).convert("RGBA") if overlay else None
    p = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(fps),
         "-i", "-", "-vf", GRADE, *X264, out],
        stdin=subprocess.PIPE,
    )
    for i in range(frames):
        t = i / max(1, frames - 1)
        t = t * t * (3 - 2 * t) * 0.6 + t * 0.4          # gentle ease
        z = {"in": 1.02 + 0.10 * t, "out": 1.12 - 0.10 * t}.get(move, 1.08)
        cw, ch = bw / z, bh / z
        cx, cy = src.width / 2, src.height / 2
        slack_x, slack_y = (src.width - cw) / 2, (src.height - ch) / 2
        if move == "left":
            cx += slack_x * (0.8 - 1.6 * t)
        elif move == "right":
            cx -= slack_x * (0.8 - 1.6 * t)
        elif move == "up":
            cy += slack_y * (0.8 - 1.6 * t)
        elif move == "down":
            cy -= slack_y * (0.8 - 1.6 * t)
        box = (cx - cw / 2, cy - ch / 2, cx + cw / 2, cy + ch / 2)
        frame = src.transform((W, H), Image.Transform.EXTENT, box, Image.BILINEAR)
        if ov is not None:
            a = min(1.0, i / (fps * 0.8))                      # fade the text in
            o = ov.copy()
            o.putalpha(o.getchannel("A").point(lambda v: int(v * a)))
            frame.paste(o, (0, 0), o)
        p.stdin.write(frame.tobytes())
    p.stdin.close()
    if p.wait() != 0:
        raise RuntimeError(f"ffmpeg failed for {img_path}")


def render_video_shot(vid_path: str, frames: int, out: str, W=1920, H=1080, fps=25):
    secs = frames / fps
    _run(["ffmpeg", "-v", "error", "-y", "-stream_loop", "-1", "-i", vid_path, "-t", f"{secs:.3f}", "-an",
          "-vf", f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps={fps},setpts=PTS-STARTPTS,{GRADE}",
          "-frames:v", str(frames), *X264, out])


def _render_job(job):
    try:
        if job["kind"] == "video":
            render_video_shot(job["path"], job["frames"], job["out"])
        else:
            render_image_shot(job["path"], job["frames"], job["out"], overlay=job.get("overlay"), darken=bool(job.get("overlay")))
    except Exception as e:
        # a broken asset must not kill the whole video: fall back to a dark frame
        log.warning("shot failed (%s), using black: %s", job["path"], e)
        _run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=0x0b0805:s=1920x1080:r=25",
              "-frames:v", str(job["frames"]), *X264, job["out"]])
    return job["out"]


# ---------------------------------------------------------------- overlays
def verse_card(text: str, ref: str, out: Path, W=1920, H=1080):
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    size = 54 if len(text) < 180 else 46 if len(text) < 300 else 38
    font = ImageFont.truetype(FONT_SERIF, size)
    font.set_variation_by_axes([420]) if hasattr(font, "set_variation_by_axes") else None
    reff = ImageFont.truetype(FONT_TITLE, 30)
    lines = textwrap.wrap(f"“{text}”", width=int(1450 / (size * 0.47)))
    lh = int(size * 1.38)
    y = (H - lh * len(lines) - 90) // 2
    for ln in lines:
        w = d.textlength(ln, font=font)
        d.text(((W - w) / 2, y), ln, font=font, fill=(240, 228, 205, 255))
        y += lh
    y += 40
    w = d.textlength(ref, font=reff)
    d.text(((W - w) / 2, y), ref, font=reff, fill=(200, 160, 95, 255))
    img.save(out)
    return out


# ---------------------------------------------------------------- assemble
def assemble(jobs: list[dict], narration: Path, out_dir: Path, music_dir: Path, music_db: float, workers: int = 2) -> Path:
    shots_dir = out_dir / "shots"
    shots_dir.mkdir(exist_ok=True)
    with ProcessPoolExecutor(max_workers=workers) as ex:
        outs = list(ex.map(_render_job, jobs))
    lst = out_dir / "shots.txt"
    lst.write_text("".join(f"file '{Path(o).resolve()}'\n" for o in outs))
    silent = out_dir / "video_silent.mp4"
    _run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(silent)])

    final = out_dir / "final.mp4"
    tracks = sorted([p for p in music_dir.glob("*") if p.suffix.lower() in (".mp3", ".wav", ".m4a", ".ogg")]) if music_dir.exists() else []
    if tracks:
        music = random.choice(tracks)
        fc = (f"[1:a]aformat=sample_rates=48000:channel_layouts=stereo[v];"
              f"[2:a]aformat=sample_rates=48000:channel_layouts=stereo,volume={music_db}dB[m];"
              f"[v][m]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,"
              f"loudnorm=I=-14:TP=-1.5:LRA=11[a]")
        cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(silent), "-i", str(narration), "-stream_loop", "-1", "-i", str(music),
               "-filter_complex", fc, "-map", "0:v", "-map", "[a]"]
    else:
        cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(silent), "-i", str(narration),
               "-af", "aformat=sample_rates=48000:channel_layouts=stereo,loudnorm=I=-14:TP=-1.5:LRA=11", "-map", "0:v", "-map", "1:a"]
    _run(cmd + ["-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart", str(final)])
    return final


# ---------------------------------------------------------------- thumbnail
def thumbnail(img_path: str, text: str, out: Path, W=1280, H=720):
    src = Image.open(img_path).convert("RGB")
    s = max(W / src.width, H / src.height)
    src = src.resize((round(src.width * s), round(src.height * s)), Image.LANCZOS)
    x0, y0 = (src.width - W) // 2, (src.height - H) // 2
    img = src.crop((x0, y0, x0 + W, y0 + H))
    # dark warm grade + left-side shade for text
    img = Image.blend(img, Image.new("RGB", (W, H), (20, 10, 0)), 0.35)
    shade = Image.new("L", (W, H))
    ImageDraw.Draw(shade).rectangle((0, 0, W, H), fill=0)
    for x in range(W):
        v = int(max(0, 210 * (1 - x / (W * 0.62))))
        ImageDraw.Draw(shade).line([(x, 0), (x, H)], fill=v)
    img.paste(Image.new("RGB", (W, H), (0, 0, 0)), (0, 0), shade)
    d = ImageDraw.Draw(img)
    words = text.upper().split()
    lines = textwrap.wrap(" ".join(words), width=11) or [text.upper()]
    size = 118 if len(lines) <= 2 else 96
    font = ImageFont.truetype(FONT_TITLE, size)
    font.set_variation_by_axes([800]) if hasattr(font, "set_variation_by_axes") else None
    y = (H - len(lines) * int(size * 1.08)) // 2
    for ln in lines:
        d.text((64 + 4, y + 4), ln, font=font, fill=(0, 0, 0))
        d.text((64, y), ln, font=font, fill=(242, 214, 160))
        y += int(size * 1.08)
    img.save(out, quality=92)
    return out
