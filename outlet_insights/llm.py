"""Small client for Ollama, the local model server. Nothing is sent outside this laptop."""

from __future__ import annotations

import json
import re

import requests

from .config import Settings, is_local_url


class LLMError(RuntimeError):
    """The model could not answer. The message is safe to show on screen."""


class LLMUnavailable(LLMError):
    """Ollama is not running, or the chosen model is not installed."""


def strip_thinking(text: str) -> str:
    """Remove <think> blocks, including one that was cut off or is missing its opening tag."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S | re.I)
    text = re.sub(r"^.*?</think>", "", text, flags=re.S | re.I)
    return re.sub(r"<think>.*$", "", text, flags=re.S | re.I).strip()


class OllamaClient:
    def __init__(self, settings: Settings):
        if not is_local_url(settings.ollama_url):
            raise LLMError("The Ollama address must be on this laptop.")
        self.model = settings.model
        self.base = settings.ollama_url.rstrip("/")
        self.timeout = settings.timeout_seconds
        self.http = requests.Session()
        self.http.trust_env = False  # ignore company proxies: the server is on this machine

    def models(self) -> list[str]:
        try:
            response = self.http.get(f"{self.base}/api/tags", timeout=2)
            response.raise_for_status()
            return sorted(m["name"] for m in response.json().get("models", []))
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            raise LLMUnavailable("Ollama is not running. Open the Ollama app, or run 'ollama serve'.") from exc

    def problem(self) -> str | None:
        """None when ready, otherwise a message saying what to do."""
        try:
            installed = self.models()
        except LLMUnavailable as exc:
            return str(exc)
        wanted = self.model if ":" in self.model else f"{self.model}:latest"
        if wanted not in installed:
            return f"The model '{self.model}' is not installed. Run 'ollama pull {self.model}', or pick another in Settings."
        return None

    def chat(self, messages: list[dict], schema: dict | None = None, max_tokens: int = 700) -> str:
        body = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "keep_alive": "15m",
            "options": {"temperature": 0, "num_ctx": 8192, "num_predict": max_tokens, "seed": 7},
        }
        if schema:
            body["format"] = schema
        if self.model.lower().startswith("qwen3"):
            body["think"] = False
        try:
            response = self.http.post(f"{self.base}/api/chat", json=body, timeout=(3, self.timeout))
            if response.status_code == 400 and "think" in body and "think" in response.text.lower():
                body.pop("think")  # older Ollama versions do not know this option
                response = self.http.post(f"{self.base}/api/chat", json=body, timeout=(3, self.timeout))
            if response.status_code == 404:
                raise LLMUnavailable(f"The model '{self.model}' is not installed. Run 'ollama pull {self.model}'.")
            response.raise_for_status()
            text = strip_thinking(response.json()["message"]["content"])
        except requests.ConnectionError as exc:
            raise LLMUnavailable("Ollama is not running. Open the Ollama app, or run 'ollama serve'.") from exc
        except requests.Timeout as exc:
            raise LLMError("The model took too long to answer. Try again, or raise the time limit in Settings.") from exc
        except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
            raise LLMError("Ollama returned an error. Restart Ollama and try again.") from exc
        if not text:
            raise LLMError("The model returned an empty answer. Please try again.")
        return text

    def chat_json(self, messages: list[dict], schema: dict, max_tokens: int = 700) -> dict:
        text = self.chat(messages, schema=schema, max_tokens=max_tokens)
        text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.I).strip()
        try:
            value = json.loads(text)
        except ValueError as exc:
            raise LLMError("The model did not return valid JSON.") from exc
        if not isinstance(value, dict):
            raise LLMError("The model did not return a JSON object.")
        return value
