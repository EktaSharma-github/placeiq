"""
A provider-agnostic client for FREE large language models.

All four supported providers speak the OpenAI "chat completions" protocol,
so one small client (standard library only, no SDK) covers them:

  provider     free tier                         env var              default model
  ---------    -------------------------------   ------------------   -------------------------------
  groq         free API key, very fast           GROQ_API_KEY         llama-3.3-70b-versatile
  gemini       free API key (Google AI Studio)   GEMINI_API_KEY       gemini-2.5-flash
  openrouter   ":free" models                    OPENROUTER_API_KEY   a fallback list (below)
  ollama       runs locally, no key, no internet (none)               qwen2.5-coder:7b

Pick one with LLM_PROVIDER (otherwise the first provider with a key is used,
then a running Ollama, then offline mode). Override the model with LLM_MODEL.

LLM_MODEL may be a comma-separated list. The client tries the models in
order and moves to the next when one is retired (404), refuses the request
(400 naming the model) or is rate-limited (429). This matters most for
OpenRouter: its ":free" models come and go, and each has its own small
rate limit, so a list keeps the assistant working when one disappears.
Browse current free models at https://openrouter.ai/models?q=free and put
your favourites first, e.g.
    OPENROUTER_API_KEY=sk-or-...
    LLM_MODEL=meta-llama/llama-3.3-70b-instruct:free,qwen/qwen-2.5-coder-32b-instruct:free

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
    # Free models are tried in this order (see the module docstring).
    "openrouter": {"url": "https://openrouter.ai/api/v1/chat/completions",
                   "key": "OPENROUTER_API_KEY",
                   "model": ",".join([
                       "meta-llama/llama-3.3-70b-instruct:free",
                       "deepseek/deepseek-chat-v3-0324:free",
                       "qwen/qwen-2.5-coder-32b-instruct:free",
                       "mistralai/mistral-small-3.1-24b-instruct:free",
                       "google/gemma-3-27b-it:free",
                   ]),
                   "json_mode": False,
                   # Optional attribution headers OpenRouter asks apps to send.
                   "headers": {"X-Title": "PlaceIQ", "HTTP-Referer": "http://127.0.0.1:8000"}},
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
    used_model: str = ""   # the model that answered last (from a fallback list)

    @property
    def models(self) -> list[str]:
        return [m.strip() for m in self.model.split(",") if m.strip()]

    @property
    def label(self) -> str:
        if self.provider == "offline":
            return "Offline (verified-query retrieval)"
        models = self.models
        shown = self.used_model or (models[0] if models else "")
        more = f" (+{len(models) - 1} fallback{'s' if len(models) > 2 else ''})" if len(models) > 1 else ""
        return f"{self.provider} · {shown}{more}"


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
        cfg = LLMConfig(name, os.getenv("LLM_MODEL") or spec["model"], spec["url"], key, spec["json_mode"])
        cfg.used_model = _LAST_GOOD.get(name, "") if _LAST_GOOD.get(name) in cfg.models else ""
        return cfg
    return LLMConfig("offline")


_FALLBACK_CODES = {404, 410, 429}


def _post(cfg: LLMConfig, model: str, messages, temperature, max_tokens, want_json, timeout) -> str:
    body = {"model": model, "messages": messages, "temperature": temperature, "max_tokens": max_tokens}
    if want_json and cfg.json_mode:
        body["response_format"] = {"type": "json_object"}
    headers = {"Content-Type": "application/json", "User-Agent": "placeiq-nl2sql/1.0",
               **PROVIDERS.get(cfg.provider, {}).get("headers", {})}
    if cfg.api_key:
        headers["Authorization"] = f"Bearer {cfg.api_key}"
    req = urllib.request.Request(cfg.url, data=json.dumps(body).encode(), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode())
    if "error" in payload and not payload.get("choices"):          # OpenRouter can return 200 + error
        err = payload["error"]
        raise urllib.error.HTTPError(cfg.url, int(err.get("code") or 502), str(err.get("message")), None, None)
    content = payload["choices"][0]["message"].get("content")
    if not content:
        raise LLMError(f"{model} returned an empty reply")
    return content


def chat(cfg: LLMConfig, messages: list[dict], *, temperature: float = 0.0,
         max_tokens: int = 900, want_json: bool = True, timeout: float = 30.0) -> str:
    """One chat-completion call. Walks the model list on retired / rate-limited
    models, and retries the same model once on a transient 5xx."""
    if cfg.provider == "offline":
        raise LLMError("offline mode has no model")
    failures = []
    models = cfg.models or [cfg.model]
    # Start with the model that worked last time, so a dead first choice
    # doesn't cost a round trip on every question.
    if cfg.used_model in models:
        models = [cfg.used_model] + [m for m in models if m != cfg.used_model]
    for model in models:
        for attempt in range(2):
            try:
                out = _post(cfg, model, messages, temperature, max_tokens, want_json, timeout)
                cfg.used_model = model
                _remember(cfg.provider, model)
                return out
            except urllib.error.HTTPError as e:
                detail = (e.read().decode(errors="replace") if e.fp else str(e.reason or ""))[:200]
                if e.code in (500, 502, 503) and attempt == 0:
                    time.sleep(1.0)
                    continue
                failures.append(f"{model}: HTTP {e.code}")
                model_problem = e.code in _FALLBACK_CODES or (e.code == 400 and "model" in detail.lower())
                if e.code in (500, 502, 503) or model_problem:
                    break                                   # try the next model
                if e.code in (401, 403):
                    raise LLMError(f"{cfg.provider} rejected the API key (HTTP {e.code}). Check the key.") from None
                raise LLMError(f"{cfg.provider} returned HTTP {e.code}: {detail}") from None
            except (urllib.error.URLError, TimeoutError) as e:
                raise LLMError(f"could not reach {cfg.provider}: {getattr(e, 'reason', e)}") from None
            except (KeyError, IndexError, json.JSONDecodeError) as e:
                failures.append(f"{model}: malformed reply ({e})")
                break
            except LLMError as e:
                failures.append(str(e))
                break
    hint = (" Free models change often: pick current ones at https://openrouter.ai/models?q=free and set "
            "LLM_MODEL to a comma-separated list." if cfg.provider == "openrouter" else "")
    raise LLMError(f"every model failed ({'; '.join(failures)}).{hint}")


# Remember the last working model per provider across requests (each request
# builds a fresh LLMConfig from the environment).
_LAST_GOOD: dict[str, str] = {}


def _remember(provider: str, model: str) -> None:
    _LAST_GOOD[provider] = model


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
