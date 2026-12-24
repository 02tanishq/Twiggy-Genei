"""Genie's chat model: a chain of free-tier models, tried in order.

Gemini Flash-Lite, a second Gemini model, then two Groq models: every model has its own free
quota (Gemini 15 requests a minute; Groq 8,000 tokens a minute and 200,000 a day), so more
models means more headroom. Only Genie uses an LLM. The MCP server and the hidden tests never
need one, so they keep working when every free quota is used up.
"""

import logging
import re
import time
from collections.abc import Callable

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.runnables import Runnable

from app.config import settings

log = logging.getLogger("genie.llm")

# Takes the tool specs to bind (None = no tools) and returns something with `ainvoke`.
ModelFactory = Callable[[list[dict] | None], Runnable]

# A model whose quota ran out is skipped for a while instead of being retried on every call.
MINUTE_COOLDOWN = 60
DAY_COOLDOWN = 15 * 60
_cooling_until: dict[str, float] = {}


class LLMUnavailable(RuntimeError):
    pass


def _cooldown(error: Exception) -> float:
    """Seconds to skip a model after this error: 0 if it wasn't a quota or rate limit."""
    text = f"{type(error).__name__} {error}".lower()
    if "429" not in text and "ratelimit" not in text and "resource_exhausted" not in text:
        return 0
    daily = any(k in text for k in ("perday", "per day", "tokens per day", "(tpd)", "(rpd)"))
    return DAY_COOLDOWN if daily else MINUTE_COOLDOWN


class ProviderChain:
    """Tries each model in order. Unlike LangChain's with_fallbacks, it logs why every model
    failed and skips one whose quota ran out. Streaming still works: each model picks up the
    graph's callbacks from the context."""

    def __init__(self, models: list[tuple[str, Runnable]]) -> None:
        self.models = models
        self.fallbacks = 0  # how many models failed or were skipped before one answered

    async def ainvoke(self, messages):
        failures = []
        self.fallbacks = 0
        for name, model in self.models:
            if _cooling_until.get(name, 0) > time.monotonic():
                failures.append(f"{name}: skipped (quota)")
                self.fallbacks += 1
                continue
            try:
                return await model.ainvoke(messages)
            except Exception as e:  # any provider error: try the next model
                if wait := _cooldown(e):
                    _cooling_until[name] = time.monotonic() + wait
                failures.append(f"{name}: {type(e).__name__}")
                self.fallbacks += 1
                detail = re.sub(r"org_[A-Za-z0-9]+", "org_…", str(e))[:160]  # no account ids
                log.warning("LLM %s failed (%s): %s", name, type(e).__name__, detail)
        raise LLMUnavailable("; ".join(failures))


def _names(*parts: str | None) -> list[str]:
    return [n.strip() for part in parts if part for n in part.split(",") if n.strip()]


def chain_order() -> list[tuple[str, str]]:
    """(provider, model) in the order they're tried. Fast first: the two Gemini Flash-Lite
    models, then the Groq models (about 0.5 s a call, but only 8,000 tokens a minute each),
    then the slower Gemini models. LLM_CHAIN overrides it all."""
    if settings.llm_chain:
        return [tuple(item.split(":", 1)) for item in _names(settings.llm_chain)]
    order = [("gemini", n) for n in _names(settings.gemini_model, settings.gemini_fallback_model)]
    order += [("groq", n) for n in _names(settings.groq_model, settings.groq_extra_models,
                                          settings.groq_fallback_model)]  # fmt: skip
    order += [("gemini", n) for n in _names(settings.gemini_extra_models)]
    return list(dict.fromkeys(order))


def _providers() -> list[tuple[str, BaseChatModel]]:
    models: list[tuple[str, BaseChatModel]] = []
    for provider, name in chain_order():
        if provider == "gemini" and settings.gemini_api_key:
            from langchain_google_genai import ChatGoogleGenerativeAI

            model = ChatGoogleGenerativeAI(
                model=name,
                google_api_key=settings.gemini_api_key,
                temperature=0.2,
                max_retries=settings.llm_retries,
                timeout=settings.llm_timeout_seconds,
            )
        elif provider == "groq" and settings.groq_api_key:
            from langchain_groq import ChatGroq

            model = ChatGroq(
                model=name,
                api_key=settings.groq_api_key,
                temperature=0.2,
                max_retries=settings.llm_retries,
                timeout=settings.llm_timeout_seconds,
            )
        else:
            continue  # no key for this provider
        models.append((name, model))
    return models


def chat_model(tools: list[dict] | None = None) -> ProviderChain:
    """The provider chain. On an error (quota, timeout, 5xx) after its retries, the next runs."""
    models = _providers()
    if not models:
        raise LLMUnavailable("No LLM key configured: set GEMINI_API_KEY and/or GROQ_API_KEY.")
    if tools:
        models = [(name, m.bind_tools(tools)) for name, m in models]
    return ProviderChain(models)


def record_usage(message: AIMessage, usage: dict) -> None:
    """Adds this call's token counts to `usage` (per chat turn) and logs them."""
    counts = message.usage_metadata or {}
    model = (message.response_metadata or {}).get("model_name") or (
        message.response_metadata or {}
    ).get("model", "?")
    usage["calls"] = usage.get("calls", 0) + 1
    usage["input_tokens"] = usage.get("input_tokens", 0) + counts.get("input_tokens", 0)
    usage["output_tokens"] = usage.get("output_tokens", 0) + counts.get("output_tokens", 0)
    usage["model"] = model
    # per model, so cost can be attributed to the model that actually generated the tokens
    mine = usage.setdefault("by_model", {}).setdefault(model, {"calls": 0, "input": 0, "output": 0})
    mine["calls"] += 1
    mine["input"] += counts.get("input_tokens", 0)
    mine["output"] += counts.get("output_tokens", 0)
    log.info(
        "llm call model=%s in=%s out=%s",
        model,
        counts.get("input_tokens"),
        counts.get("output_tokens"),
    )
