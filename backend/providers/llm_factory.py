"""Build the configured language model (06 F4). Paid providers need explicit authorization."""

from __future__ import annotations

from backend.core.config import LlmProvider, Settings
from backend.providers.azure_llm import (
    AzureOpenAIChat,
    BudgetedLanguageModel,
    LanguageModel,
    gemini_chat,
    groq_chat,
    ollama_chat,
    xai_chat,
)

PAID_PROVIDERS = frozenset(
    {LlmProvider.AZURE, LlmProvider.GROQ, LlmProvider.GEMINI, LlmProvider.XAI}
)


class LlmNotConfigured(RuntimeError):
    pass


def build_language_model(
    settings: Settings,
    *,
    provider: LlmProvider | None = None,
    authorize_paid: bool = False,
    scheduled_no_retry: bool = False,
) -> BudgetedLanguageModel:
    """Return the provider wrapped in hard request/token budgets.

    Azure and xAI are billed: they are refused unless ``authorize_paid`` is true. Local Ollama
    is free and needs only a model name.
    """
    provider = provider or settings.llm_provider
    if scheduled_no_retry and provider != LlmProvider.AZURE:
        raise LlmNotConfigured("Scheduled live transport supports only Azure")
    if provider in PAID_PROVIDERS and not authorize_paid:
        raise LlmNotConfigured(
            f"{provider.value} makes billed requests; explicit authorization required"
        )
    inner: LanguageModel
    if provider is LlmProvider.OLLAMA:
        if not settings.ollama_model:
            raise LlmNotConfigured("Set OLLAMA_MODEL (e.g. qwen2.5:3b)")
        inner = ollama_chat(
            base_url=settings.ollama_base_url,
            model=settings.ollama_model,
            default_max_output_tokens=settings.llm_max_output_tokens,
            timeout_seconds=600.0,
        )
    elif provider is LlmProvider.GROQ:
        if not (settings.groq_model and settings.groq_api_key):
            raise LlmNotConfigured("Set GROQ_MODEL and GROQ_API_KEY")
        inner = groq_chat(
            base_url=settings.groq_base_url,
            model=settings.groq_model,
            api_key=settings.groq_api_key.get_secret_value(),
            default_max_output_tokens=settings.llm_max_output_tokens,
        )
    elif provider is LlmProvider.GEMINI:
        if not (settings.gemini_model and settings.gemini_api_key):
            raise LlmNotConfigured("Set GEMINI_MODEL and GEMINI_API_KEY")
        inner = gemini_chat(
            base_url=settings.gemini_base_url,
            model=settings.gemini_model,
            api_key=settings.gemini_api_key.get_secret_value(),
            default_max_output_tokens=settings.llm_max_output_tokens,
        )
    elif provider is LlmProvider.XAI:
        if not (settings.xai_model and settings.xai_api_key):
            raise LlmNotConfigured("Set XAI_MODEL and XAI_API_KEY")
        inner = xai_chat(
            base_url=settings.xai_base_url,
            model=settings.xai_model,
            api_key=settings.xai_api_key.get_secret_value(),
            default_max_output_tokens=settings.llm_max_output_tokens,
        )
    else:
        if not (settings.azure_openai_base_url and settings.azure_openai_api_key):
            raise LlmNotConfigured("Set AZURE_OPENAI_BASE_URL and AZURE_OPENAI_API_KEY")
        inner = AzureOpenAIChat(
            base_url=settings.azure_openai_base_url,
            deployment=settings.azure_openai_deployment,
            **({"max_rate_limit_retries": 0} if scheduled_no_retry else {}),
            api_key=settings.azure_openai_api_key.get_secret_value(),
            default_max_output_tokens=settings.llm_max_output_tokens,
        )
    return BudgetedLanguageModel(
        inner, max_calls=settings.llm_max_calls, max_total_tokens=settings.llm_max_total_tokens
    )
