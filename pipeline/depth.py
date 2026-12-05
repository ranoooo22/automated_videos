"""Depth maps for the 2.5D parallax camera move.

Depth Anything V2 Small (Apache 2.0) as ONNX, run on CPU: about a second per image.
The model is downloaded once into models/depth/ (cached by the workflow). If anything
fails, the caller simply gets no depth map and the shot falls back to a plain Ken Burns move.
"""
from __future__ import annotations

import hashlib
import logging
from pathlib import Path

import numpy as np
import requests
from PIL import Image, ImageFilter

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parent.parent
MODEL_DIR = ROOT / "models" / "depth"
URLS = [
    "https://huggingface.co/onnx-community/depth-anything-v2-small/resolve/main/onnx/model.onnx",
    "https://huggingface.co/onnx-community/depth-anything-v2-small/resolve/main/onnx/model_fp16.onnx",
]
SIDE = 518  # the model's native input size (multiple of 14)
_SESSION = None
_FAILED = False


def _session():
    global _SESSION, _FAILED
    if _SESSION is not None or _FAILED:
        return _SESSION
    import onnxruntime as ort
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    for url in URLS:
        path = MODEL_DIR / url.rsplit("/", 1)[-1]
        try:
            if not path.exists() or path.stat().st_size < 10e6:
                log.info("downloading depth model %s", url)
                with requests.get(url, timeout=300, stream=True) as r:
                    r.raise_for_status()
                    tmp = path.with_suffix(".part")
                    with open(tmp, "wb") as f:
                        for chunk in r.iter_content(1 << 20):
                            f.write(chunk)
                    tmp.rename(path)
            opts = ort.SessionOptions()
            opts.log_severity_level = 3
            _SESSION = ort.InferenceSession(str(path), opts, providers=["CPUExecutionProvider"])
            i = _SESSION.get_inputs()[0]
            log.info("depth model ready: %s, input %s %s %s", path.name, i.name, i.shape, i.type)
            return _SESSION
        except Exception as e:
            log.warning("depth model %s unusable: %s", url, str(e)[:200])
    _FAILED = True
    return None


def estimate(image_path: str, out_dir: Path) -> str | None:
    """Writes a depth PNG next to the assets (255 = near) and returns its path, or None."""
    out = out_dir / f"depth_{hashlib.md5(image_path.encode()).hexdigest()[:16]}.png"
    if out.exists():
        return str(out)
    try:
        sess = _session()
        if sess is None:
            return None
        img = Image.open(image_path).convert("RGB")
        x = np.asarray(img.resize((SIDE, SIDE), Image.BICUBIC), np.float32) / 255
        x = (x - [0.485, 0.456, 0.406]) / [0.229, 0.224, 0.225]
        x = x.transpose(2, 0, 1)[None]
        inp = sess.get_inputs()[0]
        x = x.astype(np.float16 if "float16" in inp.type else np.float32)
        d = np.asarray(sess.run(None, {inp.name: x})[0], np.float32).squeeze()
        lo, hi = np.percentile(d, 2), np.percentile(d, 98)
        d = np.clip((d - lo) / max(1e-6, hi - lo), 0, 1)  # relative inverse depth: 1 = near
        dm = Image.fromarray((d * 255).astype(np.uint8)).resize(img.size, Image.BICUBIC)
        dm = dm.filter(ImageFilter.GaussianBlur(max(4, img.width // 70)))  # soft edges = fewer tearing artefacts
        dm.save(out)
        return str(out)
    except Exception as e:
        log.warning("depth failed for %s: %s", image_path, str(e)[:200])
        return None
