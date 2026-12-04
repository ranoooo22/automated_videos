"""Fetch one asset (image or video clip) per planned shot.

Providers, tried in the order set in config (the shot's "prefer" goes first):
- commons: Wikimedia Commons, public-domain / CC paintings and photos (no key)
- pexels:  stock video (free key: PEXELS_API_KEY)
- pixabay: stock video (free key: PIXABAY_API_KEY)
- placeholder: generated dark gradient, so a run never fails for lack of footage
"""
from __future__ import annotations

import hashlib
import logging
import os
import random
import re
import time
from pathlib import Path

import numpy as np
import requests
from PIL import Image

log = logging.getLogger(__name__)
# Wikimedia throttles clients that do not identify themselves with a contact URL
# (https://meta.wikimedia.org/wiki/User-Agent_policy). On GitHub Actions the
# repository URL is used; locally a generic name.
_REPO = os.environ.get("GITHUB_REPOSITORY")
UA = {"User-Agent": "DharmaPipeline/1.1 (" + (f"https://github.com/{_REPO}" if _REPO else "personal non-commercial video project") + ") python-requests"}
OK_LICENSES = ("public domain", "pd", "cc0", "cc by", "cc-by")
# words that make a Commons full-text search too narrow (all terms must match)
_FILLER = {"painting", "paintings", "oil", "film", "footage", "photo", "photograph", "photography", "image",
           "of", "the", "a", "an", "in", "on", "at", "with", "and", "by", "depicting", "showing", "scene", "art",
           "artwork", "style", "classical", "dark", "dramatic", "chiaroscuro", "black", "white", "old", "vintage"}


def _lic_ok(lic: str) -> bool:
    """Public domain, CC0 or plain CC BY only: share-alike would bind the whole video,
    NC blocks monetisation, ND forbids montage."""
    lic = lic.lower().strip()
    return lic.startswith(OK_LICENSES) and not re.search(r"\b(sa|nc|nd)\b", lic)


def _variants(q: str) -> list[str]:
    """The query as written, then shorter versions: an exact-work query like
    'Raja Ravi Varma Siddhartha leaving the palace' often has no hit, 'Raja Ravi Varma Siddhartha' has."""
    words = q.split()
    content = [w for w in words if w.lower().strip(",.") not in _FILLER]
    out = [q, " ".join(content), " ".join(content[:3]), " ".join(content[:2])]
    seen, res = set(), []
    for v in out:
        v = v.strip()
        if v and v.lower() not in seen and (len(v.split()) >= 2 or v == q):
            seen.add(v.lower())
            res.append(v)
    return res


def _work_key(title: str) -> str:
    """Same painting uploaded twice ('...Sea of fog.jpg' / '...sea of Fog.jpeg') counts once."""
    t = re.sub(r"\.(jpe?g|png|tiff?|webm|ogv|ogg)$", "", title.removeprefix("File:").lower())
    return re.sub(r"[^a-z]", "", t)[:40]


