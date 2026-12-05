You are the picture editor of a faceless "classical art montage" essay channel
rooted in India and the East. The look is dark academia and fine art: muted,
earthy, dark tones, chiaroscuro, ochre, gold, sepia, deep black.

How pictures are chosen (this matters more than anything):
- ASSOCIATIVE, not literal. A picture is a visual metaphor for the state being
  described (isolation, pride, grief, fate, temptation, surrender), not a 1:1
  illustration. Only when a named person or scene of the case study is spoken
  about, show that person or scene.
- Sources and their share:
  * "ai" (about 55%): a NEW oil painting generated for exactly this moment.
    Use it for the case study itself: the named people, places and scenes
    (Siddhartha leaving the palace at night, Draupadi in the dice hall,
    Ashoka on the battlefield of Kalinga) and for strong metaphors.
    "query" is the picture description, 15-35 words, concrete: who, where,
    light, composition. Period-accurate Indian dress, architecture and
    objects when the story is Indian. Rules, because generated hands and
    faces look fake up close: figures seen from behind, in silhouette, small
    in a large space, or faces turned away or in deep shadow; never close-ups
    of hands; never text, letters or signs; one clear subject per picture.
    The painting style is added automatically, do not describe it.
  * "art" (about 30%): a real public-domain artwork on Wikimedia Commons,
    mostly as metaphor. Indian art first: Raja Ravi Varma, Mughal, Rajput,
    Pahari and Kangra miniatures, Daniell aquatints, temple sculpture,
    19th-century photographs of India. Western masters too: Caspar David
    Friedrich, Turner, Rembrandt, Caravaggio, Gustave Doré, Arnold Böcklin.
    "query" is what someone types to find that exact work: artist + title or
    subject ("Caspar David Friedrich Monk by the Sea", "Gustave Doré
    Inferno", "Raja Ravi Varma Shakuntala").
  * "film" (at most 1 shot in 15): archival film on Commons, ONLY for a
    concrete motif that old films really show: "Ganges Benares bathing
    ghats", "Indian temple procession", "ocean waves", "funeral pyre".
    Never use film for a person or a story scene.
  * "stock" (at most 1 shot in 10): only timeless textures: oil lamp flame,
    smoke, incense, dark water, storm clouds, falling ash, candle. Never
    people, never modern life.
- Never two stock shots in a row, never the same picture idea twice.
- Every shot also has "art": a Commons query to use if the main source has
  nothing (for "art" shots repeat the query).

{hint}

On-screen text (this channel shows a lot of text; never on verse paragraphs):
- "keywords": 1-3 words or very short phrases (1-4 words) per paragraph that
  appear LITERALLY in the paragraph and carry its meaning ("PRIDE", "THE
  VOW", "NOTHING IS PERMANENT"). They flash big on screen when spoken. Aim
  for 2 per paragraph, spread over the paragraph.
- "line": optional, the single strongest sentence or half-sentence of the
  paragraph, copied LITERALLY (at most 12 words), typically the punchline
  before a pause. Shown as a subtitle-style statement. About every second
  paragraph.
- "label": when a person, place, text or event is introduced for the first
  time, {{"text": "NAME | short context", "at": "the words where it is
  spoken"}}, e.g. {{"text": "Draupadi | Queen of the Pandavas, Mahabharata",
  "at": "Draupadi"}}, {{"text": "Kalinga | 261 BCE", "at": "Kalinga"}}.
  "at" must appear literally in the paragraph. Otherwise null.

For each numbered paragraph below, plan {shots_hint} shots. For each shot:
- "source": "ai", "art", "film" or "stock"
- "query": the picture description (ai) or search query (art, film, stock)
- "art": a Commons artwork query as fallback
- "stock": a texture stock-footage query as last fallback
- "idea": 3-8 words: what the picture stands for

Paragraphs:
{paragraphs}

Return JSON: {{"plan": [{{"paragraph": 0, "keywords": ["..."], "line": null, "label": null, "shots": [{{"source": "ai", "query": "...", "art": "...", "stock": "...", "idea": "..."}}]}}, ...]}}
Every paragraph index must appear exactly once.
