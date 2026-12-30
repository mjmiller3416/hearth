"""The hub's bridge API (docs/ember.md), as the bridge calls it.

All with the bridge's bearer token: wait for a turn, post a turn's events, list Hearth's
tools, run one, read the household, report voices, and hand a puck's turn to a screen (the
relay). Nothing here retries: the callers know what a failure means for them.
"""

from __future__ import annotations

from typing import Any

import httpx

from .log import EmberLogger

#: How long the hub may hold a "next turn" request open (the contract allows 1 to 50 seconds).
DEFAULT_WAIT_SECONDS = 25


class HubUnavailable(Exception):
    """The hub couldn't be reached, or answered with a server error. Worth trying again.

    `reached` says whether the request may have got through to Hearth: False when it
    certainly did not (no connection was made, or the host's own 502/503 answered while
    Hearth restarted, or Hearth turned it away with 429), True when it may have (it was
    sent and the answer was slow, lost or a 500). A caller about to repeat something that
    isn't safe to do twice, or to say that something "was not done", reads it.
    """

    def __init__(self, message: str = "", *, reached: bool = True) -> None:
        super().__init__(message)
        self.reached = reached


class HubRefused(Exception):
    """The hub answered and said no (a bad token, Ember switched off, a bad request)."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"{status}: {message}")
        self.status = status
        self.message = message


def _error_text(response: httpx.Response) -> str:
    """The hub's own words for a refusal, when it sent any."""
    try:
        body = response.json()
    except ValueError:
        return response.text[:200].strip() or response.reason_phrase
    if isinstance(body, dict) and isinstance(body.get("error"), str):
        return body["error"][:200]
    return response.reason_phrase


