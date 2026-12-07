"""Integration checks for the upstream browser contracts and pilot APIs."""

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
import shutil

import httpx

import app as server



def test_routes(tmp_path, monkeypatch):
    async def scenario():
        started = asyncio.Event()
        release = asyncio.Event()

        class TextClient:
            model = DEFAULT_MODEL = "test-model"
            base_url = "http://model.test/v1"

            def available_models(self):
                return [self.model]

            def check_connection(self):
                return True

            def model_available(self, available_models=None, model=None):
                return True

            def set_model(self, model):
                self.model = model

            def initialize_context(self, context, mode):
                return {"response": "What are we discussing?"}

            async def generate_editor_response_stream(self, *args, **kwargs):
                yield "Consider your opening paragraph."

            async def generate_socratic_response_stream(self, student_input, pdf_context, conversation_history):
                if student_input == "wait":
                    started.set()
                    await release.wait()
                yield "What informed your decision?"

        class VisionClient:
            async def chat_stream(self, messages, options):
                assert messages[-1]["content"][0]["image_url"]["url"].startswith("data:image/png;base64,")
                yield "Why did you connect those spaces?"

        from PIL import Image
        from io import BytesIO

        buffer = BytesIO()
        Image.new("RGB", (32, 32), "white").save(buffer, format="PNG")
        image_bytes = buffer.getvalue()
        monkeypatch.setenv("TEXT_BACKEND", "vllm")
        monkeypatch.setattr(server, "VLLMClient", TextClient)
        monkeypatch.setattr(server, "inference_queue", server.InferenceQueue(1))
        monkeypatch.setattr(
            server.PDFParser, "extract_words_with_stats",
            lambda *args, **kwargs: {
                "text": "Abstract\n" + "evidence argument and professional context " * 12,
                "words_extracted": 60, "total_words": 60, "word_limit": 5000, "truncated": False,
            },
        )
        monkeypatch.setattr(server.pilot_api, "queue", server.inference_queue)
        monkeypatch.setattr(server.pilot_api, "root", tmp_path / "pilot")
        monkeypatch.setattr(server.pilot_api, "make_vision_client", VisionClient)
        app = server.app
        monkeypatch.chdir(tmp_path)
        shutil.copytree(STATIC, tmp_path / "static")
        transport = httpx.ASGITransport(app=app)
        async with (
            httpx.AsyncClient(transport=transport, base_url="http://test") as browser,
            httpx.AsyncClient(transport=transport, base_url="http://test") as other,
        ):
            assert (await browser.get("/")).status_code == 200
            assert (await browser.get("/conversation")).status_code == 200
            assert (await browser.get("/health")).json()["available_models"] == ["test-model"]
            uploaded = await browser.post("/upload-pdf/stream", files={"file": ("test.pdf", b"pdf")})
            assert any(json.loads(line)["type"] == "success" for line in uploaded.text.splitlines()), uploaded.text
            assert (await other.get("/session-state")).json()["pdf_uploaded"] is False
            assert (await browser.post("/start-session", json={"mode": "text"})).status_code == 200
            normal = await browser.post("/message", json={"text": "My question"})
            assert normal.status_code == 200, normal.text
            stream = await browser.post("/message/stream", json={"text": "Keep going"})
            assert "opening paragraph" in stream.text
            assert (await other.get("/session-state")).json()["conversation"] == []
            assert (await browser.post("/end-session")).status_code == 200
            assert (await browser.get("/admin/dashboard")).status_code == 200

            class Microphone:
                def __init__(self, **kwargs):
                    self.first_phrase = True
                    self.phrase_timeout = kwargs["phrase_timeout"]

                @staticmethod
                def list_microphones():
                    return ["Test microphone"]

                def start_listening(self):
                    pass

                def stop_listening(self, **kwargs):
                    pass

                def clear_audio_queue(self):
                    pass

                def process_audio_queue(self):
                    if self.first_phrase:
                        self.first_phrase = False
                        return {"phrase_complete": True, "text": "My design rationale", "timestamp": datetime.now(timezone.utc)}
                    return None

            monkeypatch.setattr(server, "get_whisper_stt_class", lambda: Microphone)
            upload = await browser.post("/upload-pdf", files={"file": ("test.pdf", b"pdf")})
            assert upload.status_code == 200, upload.text
            assert (await browser.post("/start-session", json={"mode": "voice"})).status_code == 200
            inbox = asyncio.Queue()
            await inbox.put({"type": "websocket.connect"})
            events = []

            async def send(message):
                if message["type"] == "websocket.send":
                    event = json.loads(message["text"])
                    events.append(event)
                    if event["type"] in {"bot_response_complete", "error"}:
                        await inbox.put({"type": "websocket.disconnect", "code": 1000})

            cookie = "wrtvoice_session=" + browser.cookies.get("wrtvoice_session")
            scope = {
                "type": "websocket", "path": "/ws/conversation", "root_path": "", "scheme": "ws",
                "headers": [(b"cookie", cookie.encode())], "query_string": b"",
                "client": ("127.0.0.1", 1), "server": ("test", 80), "subprotocols": [],
            }
            await asyncio.wait_for(app(scope, inbox.get, send), timeout=3)
            assert any(event["type"] == "transcription" and event["text"] == "My design rationale" for event in events)
            assert any(event["type"] == "bot_response_complete" for event in events), events
            assert not server.microphone_lock.locked()

            async def session(client):
                response = await client.post("/api/sessions", json={})
                assert response.status_code == 201, response.text
                return response.json()["session_id"]

            async def wait_for_job(url):
                for _ in range(100):
                    state = (await browser.get(url)).json()
                    if state["status"] in {"complete", "failed"}:
                        return state
                    await asyncio.sleep(0.005)
                raise AssertionError(f"Turn did not complete: {url}")

            a, b = await session(browser), await session(other)
            first = await browser.post(f"/api/sessions/{a}/turns", json={"text": "wait"})
            assert first.status_code == 202
            await asyncio.wait_for(started.wait(), timeout=1)
            rejected = await browser.post(f"/api/sessions/{a}/turns", json={"text": "duplicate"})
            assert rejected.status_code == 409
            malformed = await other.post(
                f"/api/sessions/{b}/vision", files={"image": ("bad.png", b"not an image", "image/png")},
            )
            assert malformed.status_code == 415, malformed.text
            second = await other.post(
                f"/api/sessions/{b}/vision", files={"image": ("plan.png", image_bytes, "image/png")},
                data={"text": "I connected the spaces."},
            )
            assert second.status_code == 202, second.text
            queued_url = second.json()["status_url"]
            assert (await other.get(queued_url)).json() == {"status": "queued", "position": 1}
            assert (await browser.get("/admin/api/stats")).json()["queue_depth"] == 1
            assert (await browser.get(f"/api/sessions/{a}/turns/{second.json()['turn_id']}")).status_code == 404
            release.set()
            assert (await wait_for_job(first.json()["status_url"]))["status"] == "complete"
            assert (await wait_for_job(queued_url))["status"] == "complete"
            text_history = (await browser.get(f"/api/sessions/{a}")).json()["conversation"]
            image_history = (await other.get(f"/api/sessions/{b}")).json()["conversation"]
            assert "image" not in text_history[0]
            attachment = image_history[0]["image"]
            assert attachment["filename"] == "plan.png"
            assert (tmp_path / "pilot" / "images" / b / attachment["key"]).read_bytes() == image_bytes

    asyncio.run(scenario())


STATIC = Path(__file__).resolve().parents[1] / "static"
