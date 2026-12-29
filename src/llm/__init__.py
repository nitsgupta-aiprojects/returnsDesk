"""ReturnsDesk LLM provider client (OpenRouter primary, Gemini backup)."""

from src.llm.client import (
    ChatCompletionResult,
    LLMUnavailableError,
    ProviderError,
    available_providers,
    chat_completion,
    llm_ready,
    mask_payment_data,
)

__all__ = [
    "ChatCompletionResult",
    "LLMUnavailableError",
    "ProviderError",
    "available_providers",
    "chat_completion",
    "llm_ready",
    "mask_payment_data",
]