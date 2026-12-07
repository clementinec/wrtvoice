"""vLLM transport for the upstream Socratic and editor prompts."""

import json
import os

import aiohttp
import requests

from .ollama_client import OllamaClient


class VLLMClient(OllamaClient):
    DEFAULT_MODEL = "Qwen/Qwen2.5-7B-Instruct"

    def __init__(self, base_url=None, model=None, api_key=None):
        self.base_url = (base_url or os.getenv("VLLM_BASE_URL", "http://127.0.0.1:8001/v1")).rstrip("/")
        self.model = model or os.getenv("VLLM_MODEL", self.DEFAULT_MODEL)
        self.api_key = api_key if api_key is not None else os.getenv("VLLM_API_KEY")
        self.chat_url = f"{self.base_url}/chat/completions"

    @property
    def headers(self):
        return {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}

    def _models(self):
        response = requests.get(f"{self.base_url}/models", headers=self.headers, timeout=5)
        response.raise_for_status()
        return [item["id"] for item in response.json()["data"]]

    def check_connection(self):
        try:
            self._models()
            return True
        except (requests.RequestException, ValueError, KeyError):
            return False

    def available_models(self):
        try:
            return self._models()
        except (requests.RequestException, ValueError, KeyError):
            return []

    def model_available(self, available_models=None, model=None):
        models = self.available_models() if available_models is None else available_models
        return (model or self.model) in models

    def _payload(self, messages, options, stream):
        options = options or {}
        fields = {key: options[key] for key in ("temperature", "top_p", "seed") if key in options}
        fields["max_tokens"] = options.get("num_predict", 512)
        if "repeat_penalty" in options:
            fields["repetition_penalty"] = options["repeat_penalty"]
        return {"model": self.model, "messages": messages, "stream": stream, **fields}

    def chat(self, messages, options=None):
        try:
            response = requests.post(
                self.chat_url, json=self._payload(messages, options, False),
                headers=self.headers, timeout=120,
            )
            response.raise_for_status()
            content = response.json()["choices"][0]["message"]["content"]
            return {"response": content or "", "done": True}
        except (requests.RequestException, ValueError, KeyError, IndexError):
            return {"response": "The vLLM model could not complete the request.", "error": True, "done": True}

    async def chat_stream(self, messages, options=None):
        timeout = aiohttp.ClientTimeout(total=180)
        async with aiohttp.ClientSession(timeout=timeout, headers=self.headers) as session:
            async with session.post(self.chat_url, json=self._payload(messages, options, True)) as response:
                response.raise_for_status()
                async for line in response.content:
                    if not line.startswith(b"data:"):
                        continue
                    data = line[5:].strip()
                    if data == b"[DONE]":
                        return
                    event = json.loads(data)
                    if event.get("error"):
                        raise RuntimeError("The vLLM model reported an inference error.")
                    choices = event.get("choices", [])
                    if choices and (content := choices[0]["delta"].get("content")):
                        yield content
        raise RuntimeError("The vLLM stream ended before completion.")

    def generate(self, prompt, stream=False):
        if stream:
            raise ValueError("Use generate_stream for streaming requests")
        return self.chat([{"role": "user", "content": prompt}])

    async def generate_stream(self, prompt):
        async for chunk in self.chat_stream([{"role": "user", "content": prompt}]):
            yield chunk
