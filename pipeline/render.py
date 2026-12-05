"""Assemble the final video.

Look ("classical art montage"):
- paintings move with a very slow Ken Burns drift
- landscape works fill the frame; portrait works and archival film sit centred
  on black with rounded corners, like a projected slide or 16mm reel
- archival film is toned sepia with a slight flicker
- shots inside a paragraph crossfade; paragraphs change with a hard cut
  (always in a speech pause)
- key words flash up large, in sync with the sentence that says them
- Gita verses appear word by word on a darkened background while they are read
- one shared grade (muted, warm, deep blacks), film grain and vignette

Frames are generated in Python (Pillow/numpy) and piped into FFmpeg, one
encoder per paragraph, so paragraphs render in parallel. All pieces share codec
settings, so the final join is a lossless concat.
"""
from __future__ import annotations

import logging
import random
import subprocess
import textwrap
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from . import ROOT

log = logging.getLogger(__name__)
FONT_SERIF = str(ROOT / "assets/fonts/EBGaramond.ttf")
FONT_TITLE = str(ROOT / "assets/fonts/Cinzel.ttf")
W, H, FPS = 1920, 1080, 25
GRADE = ("eq=contrast=1.12:saturation=0.78:brightness=-0.03,"
         "colorbalance=rs=0.05:gs=0.015:bs=-0.06:rm=0.03:bm=-0.03,"
         "curves=all='0/0 0.3/0.25 0.7/0.73 1/1',"
         "vignette=PI/4.2,noise=alls=6:allf=t")
X264 = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-r", str(FPS)]
XFADE = 15            # crossfade length in frames (0.6 s)
FULL_BLEED_MIN = 1.42  # aspect ratio from which a work fills the screen; narrower ones are framed
CARD_MAX = (0.80, 0.86)
UA = "DharmaPipeline/1.1 (video essay renderer)"


def _run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {' '.join(cmd[:6])}...\n{r.stderr[-1500:]}")
    return r


# ---------------------------------------------------------------- frame sources
def _card_size(aspect: float) -> tuple[int, int]:
    mw, mh = W * CARD_MAX[0], H * CARD_MAX[1]
    w, h = (mw, mw / aspect) if aspect > mw / mh else (mh * aspect, mh)
    return int(w) // 2 * 2, int(h) // 2 * 2


_MASKS: dict = {}


def _rounded(w: int, h: int, r: int = 26) -> np.ndarray:
    if (w, h) not in _MASKS:
        m = Image.new("L", (w * 2, h * 2), 0)
        ImageDraw.Draw(m).rounded_rectangle((0, 0, w * 2 - 1, h * 2 - 1), r * 2, fill=255)
        _MASKS[(w, h)] = (np.asarray(m.resize((w, h), Image.LANCZOS), dtype=np.float32) / 255)[..., None]
    return _MASKS[(w, h)]


def _on_black(card: np.ndarray) -> np.ndarray:
    h, w = card.shape[:2]
    out = np.zeros((H, W, 3), np.uint8)
    y, x = (H - h) // 2, (W - w) // 2
    out[y:y + h, x:x + w] = (card.astype(np.float32) * _rounded(w, h)).astype(np.uint8)
    return out


def _sepia(fr: np.ndarray, flicker: float) -> np.ndarray:
    g = fr.astype(np.float32) @ np.array([0.299, 0.587, 0.114], np.float32)
    g = (g - 128) * 1.1 + 128 + flicker
    return np.clip(g[..., None] * np.array([1.06, 0.95, 0.76], np.float32), 0, 255).astype(np.uint8)


