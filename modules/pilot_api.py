"""HTTP session and turn APIs for the campus pilot."""

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path
import time
from uuid import UUID, uuid4

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field

from .conversation_manager import ConversationManager
from .vision_critique import MAX_IMAGE_BYTES, critique, validate_image


logger = logging.getLogger(__name__)


class SessionInput(BaseModel):
    pdf_context: str = Field(default="", max_length=40_000)


class TurnInput(BaseModel):
    text: str = Field(min_length=1, max_length=8_000)


@dataclass
class Turn:
    session_id: UUID
    state: str = "queued"
    result: dict | None = None
    finished_at: float | None = None


class PilotAPI:
    def __init__(self, queue, make_text_client, make_vision_client, finish_question, root):
        self.queue = queue
        self.make_text_client = make_text_client
        self.make_vision_client = make_vision_client
        self.finish_question = finish_question
        self.root = Path(root)
        self.turns: dict[str, Turn] = {}
        self.tasks: dict[UUID, asyncio.Task] = {}
        self.recent_users: dict[UUID, float] = {}
        self.router = APIRouter(prefix="/api/sessions")
        for path, handler, method, status in (
            ("", self.create_session, "POST", 201),
            ("/{session_id}", self.read_session, "GET", 200),
            ("/{session_id}/turns", self.submit_text, "POST", 202),
            ("/{session_id}/vision", self.submit_image, "POST", 202),
            ("/{session_id}/turns/{ticket}", self.turn_status, "GET", 200),
        ):
            self.router.add_api_route(path, handler, methods=[method], status_code=status)

    def _manager(self, session_id):
        manager = ConversationManager(str(self.root))
        if not manager.load_session(str(session_id)):
            raise HTTPException(404, "Session not found")
        self.recent_users[session_id] = time.monotonic()
        return manager

    def active_users(self):
        cutoff = time.monotonic() - 300
        self.recent_users = {
            session_id: timestamp for session_id, timestamp in self.recent_users.items()
            if timestamp >= cutoff or session_id in self.tasks
        }
        return set(self.recent_users)

    async def create_session(self, request: SessionInput):
        session_id = uuid4()
        manager = ConversationManager(str(self.root))
        manager.start_session(request.pdf_context)
        manager.session_id = str(session_id)
        manager.save_session()
        self.recent_users[session_id] = time.monotonic()
        return {"session_id": session_id}

    async def read_session(self, session_id: UUID):
        manager = self._manager(session_id)
        return {"session_id": session_id, "conversation": manager.get_conversation_history()}

    async def submit_text(self, session_id: UUID, request: TurnInput):
        text = request.text.strip()
        if not text:
            raise HTTPException(422, "Enter a message")
        return self._submit(session_id, text)

    async def submit_image(
        self, session_id: UUID, image: UploadFile = File(...), text: str = Form("", max_length=8_000),
    ):
        try:
            data = await image.read(MAX_IMAGE_BYTES + 1)
        finally:
            await image.close()
        if len(data) > MAX_IMAGE_BYTES:
            raise HTTPException(413, "Image exceeds 8 MiB")
        mime_type, extension = await asyncio.to_thread(validate_image, data)
        name = (image.filename or "").replace(chr(92), "/").rsplit("/", 1)[-1][:255]
        return self._submit(session_id, text.strip(), (data, mime_type, extension, name))

    def _submit(self, session_id, text, image=None):
        if session_id in self.tasks:
            raise HTTPException(409, "A turn is already pending for this session")
        manager = self._manager(session_id)
        cutoff = time.monotonic() - 3600
        self.turns = {
            key: turn for key, turn in self.turns.items()
            if turn.finished_at is None or turn.finished_at >= cutoff
        }
        ticket = self.queue.register()
        self.turns[ticket] = Turn(session_id)
        self.tasks[session_id] = asyncio.create_task(self._run(ticket, manager, text, image))
        return {
            "turn_id": ticket,
            "status": "queued",
            "position": self.queue.position(ticket),
            "status_url": f"/api/sessions/{session_id}/turns/{ticket}",
        }

    async def turn_status(self, session_id: UUID, ticket: str):
        turn = self.turns.get(ticket)
        if not turn or turn.session_id != session_id:
            raise HTTPException(404, "Turn not found")
        self.recent_users[session_id] = time.monotonic()
        return {"status": turn.state, "position": self.queue.position(ticket), **(turn.result or {})}

    async def _run(self, ticket, manager, text, image):
        turn = self.turns[ticket]
        attachment_path = None
        try:
            async with self.queue.slot(ticket):
                turn.state = "running"
                history = manager.get_conversation_history()
                attachment = None
                if image:
                    data, mime_type, extension, name = image
                    answer = await critique(self.make_vision_client(), data, mime_type, text, history)
                    key = f"{ticket}{extension}"
                    folder = self.root / "images" / str(turn.session_id)
                    folder.mkdir(parents=True, exist_ok=True)
                    attachment_path = folder / key
                    attachment_path.write_bytes(data)
                    attachment = {"filename": name, "mime_type": mime_type, "key": key}
                else:
                    client = self.make_text_client()
                    parts = [
                        part async for part in client.generate_socratic_response_stream(
                            text, manager.pdf_context, history,
                        )
                    ]
                    answer = "".join(parts).strip()
                if not answer or answer.startswith("[Error communicating with Ollama"):
                    raise ValueError("No usable model response")
                if not image:
                    answer = self.finish_question(answer)
                elif not answer.rstrip().endswith(("?", "？")):
                    answer += " Which design decision led to that relationship?"
                manager.add_turn(text, answer, attachment)
                turn.state = "complete"
                turn.result = {"response": answer}
        except (Exception, asyncio.CancelledError) as exc:
            turn.state = "failed"
            turn.result = {"error": "The model could not complete this turn. Please retry."}
            if attachment_path:
                try:
                    attachment_path.unlink(missing_ok=True)
                except OSError:
                    logger.warning("Could not remove failed image for turn %s", ticket)
            if isinstance(exc, asyncio.CancelledError):
                raise
            logger.warning("Turn %s failed: %s", ticket, type(exc).__name__)
        finally:
            turn.finished_at = time.monotonic()
            self.tasks.pop(turn.session_id, None)
