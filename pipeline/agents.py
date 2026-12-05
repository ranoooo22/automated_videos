"""The writing agents: ideas -> selection -> research -> outline -> script <-> critic
-> visual plan -> metadata. Each agent is a plain function with its prompt in
pipeline/prompts/. No framework on purpose: easy to read, easy to fix.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path

from .corpus import MARKER, Corpus
from .llm import LLM
from .visuals import look

log = logging.getLogger(__name__)
PROMPTS = Path(__file__).parent / "prompts"


def _p(name: str, **kw) -> str:
    return (PROMPTS / f"{name}.md").read_text(encoding="utf-8").format(**kw)


def _style() -> str:
    return (PROMPTS / "style.md").read_text(encoding="utf-8")


# ---------------------------------------------------------------- ideas
def generate_ideas(llm: LLM, cfg: dict, history: list[str]) -> list[dict]:
    hist = "\n".join(f"- {h}" for h in history[-200:]) or "(none yet)"
    out = llm.json(
        "You are a content strategist for a YouTube philosophy channel.",
        _p("ideas", style=_style(), audience=cfg["channel"]["audience"], history=hist),
        temperature=1.0,
    )
    ideas = out["ideas"] if isinstance(out, dict) else out
    lowered = {h.lower() for h in history}
    return [i for i in ideas if i.get("title", "").lower() not in lowered]


def select_idea(llm: LLM, cfg: dict, ideas: list[dict]) -> dict:
    listing = "\n".join(f"{n}. {json.dumps(i, ensure_ascii=False)}" for n, i in enumerate(ideas))
    out = llm.json(
        "You are a demanding YouTube editor.",
        _p("select", audience=cfg["channel"]["audience"], ideas=listing),
        temperature=0.3,
    )
    idx = int(out.get("chosen_index", 0))
    idea = dict(ideas[max(0, min(idx, len(ideas) - 1))])
    idea["thumbnail_text"] = out.get("thumbnail_text") or idea["title"].upper()
    idea["selection_reason"] = out.get("reason", "")
    return idea


# ---------------------------------------------------------------- research
def research(corpus: Corpus, cfg: dict, idea: dict) -> list[str]:
    terms = idea.get("search_terms") or []
    query = " ".join(terms if isinstance(terms, list) else [str(terms)]) + " " + idea.get("thesis", "")
    verses = corpus.search(query, k=cfg["writing"]["verses_for_research"])
    return [v.id for v in verses]


# ---------------------------------------------------------------- outline + script
def outline(llm: LLM, cfg: dict, corpus: Corpus, idea: dict, verse_ids: list[str], facts: str = "") -> dict:
    tr = cfg["writing"]["quote_translation"]
    return llm.json(
        "You are a senior writer of philosophical video essays.",
        _p(
            "outline",
            style=_style(),
            title=idea["title"],
            thesis=idea["thesis"],
            story=idea.get("story", ""),
            concepts=", ".join(idea.get("concepts", [])),
            facts=facts,
            candidates=corpus.candidates_block([corpus.get(v) for v in verse_ids], tr),
            max_quotes=cfg["writing"]["max_quotes_per_video"],
            target_words=cfg["channel"]["target_words"][1],
        ),
        temperature=0.8,
    )


def write_and_critique(llm: LLM, cfg: dict, corpus: Corpus, idea: dict, verse_ids: list[str], plan: dict, facts: str = ""):
    """Writer/critic loop. Returns (segments, critique_history)."""
    w = cfg["writing"]
    lo, hi = cfg["channel"]["target_words"]
    tr = w["quote_translation"]
    cands = corpus.candidates_block([corpus.get(v) for v in verse_ids], tr)
    revision = ""
    history = []
    best = None
    for round_ in range(w["max_revisions"] + 1):
        raw = llm.text(
            "You are a senior writer of philosophical video essays. Output only the narration.",
            _p(
                "script",
                style=_style(),
                title=idea["title"],
                thesis=idea["thesis"],
                outline=json.dumps(plan, ensure_ascii=False, indent=1),
                facts=facts,
                candidates=cands,
                max_quotes=w["max_quotes_per_video"],
                min_words=lo,
                max_words=hi,
                revision=revision,
            ),
            temperature=0.85,
        )
        segments, problems = parse_script(raw, set(verse_ids), w["max_quotes_per_video"])
        words = narration_words(segments)
        crit = llm.json(
            "You are a harsh, precise editor.",
            _p(
                "critic",
                style=_style(),
                title=idea["title"],
                thesis=idea["thesis"],
                facts=facts,
                script=render_for_review(segments, corpus, tr),
                words=words,
                min_words=lo,
                max_words=hi,
            ),
            temperature=0.2,
        )
        overall = float(crit.get("overall", 0))
        crit["round"], crit["words"], crit["parse_problems"] = round_, words, problems
        history.append(crit)
        log.info("script round %d: score %.1f, %d words", round_, overall, words)
        if best is None or overall > best[0]:
            best = (overall, segments)
        length_ok = lo * 0.95 <= words <= hi * 1.05
        if overall >= w["critic_min_score"] and length_ok and not crit.get("accuracy_issues"):
            break
        notes = list(crit.get("revision_notes", []))
        notes += [f"Fix or remove this doubtful claim: {a}" for a in crit.get("accuracy_issues", [])]
        notes += [f"Cut this cliche: {c}" for c in crit.get("cliches", [])]
        notes += problems
        if not length_ok:
            if words > hi:
                notes.append(f"The script has {words} words; it MUST be between {lo} and {hi}. "
                             f"Cut about {words - (lo + hi) // 2} words: remove whole sentences and the weakest paragraph, "
                             "do not just shorten words.")
            else:
                notes.append(f"The script has {words} words; it MUST be between {lo} and {hi}. Add about {(lo + hi) // 2 - words} words of concrete scene.")
        revision = (
            "\n\nThis is a REVISION. Your previous draft is below, followed by the editor's notes. "
            "Rewrite the full script, keeping what works and fixing every note.\n\nPREVIOUS DRAFT:\n"
            + raw
            + "\n\nEDITOR NOTES:\n"
            + "\n".join(f"- {n}" for n in notes)
        )
    segments = best[1]
    words = narration_words(segments)
    if words > hi * 1.05:  # writers overshoot; a dedicated cutting pass works better than another rewrite
        target = (lo + hi) // 2
        raw = llm.text(
            "You are a film editor who tightens narration scripts. Output only the script.",
            "Shorten this narration script to about " + str(target) + f" words (now {words}). "
            "Cut whole sentences and the weakest passages; keep the hook, the case study's key scenes, "
            "every [[BGx.y]] verse marker line exactly as it is, the [pause] marks you keep, and the final line. "
            "Do not add anything new. Same format: plain paragraphs separated by blank lines.\n\n"
            + render_for_review(segments, corpus, tr, markers_only=True),
            temperature=0.3,
        )
        cut, _ = parse_script(raw, set(verse_ids), w["max_quotes_per_video"])
        cw = narration_words(cut)
        log.info("cutting pass: %d -> %d words", words, cw)
        if lo * 0.85 <= cw < words:
            segments = cut
    return segments, history


def parse_script(raw: str, allowed: set[str], max_quotes: int):
    """Split writer output into narration/quote segments. Enforces the verse whitelist."""
    segments, problems, quotes = [], [], 0
    raw = re.sub(r"^```.*?$", "", raw, flags=re.M)
    for para in re.split(r"\n\s*\n", raw.strip()):
        para = para.strip()
        if not para:
            continue
        # re.split with a capture group alternates: text, id, text, id, text ...
        parts = MARKER.split(para)
        for n, part in enumerate(parts):
            if n % 2 == 0:
                text = _clean(part)
                if text and not _unpause(text).strip():  # a lone [pause] belongs to the line before
                    if segments and segments[-1]["type"] == "narration":
                        segments[-1]["text"] += " [pause]"
                elif text:
                    segments.append({"type": "narration", "text": text})
            elif part not in allowed:
                problems.append(f"Verse {part} was not in the allowed list and was removed.")
            elif quotes >= max_quotes:
                problems.append(f"Too many verse quotes; {part} was removed.")
            else:
                segments.append({"type": "quote", "verse": part})
                quotes += 1
    return segments, problems


def _clean(s: str) -> str:
    s = re.sub(r"[*_#>]+", "", s)          # stray markdown
    s = re.sub(r"\s+", " ", s)
    return s.replace("—", ", ").replace(" ,", ",").strip()


def narration_words(segments) -> int:
    return sum(len(_unpause(s["text"]).split()) for s in segments if s["type"] == "narration")


def _unpause(s: str) -> str:
    return re.sub(r"\s*\[pause\]", "", s, flags=re.I)


def render_for_review(segments, corpus: Corpus, tr: str, markers_only=False) -> str:
    out = []
    for s in segments:
        if s["type"] == "quote":
            out.append(f"[[{s['verse']}]]" if markers_only else f"[[{s['verse']}]] [{corpus.get(s['verse']).text(tr)}]")
        else:
            out.append(s["text"])
    return "\n\n".join(out)


# ---------------------------------------------------------------- visuals + metadata
def plan_visuals(llm: LLM, cfg: dict, segments: list[dict], durations: list[float], corpus: Corpus,
                 idea: dict | None = None, batch: int = 8) -> list[dict]:
    """Picture plan, asked for in batches of paragraphs: small answers survive
    free-tier output and rate limits, and one bad batch does not sink the video."""
    lo, hi = cfg["visuals"]["seconds_per_shot"]
    tr = cfg["writing"]["quote_translation"]
    lines = []
    for i, (s, d) in enumerate(zip(segments, durations)):
        n = max(1, round(d / ((lo + hi) / 2)))
        text = _unpause(s["text"]) if s["type"] == "narration" else "(verse) " + corpus.get(s["verse"]).text(tr)
        lines.append(f"{i}. [{n} shots, {d:.0f}s] {text}")
    by_idx = {}
    for b in range(0, len(lines), batch):
        part = lines[b:b + batch]
        context = f"Video: {idea['title']} (case study: {idea.get('story', '')})\n\n" if idea else ""
        try:
            out = llm.json(
                "You are a visual editor for documentary-style video essays.",
                _p("visuals", hint=cfg["visuals"]["commons_categories_hint"], shares=look(cfg).get("shares", "ai about 55%, art about 30%"),
                   shots_hint="the given number of", paragraphs=context + "\n".join(part)),
                temperature=0.6,
            )
        except Exception as e:
            log.warning("visual plan for paragraphs %d-%d failed, using a generic plan: %s", b, b + len(part) - 1, str(e)[:200])
            continue
        for p in (out.get("plan", []) if isinstance(out, dict) else out):
            try:
                by_idx[int(p["paragraph"])] = p
            except (KeyError, ValueError, TypeError):
                continue
    story = (idea or {}).get("story", "Indian miniature painting").split("(")[0].strip()
    generic = [{"source": "ai", "query": f"{story}, a lone figure seen from behind in a vast dim hall", "art": f"{story} painting"},
               {"source": "ai", "query": "a single oil lamp burning on a stone floor of an ancient Indian temple at night", "art": "Raja Ravi Varma"}]
    plan = []
    for i, s in enumerate(segments):
        p = by_idx.get(i) or {}
        shots = p.get("shots") or generic
        said = _unpause(s["text"]).lower() if s["type"] == "narration" else ""

        def spoken(t):  # on-screen text must be spoken in this paragraph, otherwise it cannot be synced
            return isinstance(t, str) and t.strip() and t.lower().strip(" .,;:!?") in said

        kws = p.get("keywords") or ([p["keyword"]] if p.get("keyword") else [])
        kws = [k for k in kws if spoken(k) and len(k.split()) <= 4][:3]
        line = p.get("line") if spoken(p.get("line")) and len(str(p.get("line")).split()) <= 12 else None
        label = p.get("label") if isinstance(p.get("label"), dict) else None
        if label and not (label.get("text") and spoken(label.get("at"))):
            label = None
        plan.append({"paragraph": i, "keywords": kws, "line": line, "label": label, "shots": shots})
    return plan


def metadata(llm: LLM, idea: dict, segments, corpus, chapters: list[float]) -> dict:
    script = "\n\n".join(_unpause(s["text"]) for s in segments if s["type"] == "narration")
    verses = ", ".join(f"{corpus.get(s['verse']).chapter}.{corpus.get(s['verse']).verse}"
                       for s in segments if s["type"] == "quote") or "none"
    ch = "\n".join(f"{i}. starts at {_ts(t)}" for i, t in enumerate(chapters))
    return llm.json(
        "You write YouTube metadata for a philosophy channel. No clickbait lies, no emojis.",
        _p("metadata", title=idea["title"], thesis=idea["thesis"], verses=verses, script=script[:12000], chapters=ch),
        temperature=0.6,
    )


def _ts(t: float) -> str:
    t = int(t)
    return f"{t // 60}:{t % 60:02d}"
