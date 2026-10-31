from typing import Protocol

import httpx

from .config import LLMConfig


class LLMProviderError(Exception):
    pass


class ChatCompletionProvider(Protocol):
    def complete(self, system_prompt: str, user_prompt: str) -> str: ...


class OpenAICompatibleChatCompletionProvider:
    def __init__(self, config: LLMConfig, client: httpx.Client | None = None) -> None:
        self._config = config
        self._client = client or httpx.Client(timeout=config.timeout_seconds)

    def complete(self, system_prompt: str, user_prompt: str) -> str:
        url = self._config.base_url.rstrip("/") + "/chat/completions"
        headers = {"Content-Type": "application/json"}
        if self._config.api_key is not None:
            headers["Authorization"] = f"Bearer {self._config.api_key}"
        payload = {
            "model": self._config.model,
            "temperature": 0,
            "max_tokens": 512,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        try:
            response = self._client.post(url, headers=headers, json=payload)
        except httpx.HTTPError as exc:
            raise LLMProviderError("LLM request failed") from exc

        if response.status_code != 200:
            raise LLMProviderError(f"LLM provider returned status {response.status_code}")

        try:
            data = response.json()
        except ValueError as exc:
            raise LLMProviderError("LLM provider returned malformed JSON") from exc

        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMProviderError("LLM provider response missing content") from exc

        if not isinstance(content, str) or not content:
            raise LLMProviderError("LLM provider returned empty content")

        return content

    def close(self) -> None:
        self._client.close()
