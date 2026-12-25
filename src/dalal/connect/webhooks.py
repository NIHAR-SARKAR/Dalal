"""The one web server that all chat apps with webhooks share."""

from __future__ import annotations

import asyncio
import contextlib
import secrets
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from dalal.connect.models import SetupError

if TYPE_CHECKING:
    from fastapi import FastAPI

MAX_BODY = 1_000_000
_SHARED_SECONDS = 600.0


@dataclass(frozen=True)
class Call:
    method: str
    headers: Mapping[str, str]
    query: Mapping[str, str]
    body: bytes = b""


@dataclass(frozen=True)
class Answer:
    status: int = 200
    text: str = ""


Handler = Callable[[Call], Awaitable[Answer]]


@dataclass
class Webhooks:
    host: str = "127.0.0.1"
    port: int = 8787
    routes: dict[str, Handler] = field(default_factory=dict)
    """Adapters add and remove theirs while the server runs."""
    _shared: dict[str, tuple[Path, str, float]] = field(default_factory=dict)
    _serving: asyncio.Task[None] | None = None
    _server: Any = None

    def share(self, path: Path, mime: str) -> str:
        """Make one file readable for a few minutes at an address nobody can guess."""
        now = time.monotonic()
        self._shared = {k: v for k, v in self._shared.items() if v[2] > now}
        token = secrets.token_urlsafe(24)
        self._shared[token] = (path, mime, now + _SHARED_SECONDS)
        return f"/files/{token}"

    def app(self) -> FastAPI:
        from fastapi import FastAPI, Request, Response
        from fastapi.responses import FileResponse, PlainTextResponse

        app = FastAPI(title="Dalal Connect", docs_url=None, redoc_url=None, openapi_url=None)

        async def shared(request: Request) -> Response:
            token = request.path_params["token"]
            path, mime, until = self._shared.get(token, (None, "", 0.0))
            if path is None or until < time.monotonic() or not path.is_file():
                return PlainTextResponse("", 404)
            return FileResponse(path, media_type=mime)

        async def webhook(request: Request) -> Response:
            handler = self.routes.get(request.url.path)
            if handler is None:
                return PlainTextResponse("", 404)
            body = bytearray()
            async for chunk in request.stream():
                body += chunk
                if len(body) > MAX_BODY:
                    return PlainTextResponse("", 413)
            call = Call(request.method, request.headers, request.query_params, bytes(body))
            answer = await handler(call)
            return PlainTextResponse(answer.text, answer.status)

        # Plain routes, which leave the body alone: a signature covers its exact bytes.
        app.add_route("/files/{token}", shared, methods=["GET"])
        app.add_route("/{path:path}", webhook, methods=["GET", "POST"])
        return app

    async def start(self) -> None:
        import uvicorn

        class Server(uvicorn.Server):
            @contextlib.contextmanager
            def capture_signals(self) -> Iterator[None]:
                yield  # Ctrl+C belongs to Dalal, which then stops this server too

        config = uvicorn.Config(
            self.app(),
            host=self.host,
            port=self.port,
            log_config=None,
            access_log=False,  # addresses can hold verify tokens
            server_header=False,
            lifespan="off",
            timeout_graceful_shutdown=5,
        )
        server = Server(config)

        async def serve() -> None:
            try:
                await server.serve()
            except SystemExit:  # how uvicorn says that the port is taken
                return

        self._serving = task = asyncio.create_task(serve())
        self._server = server
        while not server.started:
            if task.done():
                raise SetupError(
                    f"The web server could not start on {self.host}:{self.port}. Another program "
                    "may use that port. Change `port` under connect, webhook."
                )
            await asyncio.sleep(0.02)
        if self.port == 0:
            self.port = server.servers[0].sockets[0].getsockname()[1]

    @property
    def running(self) -> bool:
        return self._serving is not None and not self._serving.done()

    async def stop(self) -> None:
        if self._serving is None:
            return
        self._server.should_exit = True
        _, late = await asyncio.wait({self._serving}, timeout=8)
        for task in late:
            task.cancel()
        self._serving = None