class Fetcher:
    def __init__(self, cfg: dict, out_dir: Path):
        self.cfg = cfg
        self.dir = out_dir / "assets"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.used: set[str] = set()
        self.credits: list[str] = []
        self._commons_last = 0.0
        self._commons_cache: dict[str, list] = {}
        self._commons_off_until = 0.0
        self.works: set[str] = set()
        self.stats: dict[str, list[int]] = {}  # kind -> [hits, misses]
        self.misses: list[str] = []

    def fetch(self, shot: dict, seconds: float) -> dict:
        """shot: {"source": "art"|"film"|"stock", "query": ..., "stock": fallback stock query}.
        Old plans with {"commons", "stock", "prefer"} still work."""
        src = shot.get("source") or ("art" if shot.get("prefer") == "commons" else "stock")
        q = shot.get("query") or (shot.get("commons") if src == "art" else shot.get("stock"))
        art_q = q if src == "art" else shot.get("commons") or shot.get("art")
        stock_q = shot.get("stock") or (q if src == "stock" else None)
        if src == "film":
            order = [("film", q), ("stock", stock_q), ("art", art_q)]
        elif src == "art":
            order = [("art", q), ("stock", stock_q)]
        else:
            order = [("stock", q), ("art", art_q)]
        for kind, query in order:
            if not query:
                continue
            queries = _variants(query) if kind in ("art", "film") else [query]
            for prov in self._providers(kind):
                for qv in queries:
                    try:
                        got = getattr(self, f"_{prov}")({**shot, "commons": qv, "stock": qv}, seconds)
                        if got:
                            self.stats.setdefault(kind, [0, 0])[0] += 1
                            return got
                    except Exception as e:  # provider down, quota, bad result: just try the next
                        log.warning("%s failed for %r: %s", prov, qv, str(e)[:200])
                        break
            self.stats.setdefault(kind, [0, 0])[1] += 1
            if kind in ("art", "film"):
                self.misses.append(f"{kind}: {query}")
        return self._placeholder(shot, seconds)

    def _providers(self, kind):
        enabled = self.cfg["visuals"]["providers"]
        want = {"art": ["commons"], "film": ["commons_film"], "stock": ["pexels", "pixabay"]}[kind]
        return [p for p in want if p in enabled or (p == "commons_film" and "commons" in enabled)]

    # ------------------------------------------------------------ providers
    def _commons(self, shot, seconds):
        q = shot.get("commons")
        if not q:
            return None
        pages = self._commons_search(q)
        for p in pages:
            ii = (p.get("imageinfo") or [{}])[0]
            url = ii.get("thumburl") or ii.get("url")
            if not url or url in self.used or ii.get("mime") not in ("image/jpeg", "image/png"):
                continue
            if max(ii.get("width", 0), ii.get("height", 0)) < 1100 or min(ii.get("width", 0), ii.get("height", 0)) < 650:
                continue
            meta = ii.get("extmetadata", {})
            lic = (meta.get("LicenseShortName", {}).get("value") or "").lower()
            if not _lic_ok(lic) or _work_key(p["title"]) in self.works:
                continue
            path = self._download(url, ".jpg")
            self.used.add(url)
            self.works.add(_work_key(p["title"]))
            artist = _strip_html(meta.get("Artist", {}).get("value", "unknown"))
            self.credits.append(f"{p['title'].removeprefix('File:')} | {artist} | {meta.get('LicenseShortName', {}).get('value', '')} | Wikimedia Commons")
            return {"kind": "image", "path": str(path), "source": "commons", "query": q,
                    "aspect": ii.get("width", 16) / max(1, ii.get("height", 9))}
        return None

    def _commons_film(self, shot, seconds):
        """Archival film from Commons (silent-era and early documentary footage)."""
        q = shot.get("commons")
        if not q:
            return None
        for p in self._commons_search(q, "video"):
            ii = (p.get("imageinfo") or [{}])[0]
            url, size = ii.get("url"), ii.get("size", 0)
            dur = float(ii.get("duration") or 0)
            if not url or url in self.used or not (ii.get("mime") or "").startswith(("video/webm", "video/ogg")):
                continue
            if dur and dur < seconds + 4:
                continue
            meta = ii.get("extmetadata", {})
            lic = (meta.get("LicenseShortName", {}).get("value") or "").lower()
            if not _lic_ok(lic):
                continue
            # skip opening titles and end cards: start somewhere in the middle 80%
            ss = random.uniform(dur * 0.1, max(dur * 0.1, dur * 0.9 - seconds - 2)) if dur else 0
            if size and size < 150e6:
                path = str(self._download(url, "." + url.rsplit(".", 1)[-1]))
            else:
                path = url  # large film: ffmpeg seeks inside it over HTTP
            self.used.add(url)
            artist = _strip_html(meta.get("Artist", {}).get("value", "unknown"))
            self.credits.append(f"{p['title'].removeprefix('File:')} | {artist} | {meta.get('LicenseShortName', {}).get('value', '')} | Wikimedia Commons")
            return {"kind": "video", "path": path, "ss": round(ss, 2), "source": "commons_film", "query": q, "archival": True}
        return None

    def _commons_search(self, q: str, filetype: str = "bitmap") -> list:
        ck = f"{filetype}:{q}"
        if ck in self._commons_cache:
            return self._commons_cache[ck]
        if time.time() < self._commons_off_until:
            return []  # cooling down after repeated 429s, let stock footage fill in
        params = {
            "action": "query", "format": "json", "generator": "search",
            "gsrsearch": f"{q} filetype:{filetype}", "gsrnamespace": 6, "gsrlimit": 20,
            "prop": "imageinfo", "iiprop": "url|size|extmetadata|mime", "iiurlwidth": 2600,
            "maxlag": 5,
        }
        for attempt in range(4):
            wait = self._commons_last + 1.5 - time.time()  # at most one API call per 1.5 s
            if wait > 0:
                time.sleep(wait)
            self._commons_last = time.time()
            r = requests.get("https://commons.wikimedia.org/w/api.php", params=params, headers=UA, timeout=30)
            if r.status_code == 429 or (r.ok and "maxlag" in r.text[:200]):
                ra = r.headers.get("Retry-After", "")
                delay = min(60, int(ra) if ra.isdigit() else 10 * (attempt + 1))
                log.info("commons rate limited, waiting %ss", delay)
                time.sleep(delay)
                continue
            r.raise_for_status()
            pages = sorted((r.json().get("query") or {}).get("pages", {}).values(), key=lambda p: p.get("index", 99))
            self._commons_cache[ck] = pages
            return pages
        self._commons_off_until = time.time() + 120
        raise RuntimeError("commons still rate limited after retries, pausing commons for 2 min")

    def _pexels(self, shot, seconds):
        key = os.environ.get("PEXELS_API_KEY")
        q = shot.get("stock")
        if not key or not q:
            return None
        r = requests.get("https://api.pexels.com/videos/search",
                         params={"query": q, "orientation": "landscape", "per_page": 15},
                         headers={"Authorization": key}, timeout=30)
        r.raise_for_status()
        for v in r.json().get("videos", []):
            if v.get("duration", 0) < min(seconds, 5):
                continue
            files = [f for f in v.get("video_files", []) if f.get("file_type") == "video/mp4" and (f.get("width") or 0) >= 1280]
            if not files:
                continue
            f = min(files, key=lambda f: abs((f.get("width") or 0) - 1920))
            if f["link"] in self.used:
                continue
            self.used.add(f["link"])
            return {"kind": "video", "path": str(self._download(f["link"], ".mp4")), "source": "pexels", "query": q,
                    "aspect": (f.get("width") or 16) / max(1, f.get("height") or 9)}
        return None

    def _pixabay(self, shot, seconds):
        key = os.environ.get("PIXABAY_API_KEY")
        q = shot.get("stock")
        if not key or not q:
            return None
        r = requests.get("https://pixabay.com/api/videos/", params={"key": key, "q": q, "per_page": 15}, timeout=30)
        r.raise_for_status()
        for h in r.json().get("hits", []):
            if h.get("duration", 0) < min(seconds, 5):
                continue
            vids = h.get("videos", {})
            f = vids.get("large") or vids.get("medium")
            if not f or not f.get("url") or f["url"] in self.used or (f.get("width") or 0) < 1280:
                continue
            self.used.add(f["url"])
            return {"kind": "video", "path": str(self._download(f["url"], ".mp4")), "source": "pixabay", "query": q,
                    "aspect": (f.get("width") or 16) / max(1, f.get("height") or 9)}
        return None

    def _placeholder(self, shot, seconds):
        w, h = self.cfg["visuals"]["resolution"]
        seed = int(hashlib.md5(str(shot).encode()).hexdigest()[:8], 16)
        rng = np.random.default_rng(seed)
        hue = rng.uniform(0, 1)
        yy, xx = np.mgrid[0:h, 0:w]
        cx, cy = rng.uniform(0.3, 0.7) * w, rng.uniform(0.3, 0.7) * h
        d = np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2) / np.hypot(w, h)
        glow = np.clip(1 - d * 2.2, 0, 1) ** 1.6
        base = np.array([0.55 + 0.3 * hue, 0.35, 0.18 + 0.2 * (1 - hue)])
        img = (glow[..., None] * base * 255 + rng.normal(0, 4, (h, w, 1))).clip(0, 255).astype(np.uint8)
        path = self.dir / f"placeholder_{seed}.jpg"
        Image.fromarray(img).save(path, quality=92)
        return {"kind": "image", "path": str(path), "source": "placeholder", "query": shot.get("stock", ""), "aspect": w / h}

    # ------------------------------------------------------------ music
    def music(self, queries: list[str], min_seconds: float) -> dict | None:
        """One public-domain / CC-BY recording (Satie, Beethoven, ...) from Commons."""
        queries = list(queries)
        random.shuffle(queries)
        for q in queries:
            try:
                pages = self._commons_search(q, "audio")
            except Exception as e:
                log.warning("music search failed for %r: %s", q, e)
                continue
            random.shuffle(pages)
            for p in pages:
                ii = (p.get("imageinfo") or [{}])[0]
                meta = ii.get("extmetadata", {})
                lic = (meta.get("LicenseShortName", {}).get("value") or "").lower()
                dur = float(ii.get("duration") or 0)
                if not ii.get("url") or not _lic_ok(lic):
                    continue
                if dur and dur < min_seconds:
                    continue
                if (ii.get("size") or 0) > 120e6:
                    continue
                try:
                    path = self._download(ii["url"], "." + ii["url"].rsplit(".", 1)[-1])
                except Exception as e:
                    log.warning("music download failed: %s", e)
                    continue
                artist = _strip_html(meta.get("Artist", {}).get("value", "unknown"))
                credit = f"{p['title'].removeprefix('File:')} | {artist} | {meta.get('LicenseShortName', {}).get('value', '')} | Wikimedia Commons"
                log.info("music: %s", credit)
                return {"path": str(path), "credit": credit}
        return None

    # ------------------------------------------------------------ util
    def _download(self, url: str, ext: str) -> Path:
        path = self.dir / (hashlib.md5(url.encode()).hexdigest()[:16] + ext)
        if not path.exists():
            with requests.get(url, headers=UA, timeout=120, stream=True) as r:
                r.raise_for_status()
                with open(path, "wb") as f:
                    for chunk in r.iter_content(1 << 20):
                        f.write(chunk)
        return path


def _strip_html(s: str) -> str:
    import re
    return re.sub(r"<[^>]+>", "", s).strip()[:120]


def split_shots(duration: float, n: int, lo: float, hi: float) -> list[float]:
    """Divide a paragraph's duration into n shot lengths, adjusted to stay in [lo, hi]."""
    n = max(1, min(n, int(duration // lo) or 1))
    while n > 1 and duration / n < lo:
        n -= 1
    while duration / n > hi * 1.3:
        n += 1
    weights = [random.uniform(0.8, 1.2) for _ in range(n)]
    s = sum(weights)
    return [duration * w / s for w in weights]
