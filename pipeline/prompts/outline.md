{style}

Write the outline for this video.

Title: {title}
Thesis: {thesis}
Case study / story spine: {story}
Concepts: {concepts}

FACTS (from Wikipedia; the only source for historical claims):
---
{facts}
---

Gita verses you may use (you may only cite these markers, max {max_quotes}):
{candidates}

Structure (about {target_words} words total when written out):
1. Hook (60-100 words): open inside a scene of the case study, at the moment of
   highest tension, or on an uncomfortable statement. No "In this video".
2. Four or five movements. Each has: the point it makes, the part of the case
   study it uses (a concrete scene), the idea or text that illuminates it, and
   optionally one verse marker. The movements must deepen: the ideal first
   looks noble, then its price and shadow become visible.
3. Turn: the moment the paradox resolves or is honestly left open, ideally
   carried by the climax or the end of the case study.
4. Ending (80-120 words): lands on one sentence the viewer will remember.
   No "subscribe", no summary of the points.

Return JSON:
{{"hook": "...", "movements": [{{"point": "...", "scene": "...", "idea": "...", "verse": "[[BGx.y]] or null"}}],
"turn": "...", "ending": "...", "final_line": "..."}}
