"""
A provider-agnostic client for FREE large language models.

All four supported providers speak the OpenAI "chat completions" protocol,
so one small client (standard library only, no SDK) covers them:

  provider     free tier                         env var              default model
  ---------    -------------------------------   ------------------   -------------------------------
  groq         free API key, very fast           GROQ_API_KEY         llama-3.3-70b-versatile
  gemini       free API key (Google AI Studio)   GEMINI_API_KEY       gemini-2.5-flash
  openrouter   ":free" models                    OPENROUTER_API_KEY   meta-llama/llama-3.3-70b-instruct:free
  ollama       runs locally, no key, no internet (none)               qwen2.5-coder:7b

Pick one with LLM_PROVIDER (otherwise the first provider with a key is used,
then a running Ollama, then offline mode). Override the model with LLM_MODEL.

Offline mode needs no AI at all: questions are matched against the verified
examples in the knowledge base (see service.py). That keeps a classroom demo
working with no internet.
"""

import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

PROVIDERS = {
    "groq": {"url": "https://api.groq.com/openai/v1/chat/completions",
             "key": "GROQ_API_KEY", "model": "llama-3.3-70b-versatile", "json_mode": True},
    "gemini": {"url": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
               "key": "GEMINI_API_KEY", "model": "gemini-2.5-flash", "json_mode": True},
    "openrouter": {"url": "https://openrouter.ai/api/v1/chat/completions",
                   "key": "OPENROUTER_API_KEY", "model": "meta-llama/llama-3.3-70b-instruct:free",
                   "json_mode": False},
    "ollama": {"url": os.getenv("OLLAMA_URL", "http://localhost:11434") + "/v1/chat/completions",
               "key": None, "model": "qwen2.5-coder:7b", "json_mode": True},
}


class LLMError(Exception):
    pass


@dataclass
class LLMConfig:
    provider: str          # one of PROVIDERS, or "offline"
    model: str = ""
    url: str = ""
    api_key: str = ""
    json_mode: bool = False

    @property
    def label(self) -> str:
        return "Offline (verified-query retrieval)" if self.provider == "offline" else f"{self.provider} · {self.model}"


def _ollama_running() -> bool:
    try:
        base = PROVIDERS["ollama"]["url"].rsplit("/v1/", 1)[0]
        with urllib.request.urlopen(base + "/api/tags", timeout=0.6):
            return True
    except Exception:
        return False


def resolve_config() -> LLMConfig:
    wanted = os.getenv("LLM_PROVIDER", "").strip().lower()
    order = [wanted] if wanted else ["groq", "gemini", "openrouter", "ollama"]
    for name in order:
        if name == "offline":
            break
        spec = PROVIDERS.get(name)
        if spec is None:
            continue
        key = os.getenv(spec["key"], "") if spec["key"] else ""
        if spec["key"] and not key:
            continue
        if name == "ollama" and not wanted and not _ollama_running():
            continue
        return LLMConfig(name, os.getenv("LLM_MODEL") or spec["model"], spec["url"], key, spec["json_mode"])
    return LLMConfig("offline")


def chat(cfg: LLMConfig, messages: list[dict], *, temperature: float = 0.0,
         max_tokens: int = 900, want_json: bool = True, timeout: float = 30.0) -> str:
    """One chat-completion call. Retries once on rate limiting / 5xx."""
    if cfg.provider == "offline":
        raise LLMError("offline mode has no model")
    body = {"model": cfg.model, "messages": messages, "temperature": temperature, "max_tokens": max_tokens}
    if want_json and cfg.json_mode:
        body["response_format"] = {"type": "json_object"}
    headers = {"Content-Type": "application/json", "User-Agent": "placeiq-nl2sql/1.0"}
    if cfg.api_key:
        headers["Authorization"] = f"Bearer {cfg.api_key}"
    data = json.dumps(body).encode()

    for attempt in range(2):
        req = urllib.request.Request(cfg.url, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode())
            return payload["choices"][0]["message"]["content"] or ""
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503) and attempt == 0:
                time.sleep(1.5)
                continue
            detail = e.read().decode(errors="replace")[:300]
            raise LLMError(f"{cfg.provider} returned HTTP {e.code}: {detail}") from None
        except (urllib.error.URLError, TimeoutError) as e:
            raise LLMError(f"could not reach {cfg.provider}: {getattr(e, 'reason', e)}") from None
        except (KeyError, IndexError, json.JSONDecodeError) as e:
            raise LLMError(f"unexpected response from {cfg.provider}: {e}") from None
    raise LLMError("unreachable")


def parse_json(text: str) -> dict:
    """Models sometimes wrap JSON in prose or code fences; take the first object."""
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.I)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, re.S)
        if match:
            try:
                return json.loads(match.group(0))
            except json.JSONDecodeError:
                pass
    raise LLMError("the model did not return valid JSON")
