"""Produce one video end to end.

    python run.py                      # full run: write, voice, render, upload (private)
    python run.py --no-upload          # everything except the upload
    python run.py --resume out/<id>    # continue a failed run from the last finished stage
    python run.py --fixture tests/fixture.json --no-upload --max-seconds 60
                                       # offline test: no LLM, short render

Every stage stores its result in out/<id>/state.json, so a failure costs only
the failed stage.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os
import re
import sys
import time
from pathlib import Path

from pipeline import ROOT, load_config
from pipeline import agents
from pipeline.corpus import Corpus
from pipeline.render import FPS, assemble, thumbnail
from pipeline import facts as facts_mod
from pipeline.visuals import Fetcher

log = logging.getLogger("run")
_T = {"last": time.time(), "stages": {}}


def mark(stage: str):
    """Record how long the stage that just finished took (cached stages count ~0)."""
    now = time.time()
    _T["stages"][stage] = round(now - _T["last"])
    _T["last"] = now
    log.info("stage %s took %ss", stage, _T["stages"][stage])


class State:
    def __init__(self, d: Path):
        self.dir = d
        self.path = d / "state.json"
        self.data = json.loads(self.path.read_text()) if self.path.exists() else {}

    def __contains__(self, k):
        return k in self.data

    def __getitem__(self, k):
        return self.data[k]

    def __setitem__(self, k, v):
        self.data[k] = v
        self.path.write_text(json.dumps(self.data, indent=1, ensure_ascii=False))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-upload", action="store_true")
    ap.add_argument("--resume")
    ap.add_argument("--fixture", help="JSON with idea + segments (+ optional visual plan); skips the LLM")
    ap.add_argument("--max-seconds", type=float, help="cut the video after N seconds of narration (testing)")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%H:%M:%S")

    cfg = load_config()
    corpus = Corpus()
    if args.resume:
        out = Path(args.resume)
    else:
        out = ROOT / "out" / dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    st = State(out)
    hist_path = ROOT / cfg["schedule"]["history_file"]
    history = json.loads(hist_path.read_text()) if hist_path.exists() else []

    llm = None
    if not args.fixture:
        from pipeline.llm import LLM
        llm = LLM(cfg)
    else:
        fx = json.loads(Path(args.fixture).read_text())
        for k in ("idea", "segments", "visual_plan", "metadata"):
            if k in fx and k not in st:
                st[k] = fx[k]

    # 1-2. ideas + selection
    if "idea" not in st:
        ideas = agents.generate_ideas(llm, cfg, [h["title"] for h in history])
        st["ideas"] = ideas
        st["idea"] = agents.select_idea(llm, cfg, ideas)
    idea = st["idea"]
    mark("ideas")
    log.info("TOPIC: %s", idea["title"])

    # 3. research: candidate verses from the corpus
    if "verses" not in st:
        st["verses"] = agents.research(corpus, cfg, idea)
    if "facts" not in st:
        st["facts"] = facts_mod.gather(idea) if not args.fixture else ""

    # 4-6. outline, script, critic loop
    if "segments" not in st:
        st["outline"] = agents.outline(llm, cfg, corpus, idea, st["verses"], st["facts"])
        segs, critiques = agents.write_and_critique(llm, cfg, corpus, idea, st["verses"], st["outline"], st["facts"])
        st["critiques"] = critiques
        st["segments"] = segs
    segments = st["segments"]
    mark("script")

    # 7. voice
    if "timings" not in st:
        from pipeline.tts import synthesize
        segs = segments
        if args.max_seconds:  # rough cut for tests, ~2.6 words per second
            keep, words = [], 0
            for s in segs:
                keep.append(s)
                words += len(s.get("text", "").split()) or 25
                if words / 2.6 > args.max_seconds:
                    break
            segs = keep
            st["segments"] = segments = segs
        timings, sentences, total = synthesize(segments, corpus, cfg, out)
        st["sentences"] = sentences
        st["timings"], st["duration"] = timings, total
    timings, total = st["timings"], st["duration"]
    sentences = st.data.get("sentences") or [[] for _ in segments]
    mark("voice")
    log.info("narration: %.1f min", total / 60)

    # 8. visual plan
    if "visual_plan" not in st:
        st["visual_plan"] = agents.plan_visuals(llm, cfg, segments, [d for _, d in timings], corpus, idea)
    plan = st["visual_plan"]
    mark("visual_plan")

    # chapters + metadata before the render: chapter titles go on screen
    chapters = _chapters(segments, timings)
    if "metadata" not in st:
        st["metadata"] = agents.metadata(llm, idea, segments, corpus, chapters)
    md = st["metadata"]
    labels = md.get("chapter_labels") or []
    chapter_at = {}
    if len(chapters) >= 3 and len(labels) >= len(chapters):
        romans = ["I", "II", "III", "IV", "V", "VI", "VII", "VIII"]
        for k, t in enumerate(chapters[1:], start=1):  # chapter I is the cold open: no card
            i = next((i for i, (s0, _) in enumerate(timings) if abs(s0 - t) < 0.01), None)
            if i is not None:
                chapter_at[i] = f"{romans[k] if k < len(romans) else k + 1}|{labels[k]}"

    # 9. fetch assets, build one render job per paragraph with exact frame boundaries
    if "jobs" not in st:
        fetch = Fetcher(cfg, out)
        log.info("look: %s", os.environ.get("LOOK") or (cfg["visuals"].get("ai") or {}).get("look", "oil"))
        lo, hi = cfg["visuals"]["seconds_per_shot"]
        tr = cfg["writing"]["quote_translation"]
        bounds = [s for s, _ in timings] + [total]
        bounds[0] = 0.0  # first paragraph covers the lead-in silence
        jobs, frame_pos, busy_until = [], 0, -999.0
        for i, seg in enumerate(segments):
            seg_start = bounds[i]
            seg_frames = round(bounds[i + 1] * FPS) - frame_pos
            p = plan[i] if i < len(plan) else {}
            shots = p.get("shots") or [{"source": "art", "query": "Indian miniature painting", "art": "Raja Ravi Varma"}]
            job = {"out": str(out / "shots" / f"{i:04d}.mp4"), "frames": seg_frames, "shots": [], "keywords": []}
            if seg["type"] == "quote":
                v = corpus.get(seg["verse"])
                asset = fetch.fetch(dict(shots[0], source="ai" if shots[0].get("source") == "ai" else "art"), seg_frames / FPS)
                if asset["kind"] != "image":  # quote cards need a still background
                    asset = fetch._placeholder(shots[0], 0)
                job["shots"] = [{**asset, "frames": seg_frames}]
                job["quote"] = {"text": v.text(tr), "ref": f"BHAGAVAD GITA {v.chapter}.{v.verse}",
                                "word_times": _word_times(sentences[i], seg_start)}
            else:
                cuts = _cut_points(sentences[i], seg_start, bounds[i + 1], len(shots), lo, hi)
                edges = [0] + [round((c - seg_start) * FPS) for c in cuts] + [seg_frames]
                for j in range(len(edges) - 1):
                    asset = fetch.fetch(shots[j % len(shots)], (edges[j + 1] - edges[j]) / FPS)
                    job["shots"].append({**asset, "frames": edges[j + 1] - edges[j]})
                busy_until = _overlays(job, p, sentences[i], seg_start, bounds[i + 1], chapter_at.get(i), busy_until)
            jobs.append(job)
            frame_pos += seg_frames
        if cfg["visuals"].get("parallax"):
            from pipeline import depth
            t0, done = time.time(), {}
            for j in jobs:
                if j.get("quote"):
                    continue
                for sh in j["shots"]:
                    if sh["kind"] == "image" and sh.get("aspect", 0) >= 1.42 and sh.get("source") != "placeholder":
                        if sh["path"] not in done:
                            done[sh["path"]] = depth.estimate(sh["path"], out / "assets")
                        if done[sh["path"]]:
                            sh["depth"] = done[sh["path"]]
            log.info("depth maps: %d of %d pictures in %.0fs", sum(1 for v in done.values() if v), len(done), time.time() - t0)
        for j in jobs:
            j["dust"] = bool(cfg["visuals"].get("dust"))
        st["credits"] = fetch.credits
        music = None
        if cfg["audio"].get("music_dir"):
            mdir = ROOT / cfg["audio"]["music_dir"]
            local = sorted(q for q in mdir.glob("*") if q.suffix.lower() in (".mp3", ".wav", ".m4a", ".ogg", ".flac")) if mdir.exists() else []
            if local:
                import random
                music = {"path": str(random.choice(local)), "credit": None}
        if not music and cfg["audio"].get("commons_music"):
            music = fetch.music(cfg["audio"]["commons_music"], min_seconds=90)
        st["music"] = music
        st["jobs"] = jobs
        sources = {}
        for j in jobs:
            for s in j["shots"]:
                sources[s["source"]] = sources.get(s["source"], 0) + 1
        log.info("assets by source: %s, music: %s", sources, (music or {}).get("credit") or (music or {}).get("path"))
        log.info("asset hits/misses per planned kind: %s", fetch.stats)
        for m in fetch.misses[:40]:
            log.info("asset miss: %s", m)
    jobs = st["jobs"]
    mark("fetch_assets")

    # 10. render
    final = out / "final.mp4"
    if "rendered" not in st:
        assemble(jobs, out / "narration.wav", out, (st.data.get("music") or {}).get("path"), cfg["audio"]["music_volume_db"],
                 workers=int(os.environ.get("RENDER_WORKERS", "2")))
        st["rendered"] = True
    mark("render")

    # 11. thumbnail: first real painting if there is one
    thumb = out / "thumbnail.jpg"
    if not thumb.exists():
        imgs = [s for j in jobs for s in j["shots"] if s["kind"] == "image"]
        best = ([s for s in imgs if s["source"] in ("ai", "commons") and s.get("aspect", 1.7) >= 1.2]
                or [s for s in imgs if s["source"] in ("ai", "commons")] or imgs)
        if best:
            thumbnail(best[0]["path"], idea.get("thumbnail_text", idea["title"]), thumb)
    mark("thumbnail_metadata")
    description = _description(md, chapters, st, corpus, cfg)
    (out / "description.txt").write_text(description)
    tags = list(dict.fromkeys((md.get("tags") or []) + cfg["upload"]["default_tags"]))
    (out / "title.txt").write_text(idea["title"])
    (out / "tags.txt").write_text(", ".join(tags))

    # 13. upload (private)
    if not args.no_upload and "video_id" not in st:
        from pipeline.upload import upload
        st["video_id"] = upload(final, thumb, idea["title"], description, tags, cfg)

    # history + result for the notification step
    if not args.fixture and not any(h.get("run") == out.name for h in history):
        history.append({"run": out.name, "title": idea["title"], "thesis": idea["thesis"],
                        "verses": [s["verse"] for s in segments if s["type"] == "quote"],
                        "video_id": st.data.get("video_id"), "date": dt.date.today().isoformat()})
        hist_path.parent.mkdir(parents=True, exist_ok=True)
        hist_path.write_text(json.dumps(history, indent=1, ensure_ascii=False))
    mark("upload_history")
    log.info("TIMINGS (s): %s", _T["stages"])
    result = {"stage_seconds": _T["stages"], "title": idea["title"], "video_id": st.data.get("video_id"), "duration_min": round(total / 60, 1),
              "critic_scores": [c.get("overall") for c in st.data.get("critiques", [])], "out_dir": str(out)}
    (out / "result.json").write_text(json.dumps(result, indent=1))
    print(json.dumps(result, indent=1))


def _cut_points(sents, start, end, n_shots, lo, hi):
    """Shot cuts inside a paragraph, placed in the pauses between sentences."""
    dur = end - start
    n = max(1, min(n_shots, int(dur // lo) or 1))
    while dur / n > hi * 1.4:
        n += 1
    if n == 1:
        return []
    gaps = [s + d + 0.12 for s, d, _ in sents[:-1]]  # just after a sentence ends
    cuts, prev = [], start
    for k in range(1, n):
        ideal = start + dur * k / n
        ok = [g for g in gaps if g - prev >= lo * 0.75 and end - g >= lo * 0.75 and g not in cuts]
        c = min(ok, key=lambda g: abs(g - ideal)) if ok else None
        if c is None or abs(c - ideal) > dur / n * 0.6:
            c = ideal if ideal - prev >= lo * 0.6 else None
        if c is not None:
            cuts.append(c)
            prev = c
    return sorted(cuts)


# seconds on screen per overlay style (must match render.overlay_patch)
_OV_DUR = {"kw": 2.6, "line": 3.8, "label": 4.5, "chapter": 3.6}


def _overlays(job, p, sents, seg_start, seg_end, chapter, busy_until):
    """On-screen text for one paragraph: chapter card, name labels, punchline, keywords.
    Centre-screen texts never overlap and keep a short gap; labels sit bottom left
    and only avoid each other and chapter cards."""
    cand = []
    if chapter:
        cand.append((seg_start + 0.2, chapter, "chapter"))
    lab = p.get("label")
    if lab:
        t = _keyword_time(sents, lab["at"])
        if t is not None:
            cand.append((t, lab["text"], "label"))
    if p.get("line"):
        t = _keyword_time(sents, p["line"], start=True)
        if t is not None:
            cand.append((t, p["line"], "line"))
    for kw in p.get("keywords") or ([p["keyword"]] if p.get("keyword") else []):
        t = _keyword_time(sents, kw)
        if t is not None:
            cand.append((t + 0.15, kw, "kw"))
    prio = {"chapter": 0, "label": 1, "line": 2, "kw": 3}
    taken = []  # (start, end, style)
    for t, text, style in sorted(cand, key=lambda c: prio[c[2]]):
        end = t + _OV_DUR[style]
        if end > seg_end + 0.5 or (style not in ("label", "chapter") and t < busy_until + 1.0):
            continue
        label_blockers = {"label", "chapter"}  # a label sits bottom left, below the punchline line
        def clashes(t, end):
            return [x1 for x0, x1, xs in taken if t < x1 + 1.0 and x0 < end + 1.0
                    and ((style == "label" and xs in label_blockers) or (style != "label" and xs != "label"))]
        c = clashes(t, end)
        if c and style == "label":  # a name may come a moment later, right after the chapter card
            t = max(c) + 1.0
            end = t + _OV_DUR[style]
            c = clashes(t, end) or (end > seg_end + 0.5)
        if c:
            continue
        taken.append((t, end, style))
        job["keywords"].append([max(0, round((t - seg_start) * FPS)), text, style])
    job["keywords"].sort(key=lambda k: k[0])
    centre = [e for s0, e, st_ in taken if st_ != "label"]
    return max([busy_until] + centre)


def _keyword_time(sents, kw, start=False):
    """When kw is spoken: roughly by its position inside the sentence. start=True: when it begins
    (for the punchline line, so it is on screen while it is being said)."""
    k = kw.lower().strip(" .,;:!?")
    for s, d, text in sents:
        pos = text.lower().find(k)
        if pos >= 0:  # roughly when the word is spoken inside the sentence
            return s + d * pos / max(1, len(text))
    return None


def _word_times(sents, seg_start):
    out = []
    for s, d, text in sents:
        words = text.split()
        for k in range(len(words)):
            out.append(s - seg_start + d * 0.92 * k / max(1, len(words)))
    return out


def _chapters(segments, timings, n=5):
    narr = [i for i, s in enumerate(segments) if s["type"] == "narration"]
    if len(narr) < n * 2:
        return [0.0]
    idx = [narr[round(k * len(narr) / n)] for k in range(n)]
    return [0.0] + [timings[i][0] for i in idx[1:]]


def _description(md, chapters, st, corpus, cfg):
    labels = md.get("chapter_labels") or []
    parts = [md.get("description", "").strip(), ""]
    if len(chapters) >= 3 and len(labels) >= len(chapters):
        parts += [f"{agents._ts(t)} {labels[i]}" for i, t in enumerate(chapters)] + [""]
    tr = cfg["writing"]["quote_translation"]
    verses = [corpus.get(s["verse"]) for s in st["segments"] if s["type"] == "quote"]
    if verses:
        parts.append(f"Gita translations: {verses[0].author(tr)}.")
    parts.append("Narration voice is AI-generated.")
    credits = list(st.data.get("credits") or [])
    mus = (st.data.get("music") or {}).get("credit")
    if mus:
        parts += ["", f"Music: {mus}"]
    if credits:
        parts += ["", "Image credits (Wikimedia Commons):"] + [f"- {c}" for c in credits]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(parts)).strip()


if __name__ == "__main__":
    sys.exit(main())
