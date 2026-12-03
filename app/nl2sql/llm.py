"""
A provider-agnostic client for FREE large language models.

All four supported providers speak the OpenAI "chat completions" protocol,
so one small client (standard library only, no SDK) covers them:

  provider     what you need                          key env var          model env var
  ---------    ------------------------------------   ------------------   ----------------
  groq         free key, console.groq.com (fastest)   GROQ_API_KEY         GROQ_MODEL
  gemini       free key, aistudio.google.com          GEMINI_API_KEY       GEMINI_MODEL
  openrouter   free key, openrouter.ai (":free")      OPENROUTER_API_KEY   OPENROUTER_MODEL
  ollama       installed locally, no key/internet     (none)               OLLAMA_MODEL
               or Ollama Cloud (ollama.com), with a key  OLLAMA_API_KEY       OLLAMA_MODEL

FALLBACK ACROSS PROVIDERS. Every provider that has a key (and Ollama, if it
is running) joins a chain, in the order above. A question goes to the first;
if that provider fails (daily limit reached, key rejected, unreachable, every
model retired, or replies that are cut off or not valid JSON) the next one
answers. If they all fail, the service falls back
to offline mode. LLM_PROVIDER narrows or reorders the chain, e.g.
    LLM_PROVIDER=gemini,groq        only these two, Gemini first
    LLM_PROVIDER=offline            no AI at all

FALLBACK ACROSS MODELS. Each provider has a list of models, tried in order:
a model that is retired (404), refused (400 naming the model) or rate-limited
(429) is skipped, and the one that worked is tried first next time. Free
models change every few months, so the defaults below list current and older
names; set <PROVIDER>_MODEL to your own comma-separated list to override.
LLM_MODEL still works when LLM_PROVIDER names a single provider. Current
model names: console.groq.com/docs/models, ai.google.dev/gemini-api/docs/models,
openrouter.ai/models?q=free, ollama.com/library.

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
from dataclasses import dataclass, field

PROVIDERS = {
    "groq": {"url": "https://api.groq.com/openai/v1/chat/completions",
             "key": "GROQ_API_KEY", "json_mode": True,
             "model": ",".join([
                 "openai/gpt-oss-120b",                 # strong at SQL, on Groq's free plan
                 "openai/gpt-oss-20b",
                 "qwen/qwen3.8-27b",
             ])},
    "gemini": {"url": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
               "key": "GEMINI_API_KEY", "json_mode": True,
               "model": ",".join([
                   "gemini-3.5-flash-lite",             # fast (about 1 s), larger free daily quota
                   "gemini-3-flash-preview",            # stronger but slower (10-25 s)
                   "gemini-flash-lite-latest",          # Google's aliases for its current models
                   "gemini-flash-latest",
               ]),
               # Gemini 3 models "think" first, and the thinking counts against
               # max_tokens: keep it short and leave room, or the JSON is cut off.
               "extra": {"reasoning_effort": "low"}, "min_tokens": 4096},
    "openrouter": {"url": "https://openrouter.ai/api/v1/chat/completions",
                   "key": "OPENROUTER_API_KEY", "json_mode": False,
                   "model": ",".join([
                       "openrouter/free",                # OpenRouter's own router over free models
                       "nvidia/nemotron-3-ultra-550b-a55b:free",
                       "google/gemma-4-31b-it:free",
                       "google/gemma-4-26b-a4b-it:free",
                   ]),
                   # Optional attribution headers OpenRouter asks apps to send.
                   "headers": {"X-Title": "PlaceIQ", "HTTP-Referer": "http://127.0.0.1:8000"}},
    "ollama": {"url": os.getenv("OLLAMA_URL", "http://localhost:11434") + "/v1/chat/completions",
               "key": None, "json_mode": True,
               "model": ",".join(["qwen2.5-coder:7b", "qwen3:8b", "llama3.1:8b"])},
}
# With OLLAMA_API_KEY set, "ollama" means Ollama Cloud's hosted models instead
# of a local install (free usage is limited; ollama.com/plans).
OLLAMA_CLOUD = {"url": "https://ollama.com/v1/chat/completions",
                "model": ",".join(["gpt-oss:120b", "gpt-oss:20b", "deepseek-v4.1-flash", "gemma4:31b"])}
DEFAULT_ORDER = ["groq", "gemini", "openrouter", "ollama"]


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
    fallbacks: list["LLMConfig"] = field(default_factory=list)   # next providers in the chain
    answered_by: str = ""  # the provider that answered last, when it was a fallback

    @property
    def models(self) -> list[str]:
        return [m.strip() for m in self.model.split(",") if m.strip()]

    @property
    def chain(self) -> list["LLMConfig"]:
        return [self] + self.fallbacks

    @property
    def label(self) -> str:
        if self.provider == "offline":
            return "Offline (verified-query retrieval)"
        current = next((c for c in self.chain if c.provider == self.answered_by), self)
        models = current.models
        shown = current.used_model or (models[0] if models else "")
        more = f" (+{len(models) - 1} fallback{'s' if len(models) > 2 else ''})" if len(models) > 1 else ""
        others = [c.provider for c in self.chain if c is not current]
        then = f" · then {', '.join(others)}" if others else ""
        return f"{current.provider} · {shown}{more}{then}"


def _ollama_running() -> bool:
    try:
        base = PROVIDERS["ollama"]["url"].rsplit("/v1/", 1)[0]
        with urllib.request.urlopen(base + "/api/tags", timeout=0.6):
            return True
    except Exception:
        return False


def resolve_config() -> LLMConfig:
    """Build the provider chain from the environment (see the module docstring)."""
    wanted = [n.strip().lower() for n in os.getenv("LLM_PROVIDER", "").split(",") if n.strip()]
    if wanted[:1] == ["offline"]:
        return LLMConfig("offline")
    chain = []
    for name in wanted or DEFAULT_ORDER:
        spec = PROVIDERS.get(name)
        if spec is None or any(c.provider == name for c in chain):
            continue
        key = os.getenv(spec["key"], "") if spec["key"] else ""
        if spec["key"] and not key:
            continue
        url, default_model = spec["url"], spec["model"]
        if name == "ollama" and os.getenv("OLLAMA_API_KEY"):
            key, url, default_model = os.getenv("OLLAMA_API_KEY"), OLLAMA_CLOUD["url"], OLLAMA_CLOUD["model"]
        elif name == "ollama" and name not in wanted and not _ollama_running():
            continue
        model = (os.getenv(f"{name.upper()}_MODEL")
                 or (os.getenv("LLM_MODEL") if len(wanted) == 1 else None)
                 or default_model)
        cfg = LLMConfig(name, model, url, key, spec["json_mode"])
        cfg.used_model = _LAST_GOOD.get(name, "") if _LAST_GOOD.get(name) in cfg.models else ""
        chain.append(cfg)
    if not chain:
        return LLMConfig("offline")
    head = chain[0]
    head.fallbacks = chain[1:]
    head.answered_by = _LAST_PROVIDER[0] if _LAST_PROVIDER and _LAST_PROVIDER[0] in {c.provider for c in chain} else ""
    return head


_FALLBACK_CODES = {404, 410, 429}


def _post(cfg: LLMConfig, model: str, messages, temperature, max_tokens, want_json, timeout) -> str:
    spec = PROVIDERS.get(cfg.provider, {})
    body = {"model": model, "messages": messages, "temperature": temperature,
            "max_tokens": max(max_tokens, spec.get("min_tokens", 0)), **spec.get("extra", {})}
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
    choice = payload["choices"][0]
    content = choice["message"].get("content")
    if not content:
        raise LLMError(f"{model} returned an empty reply")
    if choice.get("finish_reason") == "length" and want_json:
        raise LLMError(f"{model}: the reply was cut off")
    return content


def chat(cfg: LLMConfig, messages: list[dict], *, temperature: float = 0.0,
         max_tokens: int = 900, want_json: bool = True, timeout: float = 30.0, check=None):
    """One chat-completion call. Tries each provider in the chain in turn; within
    a provider, walks its model list (see _chat_one).

    `check`, if given, is applied to each reply (e.g. parse_json); if it raises
    LLMError the reply counts as a failure and the next model is tried. The
    checked value is returned."""
    if cfg.provider == "offline":
        raise LLMError("offline mode has no model")
    failures = []
    for c in cfg.chain:
        try:
            out = _chat_one(c, messages, temperature=temperature, max_tokens=max_tokens,
                            want_json=want_json, timeout=timeout, check=check)
        except LLMError as e:
            failures.append(f"{c.provider}: {e}")
            continue
        cfg.answered_by = c.provider if c is not cfg else ""
        _LAST_PROVIDER[:] = [cfg.answered_by] if cfg.answered_by else []
        return out
    if len(failures) == 1:
        raise LLMError(failures[0].split(": ", 1)[1])
    raise LLMError("every provider failed (" + " | ".join(failures) + ")")


def _chat_one(cfg: LLMConfig, messages: list[dict], *, temperature: float, max_tokens: int,
              want_json: bool, timeout: float, check=None):
    """One provider. Walks the model list on retired / rate-limited models, and
    retries the same model once on a transient 5xx."""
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
                if check is not None:
                    out = check(out)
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
                failures.append(f"{model}: {e}" if not str(e).startswith(model) else str(e))
                break
    hint = (" Free models change often: pick current ones at https://openrouter.ai/models?q=free and set "
            "LLM_MODEL to a comma-separated list." if cfg.provider == "openrouter" else "")
    raise LLMError(f"every model failed ({'; '.join(failures)}).{hint}")


# Remember the last working model per provider across requests (each request
# builds a fresh LLMConfig from the environment).
_LAST_GOOD: dict[str, str] = {}
_LAST_PROVIDER: list[str] = []          # the fallback provider that answered last, if any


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
