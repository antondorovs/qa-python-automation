"""Small local API used by deterministic API and browser tests."""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import parse_qs, urlsplit


def _pagination_integer(values: list[str], minimum: int) -> int | None:
    if len(values) != 1 or not values[0].isascii() or not values[0].isdecimal():
        return None
    try:
        value = int(values[0])
    except ValueError:
        return None
    return value if value >= minimum else None


def _handler_factory() -> type[BaseHTTPRequestHandler]:
    users: list[dict[str, object]] = [
        {"id": 1, "name": "Anna Smith", "email": "anna@example.com"},
        {"id": 2, "name": "Brian Miller", "email": "brian@example.com"},
    ]

    class Handler(BaseHTTPRequestHandler):
        def parse_request(self) -> bool:
            if not super().parse_request():
                return False
            try:
                urlsplit(self.path)
            except ValueError:
                self._json(400, {"error": "Invalid request URL"})
                return False
            return True

        def log_message(self, format: str, *args: object) -> None:
            pass

        def _json(self, status: int, body: object) -> None:
            data = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _discard_body(self) -> bool:
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 <= size <= sys.maxsize:
                    raise ValueError("Content-Length is out of range")
                if len(self.rfile.read(size)) != size:
                    raise ValueError("Request body ended before Content-Length bytes")
            except ValueError:
                self._json(400, {"error": "Invalid Content-Length"})
                return False
            return True

        def _method_not_allowed(self) -> None:
            # Consume the rejected payload so closing the socket preserves the response.
            if not self._discard_body():
                return
            self.send_response(405)
            self.send_header("Allow", "GET, POST")
            self.send_header("Content-Type", "application/json; charset=utf-8")
            body = json.dumps({"error": "Method not allowed"}).encode("utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _allowed_methods(self) -> None:
            self.send_response(204)
            self.send_header("Allow", "GET, POST, OPTIONS")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:  # noqa: N802 - required by BaseHTTPRequestHandler
            request_url = urlsplit(self.path)
            path = request_url.path
            if path == "/":
                html = (
                    b"<!doctype html><html><head><title>QA Python Lab</title></head>"
                    b"<body><main><h1>QA Python Lab</h1>"
                    b'<a href="/about">About the lab</a></main></body></html>'
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
            elif path == "/about":
                html = b"<!doctype html><title>About</title><h1>About this lab</h1>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
            elif path == "/api/health":
                self._json(
                    200,
                    {
                        "status": "ok",
                        "user_count": len(users),
                        "next_user_id": max(item["id"] for item in users) + 1,
                    },
                )
            elif path == "/api/users":
                query = parse_qs(request_url.query, keep_blank_values=True)
                limit_values = query.get("limit")
                offset_values = query.get("offset", ["0"])
                offset = _pagination_integer(offset_values, minimum=0)
                limit = (
                    _pagination_integer(limit_values, minimum=1) if limit_values else None
                )
                unsupported_parameters = set(query) - {"limit", "offset"}
                if unsupported_parameters:
                    self._json(400, {"error": "unsupported user list query parameter"})
                elif offset is None:
                    self._json(400, {"error": "offset must be a non-negative integer"})
                elif limit_values is not None and limit is None:
                    self._json(400, {"error": "limit must be a positive integer"})
                else:
                    end = offset + limit if limit is not None else None
                    self._json(200, users[offset:end])
            elif path.startswith("/api/users/") and path.removeprefix("/api/users/").isdigit():
                try:
                    user_id = int(path.rsplit("/", 1)[1])
                except ValueError:
                    self._json(404, {"error": "User not found"})
                    return
                user = next((item for item in users if item["id"] == user_id), None)
                if user:
                    self._json(200, user)
                else:
                    self._json(404, {"error": "User not found"})
            else:
                self._json(404, {"error": "Resource not found"})

        def do_POST(self) -> None:  # noqa: N802 - required by BaseHTTPRequestHandler
            if urlsplit(self.path).path != "/api/users":
                self._json(404, {"error": "Resource not found"})
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 <= size <= sys.maxsize:
                    raise ValueError("Content-Length is out of range")
                payload = self.rfile.read(size)
                if len(payload) != size:
                    raise ValueError("Request body ended before Content-Length bytes")
                body = json.loads(payload)
            except (ValueError, UnicodeDecodeError, RecursionError):
                self._json(400, {"error": "Invalid JSON"})
                return
            if not isinstance(body, dict) or not all(
                isinstance(body.get(field), str) and body[field].strip()
                for field in ("name", "email")
            ):
                self._json(400, {"error": "name and email are required"})
                return
            normalized_email = body["email"].strip().lower()
            local_part, separator, domain = normalized_email.partition("@")
            if (
                not separator
                or not local_part
                or not domain
                or "@" in domain
                or any(character.isspace() for character in normalized_email)
            ):
                self._json(400, {"error": "valid email is required"})
                return
            if any(item["email"].strip().lower() == normalized_email for item in users):
                self._json(409, {"error": "email already exists"})
                return
            user = {
                "id": max(item["id"] for item in users) + 1,
                "name": body["name"].strip(),
                "email": normalized_email,
            }
            users.append(user)
            self._json(201, user)

        def do_PUT(self) -> None:  # noqa: N802 - required by BaseHTTPRequestHandler
            self._method_not_allowed()

        def do_PATCH(self) -> None:  # noqa: N802 - required by BaseHTTPRequestHandler
            self._method_not_allowed()

        def do_DELETE(self) -> None:  # noqa: N802 - required by BaseHTTPRequestHandler
            self._method_not_allowed()

        def do_OPTIONS(self) -> None:  # noqa: N802 - required by BaseHTTPRequestHandler
            if not self._discard_body():
                return
            if urlsplit(self.path).path == "/api/users":
                self._allowed_methods()
            else:
                self._json(404, {"error": "Resource not found"})

    return Handler


@contextmanager
def local_server() -> Iterator[str]:
    """Start a fresh server on an ephemeral loopback port and stop it afterward."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler_factory())
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
