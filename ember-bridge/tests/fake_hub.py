"""A stand-in for Hearth's side of the contract (docs/ember.md), for tests.

It serves the four bridge routes with the same rules the real hub applies (the bearer token,
which events are kept and their size limits, `cancelled`, 404 for a turn it doesn't know), and
records everything the bridge sends with the moment it arrived, so a test can check order and
timing. Anything the bridge sends that the contract doesn't allow lands in `violations`.

Run it alone to poke at a bridge by hand:

    python tests/fake_hub.py            # prints its address and the token to put in a config
"""

from __future__ import annotations

import base64
import json
import re
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

#: The same limits as Hearth's `src/lib/ember/actions.ts`.
MAX_AUDIO_B64 = 90_000
MAX_AUDIO_PCM_BYTES = 64 * 1024
TERMINAL = ("done", "error", "ignored")

DEFAULT_TOOLS: list[dict[str, Any]] = [
    {
        "name": "get_shopping_list",
        "title": "Checking the shopping list",
        "description": "The family's shopping list.",
        "input_schema": {"type": "object", "properties": {}},
        "read_only": True,
    },
    {
        "name": "set_timer",
        "title": "Set a timer",
        "description": "Starts a timer that rings on the wall.",
        "input_schema": {"type": "object", "properties": {"seconds": {"type": "integer"}}, "required": ["seconds"]},
        "read_only": False,
    },
    {
        "name": "add_shopping_item",
        "title": "Adding to the shopping list",
        "description": "Add one item to the family's shopping list.",
        "input_schema": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]},
        "read_only": False,
    },
]


@dataclass
class FakeTurn:
    """A turn as the fake hub holds it."""

    body: dict[str, Any]
    state: str = "queued"  # queued, claimed, ended
    cancelled: bool = False
    #: True once a post was answered `cancelled: true`: any post after that breaks the contract.
    told_cancelled: bool = False
    claimed_at: float | None = None
    #: (seconds since the turn was handed to the bridge, event)
    events: list[tuple[float, dict[str, Any]]] = field(default_factory=list)
    #: Number of posts received for this turn, and how many of them were empty.
    posts: int = 0
    empty_posts: int = 0
    done: threading.Event = field(default_factory=threading.Event)


#: The household block a turn carries, and the one the bridge can read for a puck's turn.
HOUSEHOLD: dict[str, Any] = {
    "timezone": "America/New_York",
    "now": "2026-12-08T18:42:10-05:00",
    "members": [
        {"key": "mitchell", "name": "Mitchell", "role": "adult"},
        {"key": "maryann", "name": "Maryann", "role": "adult"},
        {"key": "lincoln", "name": "Lincoln", "role": "kid"},
    ],
}