def image_frames(path: str, n: int, darken=False, force_full=False):
    src = Image.open(path).convert("RGB")
    if darken:
        src = src.filter(ImageFilter.GaussianBlur(8))
        src = Image.blend(src, Image.new("RGB", src.size, (0, 0, 0)), 0.62)
    full = force_full or src.width / src.height >= FULL_BLEED_MIN
    tw, th = (W, H) if full else _card_size(src.width / src.height)
    s = max(tw / src.width, th / src.height) * 1.12
    src = src.resize((max(tw, round(src.width * s)), max(th, round(src.height * s))), Image.LANCZOS)
    bw, bh = (src.height * tw / th, src.height) if src.width / src.height > tw / th else (src.width, src.width * th / tw)
    moves = ["in", "out", "left", "right"] if src.width / src.height > 1.2 else ["in", "out", "up", "down"]
    move = random.choice(moves)
    for i in range(n):
        t = i / max(1, n - 1)
        t = t * t * (3 - 2 * t) * 0.5 + t * 0.5           # gentle ease
        z = {"in": 1.0 + 0.07 * t, "out": 1.07 - 0.07 * t}.get(move, 1.06)
        cw, ch = bw / z, bh / z
        cx, cy = src.width / 2, src.height / 2
        sx, sy = (src.width - cw) / 2, (src.height - ch) / 2
        if move == "left":
            cx += sx * (0.7 - 1.4 * t)
        elif move == "right":
            cx -= sx * (0.7 - 1.4 * t)
        elif move == "up":
            cy += sy * (0.7 - 1.4 * t)
        elif move == "down":
            cy -= sy * (0.7 - 1.4 * t)
        fr = np.asarray(src.transform((tw, th), Image.Transform.EXTENT,
                                      (cx - cw / 2, cy - ch / 2, cx + cw / 2, cy + ch / 2), Image.BILINEAR))
        yield fr if full else _on_black(fr)


