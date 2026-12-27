"""A stand-in for the Qwen3-TTS voice worker, for tests.

Same routes and rules as the real one (`/health`, `/voices`, `POST /warm`, `POST /speak`
with a bearer token, PCM streamed in pieces), with switches to make it slow, fail, or hang.
It records every request, and notices when a client hangs up part-way through a sentence.
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


def tone(text: str) -> bytes:
    """Deterministic fake speech: 2400 samples (0.1 s) per character, each sample the text's length."""
    sample = (len(text) % 30000).to_bytes(2, "little", signed=True)
    return sample * (2400 * max(1, len(text)))


class FakeVoice:
    """An in-process voice worker."""

    def __init__(self, token: str = "voice-token", voices: tuple[str, ...] = ("Narrator", "Riley")) -> None:
        self.token = token
        self.voices = voices
        #: Seconds before a sentence's first audio, and between its pieces.
        self.first_delay = 0.0
        self.piece_delay = 0.0
        #: Bytes per piece written to the client (odd on purpose: samples get split across pieces).
        self.piece_bytes = 7001
        #: "ok", "error" (HTTP 500), "hang" (accept, then send nothing), "break" (drop the line mid-sentence),
        #: "babble" (a sentence with "babble" in it goes on for five minutes).
        self.mode = "ok"
        self.speaks: list[dict[str, Any]] = []
        self.warms = 0
        #: False: the model has unloaded after a quiet spell (`/warm` loads it).
        self.loaded = True
        #: Sentences whose client hung up before the end.
        self.abandoned: list[str] = []
        #: Sentences sent whole.
        self.completed: list[str] = []
        self._httpd: ThreadingHTTPServer | None = None
        self.url = ""
        self._serial = threading.Lock()  # one synthesis at a time, first in first out, like the worker

    def start(self) -> "FakeVoice":
        voice = self

        class Handler(_Handler):
            fake = voice

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._httpd.server_address[1]}"
        threading.Thread(target=self._httpd.serve_forever, name="fake-voice", daemon=True).start()
        return self

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None


class _Handler(BaseHTTPRequestHandler):
    fake: FakeVoice
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass

    def _send_json(self, status: int, body: dict[str, Any]) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _authorized(self) -> bool:
        if self.headers.get("Authorization") == f"Bearer {self.fake.token}":
            return True
        self._send_json(401, {"detail": "missing or invalid bearer token"})
        return False

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            self._send_json(200, {"status": "ok", "loaded": self.fake.loaded, "loading": False, "voices": list(self.fake.voices), "sample_rate": 24000})
        elif self.path == "/voices":
            self._send_json(200, {"default": "riley", "voices": list(self.fake.voices)})
        else:
            self._send_json(404, {"detail": "Not Found"})

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b""
        if not self._authorized():
            return
        if self.path.startswith("/warm"):
            self.fake.warms += 1
            self.fake.loaded = True
            self._send_json(200, {"warmed_seconds": 0.4, "loading": False})
            return
        if self.path != "/speak":
            self._send_json(404, {"detail": "Not Found"})
            return
        body = json.loads(raw or b"{}")
        self.fake.speaks.append(body)
        text = str(body.get("text", ""))
        voice = str(body.get("voice") or "")
        if voice.casefold() not in [v.casefold() for v in self.fake.voices]:
            self._send_json(404, {"detail": f"unknown voice {voice!r}; see /voices"})
            return
        if self.fake.mode == "error":
            self._send_json(500, {"detail": "boom"})
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("X-Sample-Rate", "24000")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        self.wfile.flush()
        try:
            with self.fake._serial:
                if self.fake.mode == "hang":
                    for _ in range(600):
                        time.sleep(0.05)
                        self._chunk(b"")  # nothing to send: just find out when the client leaves
                    return
                time.sleep(self.fake.first_delay)
                pcm = tone(text)
                if self.fake.mode == "babble" and "babble" in text:
                    pcm = bytes(300 * 48_000)
                for start in range(0, len(pcm), self.fake.piece_bytes):
                    if _closed(self.connection):
                        raise BrokenPipeError
                    self._chunk(pcm[start : start + self.fake.piece_bytes])
                    if self.fake.mode == "break" and start > 0:
                        self.connection.close()
                        return
                    time.sleep(self.fake.piece_delay)
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
                self.fake.completed.append(text)
        except (BrokenPipeError, ConnectionResetError, OSError):
            self.fake.abandoned.append(text)

    def _chunk(self, data: bytes) -> None:
        """One HTTP chunk. An empty one is sent as a probe that raises once the client is gone."""
        if data:
            self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
        else:
            # A zero-length chunk would end the body, so probe the socket instead.
            self.connection.sendall(b"")
            if _closed(self.connection):
                raise BrokenPipeError
        self.wfile.flush()


def _closed(sock: Any) -> bool:
    """True when the other end has hung up."""
    import select
    import socket

    readable, _, _ = select.select([sock], [], [], 0)
    if not readable:
        return False
    try:
        return sock.recv(1, socket.MSG_PEEK) == b""
    except OSError:
        return True
