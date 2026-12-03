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


PAUSE = re.compile(r"\s*\[pause\]\s*", re.I)


def _sentences(text: str) -> list[tuple[str, bool]]:
    """Split into sentences. Very short ones are merged into the next.
    Returns (sentence, pause_after) pairs; the writer marks dramatic pauses with [pause]."""
    out, cur = [], ""
    for part in re.split(r"(?<=[.!?])\s+", text.strip()):
        pause = bool(PAUSE.search(part))
        part = PAUSE.sub(" ", part).strip()
        if not part:
            if out:
                out[-1] = (out[-1][0], True)
            continue
        cur = (cur + " " + part).strip()
        if len(cur) >= 25 or pause:
            out.append((cur, pause))
            cur = ""
    if cur:
        out.append((cur, False))
    return out


def synthesize(segments: list[dict], corpus, cfg: dict, out_dir: Path):
    """Writes narration.wav. Returns per-segment (start, duration), per-segment
    sentence timings [(start, duration, text), ...] and the total length."""
    from kokoro_onnx import Kokoro

    t = cfg["tts"]
    tr = cfg["writing"]["quote_translation"]
    model, voices = ensure_model()
    k = Kokoro(str(model), str(voices))
    voice = t["voice"]
    if "+" in voice:  # blend, e.g. "am_michael+am_onyx" or "am_michael*0.6+am_onyx*0.4"
        style = 0
        for part in voice.split("+"):
            name, _, w = part.partition("*")
            style = style + k.get_voice_style(name.strip()) * float(w or 1 / len(voice.split("+")))
        voice = style
    sr = 24000
    gap, dramatic = t.get("pause_between_sentences", 0.3), t.get("dramatic_pause", 1.0)
    lead = t.get("lead_in", 0.8)
    chunks, timings, sentences, pos = [], [], [], lead
    for i, seg in enumerate(segments):
        if seg["type"] == "quote":
            text, speed, pause = corpus.get(seg["verse"]).text(tr), t["speed"] * 0.93, t["pause_after_quote"]
        else:
            text, speed, pause = seg["text"], t["speed"], t["pause_between_paragraphs"]
        audio, sents, seg_start = [], [], pos
        for sent, pause_after in _sentences(text):
            a, sr = k.create(_pronounce(sent), voice=voice, speed=speed, lang="en-us")
            sents.append((pos, len(a) / sr, sent))
            audio.append(a)
            g = gap + (dramatic if pause_after else 0)
            audio.append(np.zeros(int(sr * g), dtype=np.float32))
            pos += len(a) / sr + g
        audio.append(np.zeros(int(sr * pause), dtype=np.float32))
        pos += pause
        seg_audio = np.concatenate(audio)
        pos = seg_start + len(seg_audio) / sr  # exact, no rounding drift
        timings.append((seg_start, len(seg_audio) / sr))
        sentences.append(sents)
        chunks.append(seg_audio)
        log.info("tts %d/%d (%.1fs)", i + 1, len(segments), len(seg_audio) / sr)
    full = np.concatenate([np.zeros(int(sr * lead), dtype=np.float32)] + chunks)
    sf.write(out_dir / "narration.wav", full, sr)
    return timings, sentences, len(full) / sr
