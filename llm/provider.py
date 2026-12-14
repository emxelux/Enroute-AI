"""Shared Groq/Gemini model setup with rate-limit-only fallback."""

import logging
import os
from typing import Any

from dotenv import load_dotenv
from langchain.chat_models import init_chat_model
from langchain_core.messages import BaseMessage

load_dotenv()

# LangSmith tracing is opt-in so an unavailable tracing endpoint cannot slow
# down or clutter normal application runs. Enable it with
# AI_TRAVEL_LANGSMITH_TRACING=true when tracing is desired.
_langsmith_tracing_enabled = (
    os.getenv("AI_TRAVEL_LANGSMITH_TRACING", "false").strip().lower()
    in {"1", "true", "yes", "on"}
)
os.environ["LANGSMITH_TRACING"] = "true" if _langsmith_tracing_enabled else "false"

logger = logging.getLogger(__name__)
logging.getLogger("google.genai._api_client").setLevel(logging.ERROR)


def _normalize_google_api_key() -> None:
    """Use one Google key variable to keep google-genai startup quiet."""
    gemini_key = os.environ.pop("GEMINI_API_KEY", None)
    if not os.getenv("GOOGLE_API_KEY") and gemini_key:
        os.environ["GOOGLE_API_KEY"] = gemini_key


def create_chat_model_pair(task: str, groq_default: str):
    """Create primary and fallback chat models for a task.

    Groq is primary by default. Set LLM_PRIMARY_PROVIDER=gemini to reverse
    provider order. Task model overrides are GROQ_<TASK>_MODEL and
    GEMINI_<TASK>_MODEL; GEMINI_MODEL is the shared Gemini override.
    """
    task = task.upper()
    # Other application modules may call load_dotenv() after this module was
    # imported, so normalize immediately before constructing provider clients.
    _normalize_google_api_key()
    groq_model = os.getenv(f"GROQ_{task}_MODEL", groq_default)
    gemini_model = os.getenv(
        f"GEMINI_{task}_MODEL",
        os.getenv("GEMINI_MODEL", "gemini-3.5-flash"),
    )

    # Limit max_tokens to avoid Groq OTPM rate limits (qwen/qwen3.8-27b has 1000 OTPM)
    request_timeout = float(os.getenv("LLM_REQUEST_TIMEOUT_SECONDS", "90"))
    groq = init_chat_model(
        f"groq:{groq_model}", max_tokens=800, timeout=request_timeout, max_retries=1
    )
    gemini = init_chat_model(
        f"google_genai:{gemini_model}",
        max_tokens=800,
        timeout=request_timeout,
        max_retries=1,
    )

    if os.getenv("LLM_PRIMARY_PROVIDER", "groq").strip().lower() == "gemini":
        return gemini, groq
    return groq, gemini


def is_rate_limit_error(error: BaseException) -> bool:
    """Recognize common 429/quota errors from provider SDKs and HTTP clients."""
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        status = getattr(current, "status_code", None)
        if status is None:
            status = getattr(current, "code", None)
        response = getattr(current, "response", None)
        if status is None and response is not None:
            status = getattr(response, "status_code", None)
        # 413 from Groq = token limit (TPM) exceeded, treat as rate limit
        if str(status) in ("413", "429"):
            return True

        message = str(current).lower().replace("_", " ")
        if any(term in message for term in (
            "rate limit",
            "rate-limit",
            "too many requests",
            "resource exhausted",
            "quota exceeded",
            "quota has been exceeded",
            "tokens per minute",
            "tpm limit",
            "request too large",
        )):
            return True
        current = current.__cause__ or current.__context__
    return False


