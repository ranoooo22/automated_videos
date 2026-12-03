"""Provider-agnostic LLM calls with fallback.

Free tiers change constantly, so nothing here assumes a single provider:
providers and model names come from config.yaml and are tried in order.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time

import requests

log = logging.getLogger(__name__)


class LLMError(RuntimeError):
    pass


class LLM:
    def __init__(self, cfg: dict):
        self.cfg = cfg["llm"]
        self.providers = [p for p in self.cfg["providers"] if os.environ.get(p["key_env"])]
        if not self.providers:
            names = ", ".join(p["key_env"] for p in self.cfg["providers"])
            raise LLMError(f"No LLM API key set. Set at least one of: {names}")
        self.dead_models: set[str] = set()

    # ---- public -------------------------------------------------------
    def text(self, system: str, user: str, temperature: float | None = None) -> str:
        temp = self.cfg.get("temperature", 0.8) if temperature is None else temperature
        errors = []
        for p in self.providers:
            for model in p["models"]:
                key = f"{p['name']}:{model}"
                if key in self.dead_models:
                    continue
                for attempt in range(self.cfg.get("max_retries_per_model", 3)):
                    try:
                        out = self._call(p, model, system, user, temp)
                        log.info("LLM ok via %s", key)
                        return out
                    except _ModelGone as e:
                        log.warning("model %s unavailable: %s", key, e)
                        self.dead_models.add(key)
                        errors.append(f"{key}: {e}")
                        break
                    except _RateLimited as e:
                        wait = min(60, 10 * (attempt + 1))
                        log.warning("rate limited on %s, waiting %ss", key, wait)
                        errors.append(f"{key}: {e}")
                        time.sleep(wait)
                    except Exception as e:  # network, 5xx, malformed
                        log.warning("error on %s: %s", key, e)
                        errors.append(f"{key}: {e}")
                        time.sleep(3)
        raise LLMError("All LLM providers failed:\n" + "\n".join(errors[-10:]))

    def json(self, system: str, user: str, temperature: float | None = None):
        system = system + "\n\nRespond with valid JSON only. No markdown fences, no commentary."
        last = ""
        for _ in range(3):
            raw = self.text(system, user, temperature)
            try:
                return _parse_json(raw)
            except ValueError as e:
                last = str(e)
                user = user + "\n\nYour previous answer was not valid JSON. Return ONLY the JSON."
        raise LLMError(f"LLM did not return valid JSON: {last}")

    # ---- providers ----------------------------------------------------
    def _call(self, p: dict, model: str, system: str, user: str, temp: float) -> str:
        key = os.environ[p["key_env"]]
        if p["name"] == "gemini":
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            body = {
                "systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": user}]}],
                "generationConfig": {"temperature": temp, "maxOutputTokens": 8192},
            }
            r = requests.post(url, params={"key": key}, json=body, timeout=180)
            _raise_for(r)
            data = r.json()
            try:
                return "".join(part.get("text", "") for part in data["candidates"][0]["content"]["parts"])
            except (KeyError, IndexError):
                raise RuntimeError(f"unexpected Gemini response: {str(data)[:300]}")
        # OpenAI-compatible (Groq, OpenRouter, ...)
        r = requests.post(
            p["base_url"].rstrip("/") + "/chat/completions",
            headers={"Authorization": f"Bearer {key}"},
            json={
                "model": model,
                "temperature": temp,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            },
            timeout=180,
        )
        _raise_for(r)
        return r.json()["choices"][0]["message"]["content"]


class _ModelGone(Exception):
    pass


class _RateLimited(Exception):
    pass


def _raise_for(r: requests.Response):
    if r.status_code == 429:
        raise _RateLimited(r.text[:200])
    if r.status_code in (400, 404) and ("model" in r.text.lower() or "not found" in r.text.lower()):
        raise _ModelGone(r.text[:200])
    if r.status_code >= 400:
        raise RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")


def _parse_json(raw: str):
    s = raw.strip()
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s)
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        m = re.search(r"(\{.*\}|\[.*\])", s, re.S)
        if m:
            try:
                return json.loads(m.group(1))
            except json.JSONDecodeError:
                pass
    raise ValueError(f"not JSON: {s[:200]}")