def parallax_frames(path: str, depth_path: str, n: int, strength: float = 1.0):
    """2.5D camera move: near parts of the picture (depth map, 255 = near) move more than far ones.
    Push-in or lateral drift, chosen at random. Needs OpenCV for fast remapping."""
    import cv2
    src = Image.open(path).convert("RGB")
    s = max(W / src.width, H / src.height) * 1.16
    sw, sh = round(src.width * s), round(src.height * s)
    img = np.asarray(src.resize((sw, sh), Image.LANCZOS))
    dep = np.asarray(Image.open(depth_path).convert("L").resize((sw, sh), Image.BILINEAR), np.float32) / 255
    X, Y = np.meshgrid(np.arange(W, dtype=np.float32) - W / 2, np.arange(H, dtype=np.float32) - H / 2)
    cx, cy = sw / 2, sh / 2
    move = random.choice(["push", "push", "push", "left", "right"])  # push-in tears least at depth edges
    margin_x, margin_y = (sw - W) / 2, (sh - H) / 2
    for i in range(n):
        t = i / max(1, n - 1)
        e = t * t * (3 - 2 * t) * 0.5 + t * 0.5
        if move == "push":
            z = 1.0 + 0.08 * e
            bx, by = cx + X / z, cy + Y / z
            d = cv2.remap(dep, bx, by, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
            k = 1.0 + 0.08 * strength * e * (d - 0.35)   # near parts grow faster than the background
            mx, my = cx + X / (z * k), cy + Y / (z * k)
        else:
            amp = {"left": (1, 0), "right": (-1, 0), "rise": (0, 1)}[move]
            px, py = amp[0] * margin_x * 0.7 * (2 * e - 1), amp[1] * margin_y * 0.7 * (2 * e - 1)
            bx, by = cx + X / 1.02, cy + Y / 1.02
            d = cv2.remap(dep, bx, by, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
            f = 1.0 + 0.3 * strength * (d - 0.5)             # foreground a bit faster than the background
            mx, my = bx + px * f, by + py * f
        yield cv2.remap(img, mx.astype(np.float32), my.astype(np.float32), cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)


class Dust:
    """A few slow, warm dust motes drifting through the light: the picture never stands completely still."""

    def __init__(self, seed: int, count: int = 34):
        rng = np.random.default_rng(seed)
        self.p = np.column_stack([rng.uniform(0, W, count), rng.uniform(0, H, count)])
        self.v = np.column_stack([rng.uniform(-0.35, 0.35, count), rng.uniform(-0.6, -0.1, count)])
        self.r = rng.integers(1, 4, count)
        self.a = rng.uniform(0.25, 0.75, count)
        self.ph = rng.uniform(0, 6.28, count)
        self.k = {}
        for r in range(1, 4):
            yy, xx = np.mgrid[-3 * r:3 * r + 1, -3 * r:3 * r + 1]
            self.k[r] = np.exp(-(xx ** 2 + yy ** 2) / (2 * r * r)).astype(np.float32)[..., None] * np.array([255, 225, 170], np.float32)

    def apply(self, out: np.ndarray, i: int) -> np.ndarray:
        """In place on a writable uint8 frame; only the small patches are touched."""
        for j in range(len(self.p)):
            x = (self.p[j, 0] + self.v[j, 0] * i) % W
            y = (self.p[j, 1] + self.v[j, 1] * i) % H
            k = self.k[self.r[j]]
            h = k.shape[0] // 2
            x0, y0 = int(x) - h, int(y) - h
            if x0 < 0 or y0 < 0 or x0 + k.shape[1] > W or y0 + k.shape[0] > H:
                continue
            a = self.a[j] * (0.6 + 0.4 * np.sin(self.ph[j] + i * 0.07)) * 0.55
            reg = out[y0:y0 + k.shape[0], x0:x0 + k.shape[1]]
            reg[:] = np.clip(reg + k * a, 0, 255).astype(np.uint8)
        return out


def _probe_duration(path: str) -> float:
    try:
        r = _run(["ffprobe", "-v", "error", "-user_agent", UA, "-show_entries", "format=duration",
                  "-of", "default=nw=1:nk=1", path])
        return float(r.stdout.strip())
    except Exception:
        return 0.0


def video_frames(path: str, n: int, aspect: float = 16 / 9, archival=False, ss: float = 0.0):
    full = not archival and aspect >= FULL_BLEED_MIN
    if full:
        tw, th = W, H
        vf = f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H}"
    else:
        tw, th = _card_size(aspect if aspect > 0.3 else 4 / 3)
        vf = f"scale={tw}:{th}:force_original_aspect_ratio=increase,crop={tw}:{th}"
    remote = path.startswith("http")
    if archival and not ss:
        d = _probe_duration(path)
        ss = random.uniform(d * 0.1, max(d * 0.1, d * 0.9 - n / FPS)) if d else 0
    cmd = ["ffmpeg", "-v", "error"]
    if remote:
        cmd += ["-user_agent", UA, "-rw_timeout", "30000000"]
    else:
        cmd += ["-stream_loop", "-1"]
    cmd += ["-ss", f"{ss:.2f}", "-i", path, "-an", "-vf", f"{vf},fps={FPS}", "-frames:v", str(n),
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    size, last, got = tw * th * 3, None, 0
    flick = 0.0
    try:
        while got < n:
            buf = p.stdout.read(size)
            if len(buf) < size:
                break
            fr = np.frombuffer(buf, np.uint8).reshape(th, tw, 3)
            if archival:
                flick = flick * 0.6 + random.uniform(-6, 6)
                fr = _sepia(fr, flick)
            last = fr if full else _on_black(fr)
            got += 1
            yield last
    finally:
        p.stdout.close()
        p.kill()
        p.wait()
    if last is None:
        raise RuntimeError(f"no frames decoded from {path}")
    while got < n:  # clip shorter than needed: hold the last frame
        got += 1
        yield last


def _black(n):
    fr = np.full((H, W, 3), (11, 8, 5), np.uint8)
    for _ in range(n):
        yield fr


def shot_frames(shot: dict, n: int, quote=False):
    try:
        if shot["kind"] == "video":
            yield from video_frames(shot["path"], n, shot.get("aspect", 16 / 9), shot.get("archival", False), shot.get("ss", 0))
        elif shot.get("depth") and not quote and shot.get("aspect", 0) >= FULL_BLEED_MIN:
            try:
                yield from parallax_frames(shot["path"], shot["depth"], n)
            except ImportError:
                yield from image_frames(shot["path"], n)
        else:
            yield from image_frames(shot["path"], n, darken=quote, force_full=quote)
    except Exception as e:  # a broken asset must not kill the whole video
        log.warning("shot failed (%s), using black: %s", shot.get("path"), e)
        yield from _black(n)


# ---------------------------------------------------------------- overlays
def _blend_patch(frame: np.ndarray, patch: np.ndarray, x: int, y: int, alpha: float = 1.0):
    """Alpha-blend an RGBA patch onto frame (in place)."""
    h, w = patch.shape[:2]
    x0, y0, x1, y1 = max(0, x), max(0, y), min(W, x + w), min(H, y + h)
    if x1 <= x0 or y1 <= y0 or alpha <= 0:
        return
    p = patch[y0 - y:y1 - y, x0 - x:x1 - x].astype(np.float32)
    a = p[..., 3:4] / 255 * alpha
    reg = frame[y0:y1, x0:x1].astype(np.float32)
    frame[y0:y1, x0:x1] = (reg * (1 - a) + p[..., :3] * a).astype(np.uint8)


def keyword_patch(text: str) -> tuple[np.ndarray, int, int]:
    text = text.upper()
    size = 156 if len(text) <= 12 else 124 if len(text) <= 20 else 96
    font = ImageFont.truetype(FONT_TITLE, size)
    if hasattr(font, "set_variation_by_axes"):
        try:
            font.set_variation_by_axes([900])
        except Exception:
            pass
    lines = textwrap.wrap(text, 18) or [text]
    lh = int(size * 1.1)
    w = int(max(ImageDraw.Draw(Image.new("L", (1, 1))).textlength(l, font=font) for l in lines)) + 60
    h = lh * len(lines) + 60
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    sh = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ds, d = ImageDraw.Draw(sh), ImageDraw.Draw(img)
    for i, l in enumerate(lines):
        lx = (w - d.textlength(l, font=font)) / 2
        ds.text((lx, 30 + i * lh), l, font=font, fill=(0, 0, 0, 200))
        d.text((lx, 30 + i * lh), l, font=font, fill=(240, 200, 110, 255))
    out = Image.alpha_composite(sh.filter(ImageFilter.GaussianBlur(10)), img)
    return np.asarray(out), (W - w) // 2, (H - h) // 2


def _font(path: str, size: int, weight: int | None = None):
    f = ImageFont.truetype(path, size)
    if weight and hasattr(f, "set_variation_by_axes"):
        try:
            f.set_variation_by_axes([weight])
        except Exception:
            pass
    return f


def _text_patch(rows: list[tuple[str, object, tuple]], align="center", pad=40, band=0) -> np.ndarray:
    """rows: (text, font, rgb). Soft shadow; band > 0 adds a dark translucent plate behind."""
    d = ImageDraw.Draw(Image.new("L", (1, 1)))
    sizes = [(d.textlength(t, font=f), int(f.size * 1.22)) for t, f, _ in rows]
    w = int(max(sw for sw, _ in sizes)) + 2 * pad
    h = sum(lh for _, lh in sizes) + 2 * pad
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    if band:
        ImageDraw.Draw(img).rounded_rectangle((0, 0, w - 1, h - 1), radius=18, fill=(8, 5, 2, band))
    sh = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ds = ImageDraw.Draw(sh)
    txt = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    dt = ImageDraw.Draw(txt)
    y = pad
    for (t, f, col), (sw, lh) in zip(rows, sizes):
        x = (w - sw) / 2 if align == "center" else pad
        ds.text((x, y), t, font=f, fill=(0, 0, 0, 210))
        dt.text((x, y), t, font=f, fill=(*col, 255))
        y += lh
    img = Image.alpha_composite(img, sh.filter(ImageFilter.GaussianBlur(9)))
    return np.asarray(Image.alpha_composite(img, txt))


def overlay_patch(text: str, style: str = "kw") -> tuple[np.ndarray, int, int, int]:
    """(patch, x, y, frames on screen) for one piece of on-screen text.
    kw: big gold keyword, centre. line: a spoken punchline in serif, lower third.
    label: name / place / date, bottom left. chapter: chapter title card, centre."""
    if style == "kw":
        patch, x, y = keyword_patch(text)
        return patch, x, y, int(2.6 * FPS)
    if style == "line":
        size = 66 if len(text) < 40 else 54
        rows = [(l, _font(FONT_SERIF, size, 500), (244, 234, 214)) for l in textwrap.wrap(text, 38)]
        patch = _text_patch(rows, band=110, pad=34)
        return patch, (W - patch.shape[1]) // 2, int(H * 0.70) - patch.shape[0] // 2, int(3.8 * FPS)
    if style == "label":
        name, _, sub = text.partition("|")
        rows = [(name.strip().upper(), _font(FONT_TITLE, 54, 700), (240, 200, 110))]
        if sub.strip():
            rows.append((sub.strip(), _font(FONT_SERIF, 40, 400), (230, 220, 200)))
        patch = _text_patch(rows, align="left", pad=26)
        return patch, 96, H - 120 - patch.shape[0], int(4.5 * FPS)
    if style == "chapter":
        num, _, title = text.partition("|")
        rows = [(num.strip().upper(), _font(FONT_TITLE, 48, 600), (200, 170, 110)),
                (title.strip().upper(), _font(FONT_TITLE, 92 if len(title) < 22 else 70, 900), (242, 214, 160))]
        patch = _text_patch(rows, pad=50)
        return patch, (W - patch.shape[1]) // 2, (H - patch.shape[0]) // 2, int(3.6 * FPS)
    raise ValueError(style)


class QuoteReveal:
    """A verse that appears word by word while it is read, with its source bottom right."""

    def __init__(self, text: str, ref: str, word_times: list[float]):
        size = 62 if len(text) < 180 else 52 if len(text) < 300 else 44
        self.font = ImageFont.truetype(FONT_SERIF, size)
        words = text.split()
        words[0], words[-1] = "“" + words[0], words[-1] + "”"
        lines = textwrap.wrap(" ".join(words), width=int(1400 / (size * 0.47)))
        lh = int(size * 1.42)
        y = (H - lh * len(lines)) // 2 - 20
        d = ImageDraw.Draw(Image.new("L", (1, 1)))
        space = d.textlength(" ", font=self.font)
        self.words = []  # (patch, x, y, t_appear)
        k = 0
        for ln in lines:
            x = (W - d.textlength(ln, font=self.font)) / 2
            for wd in ln.split():
                ww = int(d.textlength(wd, font=self.font)) + 8
                im = Image.new("RGBA", (ww, lh + 10), (0, 0, 0, 0))
                ImageDraw.Draw(im).text((2, 4), wd, font=self.font, fill=(240, 230, 210, 255))
                t = word_times[min(k, len(word_times) - 1)] if word_times else 0.3 + k * 0.35
                self.words.append((np.asarray(im), int(x), y, t))
                x += ww - 8 + space
                k += 1
            y += lh
        rf = ImageFont.truetype(FONT_TITLE, 36)
        rw = int(d.textlength(ref, font=rf)) + 10
        im = Image.new("RGBA", (rw, 60), (0, 0, 0, 0))
        ImageDraw.Draw(im).text((4, 6), "\u2014 " + ref, font=rf, fill=(222, 182, 110, 255))
        self.ref = (np.asarray(im), W - rw - 120, H - 140)
        self.last_t = self.words[-1][3] if self.words else 0

    def apply(self, frame: np.ndarray, t: float):
        for patch, x, y, ta in self.words:
            if t >= ta:
                _blend_patch(frame, patch, x, y, min(1.0, (t - ta) / 0.45))
        if t > self.last_t:
            _blend_patch(frame, self.ref[0], self.ref[1], self.ref[2], min(1.0, (t - self.last_t) / 0.8))


# ---------------------------------------------------------------- one paragraph
def render_segment(job: dict) -> str:
    """job: {"out", "frames", "shots": [{kind, path, frames, ...}], "quote": {...}|None,
    "keywords": [[frame, text], ...]}"""
    enc = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS),
         "-i", "-", "-vf", GRADE, *X264, job["out"]],
        stdin=subprocess.PIPE,
    )
    quote = None
    if job.get("quote"):
        q = job["quote"]
        quote = QuoteReveal(q["text"], q["ref"], q.get("word_times") or [])
    dust = Dust(abs(hash(job["out"])) % 2**31) if job.get("dust") and not quote else None
    kws = []
    for k in job.get("keywords", []):
        f0, t, style = k[0], k[1], (k[2] if len(k) > 2 else "kw")
        try:
            kws.append((int(f0), style, overlay_patch(t, style)))
        except Exception as e:
            log.warning("text overlay %r failed: %s", t, e)
    shots, idx, tail = job["shots"], 0, []
    try:
        for si, shot in enumerate(shots):
            n = shot["frames"]
            extra = XFADE if si < len(shots) - 1 and n > XFADE * 2 else 0
            new_tail = []
            for j, fr in enumerate(shot_frames(shot, n + extra, quote=quote is not None)):
                if j >= n:
                    new_tail.append(fr)
                    continue
                if j < len(tail):  # crossfade from the previous shot
                    a = (j + 1) / (len(tail) + 1)
                    fr = (tail[j].astype(np.float32) * (1 - a) + fr.astype(np.float32) * a).astype(np.uint8)
                else:
                    fr = np.array(fr)  # writable copy for overlays
                for f0, style, (patch, x, y, dur) in kws:
                    if f0 <= idx < f0 + dur:
                        k = idx - f0
                        a = min(1.0, k / 6, (dur - k) / 8)
                        if style == "chapter":  # dim the picture behind a chapter card
                            fr = (fr.astype(np.float32) * (1 - 0.55 * a)).astype(np.uint8)
                        _blend_patch(fr, patch, x, y, a)
                if dust is not None and shot["kind"] == "image":
                    dust.apply(fr, idx)
                if quote:
                    quote.apply(fr, idx / FPS)
                enc.stdin.write(fr.tobytes())
                idx += 1
            tail = new_tail
        while idx < job["frames"]:  # rounding safety
            enc.stdin.write(fr.tobytes())
            idx += 1
    finally:
        enc.stdin.close()
        if enc.wait() != 0:
            raise RuntimeError(f"encoder failed for {job['out']}")
    return job["out"]


