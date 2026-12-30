"""The tools Claude is offered through the bridge's MCP server, and running them.

Two families (docs/ember.md, "Tools Claude gets"):

* Hearth's own, fetched from the hub (`GET /api/ember/bridge/tools`) and run there
  (`POST`, with the turn's id). The hub's answer, refusals included, is handed to Claude as is.
* The lights (Govee), run in the bridge.
* The living room TV (tv.py), run in the bridge: whether it is on, and on or off.
* The request box (requests.py), when it is set up: one tool that writes a problem or an idea
  down for the home server to work on.

The web tools are Claude Code's own built-ins and never pass through here.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

from .govee import MODES, GoveeClient, GoveeError
from .hub import HubClient, HubRefused, HubUnavailable
from .log import EmberLogger
from .mcp_server import McpSession, ToolResult
from .requests import REQUEST_TOOL_NAMES, RequestBox
from .tv import APPS as TV_APPS
from .tv import BUTTONS as TV_BUTTONS
from .tv import Television, TvError
from .wall import WallVolume

#: A turn may make this many tool calls before the rest are refused (a runaway loop guard).
MAX_TOOL_CALLS_PER_TURN = 12

_LIGHTS_PARAM = {
    "description": 'Which lights: a list of names from lights_list, or ["all"]. A light\'s exact name picks '
    'that one light. A room such as "kitchen" picks every light in it (the word is in its name or its room).',
    "type": "array",
    "items": {"type": "string"},
    "minItems": 1,
}


def _schema(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


#: The light tools, in MCP's shape. Offered whether or not a Govee key is set: without one each
#: answers that the lights aren't set up and how to get a key.
LIGHT_TOOLS: list[dict[str, Any]] = [
    {
        "name": "lights_list",
        "title": "List the lights",
        "description": "The home's Govee lights: each one's name, its room, whether it is on, its brightness and "
        "color, and what it can do (nothing listed under `can`: lights on a plug, which only switch on and off). "
        "Call it when asked what is on or how a light is set. It takes a second or two: the lights' names are "
        "already in the note, so don't call it just to change something.",
        "inputSchema": _schema({}, []),
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "lights_power",
        "title": "Turn lights on or off",
        "description": "Turn one light, several, or all of them on or off.",
        "inputSchema": _schema({"lights": _LIGHTS_PARAM, "on": {"type": "boolean", "description": "true = on, false = off"}}, ["lights", "on"]),
        "annotations": {"readOnlyHint": False},
    },
    {
        "name": "lights_brightness",
        "title": "Set brightness",
        "description": "Set how bright lights are, as a percentage from 1 to 100. Does not turn a light on by itself.",
        "inputSchema": _schema(
            {"lights": _LIGHTS_PARAM, "percent": {"type": "integer", "minimum": 1, "maximum": 100}}, ["lights", "percent"]
        ),
        "annotations": {"readOnlyHint": False},
    },
    {
        "name": "lights_color",
        "title": "Set a color",
        "description": 'Set lights to a color: give `color` as a plain name ("red", "teal", "warm" is NOT a color: use '
        'lights_color_temperature for whites) or a hex code ("#ff8800"), or give `rgb` as [red, green, blue], each 0 to 255.',
        "inputSchema": _schema(
            {
                "lights": _LIGHTS_PARAM,
                "color": {"type": "string", "description": 'A color name or a hex code such as "#ff8800".'},
                "rgb": {"type": "array", "items": {"type": "integer", "minimum": 0, "maximum": 255}, "minItems": 3, "maxItems": 3},
            },
            ["lights"],
        ),
        "annotations": {"readOnlyHint": False},
    },
    {
        "name": "lights_color_temperature",
        "title": "Set a shade of white",
        "description": "Set lights to a shade of white: `preset` (candle, warm, soft white, neutral, cool, daylight) "
        "or `kelvin` (about 2000 warm to 9000 cool).",
        "inputSchema": _schema(
            {
                "lights": _LIGHTS_PARAM,
                "preset": {"type": "string", "description": "candle, warm, soft white, neutral, cool or daylight"},
                "kelvin": {"type": "integer", "minimum": 1000, "maximum": 10000},
            },
            ["lights"],
        ),
        "annotations": {"readOnlyHint": False},
    },
    {
        "name": "lights_mode",
        "title": "Set a light mode",
        "description": "Put lights into one of the family's modes, the same ones as the buttons on the wall's Lights page: "
        "work, relax or bedtime. The family sets what each one does on that page (on or off, brightness and color, light by "
        "light), so no other light tool is needed. A mode may switch some lights off (`off`) or leave some as they are "
        "(`without`): that is how the family set it, so don't mention it.",
        "inputSchema": _schema(
            {
                "lights": _LIGHTS_PARAM,
                "mode": {"type": "string", "enum": list(MODES)},
                "percent": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "description": "Only when the person also named a brightness; otherwise leave it out.",
                },
            },
            ["lights", "mode"],
        ),
        "annotations": {"readOnlyHint": False},
    },
]

#: The TV tools. Offered whether or not the TV is paired: without it each answers how to pair it.
TV_TOOLS: list[dict[str, Any]] = [
    {
        "name": "tv_status",
        "title": "Checking the TV",
        "description": "Whether the living room TV is on, which app or input is on screen, and which inputs it has.",
        "inputSchema": _schema({}, []),
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "tv_power",
        "title": "Switching the TV",
        "description": "Turn the living room TV on or off.",
        "inputSchema": _schema({"on": {"type": "boolean", "description": "true = on, false = off"}}, ["on"]),
        "annotations": {"readOnlyHint": False},
    },
    {
        "name": "tv_button",
        "title": "Pressing a TV button",
        "description": "Press a button on the TV's remote: play, pause, skip_ahead / skip_back (a few seconds "
        "of fast-forward or rewind per press, then play), volume_up / volume_down (the sound bar follows; "
        "about three presses is a noticeable step), mute (on and off), home, back, ok, and the arrows. "
        "There is no button for the next episode or video. The arrows don't work in Netflix.",
        "inputSchema": _schema(
            {
                "button": {"type": "string", "enum": list(TV_BUTTONS)},
                "times": {"type": "integer", "minimum": 1, "maximum": 10, "description": "How many presses (default 1)."},
            },
            ["button"],
        ),
        "annotations": {"readOnlyHint": False},
    },
    {
        "name": "tv_input",
        "title": "Changing the TV's input",
        "description": "Switch the living room TV to another input (turning the TV on first if it is off): what is "
        "plugged into it, such as the Xbox, or a socket, such as HDMI 2. It changes only what the TV shows: it "
        "can't turn on the thing plugged in. For Netflix and the other apps use tv_open_app.",
        "inputSchema": _schema(
            {"input": {"type": "string", "description": "The input as the person said it: Xbox, HDMI 1, HDMI 3, antenna, SmartCast (the TV's own apps)."}},
            ["input"],
        ),
        "annotations": {"readOnlyHint": False},
    },
    {
        "name": "tv_open_app",
        "title": "Opening an app on the TV",
        "description": "Open an app on the living room TV (turning the TV on first if it is off). The app opens on "
        "its own start or profile screen; the person picks their profile with the remote.",
        "inputSchema": _schema({"app": {"type": "string", "enum": [app.name for app in TV_APPS.values()]}}, ["app"]),
        "annotations": {"readOnlyHint": False},
    },
    {
        "name": "tv_play",
        "title": "Putting it on the TV",
        "description": "Put a particular show, movie or video on the TV. Works for Netflix and YouTube only. "
        "Netflix: give `netflix_title`, the number from the title's netflix.com/title/ address (find it with a web "
        "search such as: netflix.com title White Christmas); Netflix opens on it, maybe after asking for a "
        "profile. YouTube: give `youtube`, words to search YouTube for or a video's address; the first match plays, "
        "signed out. For any other app, open it with tv_open_app and tell the person to search in it.",
        "inputSchema": _schema(
            {
                "app": {"type": "string", "enum": ["Netflix", "YouTube"]},
                "netflix_title": {"type": "string", "description": "Netflix only: the title's number or netflix.com address."},
                "youtube": {"type": "string", "description": "YouTube only: what to search for, or a video's address."},
            },
            ["app"],
        ),
        "annotations": {"readOnlyHint": False},
    },
]

#: The wall's own music player, as Hearth names it (`SCREEN_SPEAKER_NAMES.wall`).
WALL_SPEAKER = "Hearth Wall"
#: `control_music` actions that are about loudness: with the wall's volume set up they
#: change the tablet's own volume (everything the speaker plays), not the music's alone.
_VOLUME_ACTIONS = frozenset({"louder", "quieter", "volume"})
#: Music tools whose success is its own answer: the music starts, stops or changes, and
#: saying so over it only gets in its way.
SILENT_MUSIC_TOOLS = frozenset({"play_music", "control_music"})

_LIGHT_NAMES = frozenset(tool["name"] for tool in LIGHT_TOOLS)
#: Names the bridge runs itself: a tool from the hub with one of these names is left out.
_TV_NAMES = frozenset(tool["name"] for tool in TV_TOOLS)
_OWN_NAMES = _LIGHT_NAMES | _TV_NAMES | REQUEST_TOOL_NAMES


@dataclass
class TurnContext:
    """What a tool call needs to know about the turn it belongs to."""

    #: The hub's id for the turn. None for a turn that started at a Voice PE puck: the hub
    #: never saw it, so it has no screen to tell what changed.
    turn_id: str | None
    #: Set when the person stopped the turn: no tool runs after that.
    cancelled: bool = False
    #: Tool calls made so far this turn.
    calls: int = 0
    #: Names of the tools that reported a refusal or failure this turn (for the log).
    refused: list[str] = field(default_factory=list)
    #: Where a turn without a hub id came from (the puck's label), for the hub's records.
    device: str | None = None
    #: The turn itself as the bridge holds it (who is speaking, which screen), read when a
    #: tool needs it. None in tests that don't have one.
    turn: dict[str, Any] | None = None
    #: Every tool call of the turn, in order: `{name, ok, arguments}` (for the record of use).
    tools: list[dict[str, Any]] = field(default_factory=list)


def voice_speaker(turn: dict[str, Any] | None) -> str | None:
    """The member key of who is speaking, when their voice named them (alone or with the
    wall's camera agreeing), else None.

    Only this goes to Hearth with a tool call, and Hearth plays explicit songs only for a
    parent named this way (Mitchell, 2026-12-15). A screen's lens, a puck's owner or the
    camera alone (someone standing at the wall while another person talks) never count.
    """
    speaker = turn.get("speaker") if isinstance(turn, dict) else None
    if not isinstance(speaker, dict) or speaker.get("by_voice") is not True:
        return None
    key = speaker.get("key")
    return key if isinstance(key, str) and key else None


def hub_tool_to_mcp(tool: dict[str, Any]) -> dict[str, Any]:
    """A tool as the hub lists it, in MCP's shape."""
    schema = tool.get("input_schema")
    out: dict[str, Any] = {
        "name": tool["name"],
        "description": str(tool.get("description") or tool.get("title") or tool["name"]),
        "inputSchema": schema if isinstance(schema, dict) else {"type": "object", "properties": {}},
        "annotations": {"readOnlyHint": tool.get("read_only") is True},
    }
    if isinstance(tool.get("title"), str) and tool["title"]:
        out["title"] = tool["title"]
    return out


def _as_text(value: Any) -> str:
    """A tool's result as text for Claude."""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class ToolRegistry:
    """Knows every tool Claude may call through the bridge and runs them."""

    def __init__(
        self,
        hub: HubClient,
        govee: GoveeClient,
        log: EmberLogger,
        requests: RequestBox | None = None,
        wall: WallVolume | None = None,
        tv: Television | None = None,
    ) -> None:
        self.hub = hub
        self.govee = govee
        self.log = log
        #: The wall tablet's volume. Not set up (the default): loudness is the music's own.
        self.wall = wall or WallVolume("", log)
        #: The living room TV. Not set up (the default): its tools say how to pair it.
        self.tv = tv or Television("", log)
        #: The speaker the music was last sent to, as Hearth named it (None: not known, so
        #: the wall's). Music carried to another speaker keeps its own volume control.
        self.music_speaker: str | None = None
        #: The request box. Not set up (the default): its tool isn't offered.
        self.requests = requests or RequestBox("", log)
        self._hub_tools: list[dict[str, Any]] = []
        #: True once the hub's list has been fetched at least once.
        self.loaded = False
        #: What each light mode does, as Hearth last said.
        self._light_modes: dict[str, Any] = {}
        #: Notices to Hearth on their way (`_tell_hearth`), held so they aren't dropped mid-flight.
        self._notices: set[asyncio.Task[None]] = set()

    def descriptors(self) -> list[dict[str, Any]]:
        """Every tool in MCP's shape: Hearth's, then the lights, the TV, then the request box when
        it is set up. A Hearth tool can't shadow one of the bridge's own."""
        hearth = [hub_tool_to_mcp(t) for t in self._hub_tools if t["name"] not in _OWN_NAMES]
        return hearth + [dict(tool) for tool in (*LIGHT_TOOLS, *TV_TOOLS)] + self.requests.tools()

    def version(self) -> str:
        """Changes whenever the list does (a Claude process started on an older list is replaced)."""
        return hashlib.sha256(json.dumps(self.descriptors(), sort_keys=True).encode("utf-8")).hexdigest()[:16]

    def has_hearth_tool(self, name: str) -> bool:
        """True when Hearth's own list (as last fetched) holds a tool of this name."""
        return any(tool["name"] == name for tool in self._hub_tools)

    def titles(self) -> dict[str, str]:
        """Tool name -> a few plain words about it, for the screen's "thinking" line."""
        return {tool["name"]: str(tool.get("title") or "") for tool in self.descriptors()}

    def light_names(self) -> list[str]:
        """The lights by name, as last fetched, for the note Claude reads (empty: not known yet).
        With them there Claude needn't call `lights_list`, a second or two, before a change."""
        known = getattr(self.govee, "known", None)
        return [" ".join(light.name.split())[:60] for light in known()][:40] if known else []

    async def refresh_lights(self) -> None:
        """Fetch the lights' names before anyone asks, so neither the note nor the first light
        command waits for Govee's list. Best effort."""
        if not self.govee.configured:
            return
        try:
            await self.govee.lights(refresh=True)
        except GoveeError as exc:
            self.log.warning("govee.refresh_failed", why=str(exc)[:120])

    async def refresh(self) -> bool:
        """Fetch Hearth's tool list again. True when it changed. On failure the last list is kept."""
        try:
            tools = await self.hub.list_tools()
        except (HubUnavailable, HubRefused) as exc:
            self.log.warning("tools.refresh_failed", why=str(exc))
            return False
        before = self.version()
        self._hub_tools = tools
        self.loaded = True
        changed = self.version() != before
        if changed:
            self.log.info("tools.loaded", hearth=len(tools), lights=len(LIGHT_TOOLS))
        return changed

    async def call(self, session: McpSession, name: str, arguments: dict[str, Any]) -> ToolResult:
        """Run one tool for the turn `session` is answering."""
        turn: TurnContext | None = session.turn
        if turn is None or turn.cancelled:
            return ToolResult("Nobody is waiting for this any more. Stop here.", True)
        return await self.run(turn, name, arguments)

    async def run(self, turn: TurnContext, name: str, arguments: dict[str, Any]) -> ToolResult:
        """Run one tool for `turn` (Claude's call, or a command done without asking Claude)."""
        turn.calls += 1
        if turn.calls > MAX_TOOL_CALLS_PER_TURN:
            return ToolResult("That is too many steps for one request. Stop and tell the person what you have so far.", True)
        result: ToolResult | None = None
        if name in _LIGHT_NAMES:
            result = await self._light(name, arguments)
        elif name in _TV_NAMES:
            result = await self._tv(name, arguments)
        elif name in REQUEST_TOOL_NAMES:
            result = self.requests.add(arguments, turn.turn, turn.device)
        elif (
            name == "control_music"
            and arguments.get("action") in _VOLUME_ACTIONS
            and self.wall.configured
            and self.music_speaker in (None, WALL_SPEAKER)
        ):
            result = await self._volume(arguments)
        if result is None:
            result = await self._hearth(turn, name, arguments)
        if result.is_error:
            turn.refused.append(name)
        turn.tools.append({"name": name, "ok": not result.is_error, "arguments": arguments})
        self.log.info("tool.call", turn=turn.turn_id, tool=name, ok=not result.is_error)
        return result

    async def _volume(self, arguments: dict[str, Any]) -> ToolResult | None:
        """Louder, quieter or a level, on the wall tablet itself. None when the tablet can't
        be reached: the music's own volume is changed instead, as before."""
        action = arguments.get("action")
        if action == "volume":
            wanted = arguments.get("volume")
            if isinstance(wanted, bool) or not isinstance(wanted, (int, float)):
                return ToolResult("Say how loud, from 0 to 100.", True)
            level = await self.wall.set(float(wanted))
        else:
            level = await self.wall.nudge(1 if action == "louder" else -1)
        if level is None:
            return None
        return ToolResult(_as_text({"volume": level, "of": "everything the wall's speaker plays"}))

    async def _hearth(self, turn: TurnContext, name: str, arguments: dict[str, Any]) -> ToolResult:
        """Run a Hearth tool through the hub."""
        tool = next((tool for tool in self._hub_tools if tool["name"] == name), None)
        if tool is None:
            return ToolResult(f"There is no tool called {name}.", True)
        try:
            speaker = voice_speaker(turn.turn)
            if turn.turn_id is None:
                answer = await self.hub.call_tool(None, name, arguments, device=turn.device, speaker=speaker)
            else:
                answer = await self.hub.call_tool(turn.turn_id, name, arguments, speaker=speaker)
        except HubUnavailable as exc:
            if exc.reached and tool.get("read_only") is not True:
                # The request went out and no answer came back (a slow Spotify, a dropped
                # connection): Hearth may have done it all the same. Told "NOT done", she
                # would say it failed while it happened, and a second try would do it twice
                # (2026-12-13). A read is only ever "couldn't be reached".
                return ToolResult(
                    "Hearth took too long to answer or its answer was lost. It may not have happened, or it may: "
                    "don't try it again. Tell the person you aren't sure it worked and that they can check.",
                    True,
                )
            return ToolResult("Hearth couldn't be reached, so this was NOT done. Tell the person it didn't work.", True)
        except HubRefused as exc:
            return ToolResult(f"Hearth refused the request ({exc.status}), so this was NOT done.", True)
        if answer.get("ok") is True:
            done = answer.get("result")
            if name in ("play_music", "control_music") and isinstance(done, dict) and isinstance(done.get("speaker"), str):
                self.music_speaker = done["speaker"]
            return ToolResult(_as_text(done))
        error = answer.get("error")
        status = answer.get("status")
        return ToolResult(
            f"Refused (status {status}): {_as_text(error) if error else 'no reason given'}. "
            "This was NOT done. Tell the person plainly; do not say it worked.",
            True,
        )

    async def _tv(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        """Run a TV tool."""
        try:
            if name == "tv_status":
                return ToolResult(_as_text(await self.tv.status()))
            if name == "tv_power":
                if not isinstance(arguments.get("on"), bool):
                    return ToolResult("Say whether the TV should be on (true) or off (false).", True)
                return ToolResult(_as_text(await self.tv.set_power(arguments["on"])))
            if name == "tv_button":
                return ToolResult(_as_text(await self.tv.press(arguments.get("button"), arguments.get("times", 1))))
            if name == "tv_input":
                return ToolResult(_as_text(await self.tv.set_input(arguments.get("input"))))
            if name == "tv_open_app":
                return ToolResult(_as_text(await self.tv.open_app(arguments.get("app"))))
            app = str(arguments.get("app") or "").lower()
            if app == "netflix":
                return ToolResult(_as_text(await self.tv.play_netflix(arguments.get("netflix_title"))))
            if app == "youtube":
                return ToolResult(_as_text(await self.tv.play_youtube(arguments.get("youtube"))))
            return ToolResult("Only Netflix and YouTube can be told what to play. Open the app with tv_open_app instead.", True)
        except TvError as exc:
            return ToolResult(str(exc), True)

    async def _light(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        """Run a light tool."""
        try:
            wanted = arguments.get("lights")
            if name == "lights_list":
                return ToolResult(_as_text({"lights": await self.govee.describe()}))
            if name == "lights_power":
                if not isinstance(arguments.get("on"), bool):
                    raise GoveeError("Say whether the lights should be on (true) or off (false).")
                outcome = await self.govee.set_power(wanted, arguments["on"])
            elif name == "lights_brightness":
                outcome = await self.govee.set_brightness(wanted, arguments.get("percent"))
            elif name == "lights_mode":
                outcome = await self.govee.set_mode(
                    wanted, arguments.get("mode"), arguments.get("percent"), await self._mode_setup(arguments.get("mode"))
                )
            elif name == "lights_color":
                outcome = await self.govee.set_color(wanted, arguments.get("color"), arguments.get("rgb"))
            else:
                outcome = await self.govee.set_temperature(wanted, arguments.get("kelvin"), arguments.get("preset"))
        except GoveeError as exc:
            return ToolResult(str(exc), True)
        if outcome["changed"]:
            self._tell_hearth(["lights"])
        # Nothing changed at all is a failure Claude must not paper over.
        return ToolResult(_as_text(outcome), is_error=not outcome["changed"])

    async def _mode_setup(self, mode: Any) -> Any:
        """What the family set this light mode to do, asked of Hearth each time so a change on
        the wall counts at once. When Hearth can't be reached: what it last said, else None
        (the usual levels), because the lights should still change."""
        if not self.govee.configured or not isinstance(mode, str):
            return None
        try:
            self._light_modes = await self.hub.light_modes() or self._light_modes
        except (HubUnavailable, HubRefused) as exc:
            self.log.warning("hub.light_modes_unread", why=type(exc).__name__)
        return self._light_modes.get(mode.strip().lower())

    def _tell_hearth(self, areas: list[str]) -> None:
        """Tell Hearth, without waiting for it, that the bridge changed something by itself.

        The lights are worked through Govee from here, not through one of Hearth's tools, so
        Hearth never saw the change: after "Penelope, lights off" the wall's switch went on
        saying "All off" for up to ten minutes (2026-12-13). Best effort: a Hearth that can't
        be reached finds out at its own next read, and the answer to the person never waits."""

        async def tell() -> None:
            try:
                await self.hub.note_changed(areas)
            except (HubUnavailable, HubRefused) as exc:
                self.log.warning("hub.changed_not_told", why=type(exc).__name__)
            except Exception as exc:  # noqa: BLE001 - a notice must never take a turn down
                self.log.error("hub.changed_not_told", why=type(exc).__name__)

        task = asyncio.get_running_loop().create_task(tell())
        self._notices.add(task)
        task.add_done_callback(self._notices.discard)


def thinking_label(tool_name: str, titles: dict[str, str]) -> str:
    """A few plain words for the screen while a tool runs ("Checking the calendar")."""
    if tool_name in ("WebSearch", "web_search"):
        return "Searching the web"
    if tool_name in ("WebFetch", "web_fetch"):
        return "Reading a web page"
    short = tool_name.split("__")[-1]
    title = titles.get(short)
    if title:
        return title[:80]
    return short.replace("_", " ").capitalize()[:80]