class HubClient:
    """Calls to `/api/ember/bridge/*` on Hearth."""

    def __init__(self, base_url: str, token: str, log: EmberLogger, client: httpx.AsyncClient | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self.log = log
        self._headers = {"Authorization": f"Bearer {token}"}
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(15.0, connect=5.0),
            limits=httpx.Limits(max_keepalive_connections=8, keepalive_expiry=60.0),
        )

    async def aclose(self) -> None:
        """Close the connections."""
        await self._client.aclose()

    async def _request(self, method: str, path: str, *, timeout: float | None = None, **kwargs: Any) -> httpx.Response:
        """One call. Raises HubUnavailable for anything worth retrying; returns every other answer."""
        options: dict[str, Any] = dict(kwargs)
        headers = {**self._headers, **options.pop("headers_extra", {})}
        if timeout is not None:
            options["timeout"] = httpx.Timeout(timeout, connect=5.0)
        try:
            response = await self._client.request(method, self.base_url + path, headers=headers, **options)
        except httpx.HTTPError as exc:
            never_sent = isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout))
            raise HubUnavailable(type(exc).__name__, reached=not never_sent) from exc
        if response.status_code >= 500 or response.status_code == 429:
            raise HubUnavailable(f"HTTP {response.status_code}", reached=response.status_code not in (429, 502, 503))
        return response

    async def next_turn(self, wait: int = DEFAULT_WAIT_SECONDS) -> dict[str, Any] | None:
        """Long-poll for the next turn. None when none came in time."""
        response = await self._request("GET", f"/api/ember/bridge/next?wait={int(wait)}", timeout=wait + 15.0)
        if response.status_code == 204:
            return None
        if response.status_code != 200:
            raise HubRefused(response.status_code, _error_text(response))
        try:
            body = response.json()
        except ValueError as exc:
            raise HubUnavailable("the hub's answer wasn't JSON") from exc
        # JSON that isn't an object (a list, a number) is no turn either: `.get` on it was an
        # AttributeError nobody catches, which ended the bridge (2026-12-13).
        turn = body.get("turn") if isinstance(body, dict) else None
        if not isinstance(turn, dict) or not isinstance(turn.get("id"), str):
            raise HubUnavailable("the hub's answer held no turn")
        return turn

    async def post_events(self, turn_id: str, events: list[dict[str, Any]]) -> bool:
        """Post a turn's events, in order. Returns True when the turn is cancelled.

        `cancelled: true` and 404 (the hub no longer knows the turn) both mean stop. An empty
        list is how the bridge asks "has the person stopped it?" while it has nothing to say.
        """
        response = await self._request("POST", f"/api/ember/bridge/turns/{turn_id}/events", json={"events": events})
        if response.status_code == 404:
            return True
        if response.status_code != 200:
            raise HubRefused(response.status_code, _error_text(response))
        try:
            body = response.json()
        except ValueError:
            return False
        return isinstance(body, dict) and body.get("cancelled") is True

    async def list_tools(self) -> list[dict[str, Any]]:
        """Every Hearth tool Ember may use: `name`, `title`, `description`, `input_schema`, `read_only`."""
        response = await self._request("GET", "/api/ember/bridge/tools")
        if response.status_code != 200:
            raise HubRefused(response.status_code, _error_text(response))
        try:
            body = response.json()
        except ValueError as exc:
            raise HubUnavailable("the hub's tool list wasn't JSON") from exc
        if not isinstance(body, dict):
            raise HubUnavailable("the hub's tool list wasn't an object")
        tools = body.get("tools")
        return [t for t in tools if isinstance(t, dict) and isinstance(t.get("name"), str)] if isinstance(tools, list) else []

    async def household(self) -> dict[str, Any] | None:
        """The household as a screen's turn carries it: `timezone`, `now` and `members`.

        For a turn the hub never saw (one that started at a Voice PE puck), so Claude still
        knows the family's clock and who lives there. None when this Hearth has no such
        read (404: an older deploy).
        """
        response = await self._request("GET", "/api/ember/bridge/household", timeout=5.0)
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise HubRefused(response.status_code, _error_text(response))
        try:
            body = response.json()
        except ValueError as exc:
            raise HubUnavailable("the hub's household wasn't JSON") from exc
        block = body.get("household") if isinstance(body, dict) else None
        return block if isinstance(block, dict) else None

    async def call_tool(
        self,
        turn_id: str | None,
        name: str,
        arguments: dict[str, Any],
        device: str | None = None,
        speaker: str | None = None,
    ) -> dict[str, Any]:
        """Run one Hearth tool for a turn. Returns the hub's `{ok, status, result | error}`.

        A refusal (`ok: false`) is an answer for Claude to read, so it is returned, not raised.
        An unknown tool (404) comes back in the same shape.

        `turn_id` is None for a turn the hub never saw: one that started at a Voice PE puck
        (docs/ember-satellite.md). The body then carries `"turn_id": null` and, when known,
        `device` (the puck's label). A turn from the hub sends exactly what it always has.

        `speaker` is the member key of whoever the VOICE named (`voice_speaker` in tools.py);
        Hearth plays explicit songs only for a parent named this way.
        """
        body: dict[str, Any] = {"turn_id": turn_id, "name": name, "arguments": arguments}
        if turn_id is None and device:
            body["device"] = device
        if speaker:
            body["speaker"] = speaker
        response = await self._request("POST", "/api/ember/bridge/tools", json=body, timeout=45.0)
        if response.status_code == 404:
            return {"ok": False, "status": 404, "error": _error_text(response) or f"There is no tool called {name}."}
        if response.status_code != 200:
            raise HubRefused(response.status_code, _error_text(response))
        try:
            body = response.json()
        except ValueError as exc:
            raise HubUnavailable("the hub's tool answer wasn't JSON") from exc
        return body if isinstance(body, dict) else {"ok": False, "status": 502, "error": "Hearth's answer made no sense."}

    async def post_voices(self, summary: dict[str, Any]) -> bool:
        """Tell the hub who has taught Penelope their voice (counts only; voices.py `summary()`).

        Settings reads it from there. Returns False when it didn't arrive (an older deploy
        answers 404); it is posted again with the next change and every few minutes.
        """
        try:
            response = await self._request("POST", "/api/ember/bridge/voices", json=summary, timeout=10.0)
        except (HubUnavailable, HubRefused) as exc:
            self.log.warning("voices.post_failed", why=str(exc)[:120])
            return False
        if response.status_code not in (200, 204):
            self.log.warning("voices.post_failed", status=response.status_code)
            return False
        return True

    # ------------------------------------------------------------------ the wall's camera (faces.py)

    async def face_mode(self, have: str, wait: int = 25) -> dict[str, Any]:
        """Long-poll for what the camera should do: answers at once when Hearth's mode isn't
        `have` (a mode's `key`), otherwise when it changes or after `wait` seconds.
        `{wanted, mode: check|teach|watch, member, key, forget: [keys]}`.

        Raises HubRefused(404) on a hub without the camera (an older deploy).
        """
        response = await self._request(
            "GET", "/api/ember/bridge/faces", params={"wait": int(wait), "have": have}, timeout=wait + 15.0
        )
        if response.status_code != 200:
            raise HubRefused(response.status_code, _error_text(response))
        try:
            body = response.json()
        except ValueError as exc:
            raise HubUnavailable("the hub's answer wasn't JSON") from exc
        if not isinstance(body, dict):
            raise HubUnavailable("the hub's answer wasn't an object")
        return body

    async def post_face_reading(self, reading: dict[str, Any]) -> dict[str, Any]:
        """Report one look (a check's or a teaching's). Returns Hearth's answer: `{wanted, mode,
        member, key}`, with `ended` (stopped, time_up, not_started) once a check is over."""
        response = await self._request("POST", "/api/ember/bridge/faces", json=reading, timeout=10.0)
        if response.status_code != 200:
            raise HubRefused(response.status_code, _error_text(response))
        try:
            body = response.json()
        except ValueError:
            return {"wanted": False, "ended": "over"}
        return body if isinstance(body, dict) else {"wanted": False, "ended": "over"}

    async def post_face_presence(self, member: str | None, several: bool) -> int | None:
        """Tell Hearth who is in front of the wall now (a member's key, several people, or
        nobody). Hearth passes it to the wall screens.

        Returns how many wall screens were told (Hearth's `told`): 0 means none was listening
        just then, so the caller says it again. None when Hearth didn't say."""
        response = await self._request(
            "POST", "/api/ember/bridge/faces/presence", json={"member": member, "several": several}, timeout=10.0
        )
        if response.status_code not in (200, 204):
            raise HubRefused(response.status_code, _error_text(response))
        if response.status_code == 204:
            return None
        try:
            body = response.json()
        except ValueError:
            return None
        told = body.get("told") if isinstance(body, dict) else None
        return told if isinstance(told, int) and not isinstance(told, bool) else None

    async def post_face_book(self, summary: dict[str, Any]) -> None:
        """Tell Hearth who has taught the wall their face (counts only; FaceBook.summary)."""
        response = await self._request("POST", "/api/ember/bridge/faces/book", json=summary, timeout=10.0)
        if response.status_code not in (200, 204):
            raise HubRefused(response.status_code, _error_text(response))

    # ------------------------------------------------------------------ the room's volume (volume.py)

    async def volume_wanted(self, known: int, period: str, alarm: int = 0, wait: int = 25) -> dict[str, Any]:
        """Long-poll: Hearth's volume settings, the schedule's part of the day, a level asked
        for in Settings and the level a ringing timer wants (`alarm`, 0 for none), as soon as
        any differs from `known` / `period` / `alarm`, else after `wait` s.

        Raises HubRefused(404) on a hub without the volume settings (an older deploy).
        """
        response = await self._request(
            "GET", "/api/ember/bridge/volume", params={"known": str(known), "period": period, "alarm": str(int(alarm)), "wait": str(int(wait))}, timeout=wait + 15.0
        )
        if response.status_code != 200:
            raise HubRefused(response.status_code, _error_text(response))
        try:
            body = response.json()
        except ValueError as exc:
            raise HubUnavailable("the hub's answer wasn't JSON") from exc
        if not isinstance(body, dict):
            raise HubUnavailable("the hub's answer wasn't an object")
        return body

    async def post_volume(self, master: int, hardware: int, done: str | None = None) -> None:
        """Tell Hearth the levels after a change (`done`: the Settings request it carried out)."""
        body: dict[str, Any] = {"master": master, "hardware": hardware}
        if done:
            body["done"] = done
        response = await self._request("POST", "/api/ember/bridge/volume", json=body, timeout=10.0)
        if response.status_code != 200:
            raise HubRefused(response.status_code, _error_text(response))

    # ------------------------------------------------------------------ a puck speaking on a screen
    # docs/ember-satellite.md, "Speaking on a screen": the puck hears, a Hearth screen (the
    # wall) shows the turn and says the answer through its own speaker.

    async def relay_event(self, device: str, event: str, sound: bool = False, one_volume: bool = False) -> int:
        """Tell the screens of kind `device` that a puck heard the name ("wake") or that
        nothing more is coming ("idle"). `sound`: the screen plays its "heard you" sound (a
        wake by name; not the listening after an answer). `one_volume`: the screen's own
        volume is the room's one knob (`wall.py`), so its music player keeps to its usual
        level. Returns how many screens heard it (0: none open)."""
        body: dict[str, Any] = {"event": event}
        if sound:
            body["sound"] = True
        if one_volume:
            body["one_volume"] = True
        response = await self._request("POST", f"/api/ember/bridge/relay?device={device}", json=body, timeout=5.0)
        if response.status_code == 404:
            return 0  # an older Hearth without the relay
        if response.status_code != 200:
            raise HubRefused(response.status_code, _error_text(response))
        try:
            body = response.json()
        except ValueError:
            return 0
        screens = body.get("screens") if isinstance(body, dict) else None
        return screens if isinstance(screens, int) else 0

    async def relay_turn(
        self, device: str, recording_id: str, conversation: str | None, speaker: str | None, heard: str = ""
    ) -> dict[str, Any] | None:
        """Hand what a puck heard to a screen of kind `device`, as a turn it follows.

        Only `recording_id` goes to Hearth (`turn.RecordingShelf`): the recording stays on this
        machine and the turn picks it up again when it comes back (2026-12-14; until then the
        WAV itself was posted). Returns `{id, conversation, screens}`, or None when no such
        screen is open (409) or this Hearth has no relay (404): the puck then answers by
        itself. A Hearth from before the change refuses the body (400, HubRefused): the puck
        answers by itself too, and nothing is sent again as audio. The turn itself comes back
        to the bridge through `next_turn`, like a screen's. `heard` says how a puck whose
        microphone the bridge hears came by it: "named" (the recording opens with her name)
        or "open" (said in the listening after an answer); it comes back on the turn.
        """
        body: dict[str, str] = {"recording": recording_id}
        if conversation:
            body["conversation"] = conversation
        if speaker:
            body["speaker"] = speaker
        if heard:
            body["heard"] = heard
        response = await self._request(
            "POST", "/api/ember/bridge/relay", params={"device": device}, json=body, timeout=10.0,
        )  # fmt: skip
        if response.status_code in (404, 409):
            return None
        if response.status_code != 201:
            raise HubRefused(response.status_code, _error_text(response))
        try:
            body = response.json()
        except ValueError as exc:
            raise HubUnavailable("the hub's answer wasn't JSON") from exc
        return body if isinstance(body, dict) and isinstance(body.get("id"), str) else None

    async def relay_played(self, turn_id: str, wait: int = 60) -> dict[str, Any]:
        """Wait up to `wait` seconds for the screen to finish saying a relayed turn.

        `{played: true, expects_reply}` once it has; `{played: false, ended: true}` when the
        turn ended with nothing to play; `{played: false, ended: false}` when the wait ran out.
        """
        response = await self._request("GET", f"/api/ember/bridge/relay/{turn_id}?wait={int(wait)}", timeout=wait + 15.0)
        if response.status_code == 404:
            return {"played": False, "ended": True}
        if response.status_code != 200:
            raise HubRefused(response.status_code, _error_text(response))
        try:
            body = response.json()
        except ValueError as exc:
            raise HubUnavailable("the hub's answer wasn't JSON") from exc
        return body if isinstance(body, dict) else {"played": False, "ended": False}

    async def relay_stop(self, turn_id: str) -> None:
        """The person stopped it at the puck: the screen stops too."""
        await self._request("DELETE", f"/api/ember/bridge/relay/{turn_id}", timeout=5.0)

    # ------------------------------------------------------------------ what the bridge changed itself

    async def light_modes(self) -> dict[str, Any] | None:
        """What each of the wall's light modes does, as the family set it on the Lights page
        (`ModeSetup` in src/lib/govee/types.ts, by mode). None from a Hearth that has no such
        read. Someone is waiting for the lights, so it gives up after three seconds."""
        response = await self._request("GET", "/api/ember/bridge/lights", timeout=3.0)
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise HubRefused(response.status_code, _error_text(response))
        try:
            body = response.json()
        except ValueError as exc:
            raise HubUnavailable("the hub's light modes weren't JSON") from exc
        modes = body.get("modes") if isinstance(body, dict) else None
        return modes if isinstance(modes, dict) else None

    async def note_changed(self, areas: list[str]) -> None:
        """Tell Hearth the bridge changed something without one of Hearth's tools: the lights,
        which it works through Govee itself. Hearth then reads them again and its screens catch
        up (the bar's switch went on saying "All off" after "Penelope, lights off"). A Hearth
        from before this route answers 404, which is fine: nothing depends on it."""
        response = await self._request("POST", "/api/ember/bridge/changed", json={"areas": areas}, timeout=5.0)
        if response.status_code not in (204, 404):
            raise HubRefused(response.status_code, _error_text(response))