def _render_job(job):
    try:
        return render_segment(job)
    except Exception as e:
        log.warning("segment %s failed, using black: %s", job["out"], e)
        _run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=c=0x0b0805:s={W}x{H}:r={FPS}",
              "-frames:v", str(job["frames"]), *X264, job["out"]])
        return job["out"]


# ---------------------------------------------------------------- assemble
def assemble(jobs: list[dict], narration: Path, out_dir: Path, music: str | None, music_db: float, workers: int = 2) -> Path:
    (out_dir / "shots").mkdir(exist_ok=True)
    with ProcessPoolExecutor(max_workers=workers) as ex:
        outs = list(ex.map(_render_job, jobs))
    lst = out_dir / "shots.txt"
    lst.write_text("".join(f"file '{Path(o).resolve()}'\n" for o in outs))
    silent = out_dir / "video_silent.mp4"
    _run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(silent)])

    final = out_dir / "final.mp4"
    total = sum(j["frames"] for j in jobs) / FPS
    if music:
        fc = (f"[1:a]aformat=sample_rates=48000:channel_layouts=stereo[v];"
              f"[2:a]aformat=sample_rates=48000:channel_layouts=stereo,volume={music_db}dB,"
              f"afade=t=in:d=4,afade=t=out:st={max(0, total - 6):.2f}:d=6[m];"
              f"[v][m]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,"
              f"loudnorm=I=-14:TP=-1.5:LRA=11[a]")
        cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(silent), "-i", str(narration), "-stream_loop", "-1", "-i", music,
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
    for x in range(W):
        v = int(max(0, 210 * (1 - x / (W * 0.62))))
        ImageDraw.Draw(shade).line([(x, 0), (x, H)], fill=v)
    img.paste(Image.new("RGB", (W, H), (0, 0, 0)), (0, 0), shade)
    d = ImageDraw.Draw(img)
    lines = textwrap.wrap(text.upper(), width=11) or [text.upper()]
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
