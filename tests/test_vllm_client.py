"""Verify the vLLM request and SSE contract without a model service."""

import asyncio

import pytest

from modules import vllm_client


def test_vllm_transport(monkeypatch):
    client = vllm_client.VLLMClient("http://model.test/v1", "one-model", api_key="test")
    messages = [{"role": "user", "content": "A student turn"}]
    calls = []

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"data": [{"id": "one-model"}]}

    def model_list(url, headers, timeout):
        assert url == "http://model.test/v1/models"
        assert headers["Authorization"] == "Bearer test"
        return Response()

    monkeypatch.setattr(vllm_client.requests, "get", model_list)
    assert client.check_connection()
    assert client.available_models() == ["one-model"]
    assert client.model_available()
    assert not client.model_available(model="one")

    class Stream:
        lines = [
            b': keepalive\n',
            b'data: {"choices":[{"delta":{"role":"assistant"}}]}\n',
            b'data: {"choices":[{"delta":{"content":"Which "}}]}\n',
            b'data: {"choices":[{"delta":{"content":"choice?"}}]}\n',
            b'data: [DONE]\n',
        ]

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def content_lines(self):
            for line in self.lines:
                yield line

        @property
        def content(self):
            return self.content_lines()

        def raise_for_status(self):
            pass

        def post(self, url, json):
            calls.append((url, json))
            return self

    monkeypatch.setattr(vllm_client.aiohttp, "ClientSession", lambda **kwargs: Stream())

    async def collect():
        return [chunk async for chunk in client.chat_stream(messages, {"num_predict": 80, "temperature": 0})]

    assert asyncio.run(collect()) == ["Which ", "choice?"]
    assert calls == [("http://model.test/v1/chat/completions", {
        "model": "one-model", "messages": messages, "stream": True, "max_tokens": 80, "temperature": 0,
    })]
    Stream.lines = Stream.lines[:-1]
    with pytest.raises(RuntimeError, match="before completion"):
        asyncio.run(collect())
