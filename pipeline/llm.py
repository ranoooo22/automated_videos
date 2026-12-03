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
        self.good_model: str | None = None
        # Model names get retired constantly. Ask each provider what exists right
        # now and append the best candidates after the ones listed in config.
        for p in self.providers:
            try:
                found = discover_models(p)
            except Exception as e:
                log.warning("model discovery failed for %s: %s", p["name"], e)
                found = []
            p["models"] = list(dict.fromkeys(list(p.get("models", [])) + found))
            log.info("%s models to try: %s", p["name"], p["models"][:6])

    # ---- public -------------------------------------------------------
    def text(self, system: str, user: str, temperature: float | None = None) -> str:
        # Free tiers answer 429/503 a lot. Quotas are per model, so on failure we
        # move on to the next model immediately and only sleep when a whole pass
        # over every model failed.
        last = None
        for pass_ in range(6):
            try:
                return self._text_once(system, user, temperature)
            except LLMError as e:
                last = e
                if pass_ < 5:
                    wait = 20 * (pass_ + 1)
                    log.warning("every model failed this pass, waiting %ss", wait)
                    time.sleep(wait)
        raise last

    def _candidates(self):
        out = []
        for p in self.providers:
            for model in p["models"][:6]:
                if f"{p['name']}:{model}" not in self.dead_models:
                    out.append((p, model))
        # the model that answered last time goes first: it usually works again
        out.sort(key=lambda pm: f"{pm[0]['name']}:{pm[1]}" != self.good_model)
        return out

    def _text_once(self, system: str, user: str, temperature: float | None = None) -> str:
        temp = self.cfg.get("temperature", 0.8) if temperature is None else temperature
        errors = []
        for p, model in self._candidates():
            key = f"{p['name']}:{model}"
            try:
                out = self._call(p, model, system, user, temp)
                out = re.sub(r"<think>.*?</think>", "", out, flags=re.S).strip()
                if not out:
                    raise RuntimeError("empty response")
                if key != self.good_model:
                    log.info("LLM ok via %s", key)
                self.good_model = key
                return out
            except _ModelGone as e:
                log.warning("model %s unavailable, dropping it: %s", key, str(e)[:150])
                self.dead_models.add(key)
            except _RateLimited as e:
                msg = str(e)
                # "limit: 0" = this model has no free quota at all; PerDay = used up for today
                if "limit: 0" in msg or "PerDay" in msg:
                    log.warning("no free quota left on %s, dropping it for this run", key)
                    self.dead_models.add(key)
                else:
                    log.warning("rate limited on %s, trying next model", key)
                errors.append(f"{key}: 429 {msg[:150]}")
            except Exception as e:  # network, 5xx (overloaded), malformed
                log.warning("error on %s, trying next model: %s", key, str(e)[:150])
                errors.append(f"{key}: {str(e)[:300]}")
            if self.good_model == key:
                self.good_model = None
        if not errors and not self._candidates():
            raise LLMError("No usable LLM model left")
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
                "generationConfig": {"temperature": temp, "maxOutputTokens": 32768},
            }
            r = requests.post(url, params={"key": key}, json=body, timeout=240)
            _raise_for(r)
            data = r.json()
            try:
                cand = data["candidates"][0]
                if cand.get("finishReason") == "MAX_TOKENS":
                    raise RuntimeError("answer cut off (MAX_TOKENS)")
                return "".join(part.get("text", "") for part in cand["content"]["parts"])
            except (KeyError, IndexError):
                raise RuntimeError(f"unexpected Gemini response: {str(data)[:300]}")
        # OpenAI-compatible (Groq, OpenRouter, ...)
        body = {
            "model": model,
            "temperature": temp,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        if "gpt-oss" in model:  # reasoning models: keep the thinking short so the answer fits
            body["reasoning_effort"] = "low"
        r = requests.post(p["base_url"].rstrip("/") + "/chat/completions",
                          headers={"Authorization": f"Bearer {key}"}, json=body, timeout=240)
        _raise_for(r)
        choice = r.json()["choices"][0]
        if choice.get("finish_reason") == "length":
            raise RuntimeError("answer cut off (length)")
        return choice["message"].get("content") or ""


_SKIP = re.compile(r"embed|tts|audio|image|vision-only|whisper|guard|live|native|learnlm|aqa|imagen|veo|robotics|computer|search|transcribe|moderation|gemma|orpheus|allam|safeguard|prompt-guard", re.I)


def _version(name: str) -> float:
    m = re.search(r"gemini-(\d+(?:\.\d+)?)", name)
    return float(m.group(1)) if m else 0.0


def _size_b(name: str) -> float:
    m = re.findall(r"(\d+(?:\.\d+)?)b\b", name.lower())
    return max(float(x) for x in m) if m else 0.0


def discover_models(p: dict) -> list[str]:
    key = os.environ[p["key_env"]]
    if p["name"] == "gemini":
        r = requests.get("https://generativelanguage.googleapis.com/v1beta/models",
                         params={"key": key, "pageSize": 1000}, timeout=30)
        r.raise_for_status()
        names = [m["name"].removeprefix("models/") for m in r.json().get("models", [])
                 if "generateContent" in m.get("supportedGenerationMethods", [])]
        names = [n for n in names if n.startswith("gemini") and not _SKIP.search(n)]
        # Flash (not lite) first: best quality that is in the free tier. Then lite, then pro.
        def rank(n):
            tier = 0 if ("flash" in n and "lite" not in n) else 1 if "flash" in n else 2
            unstable = ("preview" in n) + ("exp" in n)
            return (tier, -_version(n), unstable, "latest" not in n)
        return sorted(names, key=rank)[:6]
    # OpenAI-compatible providers
    r = requests.get(p["base_url"].rstrip("/") + "/models", headers={"Authorization": f"Bearer {key}"}, timeout=30)
    r.raise_for_status()
    ids = [m["id"] for m in r.json().get("data", []) if not _SKIP.search(m["id"])]
    if p["name"] == "openrouter":
        ids = [i for i in ids if i.endswith(":free")]
    return sorted(ids, key=lambda i: -_size_b(i))[:6]


class _ModelGone(Exception):
    pass


class _RateLimited(Exception):
    pass


def _raise_for(r: requests.Response):
    if r.status_code == 429:
        raise _RateLimited(r.text[:2000])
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
