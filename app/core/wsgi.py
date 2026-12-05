import asyncio
from http import HTTPStatus
import logging
import threading
import traceback
from typing import Any, Callable

logger = logging.getLogger(__name__)

REQUEST_TIMEOUT_SECONDS = 120


def _status_line(code: int) -> str:
    try:
        return f"{code} {HTTPStatus(code).phrase}"
    except ValueError:
        return f"{code} Status"


def _build_scope(environ: dict[str, Any]) -> dict[str, Any]:
    headers: list[tuple[bytes, bytes]] = []
    for key, value in environ.items():
        if key.startswith("HTTP_") and key not in ("HTTP_CONTENT_TYPE", "HTTP_CONTENT_LENGTH"):
            name = key[5:].replace("_", "-").lower().encode("latin1")
            headers.append((name, str(value).encode("latin1")))
        elif key in ("CONTENT_TYPE", "CONTENT_LENGTH") and value:
            name = key.replace("_", "-").lower().encode("latin1")
            headers.append((name, str(value).encode("latin1")))

    script_name = environ.get("SCRIPT_NAME", "")
    path_info = environ.get("PATH_INFO", "")

    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.5"},
        "http_version": environ.get("SERVER_PROTOCOL", "HTTP/1.1").split("/")[-1],
        "method": environ["REQUEST_METHOD"],
        "scheme": environ.get("wsgi.url_scheme", "http"),
        "path": script_name + path_info,
        "root_path": script_name,
        "query_string": environ.get("QUERY_STRING", "").encode("latin1"),
        "server": (
            environ.get("SERVER_NAME", "localhost"),
            int(environ.get("SERVER_PORT", "80") or 80),
        ),
        "headers": headers,
        "extensions": {},
    }
    if environ.get("REMOTE_ADDR"):
        scope["client"] = (
            environ["REMOTE_ADDR"],
            int(environ.get("REMOTE_PORT", "0") or 0),
        )
    return scope


def make_wsgi_application(asgi_app: Any) -> Callable[[dict[str, Any], Callable[..., Any]], list[bytes]]:
    """Wrap an ASGI app (FastAPI) as a synchronous WSGI callable for cPanel Passenger."""
    loop_lock = threading.Lock()
    loop_holder: list[asyncio.AbstractEventLoop | None] = [None]

    def _get_loop() -> asyncio.AbstractEventLoop:
        if loop_holder[0] is None:
            with loop_lock:
                if loop_holder[0] is None:
                    loop = asyncio.new_event_loop()
                    threading.Thread(target=loop.run_forever, daemon=True).start()
                    loop_holder[0] = loop
        return loop_holder[0]  # type: ignore[return-value]

    def _run_on_loop(coro: Any) -> Any:
        return asyncio.run_coroutine_threadsafe(coro, _get_loop()).result(
            timeout=REQUEST_TIMEOUT_SECONDS
        )

    def application(environ: dict[str, Any], start_response: Callable[..., Any]) -> list[bytes]:
        scope = _build_scope(environ)
        content_length = int(environ.get("CONTENT_LENGTH") or 0)
        request_body = environ["wsgi.input"].read(content_length) if content_length else b""
        body_sent = False

        state: dict[str, Any] = {
            "status": "500 Internal Server Error",
            "headers": [],
            "chunks": [],
        }

        async def receive() -> dict[str, Any]:
            nonlocal body_sent
            if not body_sent:
                body_sent = True
                return {"type": "http.request", "body": request_body, "more_body": False}
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                state["status"] = _status_line(message["status"])
                state["headers"] = [
                    (name.decode("latin1"), value.decode("latin1"))
                    for name, value in message["headers"]
                ]
            elif message["type"] == "http.response.body":
                body = message.get("body", b"")
                if body:
                    state["chunks"].append(body)

        try:
            _run_on_loop(asgi_app(scope, receive, send))
        except Exception:
            logger.exception("Unhandled error in WSGI adapter")
            traceback.print_exc()
            state["status"] = "500 Internal Server Error"
            state["headers"] = [("content-type", "application/json")]
            state["chunks"] = [b'{"detail":"Internal server error"}']

        start_response(state["status"], state["headers"])
        return state["chunks"]

    return application
