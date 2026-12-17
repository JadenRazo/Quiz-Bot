import asyncio
import logging
import os
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional

import anthropic
import openai
from google import genai
from google.genai import types

from config import AnthropicConfig, GoogleAIConfig, OpenAIConfig, load_config
from utils.errors import APIError, ConfigurationError

logger = logging.getLogger("bot.llm")

# Seconds to wait for one reply, including the SDK's own retries
REQUEST_TIMEOUT = float(os.getenv("LLM_REQUEST_TIMEOUT") or 300)

SYSTEM_PROMPT = "You are a helpful educational assistant that creates quiz questions."


class Question:
    """Represents a quiz question with its metadata."""
    
    def __init__(
        self,
        question_id: int,
        question: str,
        answer: str,
        explanation: Optional[str] = None,
        options: Optional[List[str]] = None,
        category: str = "general",
        difficulty: str = "medium",
        question_type: str = "multiple_choice"
    ):
        """
        Initialize a Question object.
        
        Args:
            question_id: Unique identifier for the question
            question: The question text
            answer: The correct answer
            explanation: Explanation of the answer (optional)
            options: List of possible answer options for multiple choice questions
            category: Question category (e.g., "science", "history")
            difficulty: Question difficulty level (e.g., "easy", "medium", "hard")
            question_type: Type of question (e.g., "multiple_choice", "true_false", "short_answer")
        """
        self.question_id = question_id
        self.question = question
        self.answer = answer
        self.explanation = explanation
        self.options = options or []
        self.category = category
        self.difficulty = difficulty
        self.question_type = question_type

class TokenOptimizer:
    """Utility for optimizing token usage in LLM requests."""
    
    @staticmethod
    def optimize_prompt(prompt: str, max_tokens: int = 4000) -> str:
        """
        Optimize a prompt to fit within token limits.
        
        Args:
            prompt: The prompt to optimize
            max_tokens: Maximum tokens allowed
            
        Returns:
            Optimized prompt
        """
        # Simple estimation (not perfect but better than nothing)
        # Average English word is ~4-5 characters, and ~1.3 tokens
        char_count = len(prompt)
        estimated_tokens = char_count / 4
        
        if estimated_tokens <= max_tokens:
            return prompt
            
        # Need to truncate
        truncation_ratio = max_tokens / estimated_tokens
        truncated_length = int(char_count * truncation_ratio * 0.9)  # 10% safety margin
        
        # Try to truncate at a sentence boundary
        truncated_prompt = prompt[:truncated_length]
        last_period = truncated_prompt.rfind('.')
        
        if last_period > truncated_length * 0.7:  # If we found a period in the last 30%
            return prompt[:last_period + 1]
        
        return truncated_prompt
    
    @staticmethod
    def batch_requests(items: List[Any], batch_size: int = 5) -> List[List[Any]]:
        """
        Split a list of items into batches for more efficient API calls.
        
        Args:
            items: List of items to batch
            batch_size: Maximum items per batch
            
        Returns:
            List of batches
        """
        return [items[i:i+batch_size] for i in range(0, len(items), batch_size)]

class LLMProvider(ABC):
    """Base class for LLM providers. Subclasses make one API call and return its text."""

    name: str

    def __init__(self, config):
        self.config = config

    @abstractmethod
    async def _complete(self, prompt: str, model: str, max_tokens: int) -> Optional[str]:
        """Send one request to the provider and return the text of the reply."""

    def _declined(self, model: str) -> APIError:
        """The error for a refused or filtered reply."""
        return APIError(message=f"{self.name} declined the request", details={"model": model})

    async def generate_text(
        self, prompt: str, model: Optional[str] = None, max_tokens: Optional[int] = None
    ) -> str:
        """Generate text from a prompt, raising APIError if the call fails or returns no text."""
        model = model or self.config.model
        try:
            text = await asyncio.wait_for(
                self._complete(prompt, model, max_tokens or self.config.max_tokens), REQUEST_TIMEOUT
            )
        except APIError:
            raise
        except Exception as e:
            # SDK exceptions can carry request data, so report only the error type and status.
            status = getattr(e, "status_code", None) or getattr(e, "code", None)
            status = status if isinstance(status, int) else None
            raise APIError(
                message=f"{self.name} API request failed",
                details={"model": model, "error": type(e).__name__, "status": status},
            ) from None
        if not text or not text.strip():
            raise APIError(message=f"{self.name} returned no text", details={"model": model})
        return text


