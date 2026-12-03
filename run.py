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
from pipeline.render import assemble, thumbnail, verse_card
from pipeline.visuals import Fetcher, split_shots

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

    # 4-6. outline, script, critic loop
    if "segments" not in st:
        st["outline"] = agents.outline(llm, cfg, corpus, idea, st["verses"])
        segs, critiques = agents.write_and_critique(llm, cfg, corpus, idea, st["verses"], st["outline"])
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
        timings, total = synthesize(segments, corpus, cfg, out)
        st["timings"], st["duration"] = timings, total
    timings, total = st["timings"], st["duration"]
    mark("voice")
    log.info("narration: %.1f min", total / 60)

    # 8. visual plan
    if "visual_plan" not in st:
        st["visual_plan"] = agents.plan_visuals(llm, cfg, segments, [d for _, d in timings], corpus)
    plan = st["visual_plan"]
    mark("visual_plan")

    # 9. fetch assets, build render jobs with exact frame boundaries
    if "jobs" not in st:
        fps = cfg["visuals"]["fps"]
        lo, hi = cfg["visuals"]["seconds_per_shot"]
        fetch = Fetcher(cfg, out)
        jobs, frame_pos = [], 0
        bounds = [s for s, _ in timings] + [total]
        bounds[0] = 0.0  # first shot covers the lead-in silence
        tr = cfg["writing"]["quote_translation"]
        for i, seg in enumerate(segments):
            seg_frames = round(bounds[i + 1] * fps) - frame_pos
            shots = (plan[i]["shots"] if i < len(plan) else []) or [{"commons": "Indian painting", "stock": "candle flame", "prefer": "commons"}]
            if seg["type"] == "quote":
                v = corpus.get(seg["verse"])
                card = verse_card(v.text(tr), f"BHAGAVAD GITA {v.chapter}.{v.verse}", out / f"verse_{i}.png")
                asset = fetch.fetch(dict(shots[0], prefer="commons"), seg_frames / fps)
                if asset["kind"] != "image":  # cards need a still background
                    asset = fetch._placeholder(shots[0], 0)
                jobs.append({**asset, "frames": seg_frames, "overlay": str(card), "out": str(out / "shots" / f"{len(jobs):04d}.mp4")})
            else:
                lens = split_shots(seg_frames / fps, len(shots), lo, hi)
                acc = 0
                for j, L in enumerate(lens):
                    f = seg_frames - acc if j == len(lens) - 1 else round(L * fps)
                    acc += f
                    asset = fetch.fetch(shots[j % len(shots)], f / fps)
                    jobs.append({**asset, "frames": f, "out": str(out / "shots" / f"{len(jobs):04d}.mp4")})
            frame_pos += seg_frames
        st["jobs"], st["credits"] = jobs, fetch.credits
        sources = {}
        for j in jobs:
            sources[j["source"]] = sources.get(j["source"], 0) + 1
        log.info("assets by source: %s", sources)
    jobs = st["jobs"]
    mark("fetch_assets")

    # 10. render
    final = out / "final.mp4"
    if "rendered" not in st:
        assemble(jobs, out / "narration.wav", out, ROOT / cfg["audio"]["music_dir"], cfg["audio"]["music_volume_db"],
                 workers=int(os.environ.get("RENDER_WORKERS", "2")))
        st["rendered"] = True
    mark("render")

    # 11. thumbnail: first real painting if there is one
    thumb = out / "thumbnail.jpg"
    if not thumb.exists():
        imgs = [j for j in jobs if j["kind"] == "image" and j["source"] == "commons"] or [j for j in jobs if j["kind"] == "image"]
        if imgs:
            thumbnail(imgs[0]["path"], idea.get("thumbnail_text", idea["title"]), thumb)

    # 12. metadata
    chapters = _chapters(segments, timings)
    if "metadata" not in st:
        st["metadata"] = agents.metadata(llm, idea, segments, corpus, chapters)
    md = st["metadata"]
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
    credits = st.data.get("credits") or []
    if credits:
        parts += ["", "Image credits (Wikimedia Commons):"] + [f"- {c}" for c in credits]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(parts)).strip()


if __name__ == "__main__":
    sys.exit(main())