def invoke_with_rate_limit_fallback(
    primary: Any,
    fallback: Any,
    input: Any,
    **kwargs: Any,
) -> Any:
    """Invoke primary; retry once on the fallback only for rate-limit errors."""
    try:
        return primary.invoke(input, **kwargs)
    except Exception as error:
        if not is_rate_limit_error(error):
            raise
        fallback_input, removed_blocks = strip_foreign_reasoning(input)
        logger.debug(
            "Primary LLM provider was rate limited; retrying with Gemini "
            "after removing %d foreign reasoning block(s).",
            removed_blocks,
        )
        _normalize_google_api_key()
        try:
            result = fallback.invoke(fallback_input, **kwargs)
        except Exception:
            logger.exception("Gemini fallback request failed.")
            raise
        logger.debug("Gemini fallback completed successfully.")
        return result


def strip_foreign_reasoning(value: Any) -> tuple[Any, int]:
    """Remove provider-specific reasoning blocks while preserving tool calls.

    LangChain message history can contain Groq reasoning blocks that the
    Gemini adapter cannot replay as Gemini thought parts. Keep ordinary text,
    normalized tool_calls, and ToolMessages intact.
    """
    if isinstance(value, BaseMessage):
        cleaned_content, removed = _strip_reasoning_value(value.content)
        update: dict[str, Any] = {}
        if removed or cleaned_content != value.content:
            update["content"] = cleaned_content

        for field in ("additional_kwargs", "response_metadata"):
            original = getattr(value, field, None)
            if original:
                cleaned, field_removed = _strip_reasoning_value(original)
                removed += field_removed
                if field_removed:
                    update[field] = cleaned

        return (value.model_copy(update=update) if update else value), removed

    return _strip_reasoning_value(value)


_REASONING_KEYS = {
    "reasoning",
    "reasoning_content",
    "reasoning_details",
    "thinking",
    "thought_signature",
}
_REASONING_TYPES = {"reasoning", "reasoning_content", "thinking"}


def _strip_reasoning_value(value: Any) -> tuple[Any, int]:
    """Recursively clean content blocks and metadata containers."""
    if isinstance(value, BaseMessage):
        return strip_foreign_reasoning(value)

    if isinstance(value, dict):
        if str(value.get("type", "")).lower() in _REASONING_TYPES:
            return None, 1
        cleaned: dict[Any, Any] = {}
        removed = 0
        for key, item in value.items():
            if str(key).lower() in _REASONING_KEYS:
                removed += 1
                continue
            cleaned_item, item_removed = _strip_reasoning_value(item)
            if cleaned_item is not None:
                cleaned[key] = cleaned_item
            removed += item_removed
        return cleaned, removed

    if isinstance(value, list):
        cleaned_items = []
        removed = 0
        for item in value:
            cleaned_item, item_removed = _strip_reasoning_value(item)
            if cleaned_item is not None:
                cleaned_items.append(cleaned_item)
            removed += item_removed
        return cleaned_items, removed

    if isinstance(value, tuple):
        cleaned_items, removed = _strip_reasoning_value(list(value))
        return tuple(cleaned_items), removed

    return value, 0


class FallbackRunnable:
    """Runnable proxy that retries a rate-limited primary with its fallback.

    The proxy also wraps tool-bound and structured-output models, so the same
    fallback behavior is preserved for LangChain model adapters.
    """

    def __init__(self, primary: Any, fallback: Any):
        self.primary = primary
        self.fallback = fallback

    def invoke(self, input: Any, **kwargs: Any) -> Any:
        return invoke_with_rate_limit_fallback(
            self.primary, self.fallback, input, **kwargs
        )

    def bind_tools(self, tools: Any, **kwargs: Any) -> "FallbackRunnable":
        return FallbackRunnable(
            self.primary.bind_tools(tools, **kwargs),
            self.fallback.bind_tools(tools, **kwargs),
        )

    def with_structured_output(self, schema: Any, **kwargs: Any) -> "FallbackRunnable":
        return FallbackRunnable(
            self.primary.with_structured_output(schema, **kwargs),
            self.fallback.with_structured_output(schema, **kwargs),
        )


def create_chat_model(task: str, groq_default: str) -> FallbackRunnable:
    """Create a Groq chat model with automatic Gemini rate-limit fallback."""
    primary, fallback = create_chat_model_pair(task, groq_default)
    return FallbackRunnable(primary, fallback)