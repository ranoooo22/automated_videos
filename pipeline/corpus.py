"""Verse corpus: search and quote rendering.

The LLM never writes scripture text. It may only reference verse ids such as
[[BG2.47]] from the candidate list it was given; this module replaces each
marker with the exact translation from corpus/gita.jsonl.
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import dataclass

from . import ROOT

MARKER = re.compile(r"\[\[(BG\d{1,2}\.\d{1,2})\]\]")
_WORD = re.compile(r"[a-z]+")
_STOP = set("""a an the and or of to in on is are be was were it its this that thou thy thee
he his him who whom which with for by as at from not no but all so do does i me my he
shall will hath hast art have has o ye you your they them their there then than when""".split())


def _tok(s: str) -> list[str]:
    return [w for w in _WORD.findall(s.lower()) if w not in _STOP and len(w) > 2]


@dataclass
class Verse:
    id: str
    chapter: int
    verse: int
    sanskrit: str
    transliteration: str
    translations: dict

    def text(self, translator: str) -> str:
        t = self.translations.get(translator) or next(iter(self.translations.values()))
        return t["text"].strip()

    def author(self, translator: str) -> str:
        t = self.translations.get(translator) or next(iter(self.translations.values()))
        return t["author"]


class Corpus:
    def __init__(self, path=None):
        self.verses: dict[str, Verse] = {}
        with open(path or ROOT / "corpus" / "gita.jsonl", encoding="utf-8") as f:
            for line in f:
                d = json.loads(line)
                self.verses[d["id"]] = Verse(**d)
        # BM25 index over all English translations of each verse
        self._docs = {
            vid: _tok(" ".join(t["text"] for t in v.translations.values()))
            for vid, v in self.verses.items()
        }
        self._df = Counter(w for toks in self._docs.values() for w in set(toks))
        self._avgdl = sum(len(t) for t in self._docs.values()) / len(self._docs)

    def search(self, query: str, k: int = 15) -> list[Verse]:
        q = _tok(query)
        n = len(self._docs)
        scores = {}
        for vid, toks in self._docs.items():
            tf = Counter(toks)
            s = 0.0
            for w in q:
                if w not in tf:
                    continue
                idf = math.log(1 + (n - self._df[w] + 0.5) / (self._df[w] + 0.5))
                s += idf * tf[w] * 2.2 / (tf[w] + 1.2 * (0.25 + 0.75 * len(toks) / self._avgdl))
            if s > 0:
                scores[vid] = s
        best = sorted(scores, key=scores.get, reverse=True)[:k]
        return [self.verses[v] for v in best]

    def get(self, vid: str) -> Verse | None:
        return self.verses.get(vid)

    def candidates_block(self, verses: list[Verse], translator: str) -> str:
        return "\n".join(f"[[{v.id}]] (Gita {v.chapter}.{v.verse}): {v.text(translator)}" for v in verses)
