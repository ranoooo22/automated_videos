"""Narration with Kokoro (open-source, runs on CPU, ~3x faster than real time)."""
from __future__ import annotations

import logging
import os
import re
import urllib.request
from pathlib import Path

import numpy as np
import soundfile as sf
import yaml

from . import ROOT

log = logging.getLogger(__name__)
logging.getLogger("phonemizer").setLevel(logging.ERROR)  # harmless "words count mismatch" noise
MODEL_DIR = Path(os.environ.get("KOKORO_DIR", ROOT / "models"))
FILES = {
    "kokoro-v1.0.onnx": "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx",
    "voices-v1.0.bin": "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin",
}


def ensure_model():
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    for name, url in FILES.items():
        p = MODEL_DIR / name
        if not p.exists():
            log.info("downloading %s", name)
            urllib.request.urlretrieve(url, p)
    return MODEL_DIR / "kokoro-v1.0.onnx", MODEL_DIR / "voices-v1.0.bin"


def _pronounce(text: str) -> str:
    path = ROOT / "pronunciations.yaml"
    if path.exists():
        table = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for word, say in table.items():
            text = re.sub(rf"\b{re.escape(word)}\b", say, text)
    return text


def _sentences(text: str, max_chars: int = 350) -> list[str]:
    parts = re.split(r"(?<=[.!?;:])\s+", text.strip())
    out, cur = [], ""
    for p in parts:
        if len(cur) + len(p) < max_chars:
            cur = (cur + " " + p).strip()
        else:
            if cur:
                out.append(cur)
            cur = p
    if cur:
        out.append(cur)
    return out


def synthesize(segments: list[dict], corpus, cfg: dict, out_dir: Path):
    """Writes narration.wav. Returns per-segment (start, duration) in seconds."""
    from kokoro_onnx import Kokoro

    t = cfg["tts"]
    tr = cfg["writing"]["quote_translation"]
    model, voices = ensure_model()
    k = Kokoro(str(model), str(voices))
    sr = 24000
    chunks, timings, pos = [], [], 0.0
    for i, seg in enumerate(segments):
        if seg["type"] == "quote":
            text, speed, pause = corpus.get(seg["verse"]).text(tr), t["speed"] * 0.93, t["pause_after_quote"]
        else:
            text, speed, pause = seg["text"], t["speed"], t["pause_between_paragraphs"]
        audio = []
        for sent in _sentences(_pronounce(text)):
            a, sr = k.create(sent, voice=t["voice"], speed=speed, lang="en-us")
            audio.append(a)
            audio.append(np.zeros(int(sr * 0.18), dtype=np.float32))  # breath between sentences
        audio.append(np.zeros(int(sr * pause), dtype=np.float32))
        seg_audio = np.concatenate(audio)
        timings.append((pos, len(seg_audio) / sr))
        pos += len(seg_audio) / sr
        chunks.append(seg_audio)
        log.info("tts %d/%d (%.1fs)", i + 1, len(segments), len(seg_audio) / sr)
    lead = np.zeros(int(sr * 0.6), dtype=np.float32)
    full = np.concatenate([lead] + chunks)
    timings = [(s + 0.6, d) for s, d in timings]
    sf.write(out_dir / "narration.wav", full, sr)
    return timings, len(full) / sr
