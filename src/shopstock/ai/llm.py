"""Tiny LLM client: Ollama (free, local) → OpenAI → Anthropic Claude, or offline.

No SDKs needed — plain HTTPS calls. ``SSP_LLM_PROVIDER=auto`` picks, in order: a Claude key,
an OpenAI key, a running Ollama, else ``offline`` (rule-based answers, still fully useful).
"""

from __future__ import annotations

from dataclasses import dataclass

import httpx

from ..config import Settings


class LLMError(RuntimeError):
    pass


@dataclass
class LLM:
    provider: str  # ollama | openai | anthropic | offline
    model: str
    settings: Settings
    http: httpx.Client | None = None

    @property
    def label(self) -> str:
        return "Offline (built-in rules)" if self.provider == "offline" else f"{self.provider.title()} · {self.model}"

    def _client(self) -> httpx.Client:
        return self.http or httpx.Client(timeout=180)

    def complete(self, system: str, messages: list[dict], max_tokens: int = 700, temperature: float = 0.2) -> str:
        """messages: [{"role": "user"|"assistant", "content": str}, ...]"""
        if self.provider == "offline":
            raise LLMError("offline")
        try:
            if self.provider == "ollama":
                return self._ollama(system, messages, max_tokens, temperature)
            if self.provider == "openai":
                return self._openai(system, messages, max_tokens, temperature)
            if self.provider == "anthropic":
                return self._anthropic(system, messages, max_tokens, temperature)
        except httpx.HTTPError as e:
            raise LLMError(f"{self.provider} request failed: {e}") from e
        raise LLMError(f"Unknown provider {self.provider}")

    def _ollama(self, system, messages, max_tokens, temperature) -> str:
        body = {
            "model": self.model,
            "stream": False,
            "think": False,
            "messages": [{"role": "system", "content": system}, *messages],
            "options": {"temperature": temperature, "num_predict": max_tokens},
        }
        c = self._client()
        r = c.post(f"{self.settings.ollama_url.rstrip('/')}/api/chat", json=body)
        if r.status_code == 400 and "think" in r.text:  # older Ollama / model without the flag
            body.pop("think")
            r = c.post(f"{self.settings.ollama_url.rstrip('/')}/api/chat", json=body)
        if r.status_code == 404:
            raise LLMError(f"Ollama model '{self.model}' not found — run: ollama pull {self.model}")
        r.raise_for_status()
        return (r.json().get("message") or {}).get("content", "").strip()

    def _openai(self, system, messages, max_tokens, temperature) -> str:
        r = self._client().post(
            "https://api.openai.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {self.settings.openai_api_key}"},
            json={
                "model": self.model,
                "messages": [{"role": "system", "content": system}, *messages],
                "max_tokens": max_tokens,
                "temperature": temperature,
            },
        )
        if r.status_code == 401:
            raise LLMError("OpenAI rejected the API key.")
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"].strip()

    def _anthropic(self, system, messages, max_tokens, temperature) -> str:
        r = self._client().post(
            "https://api.anthropic.com/v1/messages",
            headers={"x-api-key": self.settings.anthropic_api_key, "anthropic-version": "2023-06-01"},
            json={
                "model": self.model,
                "system": system,
                "messages": messages,
                "max_tokens": max_tokens,
                "temperature": temperature,
            },
        )
        if r.status_code == 401:
            raise LLMError("Anthropic rejected the API key.")
        r.raise_for_status()
        return "".join(b.get("text", "") for b in r.json().get("content", []) if b.get("type") == "text").strip()


def ollama_available(settings: Settings, http: httpx.Client | None = None) -> bool:
    try:
        r = (http or httpx.Client(timeout=2)).get(f"{settings.ollama_url.rstrip('/')}/api/tags")
        return r.status_code == 200
    except httpx.HTTPError:
        return False


def get_llm(settings: Settings, http: httpx.Client | None = None, provider: str | None = None) -> LLM:
    p = (provider or settings.llm_provider or "auto").lower()
    if p == "auto":
        if settings.anthropic_api_key:
            p = "anthropic"
        elif settings.openai_api_key:
            p = "openai"
        elif ollama_available(settings, http):
            p = "ollama"
        else:
            p = "offline"
    model = {"ollama": settings.ollama_model, "openai": settings.openai_model, "anthropic": settings.anthropic_model}.get(
        p, "rules"
    )
    return LLM(p, model, settings, http)
