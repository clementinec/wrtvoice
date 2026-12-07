"""Isolate the existing browser routes by an opaque session cookie."""

from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
import re
import time
from uuid import uuid4

from starlette.requests import HTTPConnection
from starlette.responses import Response

from .conversation_manager import ConversationManager


COOKIE = "wrtvoice_session"
browser_runtime = ContextVar("browser_runtime")


@dataclass
class BrowserRuntime:
    state: dict
    conversation: ConversationManager
    client: object
    last_seen: float


class BrowserSessions:
    def __init__(self, app, make_client, new_state, root, sessions):
        self.app = app
        self.make_client = make_client
        self.new_state = new_state
        self.root = Path(root)
        self.sessions = sessions

    async def __call__(self, scope, receive, send):
        if scope["type"] not in {"http", "websocket"} or scope["path"].startswith(("/static/", "/api/", "/admin/")):
            await self.app(scope, receive, send)
            return

        connection = HTTPConnection(scope)
        cookie = connection.cookies.get(COOKIE)
        runtime = self.sessions.get(cookie)
        issue_cookie = runtime is None
        if runtime is None:
            if cookie and re.fullmatch(r"[0-9a-f]{32}", cookie) and (self.root / cookie).is_dir():
                issue_cookie = False
            else:
                cookie = uuid4().hex
            client = self.make_client()
            runtime = BrowserRuntime(
                self.new_state(client.model),
                ConversationManager(str(self.root / cookie)),
                client,
                time.monotonic(),
            )
            self.sessions[cookie] = runtime
        runtime.last_seen = time.monotonic()
        token = browser_runtime.set(runtime)

        async def send_with_cookie(message):
            if issue_cookie and message["type"] == "http.response.start":
                response = Response()
                response.set_cookie(COOKIE, cookie, httponly=True, samesite="lax", secure=connection.url.scheme == "https")
                message["headers"].extend(header for header in response.raw_headers if header[0] == b"set-cookie")
            await send(message)

        try:
            await self.app(scope, receive, send_with_cookie)
        finally:
            browser_runtime.reset(token)
