"""Genie's chat model: Gemini Flash first, Groq as the fallback, each with its own retries.

Only Genie uses an LLM. The MCP server and the hidden tests never need one, so they keep
working when every free quota is used up.
"""

import logging
from collections.abc import Callable

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.runnables import Runnable

from app.config import settings

log = logging.getLogger("genie.llm")

# Takes the tool specs to bind (None = no tools) and returns something with `ainvoke`.
ModelFactory = Callable[[list[dict] | None], Runnable]


class LLMUnavailable(RuntimeError):
    pass


def _providers() -> list[BaseChatModel]:
    models: list[BaseChatModel] = []
    if settings.gemini_api_key:
        from langchain_google_genai import ChatGoogleGenerativeAI

        names = [settings.gemini_model, settings.gemini_fallback_model]
        for name in dict.fromkeys(n for n in names if n):  # each model has its own free quota
            models.append(
                ChatGoogleGenerativeAI(
                    model=name,
                    google_api_key=settings.gemini_api_key,
                    temperature=0.2,
                    max_retries=settings.llm_retries,
                    timeout=settings.llm_timeout_seconds,
                )
            )
    if settings.groq_api_key:
        from langchain_groq import ChatGroq

        models.append(
            ChatGroq(
                model=settings.groq_model,
                api_key=settings.groq_api_key,
                temperature=0.2,
                max_retries=settings.llm_retries,
                timeout=settings.llm_timeout_seconds,
            )
        )
    return models


def chat_model(tools: list[dict] | None = None) -> Runnable:
    """The provider chain. On an error (429, timeout, 5xx) after its retries, the next one runs."""
    models = _providers()
    if not models:
        raise LLMUnavailable("No LLM key configured: set GEMINI_API_KEY and/or GROQ_API_KEY.")
    if tools:
        models = [m.bind_tools(tools) for m in models]
    first, *rest = models
    return first.with_fallbacks(rest) if rest else first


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
    log.info(
        "llm call model=%s in=%s out=%s",
        model,
        counts.get("input_tokens"),
        counts.get("output_tokens"),
    )
