"""The request box: Penelope's tool that writes a request down (ember_bridge/requests.py),
and the home server's side that works through them (request-box/box.py). No session is
started and no email leaves the machine: Mission Control and SMTP are faked."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from ember_bridge.config import Config, ConfigError, load_config
from ember_bridge.govee import GoveeClient
from ember_bridge.log import EmberLogger
from ember_bridge.mcp_server import McpSession
from ember_bridge.prompt import SYSTEM_PROMPT
from ember_bridge.requests import MAX_DETAILS, MAX_WAITING, REQUEST_TOOLS, RequestBox
from ember_bridge.tools import LIGHT_TOOLS, TV_TOOLS, ToolRegistry, TurnContext

LOG = EmberLogger("ember-test", "error")
BOX_FILE = Path(__file__).resolve().parents[1] / "request-box" / "box.py"


class NoHub:
    async def list_tools(self) -> list[dict[str, Any]]:
        return [{"name": "send_request", "description": "a hub tool with the same name"}, {"name": "get_calendar", "description": "x"}]


def registry_with(folder: str) -> ToolRegistry:
    return ToolRegistry(NoHub(), GoveeClient("", LOG), LOG, RequestBox(folder, LOG))  # type: ignore[arg-type]


def call(registry: ToolRegistry, arguments: dict[str, Any], turn: dict[str, Any] | None = None, device: str | None = None) -> Any:
    context = TurnContext(turn_id="t_1" if device is None else None, device=device, turn=turn)
    session = McpSession(key="k", secret="s", url="http://x", turn=context)
    return asyncio.run(registry.call(session, "send_request", arguments))


ASK = {"kind": "problem", "summary": "The shopping list shows milk twice", "details": "I added milk once and it is there two times on the wall."}


# ---------------------------------------------------------------------------- Penelope's tool


def test_the_tool_is_only_offered_when_the_box_is_set_up(tmp_path: Path) -> None:
    without = ToolRegistry(NoHub(), GoveeClient("", LOG), LOG)  # type: ignore[arg-type]
    assert [tool["name"] for tool in without.descriptors()] == [tool["name"] for tool in (*LIGHT_TOOLS, *TV_TOOLS)]
    assert Config().requests_dir == ""
    with_box = registry_with(str(tmp_path))
    assert [tool["name"] for tool in with_box.descriptors()][-1] == "send_request"
    assert with_box.version() != without.version(), "a running Claude process is replaced when the list changes"
    # Asked for without a box (an old process): refused in words, nothing written.
    refused = call(without, ASK)
    assert refused.is_error and "NOT passed on" in refused.text


def test_a_hub_tool_cannot_take_the_tools_name(tmp_path: Path) -> None:
    registry = registry_with(str(tmp_path))
    asyncio.run(registry.refresh())
    names = [tool["name"] for tool in registry.descriptors()]
    assert names.count("send_request") == 1 and "get_calendar" in names
    assert next(t for t in registry.descriptors() if t["name"] == "send_request")["description"] == REQUEST_TOOLS[0]["description"]


def test_a_request_is_written_down_with_who_asked_and_where(tmp_path: Path) -> None:
    registry = registry_with(str(tmp_path / "inbox"))
    turn = {"speaker": {"key": "lincoln", "name": "Lincoln", "role": "kid", "by_voice": True}, "device": "wall"}
    result = call(registry, ASK, turn)
    assert not result.is_error and "Passed on" in result.text
    (file,) = (tmp_path / "inbox").iterdir()
    saved = json.loads(file.read_text())
    assert file.name == saved["id"] + ".json" and saved["id"].startswith("r20")
    assert (saved["kind"], saved["summary"], saved["details"]) == (ASK["kind"], ASK["summary"], ASK["details"])
    assert saved["from"] == {"name": "Lincoln", "role": "kid", "by_voice": True} and saved["where"] == "wall"
    # From a puck, with nobody named: the room, and no asker.
    call(registry, {**ASK, "kind": "idea"}, {"speaker": None, "device": "living room"}, device="living room")
    newest = max((tmp_path / "inbox").iterdir(), key=lambda p: p.stat().st_mtime_ns)
    saved = json.loads(newest.read_text())
    assert saved["from"] is None and saved["where"] == "living room" and saved["kind"] == "idea"
    assert not any(p.name.startswith(".") for p in (tmp_path / "inbox").iterdir()), "no half-written file is left"


def test_a_request_that_says_too_little_is_refused(tmp_path: Path) -> None:
    registry = registry_with(str(tmp_path))
    for bad in ({**ASK, "kind": "bug"}, {**ASK, "summary": " "}, {**ASK, "details": ""}, {"kind": "idea"}):
        assert call(registry, bad).is_error
    assert list(tmp_path.iterdir()) == []
    long = call(registry, {**ASK, "details": "word " * 3000})
    assert not long.is_error
    (file,) = tmp_path.iterdir()
    assert len(json.loads(file.read_text())["details"]) == MAX_DETAILS


def test_only_so_many_requests_may_wait(tmp_path: Path) -> None:
    registry = registry_with(str(tmp_path))
    for _ in range(MAX_WAITING):
        assert not call(registry, ASK).is_error
    full = call(registry, ASK)
    assert full.is_error and "NOT added" in full.text
    assert len(list(tmp_path.iterdir())) == MAX_WAITING


def test_the_setting_is_read_and_penelope_is_told_about_the_tool(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"requests_dir": "~/somewhere/inbox"}))
    assert load_config(path).requests_dir == "~/somewhere/inbox"
    path.write_text(json.dumps({"requests_dir": 5}))
    with pytest.raises(ConfigError):
        load_config(path)
    assert "send_request" in SYSTEM_PROMPT


# ---------------------------------------------------------------------------- the home server's side


@pytest.fixture
def box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """request-box/box.py, pointed at a scratch folder, with no way to reach anything real."""
    monkeypatch.setenv("PENELOPE_REQUESTS_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("PENELOPE_REQUESTS_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.delenv("PENELOPE_REQUESTS_DRY", raising=False)
    spec = importlib.util.spec_from_file_location("request_box_under_test", BOX_FILE)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    password = tmp_path / "password"
    password.write_text("abcd efgh ijkl mnop\n")
    (tmp_path / "config.json").write_text(json.dumps({"from": "home@example.com", "to": ["one@example.com", "two@example.com"], "password_file": str(password)}))
    sent: list[Any] = []

    class FakeSmtp:
        def __init__(self, host: str, port: int, timeout: float = 0) -> None:
            self.where = (host, port)

        def __enter__(self) -> "FakeSmtp":
            return self

        def __exit__(self, *_: Any) -> None:
            return None

        def login(self, user: str, password: str) -> None:
            self.user, self.password = user, password

        def send_message(self, message: Any) -> None:
            sent.append((self.user, self.password, message))

    monkeypatch.setattr(module.smtplib, "SMTP_SSL", FakeSmtp)
    monkeypatch.setattr(module, "alert", lambda *a, **k: None)
    monkeypatch.setattr(module, "wait_for_other_automation", lambda: None)
    monkeypatch.setattr(module, "close_old_sessions", lambda: None)
    module.sent = sent
    yield module
    sys.modules.pop(spec.name, None)


def put(box: Any, tmp_path: Path, **over: Any) -> str:
    """A request in the inbox, written by the bridge's own code."""
    writer = RequestBox(str(box.INBOX), LOG)
    turn = {"speaker": over.pop("speaker", {"name": "Maryann", "role": "adult", "by_voice": True}), "device": "wall"}
    assert not writer.add({**ASK, **over}, turn, None).is_error
    return max(box.INBOX.iterdir(), key=lambda p: p.stat().st_mtime_ns).stem


