"""Fact grounding: plain-text Wikipedia extracts for the video's case study.

The writer and the critic both see these, and the style rules forbid
historical claims that are not backed by them. Wikipedia is free, needs no key
and is reachable from GitHub Actions.
"""
from __future__ import annotations

import logging
import os

import requests

log = logging.getLogger(__name__)
API = "https://en.wikipedia.org/w/api.php"
_REPO = os.environ.get("GITHUB_REPOSITORY")
UA = {"User-Agent": "DharmaPipeline/1.1 (" + (f"https://github.com/{_REPO}" if _REPO else "personal non-commercial video project") + ") python-requests"}


def _extract(title: str, max_chars: int) -> tuple[str, str] | None:
    r = requests.get(API, params={"action": "query", "format": "json", "prop": "extracts", "explaintext": 1,
                                  "redirects": 1, "titles": title}, headers=UA, timeout=30)
    r.raise_for_status()
    for page in (r.json().get("query") or {}).get("pages", {}).values():
        text = page.get("extract") or ""
        if text:
            # drop the reference-ish tail sections
            for cut in ("\n== See also ==", "\n== References ==", "\n== Notes ==", "\n== Further reading =="):
                text = text.split(cut)[0]
            return page["title"], text[:max_chars]
    return None


def _search(query: str) -> str | None:
    r = requests.get(API, params={"action": "query", "format": "json", "list": "search", "srsearch": query, "srlimit": 1},
                     headers=UA, timeout=30)
    r.raise_for_status()
    hits = (r.json().get("query") or {}).get("search", [])
    return hits[0]["title"] if hits else None


def gather(idea: dict, max_total: int = 14000) -> str:
    titles = idea.get("wikipedia") or []
    if isinstance(titles, str):
        titles = [titles]
    if not titles and idea.get("story"):
        titles = [idea["story"]]
    titles = titles[:3]
    per = max_total // max(1, len(titles))
    parts = []
    for t in titles:
        try:
            got = _extract(t, per)
            if not got:
                alt = _search(t)
                got = _extract(alt, per) if alt else None
            if got:
                parts.append(f"## {got[0]} (Wikipedia)\n{got[1].strip()}")
                log.info("facts: %s (%d chars)", got[0], len(got[1]))
            else:
                log.warning("facts: nothing found for %r", t)
        except Exception as e:
            log.warning("facts: %r failed: %s", t, e)
    return "\n\n".join(parts) or "(no facts available: make no specific historical claims)"