class OpenAIProvider(LLMProvider):
    """OpenAI chat completions."""

    name = "openai"

    def __init__(self, config: OpenAIConfig):
        super().__init__(config)
        self.client = openai.AsyncOpenAI(api_key=config.api_key)

    async def _complete(self, prompt: str, model: str, max_tokens: int) -> Optional[str]:
        response = await self.client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            max_completion_tokens=max_tokens,
        )
        choice = response.choices[0]
        if choice.message.refusal or choice.finish_reason == "content_filter":
            raise self._declined(model)
        return choice.message.content


class AnthropicProvider(LLMProvider):
    """Anthropic messages."""

    name = "anthropic"

    def __init__(self, config: AnthropicConfig):
        super().__init__(config)
        self.client = anthropic.AsyncAnthropic(api_key=config.api_key)

    async def _complete(self, prompt: str, model: str, max_tokens: int) -> Optional[str]:
        response = await self.client.messages.create(
            model=model,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=max_tokens,
        )
        if response.stop_reason == "refusal":
            raise self._declined(model)
        # Thinking blocks can come before the text, so select by type, not position.
        return "".join(block.text for block in response.content if block.type == "text")


class GoogleAIProvider(LLMProvider):
    """Google Gemini."""

    name = "google"

    def __init__(self, config: GoogleAIConfig):
        super().__init__(config)
        self.client = genai.Client(api_key=config.api_key)

    async def _complete(self, prompt: str, model: str, max_tokens: int) -> Optional[str]:
        response = await self.client.aio.models.generate_content(
            model=model,
            contents=prompt,
            config={"system_instruction": SYSTEM_PROMPT, "max_output_tokens": max_tokens},
        )
        finished = (types.FinishReason.STOP, types.FinishReason.MAX_TOKENS)
        if response.candidates and response.candidates[0].finish_reason not in finished:
            raise self._declined(model)
        return response.text


PROVIDERS = {
    provider.name: provider for provider in (OpenAIProvider, AnthropicProvider, GoogleAIProvider)
}


class LLMService:
    """Routes prompts to whichever LLM providers have an API key."""

    def __init__(self, api_keys: Optional[Dict[str, str]] = None, config: Optional[Any] = None):
        """
        Args:
            api_keys: API keys by provider name, used where the config has none
            config: LLM configuration; loaded from the environment if omitted
        """
        self.config = config or load_config().llm
        self._configs = {}
        for name in PROVIDERS:
            provider_config = getattr(self.config, name)
            api_key = provider_config.api_key or (api_keys or {}).get(name)
            if api_key:
                self._configs[name] = provider_config.model_copy(update={"api_key": api_key})
        self._providers: Dict[str, LLMProvider] = {}
        logger.info(f"Available LLM providers: {', '.join(self._configs) or 'None'}")

    def get_available_providers(self) -> List[str]:
        """Names of the providers that have an API key."""
        return list(self._configs)

    @property
    def default_provider(self) -> Optional[str]:
        """The configured default provider, or the first available one."""
        name = self.config.default_provider.lower()
        if name in self._configs:
            return name
        return next(iter(self._configs), None)

    def get_provider(self, provider_name: Optional[str] = None) -> Optional[LLMProvider]:
        """Get a provider by name (or the default), or None if it has no API key."""
        name = provider_name.lower() if provider_name else self.default_provider
        if name not in self._configs:
            logger.error(f"LLM provider {name} is not available")
            return None
        if name not in self._providers:
            try:
                self._providers[name] = PROVIDERS[name](self._configs[name])
            except Exception as e:
                raise APIError(
                    message=f"{name} client could not be created",
                    details={"error": type(e).__name__},
                ) from None
        return self._providers[name]

    async def generate_raw_text(self, prompt: str, provider: Optional[str] = None, **kwargs) -> str:
        """
        Generate text with the given provider, or the default one if it is not available.

        Keyword arguments (model, max_tokens) are passed to the provider.
        """
        instance = self.get_provider(provider) or self.get_provider()
        if instance is None:
            raise ConfigurationError("No LLM provider has an API key configured.")
        return await instance.generate_text(prompt, **kwargs)


# Create a singleton service instance
config = load_config()
llm_service = LLMService(config=config.llm)
