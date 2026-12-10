from collections.abc import Iterator
import json
from typing import Protocol

import httpx

from .config import LLMConfig


class LLMProviderError(Exception):
    pass


class ChatCompletionProvider(Protocol):
    def complete(self, system_prompt: str, user_prompt: str) -> str: ...

    def stream_complete(self, system_prompt: str, user_prompt: str) -> Iterator[str]: ...


class OpenAICompatibleChatCompletionProvider:
    def __init__(self, config: LLMConfig, client: httpx.Client | None = None) -> None:
        self._config = config
        self._client = client or httpx.Client(timeout=config.timeout_seconds)

    def _request_parts(
        self, system_prompt: str, user_prompt: str, *, stream: bool = False
    ) -> tuple[str, dict[str, str], dict[str, object]]:
        url = self._config.base_url.rstrip("/") + "/chat/completions"
        headers = {"Content-Type": "application/json"}
        if self._config.api_key is not None:
            headers["Authorization"] = f"Bearer {self._config.api_key}"
        payload: dict[str, object] = {
            "model": self._config.model,
            "temperature": 0,
            "max_tokens": 512,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if stream:
            payload["stream"] = True
        return url, headers, payload

    def complete(self, system_prompt: str, user_prompt: str) -> str:
        url, headers, payload = self._request_parts(system_prompt, user_prompt)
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

    def stream_complete(self, system_prompt: str, user_prompt: str) -> Iterator[str]:
        url, headers, payload = self._request_parts(
            system_prompt, user_prompt, stream=True
        )
        try:
            with self._client.stream(
                "POST", url, headers=headers, json=payload
            ) as response:
                if response.status_code != 200:
                    raise LLMProviderError(
                        f"LLM provider returned status {response.status_code}"
                    )

                for line in response.iter_lines():
                    stripped = line.strip()
                    if not stripped or stripped.startswith(":"):
                        continue
                    if not stripped.startswith("data:"):
                        continue
                    data_str = stripped[5:].strip()
                    if data_str == "[DONE]":
                        break

                    try:
                        event = json.loads(data_str)
                    except ValueError as exc:
                        raise LLMProviderError(
                            "LLM provider returned malformed JSON"
                        ) from exc

                    try:
                        choices = event["choices"]
                    except (KeyError, TypeError) as exc:
                        raise LLMProviderError(
                            "LLM provider response missing choices"
                        ) from exc

                    if not choices:
                        continue

                    try:
                        delta = choices[0]["delta"]
                    except (KeyError, IndexError, TypeError) as exc:
                        raise LLMProviderError(
                            "LLM provider response missing delta"
                        ) from exc

                    if not isinstance(delta, dict):
                        raise LLMProviderError("LLM provider response invalid delta")

                    content = delta.get("content")
                    if isinstance(content, str) and content:
                        yield content
        except httpx.HTTPError as exc:
            raise LLMProviderError("LLM request failed") from exc

    def close(self) -> None:
        self._client.close()