def run(box: Any, *argv: str) -> int:
    return box.main(list(argv))


def test_the_job_reads_the_request_as_plain_text(box: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    job = put(box, tmp_path)
    assert box.take(box.waiting()[0]) == job
    assert run(box, "show", job) == 0
    shown = capsys.readouterr().out
    assert "Asked by: Maryann (an adult, recognised by voice)" in shown
    assert "Kind: A problem" in shown and ASK["summary"] in shown and ASK["details"] in shown
    assert box.waiting() == [] and (box.JOBS / job / "request.json").exists()
    with pytest.raises(SystemExit):
        run(box, "show", "../../etc/passwd")


def test_a_file_that_is_not_a_request_is_set_aside(box: Any, tmp_path: Path) -> None:
    box.INBOX.mkdir(parents=True)
    (box.INBOX / "r20261212-090000-abcd.json").write_text("{not json")
    (box.INBOX / "notes.json").write_text(json.dumps({"id": "r20261212-090001-abcd", "kind": "problem", "summary": "s", "details": "d"}))
    for path in box.waiting():
        assert box.take(path) is None
    assert box.waiting() == [] and len(list(box.BAD.iterdir())) == 2 and not box.JOBS.exists()


def test_the_email_goes_to_both_parents_once_in_plain_words(box: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    job = put(box, tmp_path)
    box.take(box.waiting()[0])
    body = tmp_path / "draft.txt"
    body.write_text(
        "Hi,\n\nMaryann told Penelope on Saturday that milk showed up twice on the shopping list.\n\n"
        "That is fixed now: adding something that is already on the list no longer adds it again.\n\nPenelope\n"
    )
    assert run(box, "email", job, "--subject", "Penelope: milk twice on the shopping list (done)", "--body-file", str(body)) == 0
    ((user, password, message),) = box.sent
    assert (user, password) == ("home@example.com", "abcdefghijklmnop")
    assert message["To"] == "one@example.com, two@example.com" and message["From"] == "Penelope <home@example.com>"
    assert message["Subject"] == "Penelope: milk twice on the shopping list (done)"
    assert message.get_content_type() == "text/plain" and "no longer adds it again" in message.get_content()
    # One email per request.
    assert run(box, "email", job, "--subject", "again", "--body-file", str(body)) == 1
    assert len(box.sent) == 1 and "already sent" in capsys.readouterr().err


@pytest.mark.parametrize(
    "text",
    [
        "Hi,\n\nThe fix is in commit a1b2c3d and was deployed to production after the tests passed.\n\nPenelope",
        "Hi,\n\nI changed the file /mnt/d/Dev/hearth/src/lib/shopping.ts so the list no longer repeats things.\n\nPenelope",
        "Hi,\n\nThe shopping list API now ignores an item that is already there, so milk shows once.\n\nPenelope",
        "Hi,\n\nThat is fixed. By the way, The Long Way Home is coming along nicely too, more on that soon.\n\nPenelope",
    ],
)
def test_an_email_that_is_too_technical_or_tells_a_secret_is_not_sent(box: Any, tmp_path: Path, text: str, capsys: pytest.CaptureFixture[str]) -> None:
    job = put(box, tmp_path)
    box.take(box.waiting()[0])
    body = tmp_path / "draft.txt"
    body.write_text(text)
    assert run(box, "email", job, "--subject", "Penelope: the shopping list (done)", "--body-file", str(body)) == 1
    assert box.sent == [] and "Rewrite it" in capsys.readouterr().err
    assert not (box.JOBS / job / "sent.json").exists(), "it can be sent again once rewritten"


def test_plain_family_words_are_not_mistaken_for_jargon(box: Any) -> None:
    fine = (
        "Hi,\n\nLincoln asked Penelope on Saturday, December 12 at 4:05 PM to show the weather for the whole week.\n\n"
        "The wall screen now shows seven days. Tap the weather to see it. The phones show it too. "
        "I could not check the wall itself, so have a look next time you pass it.\n\nPenelope"
    )
    assert box.too_technical(fine) == []
    assert "api" in box.too_technical("the API") and box.too_technical("a capital idea, rapid and happy") == []


def test_a_whole_run_ships_and_reports(box: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first, second = put(box, tmp_path), put(box, tmp_path, kind="idea", summary="Show the week's weather on the wall")
    ran: list[str] = []

    def fake_job(job: str, status: dict[str, Any]) -> None:
        """What a session does: reads its instructions, sends the email, writes the result."""
        ran.append(job)
        prompt = box.render_prompt(job).read_text()
        assert job in prompt and "{{" not in prompt and str(box.JOBS / job) in prompt
        if job == first:
            draft = box.JOBS / job / "email-draft.txt"
            draft.write_text("Hi,\n\nMaryann said milk showed twice on the shopping list. That is fixed now.\n\nPenelope\n")
            assert run(box, "email", job, "--subject", "Penelope: milk twice (done)", "--body-file", str(draft)) == 0
            (box.JOBS / job / "result.json").write_text(json.dumps({"outcome": "shipped", "summary": "Fixed the doubled milk."}))
        # The second job dies without a word.

    monkeypatch.setattr(box, "run_job", fake_job)
    assert run(box, "run") == 0
    assert ran == [first, second] and box.waiting() == [], "oldest first"
    done, lost = (json.loads((box.JOBS / job / "status.json").read_text()) for job in (first, second))
    assert (done["outcome"], done["emailed"]) == ("shipped", True)
    # A job that ended without a result still tells the family what was asked, and waits for Mitchell.
    assert (lost["outcome"], lost["emailed"]) == ("needs_mitchell", True)
    assert len(box.sent) == 2
    fallback = box.sent[1][2]
    assert "waiting for Mitchell" in fallback["Subject"] and "Show the week's weather on the wall" in fallback.get_content()
    assert "Nothing was changed" in fallback.get_content() and box.too_technical(fallback.get_content()) == []


def test_chatter_passed_on_by_mistake_gets_no_email(box: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    job = put(box, tmp_path)
    monkeypatch.setattr(box, "run_job", lambda job, status: (box.JOBS / job / "result.json").write_text(json.dumps({"outcome": "not_a_request", "summary": "Not a request."})))
    assert run(box, "run") == 0
    status = json.loads((box.JOBS / job / "status.json").read_text())
    assert (status["outcome"], status["emailed"]) == ("not_a_request", False) and box.sent == []


def test_the_mail_check_signs_in_and_only_mails_the_sender_when_asked(box: Any, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(box, "check") == 0 and box.sent == []
    assert "2 address(es)" in capsys.readouterr().out
    assert run(box, "check", "--send") == 0
    (user, password, message), = box.sent
    assert (user, password) == ("home@example.com", "abcdefghijklmnop")
    assert message["To"] == "home@example.com", "a test never goes to the family's list"


def test_a_leftover_file_cannot_keep_the_box_starting(box: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    box.INBOX.mkdir(parents=True, exist_ok=True)
    old, new = box.INBOX / ".left-by-a-crash.tmp", box.INBOX / ".being-written.tmp"
    old.write_text("{")
    os.utime(old, (time.time() - 120, time.time() - 120))
    new.write_text("{")
    naps: list[float] = []

    def nap(seconds: float) -> None:
        naps.append(seconds)
        new.unlink(missing_ok=True)  # the bridge finished writing: the file was renamed away

    monkeypatch.setattr(box.time, "sleep", nap)
    assert run(box, "run") == 0
    assert list(box.INBOX.iterdir()) == [], "nothing is left for the watching unit to start a run for"
    assert [p.name.split("-", 2)[-1] for p in box.BAD.iterdir()] == ["left-by-a-crash.tmp"] and naps


def test_paused_requests_wait_and_a_dry_run_sends_nothing(box: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    job = put(box, tmp_path)
    monkeypatch.setattr(box, "run_job", lambda job, status: pytest.fail("a paused box must not start a job"))
    assert run(box, "pause") == 0
    # Held beside the inbox, which is left empty: the unit that watches the inbox starts a
    # run whenever something is in it, and would start one over and over.
    assert list(box.INBOX.iterdir()) == [] and [p.stem for p in box.HELD.iterdir()] == [job]
    late = put(box, tmp_path, summary="The clock on the wall is an hour behind")
    assert run(box, "run") == 0
    assert list(box.INBOX.iterdir()) == [] and sorted(p.stem for p in box.HELD.iterdir()) == sorted([job, late])
    # Held requests still count toward how many may wait.
    assert RequestBox(str(box.INBOX), LOG).waiting() == 2
    assert run(box, "resume") == 0
    assert sorted(p.stem for p in box.waiting()) == sorted([job, late]) and list(box.HELD.iterdir()) == []
    (box.INBOX / f"{late}.json").unlink()
    monkeypatch.setattr(box, "DRY", True)
    monkeypatch.setattr(box, "run_job", lambda job, status: None)
    assert run(box, "run") == 0
    assert box.sent == [] and (box.JOBS / job / "email.txt").exists()
    monkeypatch.setenv("PENELOPE_REQUESTS_DRY", "1")
    prompt = box.render_prompt(job).read_text()
    assert "DRY RUN" in prompt and f"env PENELOPE_REQUESTS_DATA={box.DATA}" in prompt and "PENELOPE_REQUESTS_DRY=1" in prompt
    assert json.loads((box.JOBS / job / "sent.json").read_text())["dry"] is True