class FakeHub:
    """An in-process hub. `start()` it, queue turns with `add_turn`, read what came back."""

    def __init__(self, token: str = "test-bridge-token", tools: list[dict[str, Any]] | None = None) -> None:
        self.token = token
        self.tools = list(DEFAULT_TOOLS if tools is None else tools)
        #: (name, arguments, turn_id) -> {"ok": ..., "status": ..., "result" | "error": ...}
        self.tool_handler: Callable[[str, dict[str, Any], str | None], dict[str, Any]] = self._default_tool
        self.tool_calls: list[tuple[str, dict[str, Any], str | None]] = []
        self.turns: dict[str, FakeTurn] = {}
        self.violations: list[str] = []
        #: Moments (time.monotonic) the bridge asked for a turn.
        self.next_calls: list[float] = []
        #: When True every route answers 503 (the hub is down).
        self.down = False
        #: What `GET /api/ember/bridge/household` answers. None: this hub has no such route (404).
        self.household: dict[str, Any] | None = dict(HOUSEHOLD)
        #: How many times the household was read.
        self.household_reads = 0
        #: Every voices summary the bridge posted, in order (POST /api/ember/bridge/voices).
        self.voice_posts: list[Any] = []
        # ---- a puck speaking on a screen (POST/GET/DELETE /api/ember/bridge/relay)
        #: How many screens are speaking for pucks (0: a recording is refused with 409).
        self.relay_screens = 0
        #: `(device, event)` for every wake/idle the bridge sent, in order.
        self.relay_events: list[tuple[str, str]] = []
        #: The next this many relay calls answer 502 (Hearth restarting for a deploy).
        self.relay_down = 0
        #: For each "wake" in `relay_events`, whether the screen was asked to play its sound.
        self.relay_sounds: list[bool] = []
        self.relay_one_volume: list[bool] = []
        #: The hub turns made from a puck's recording, in order, with the query they came with.
        self.relayed: list[tuple[str, dict[str, str]]] = []
        #: Called with the id of each relayed turn as it is made (a test's stand-in for the turn loop).
        self.on_relayed: Any = None
        #: The turns the bridge stopped at the puck.
        self.relay_stops: list[str] = []
        #: How the screen finishes a relayed turn, by itself, `relay_after` seconds after it was
        #: made: `{"expects_reply": bool}`. None: only `play()` finishes it.
        self.relay_auto: dict[str, Any] | None = {"expects_reply": False}
        self.relay_after = 0.2
        #: How many times the bridge posted a puck's audio (refused: it must stay at home).
        self.relay_audio_sent = 0
        #: turn id -> what the screen said when it finished playing.
        self.relay_played: dict[str, dict[str, Any]] = {}
        self._queue: list[str] = []
        self._condition = threading.Condition()
        self._counter = 0
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.url = ""

    # ------------------------------------------------------------------ lifecycle

    def start(self) -> "FakeHub":
        hub = self

        class Handler(_Handler):
            fake = hub

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._httpd.server_address[1]}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, name="fake-hub", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        with self._condition:
            self._condition.notify_all()
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None

    # ------------------------------------------------------------------ what a test does

    def add_turn(
        self,
        *,
        text: str | None = None,
        audio_b64: str | None = None,
        wake: bool = False,
        conversation: str | None = None,
        speaker: dict[str, Any] | None = None,
        device: str = "wall",
        voice: dict[str, Any] | None = None,
        heard: str | None = None,
        recording_id: str | None = None,
        announce: str | None = None,
    ) -> str:
        """Queue a turn as a screen would (`heard`: as a puck the home server hears would). Returns its id."""
        with self._condition:
            self._counter += 1
            turn_id = f"t_{self._counter:024x}"
            body = {
                "id": turn_id,
                "conversation": conversation or f"c_{self._counter:024x}",
                "kind": "audio" if audio_b64 is not None or recording_id is not None else "text",
                "audio_b64": audio_b64,
                "text": text,
                "wake": wake,
                "device": device,
                "speaker": speaker,
                "household": dict(HOUSEHOLD),
            }
            if voice is not None:
                body["voice"] = voice
            if heard is not None:
                body["heard"] = heard
            if recording_id is not None:
                body["recording_id"] = recording_id
            if announce is not None:
                body["announce"] = announce
            self.turns[turn_id] = FakeTurn(body=body)
            self._queue.append(turn_id)
            self._condition.notify_all()
        return turn_id

    def play(self, turn_id: str, expects_reply: bool = False) -> None:
        """The screen finished saying a relayed turn."""
        with self._condition:
            self.relay_played[turn_id] = {"played": True, "expects_reply": expects_reply}
            self._condition.notify_all()

    def relay(self, query: dict[str, str]) -> tuple[int, dict[str, Any]]:
        """POST /api/ember/bridge/relay with a kept recording's id (`query`: the JSON body plus
        `device`). As Hearth, it never takes a recording itself."""
        if not str(query.get("recording") or "").startswith("r_"):
            return 400, {"error": "`recording` must be a recording's id."}
        if self.relay_screens == 0:
            return 409, {"error": "No screen is speaking for the puck."}
        conversation = query.get("conversation")
        turn_id = self.add_turn(
            recording_id=query["recording"],
            conversation=conversation if conversation and conversation.startswith("c_") else None,
            speaker={"key": query["speaker"]} if query.get("speaker") else None,
            device=query.get("device", ""),
            heard=query["heard"] if query.get("heard") in ("named", "open") else None,
        )
        self.relayed.append((turn_id, dict(query)))
        if self.on_relayed is not None:
            self.on_relayed(turn_id)
        if self.relay_auto is not None:
            answer = dict(self.relay_auto)
            threading.Timer(self.relay_after, lambda: self.play(turn_id, bool(answer.get("expects_reply")))).start()
        body = self.turns[turn_id].body
        return 201, {"id": turn_id, "conversation": body["conversation"], "screens": self.relay_screens}

    def wait_played(self, turn_id: str, wait: float) -> dict[str, Any]:
        """GET /api/ember/bridge/relay/<id>: wait for the screen to finish."""
        deadline = time.monotonic() + wait
        with self._condition:
            while True:
                if turn_id in self.relay_played:
                    return self.relay_played[turn_id]
                turn = self.turns.get(turn_id)
                if turn is None or turn.cancelled:
                    return {"played": False, "ended": True}
                left = deadline - time.monotonic()
                if left <= 0:
                    return {"played": False, "ended": False}
                self._condition.wait(min(left, 0.05))

    def cancel(self, turn_id: str) -> None:
        """The person stopped the turn: the bridge learns on its next post."""
        turn = self.turns[turn_id]
        turn.cancelled = True
        turn.state = "ended"
        turn.done.set()

    def wait_done(self, turn_id: str, timeout: float = 10.0) -> list[dict[str, Any]]:
        """Wait for the turn's last event; returns every event in order."""
        turn = self.turns[turn_id]
        if not turn.done.wait(timeout):
            raise AssertionError(f"turn {turn_id} didn't finish in {timeout} s; events so far: {self.kinds(turn_id)}")
        return self.events(turn_id)

    def events(self, turn_id: str) -> list[dict[str, Any]]:
        return [event for _at, event in self.turns[turn_id].events]

    def kinds(self, turn_id: str) -> list[str]:
        return [event["type"] for event in self.events(turn_id)]

    def first_at(self, turn_id: str, kind: str) -> float | None:
        """Seconds from the bridge taking the turn to its first event of this kind."""
        for at, event in self.turns[turn_id].events:
            if event["type"] == kind:
                return at
        return None

    def said(self, turn_id: str) -> str:
        """The reply as a screen would join it."""
        return "".join(e["text"] for e in self.events(turn_id) if e["type"] == "say")

    def pcm_bytes(self, turn_id: str) -> int:
        """How much speech arrived, in PCM bytes."""
        import base64

        return sum(len(base64.b64decode(e["b64"])) for e in self.events(turn_id) if e["type"] == "audio")

    # ------------------------------------------------------------------ the routes

    def _default_tool(self, name: str, arguments: dict[str, Any], turn_id: str | None) -> dict[str, Any]:
        if name == "get_shopping_list":
            return {"ok": True, "status": 200, "result": {"items": [{"name": "milk"}, {"name": "eggs"}]}}
        if name == "set_timer":
            return {"ok": True, "status": 201, "result": {"timer": {"id": "tm_1", "label": None, "seconds": arguments.get("seconds")}}}
        if name == "add_shopping_item":
            return {"ok": True, "status": 201, "result": {"added": arguments.get("name")}}
        return {"ok": False, "status": 409, "error": "That was refused."}

    def take_next(self, wait: float, gone: Callable[[], bool] = lambda: False) -> dict[str, Any] | None:
        """Hand out the next turn, waiting up to `wait` seconds. `gone` says the asker hung up:
        like the real hub (which watches the request's abort signal), a turn is never handed
        to a request nobody is reading."""
        deadline = time.monotonic() + wait
        with self._condition:
            while True:
                if gone():
                    return None
                while self._queue:
                    turn = self.turns[self._queue.pop(0)]
                    if turn.state == "queued" and not turn.cancelled:
                        turn.state = "claimed"
                        turn.claimed_at = time.monotonic()
                        return {"turn": turn.body}
                left = deadline - time.monotonic()
                if left <= 0 or self._httpd is None:
                    return None
                self._condition.wait(min(left, 0.05))

    def give_back(self, turn_id: str) -> None:
        """A turn that couldn't be delivered goes back to the front of the queue."""
        with self._condition:
            turn = self.turns[turn_id]
            turn.state = "queued"
            turn.claimed_at = None
            self._queue.insert(0, turn_id)
            self._condition.notify_all()

    def receive(self, turn_id: str, body: Any) -> tuple[int, dict[str, Any]]:
        turn = self.turns.get(turn_id)
        if turn is None:
            return 404, {"error": "No such turn."}
        events = body.get("events") if isinstance(body, dict) else None
        if not isinstance(events, list):
            self.violations.append(f"{turn_id}: body without an events list")
            return 400, {"error": "Send { events: [...] }."}
        turn.posts += 1
        if not events:
            turn.empty_posts += 1
        if turn.cancelled:
            if turn.told_cancelled:
                self.violations.append(f"{turn_id}: a post ({len(events)} events) after the bridge was told it was cancelled")
            turn.told_cancelled = True
            return 200, {"cancelled": True}
        now = time.monotonic() - (turn.claimed_at or time.monotonic())
        for raw in events[:200]:
            event = self._parse(turn_id, raw)
            if event is None:
                continue
            if turn.state == "ended":
                self.violations.append(f"{turn_id}: {event['type']} after the turn ended")
                continue
            turn.events.append((now, event))
            if event["type"] in TERMINAL:
                turn.state = "ended"
                turn.done.set()
        return 200, {"cancelled": False}

    def _parse(self, turn_id: str, raw: Any) -> dict[str, Any] | None:
        """Keep an event only as the real hub would; note anything outside the contract."""
        if not isinstance(raw, dict):
            self.violations.append(f"{turn_id}: an event that isn't an object")
            return None
        kind = raw.get("type")
        if kind == "heard":
            return {"type": "heard", "text": raw["text"][:600]} if isinstance(raw.get("text"), str) and raw["text"].strip() else None
        if kind == "ignored":
            return {"type": "ignored"}
        if kind == "thinking":
            if not isinstance(raw.get("label"), str) or not raw["label"].strip() or len(raw["label"]) > 80:
                self.violations.append(f"{turn_id}: thinking without a short label")
                return None
            return {"type": "thinking", "label": raw["label"]}
        if kind == "say":
            if not isinstance(raw.get("text"), str) or not raw["text"]:
                self.violations.append(f"{turn_id}: say without text")
                return None
            if len(raw["text"]) > 2000:
                self.violations.append(f"{turn_id}: say over 2000 characters")
            return {"type": "say", "text": raw["text"][:2000]}
        if kind == "audio":
            b64 = raw.get("b64")
            rate = raw.get("rate")
            if not isinstance(rate, (int, float)) or not 8000 <= rate <= 48000:
                self.violations.append(f"{turn_id}: audio with a bad rate")
                return None
            if not isinstance(b64, str) or not b64 or not re.fullmatch(r"[A-Za-z0-9+/]*={0,2}", b64):
                self.violations.append(f"{turn_id}: audio that isn't base64")
                return None
            if len(b64) > MAX_AUDIO_B64 or len(b64) * 3 // 4 > MAX_AUDIO_PCM_BYTES:
                self.violations.append(f"{turn_id}: an audio event over 64 KB")
                return None
            return {"type": "audio", "rate": int(rate), "b64": b64}
        if kind == "done":
            if not isinstance(raw.get("spoken"), bool) or not isinstance(raw.get("expects_reply"), bool):
                self.violations.append(f"{turn_id}: done without spoken / expects_reply")
            return {"type": "done", "spoken": raw.get("spoken") is True, "expects_reply": raw.get("expects_reply") is True}
        if kind == "speaker":
            if not isinstance(raw.get("key"), str) or not isinstance(raw.get("name"), str):
                self.violations.append(f"{turn_id}: speaker without key and name")
                return None
            return {"type": "speaker", "key": raw["key"], "name": raw["name"]}
        if kind == "error":
            message = raw.get("message")
            if not isinstance(message, str) or not message.strip():
                self.violations.append(f"{turn_id}: error without a message")
            return {"type": "error", "message": (message or "Something went wrong.")[:200]}
        self.violations.append(f"{turn_id}: unknown event type {kind!r}")
        return None

    def run_tool(self, body: Any) -> tuple[int, dict[str, Any]]:
        if not isinstance(body, dict) or not isinstance(body.get("name"), str):
            return 400, {"error": "Name the tool."}
        name = body["name"]
        if not any(tool["name"] == name for tool in self.tools):
            return 404, {"error": f"There is no tool called {name}."}
        arguments = body.get("arguments") if isinstance(body.get("arguments"), dict) else {}
        turn_id = body.get("turn_id") if isinstance(body.get("turn_id"), str) else None
        self.tool_calls.append((name, arguments, turn_id))
        return 200, self.tool_handler(name, arguments, turn_id)


