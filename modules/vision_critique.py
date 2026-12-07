"""Image validation and Socratic requests for a vLLM vision model."""

import base64
import io
import os

from fastapi import HTTPException
from PIL import Image, UnidentifiedImageError

from .vllm_client import VLLMClient


MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGE_PIXELS = 24_000_000
FORMATS = {"PNG": ("image/png", ".png"), "JPEG": ("image/jpeg", ".jpg"), "WEBP": ("image/webp", ".webp")}


def validate_image(data):
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.format not in FORMATS:
                raise HTTPException(415, "Upload a PNG, JPEG or WebP image")
            if image.width * image.height > MAX_IMAGE_PIXELS:
                raise HTTPException(413, "Image dimensions are too large")
            result = FORMATS[image.format]
            image.verify()
            return result
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise HTTPException(415, "Invalid or unsupported image") from exc


def make_vision_client():
    return VLLMClient(
        base_url=os.getenv("VISION_BASE_URL", "http://127.0.0.1:8002/v1"),
        model=os.getenv("VISION_MODEL", "Qwen/Qwen2.5-VL-7B-Instruct"),
        api_key=os.getenv("VISION_API_KEY", ""),
    )


async def critique(client, data, mime_type, text, history):
    url = f"data:{mime_type};base64,{base64.b64encode(data).decode('ascii')}"
    messages = [{
        "role": "system",
        "content": (
            "You are Socratic Oracle for architecture students. Help the student reason about "
            "their design. Refer only to visible features or the student's explanation. "
            "Distinguish a readable spatial relationship from an uncertain inference. "
            "If a label, section cut, or feature is unclear, ask for clarification. "
            "Respond in one to three short sentences ending with one open question about the student's reasoning."
        ),
    }]
    for message in history[-8:]:
        messages.append({
            "role": "assistant" if message["speaker"] == "bot" else "user",
            "content": message["text"],
        })
    messages.append({"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": url}},
        {"type": "text", "text": text or "Ask me about the rationale for a visible design choice."},
    ]})
    chunks = [chunk async for chunk in client.chat_stream(messages, {"num_predict": 240})]
    return "".join(chunks).strip()
