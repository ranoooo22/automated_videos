# dharma-pipeline

Automated, zero-cost pipeline for a faceless long-form YouTube channel:
philosophical video essays (10-12 min) built on Hindu thought.

```
GitHub Actions (cron)
 ├ ideas → select → verse research → outline → script ⇄ critic   (LLM agents, pipeline/agents.py)
 ├ Kokoro TTS narration                                          (pipeline/tts.py)
 ├ visual plan → Wikimedia Commons / Pexels / Pixabay            (pipeline/visuals.py)
 ├ Ken Burns + verse cards + grade → FFmpeg                      (pipeline/render.py)
 ├ thumbnail + metadata + chapters
 └ private upload → GitHub issue "ready to publish"              (pipeline/upload.py)
```

Scripture safety: the LLM never writes verse text. It may only place markers
like `[[BG2.47]]` from a list of candidate verses retrieved from
`corpus/gita.jsonl`; code inserts the exact translation. Unknown markers are dropped.

Setup (German): see [SETUP.md](SETUP.md).

Local test without any API key:

```
pip install -r requirements.txt
python run.py --fixture tests/fixture.json --no-upload --max-seconds 60
python tests/mock_llm_test.py
```

Data: verse corpus derived from vedicscriptures/vedicscriptures.github.io (MIT).
Fonts: EB Garamond, Cinzel (SIL Open Font License).