class _Handler(BaseHTTPRequestHandler):
    fake: FakeHub
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass

    def _send(self, status: int, body: dict[str, Any] | None = None) -> None:
        data = b"" if body is None else json.dumps(body).encode("utf-8")
        self.send_response(status)
        if body is not None:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _gate(self) -> bool:
        """503 while the hub is 'down'; 401 without the bridge's token."""
        if self.fake.down:
            self._send(503, {"error": "down"})
            return False
        if self.headers.get("Authorization") != f"Bearer {self.fake.token}":
            self._send(401, {"error": "A valid Ember bridge token is required."})
            return False
        return True

    def _json(self) -> Any:
        length = int(self.headers.get("Content-Length", "0"))
        try:
            return json.loads(self.rfile.read(length) or b"null")
        except ValueError:
            return None

    def do_GET(self) -> None:  # noqa: N802
        url = urlparse(self.path)
        if url.path == "/api/ember/bridge/next":
            self.fake.next_calls.append(time.monotonic())  # every try, answered or not
        if not self._gate():
            return
        if url.path == "/api/ember/bridge/next":
            try:
                wait = min(50.0, max(0.05, float(parse_qs(url.query).get("wait", ["25"])[0])))
            except ValueError:
                wait = 25.0
            turn = self.fake.take_next(wait, gone=lambda: _hung_up(self.connection))
            try:
                self._send(200, turn) if turn else self._send(204)
            except OSError:
                if turn:
                    self.fake.give_back(turn["turn"]["id"])
        elif url.path == "/api/ember/bridge/tools":
            self._send(200, {"tools": self.fake.tools})
        elif url.path == "/api/ember/bridge/household" and self.fake.household is not None:
            self.fake.household_reads += 1
            self._send(200, {"household": self.fake.household})
        elif re.fullmatch(r"/api/ember/bridge/relay/[^/]+", url.path):
            wait = float(parse_qs(url.query).get("wait", ["30"])[0])
            self._send(200, self.fake.wait_played(url.path.rsplit("/", 1)[1], wait))
        else:
            self._send(404, {"error": "Not Found"})

    def do_DELETE(self) -> None:  # noqa: N802
        if not self._gate():
            return
        url = urlparse(self.path)
        if re.fullmatch(r"/api/ember/bridge/relay/[^/]+", url.path):
            turn_id = url.path.rsplit("/", 1)[1]
            self.fake.relay_stops.append(turn_id)
            if turn_id in self.fake.turns:
                self.fake.cancel(turn_id)
            self._send(204)
        else:
            self._send(404, {"error": "Not Found"})

    def do_POST(self) -> None:  # noqa: N802
        url = urlparse(self.path)
        if url.path == "/api/ember/bridge/relay" and self.headers.get("Content-Type", "").startswith("audio/"):
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            self.fake.relay_audio_sent += 1
            self._send(415, {"error": "A puck's recording stays on the home server."})
            return
        body = self._json()
        if not self._gate():
            return
        if url.path == "/api/ember/bridge/relay" and self.fake.relay_down > 0:
            self.fake.relay_down -= 1
            self._send(502, {"error": "restarting"})
            return
        if url.path == "/api/ember/bridge/relay" and isinstance(body, dict) and "recording" in body:
            query = {key: values[0] for key, values in parse_qs(url.query).items()}
            query.update({k: str(v) for k, v in body.items() if isinstance(v, str)})
            status, answer = self.fake.relay(query)
            self._send(status, answer)
            return
        if url.path == "/api/ember/bridge/relay":
            device = parse_qs(url.query).get("device", [""])[0]
            self.fake.relay_events.append((device, (body or {}).get("event", "")))
            if (body or {}).get("event") == "wake":
                self.fake.relay_sounds.append((body or {}).get("sound") is True)
                self.fake.relay_one_volume.append((body or {}).get("one_volume") is True)
            self._send(200, {"screens": self.fake.relay_screens})
            return
        match = re.fullmatch(r"/api/ember/bridge/turns/([^/]+)/events", url.path)
        if match:
            status, answer = self.fake.receive(match.group(1), body)
            self._send(status, answer)
        elif url.path == "/api/ember/bridge/tools":
            status, answer = self.fake.run_tool(body)
            self._send(status, answer)
        elif url.path == "/api/ember/bridge/voices":
            self.fake.voice_posts.append(body)
            self._send(204)
        else:
            self._send(404, {"error": "Not Found"})


def _hung_up(sock: Any) -> bool:
    """True when the client has closed its end of the connection."""
    import select
    import socket

    try:
        readable, _, _ = select.select([sock], [], [], 0)
        return bool(readable) and sock.recv(1, socket.MSG_PEEK) == b""
    except (OSError, ValueError):
        return True


if __name__ == "__main__":
    hub = FakeHub().start()
    print(f"fake hub at {hub.url} (bridge_token: {hub.token}); type a question and press Enter")
    try:
        while True:
            line = input("> ").strip()
            if not line:
                continue
            turn = hub.add_turn(text=line)
            for event in hub.wait_done(turn, 120):
                shown = {**event, "b64": f"<{len(event['b64'])} chars>"} if event["type"] == "audio" else event
                print("  ", shown)
    except (EOFError, KeyboardInterrupt):
        hub.stop()
