#!/usr/bin/env python3
"""Penelope's request box, the home server's side (README.md beside this file).

Someone tells Penelope about a problem or an idea. The bridge writes it into the inbox folder
(ember_bridge/requests.py). This tool, started by systemd when that folder isn't empty, takes
the requests one at a time: each becomes a Claude Code session (PROMPT.md) that fixes or builds
it, ships it, and sends one plain-language email to the parents.

  box run                      work through every waiting request (what the service runs)
  box show <id>                the request as text (for the job)
  box email <id> --subject-file <file> --body-file <file>
                               send the one email about a request (for the job; --subject "..."
                               works too, but a subject made of the family's words is safer in
                               a file than inside a shell's double quotes)
  box status                   what has been handled, newest first
  box add --kind problem|idea --summary "..." --details "..." [--from NAME]
                               put a request in by hand, exactly as Penelope would
  box pause | resume           hold new jobs (a running one finishes)
  box check [--send]           can it sign in to the mail account? (--send: a test email to the sender only)

Standard library only. Settings (who gets the email, who sends it) are outside the repo in
~/.config/penelope-requests/config.json; nothing here holds an address or a password.
"""

from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import os
import re
import secrets
import smtplib
import subprocess
import sys
import time
import urllib.error
import urllib.request
from email.message import EmailMessage
from email.utils import formataddr
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG = Path(os.environ.get("PENELOPE_REQUESTS_CONFIG", Path.home() / ".config/penelope-requests/config.json"))
DATA = Path(os.environ.get("PENELOPE_REQUESTS_DATA", Path.home() / ".local/share/penelope-requests"))
INBOX = DATA / "inbox"
JOBS = DATA / "jobs"
BAD = DATA / "bad"
PAUSED = DATA / "paused"
#: Where requests sit while the box is paused. Not the inbox: the unit that watches the
#: inbox starts a run whenever it isn't empty, and would start one over and over.
HELD = DATA / "held"
LOCK = DATA / "lock"
#: Set (to anything) for a test run: the job changes nothing and no email leaves this machine.
DRY = bool(os.environ.get("PENELOPE_REQUESTS_DRY"))

MC = "http://127.0.0.1:8787"
MC_LOGIN = ["/mnt/d/Dev/mission-control/scripts/backend.sh", "test-login", "--minutes", "240"]
ALERT_KEY = Path.home() / ".local/share/mission-control/local-alert-token"
CLAUDE = Path.home() / ".local/bin/claude"
WORKDIR = "/mnt/d/Dev"
MODEL = "opus"
JOB_HOURS = 3
#: A file in the inbox that isn't a request is set aside once it is this old (younger, it
#: may be a request still being written).
STRAY_SECONDS = 30.0
KEEP_SESSION_HOURS = 12  # a finished job's session stays open this long, to read or follow up
#: The other automation that ships to the same apps (Maryann's emails). A job of its own is
#: waited for, so two sessions don't start in one checkout at the same moment.
OTHER_AUTOMATION = "household-requests.service"

JOB_ID = re.compile(r"r\d{8}-\d{6}-[0-9a-f]{4}")
OUTCOMES = ("shipped", "asked", "needs_mitchell", "not_a_request")
KINDS = {"problem": "A problem", "idea": "An idea"}

#: Words that don't belong in an email to the family. `box email` refuses a text holding one,
#: so the job rewrites it in plain language.
JARGON = (
    "commit", "branch", "repo", "repository", "deploy", "deployed", "deployment", "staging", "production",
    "railway", "github", "pull request", "merge", "merged", "api", "endpoint", "database", "backend",
    "frontend", "refactor", "regex", "json", "config", "stack trace", "exception", "null", "localhost",
    "typescript", "python", "javascript", "codebase", "source code", "unit test", "test suite", "ci",
    "systemd", "wsl", "mcp", "webhook", "schema", "migration", "cache", "cron",
)  # fmt: skip
#: Things that must never be in an email: paths, code fences, links to this machine.
FORBIDDEN = ("/mnt/", "d:\\", "c:\\", "```", "http://127.", "http://192.168.", "~/.")
#: Never mentioned to the family in these emails (a surprise in the making).
PRIVATE = ("long way home",)


def now() -> dt.datetime:
    return dt.datetime.now().astimezone()


def log(message: str) -> None:
    print(f"{now().isoformat(timespec='seconds')} {message}", flush=True)


def read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name("." + path.name + ".tmp")
    temp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    temp.replace(path)


def settings() -> dict:
    """Who gets the email and who sends it. Raises SystemExit with what is missing."""
    config = read_json(CONFIG)
    to = [a for a in config.get("to") or [] if isinstance(a, str) and "@" in a]
    sender = config.get("from")
    password_file = config.get("password_file")
    if not to or not isinstance(sender, str) or "@" not in sender or not isinstance(password_file, str):
        raise SystemExit(f"{CONFIG} needs `to` (a list of addresses), `from` and `password_file` (README.md).")
    return {"to": to, "from": sender, "name": str(config.get("from_name") or "Penelope"), "password_file": Path(password_file).expanduser()}


def job_dir(job: str) -> Path:
    if not JOB_ID.fullmatch(job):
        raise SystemExit(f"not a request id: {job!r}")
    return JOBS / job


def request_of(job: str) -> dict:
    request = read_json(job_dir(job) / "request.json")
    if not request:
        raise SystemExit(f"no such request: {job}")
    return request


# ---------------------------------------------------------------------------- the request as text

def asker(request: dict) -> str:
    """Who asked, in words: "Lincoln (a kid, recognised by voice)" or "someone at home"."""
    who = request.get("from")
    if not isinstance(who, dict) or not who.get("name"):
        return "someone at home (Penelope didn't know who was speaking)"
    notes = [{"kid": "a kid", "adult": "an adult"}.get(who.get("role"), "")]
    notes.append("recognised by voice" if who.get("by_voice") else "the name comes from the screen or the speaker's settings")
    return f"{who['name']} ({', '.join(n for n in notes if n)})"


def when(request: dict) -> str:
    try:
        at = dt.datetime.fromisoformat(str(request.get("at")))
    except ValueError:
        return "an unknown time"
    hour = at.hour % 12 or 12
    return f"{at:%A, %B} {at.day} at {hour}:{at:%M} {'AM' if at.hour < 12 else 'PM'}"


def request_text(request: dict) -> str:
    lines = [
        f"Request {request.get('id')}",
        f"Kind: {KINDS.get(request.get('kind'), 'A request')}",
        f"Asked by: {asker(request)}",
        f"When: {when(request)}",
        f"Where: {request.get('where') or 'not known'}",
        "",
        "In short (Penelope's own summary of what was said):",
        str(request.get("summary") or ""),
        "",
        "What the person said, as Penelope wrote it down:",
        str(request.get("details") or ""),
    ]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------- email

def too_technical(text: str) -> list[str]:
    """Words and marks in an email that the family shouldn't have to read."""
    low = text.lower()
    found = [mark for mark in FORBIDDEN + PRIVATE if mark in low]
    found += [word for word in JARGON if re.search(rf"(?<![a-z]){re.escape(word)}(?![a-z])", low)]
    if re.search(r"\b[0-9a-f]{7,40}\b", low) and re.search(r"\b(?=[0-9a-f]*[a-f])(?=[0-9a-f]*[0-9])[0-9a-f]{7,40}\b", low):
        found.append("something that looks like a code or an id")
    return found


def build_email(job: str, subject: str, body: str) -> EmailMessage:
    conf = settings()
    message = EmailMessage()
    message["From"] = formataddr((conf["name"], conf["from"]))
    message["To"] = ", ".join(conf["to"])
    message["Subject"] = " ".join(subject.split())[:150]
    message["X-Penelope-Request"] = job
    message.set_content(body.strip() + "\n")
    return message


def send(message: EmailMessage) -> None:
    conf = settings()
    password = conf["password_file"].read_text(encoding="utf-8").strip().replace(" ", "")
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=60) as smtp:
        smtp.login(conf["from"], password)
        smtp.send_message(message)


def deliver(job: str, subject: str, body: str, kind: str) -> None:
    """Send the email for a job and note that it went. In a dry run it is only written down."""
    folder = job_dir(job)
    message = build_email(job, subject, body)
    (folder / "email.txt").write_text(f"Subject: {message['Subject']}\nTo: {message['To']}\n\n{body.strip()}\n", encoding="utf-8")
    if not DRY:
        send(message)
    write_json(folder / "sent.json", {"at": now().isoformat(timespec="seconds"), "subject": message["Subject"], "kind": kind, "dry": DRY})


def cmd_email(args: argparse.Namespace) -> int:
    folder = job_dir(args.job)
    request_of(args.job)
    if (folder / "sent.json").exists():
        print("The email for this request was already sent. One email per request.", file=sys.stderr)
        return 1
    body = Path(args.body_file).read_text(encoding="utf-8").strip()
    subject = " ".join((Path(args.subject_file).read_text(encoding="utf-8") if args.subject_file else args.subject).split())
    if len(body) < 40 or not subject:
        print("The email needs a subject and a real body.", file=sys.stderr)
        return 1
    found = too_technical(subject + "\n" + body)
    if found:
        print(
            "Not sent: this is too technical for the family, or holds something that must not be in it: "
            + ", ".join(sorted(set(found)))
            + ". Rewrite it in everyday words (what was asked, what is different now, how to use it) and send again.",
            file=sys.stderr,
        )
        return 1
    deliver(args.job, subject, body, "job")
    print("dry run: written to email.txt, not sent" if DRY else "sent")
    return 0


def fallback_email(job: str, request: dict, why: str) -> None:
    """The email when a job ended without sending one: what was asked, and that it waits for Mitchell."""
    body = "\n".join([
        "Hi,",
        "",
        f"{asker(request).split(' (')[0].capitalize()} told Penelope about {KINDS.get(request.get('kind'), 'a request').lower()} on {when(request)}:",
        "",
        f"  {request.get('summary')}",
        "",
        "Here is what was said:",
        "",
        f"  {request.get('details')}",
        "",
        f"It was not finished automatically ({why}). Nothing was changed. Mitchell will look at it himself.",
        "",
        "Penelope",
    ])  # fmt: skip
    deliver(job, f"Penelope: {request.get('summary')} (waiting for Mitchell)", body, "fallback")


# ---------------------------------------------------------------------------- phone alert

def alert(title: str, body: str = "") -> None:
    """A phone alert to Mitchell through Mission Control (best effort)."""
    if DRY:
        return
    try:
        key = ALERT_KEY.read_text(encoding="utf-8").strip()
        request = urllib.request.Request(
            MC + "/api/local/alert", method="POST",
            data=json.dumps({"title": title[:120], "body": body[:240], "tag": "penelope-requests"}).encode(),
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        )  # fmt: skip
        urllib.request.urlopen(request, timeout=10).read()
    except Exception as exc:  # noqa: BLE001 - an alert must never stop the work
        log(f"alert failed: {type(exc).__name__}")


# ---------------------------------------------------------------------------- jobs as Mission Control sessions

class MissionControl:
    """Each job runs as an ordinary Claude Code session in Mission Control (HQ > Sessions), so
    Mitchell can watch it from his phone and step in. Signs in with a test-login token, which
    only a program on this machine can make."""

    def __init__(self) -> None:
        out = subprocess.run(MC_LOGIN, capture_output=True, text=True, timeout=120, check=True)
        self.token = out.stdout.strip().splitlines()[-1]

    def call(self, method: str, path: str, body: dict | None = None) -> dict:
        request = urllib.request.Request(
            MC + path, method=method, data=json.dumps(body).encode() if body is not None else None,
            headers={"Cookie": f"mc_session={self.token}", "Content-Type": "application/json", "Origin": MC},
        )  # fmt: skip
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read() or b"{}")

    def session(self, sid: str) -> dict:
        return self.call("GET", f"/api/sessions/{sid}")

    def terminate(self, sid: str) -> None:
        self.call("POST", f"/api/sessions/{sid}/terminate")


def render_prompt(job: str) -> Path:
    folder = job_dir(job)
    text = (HERE / "PROMPT.md").read_text(encoding="utf-8")
    # The job's session doesn't inherit this process's environment: a test run's folders and
    # its "send nothing" switch ride on the command itself.
    carried = [f"{key}={os.environ[key]}" for key in ("PENELOPE_REQUESTS_DATA", "PENELOPE_REQUESTS_CONFIG", "PENELOPE_REQUESTS_DRY") if os.environ.get(key)]
    tool = " ".join((["env", *carried] if carried else []) + [str(HERE / "box")])
    text = text.replace("{{JOB}}", job).replace("{{DIR}}", str(folder)).replace("{{BOX}}", tool)
    if DRY:
        text += (
            "\n\nDRY RUN (a test of this automation): do steps 1 to 3 and plan step 4 by reading code only. Change no "
            "file in any repo, make no branch, commit or push, restart nothing, and call nothing that writes to Hearth. "
            "Still write the email and run the email command (it won't send), and write result.json with the outcome "
            "you would have reached and, in summary, what you would have done.\n"
        )
    out = folder / "PROMPT.md"
    out.write_text(text, encoding="utf-8")
    return out


def start_session(mc: MissionControl, job: str, summary: str) -> str:
    """Start the job's session and hand it its instructions. Raises, after closing what it
    started, if Claude Code isn't plainly ready."""
    prompt = render_prompt(job)
    name = re.sub(r"[^\w .:'-]", "", f"Penelope: {summary or job}")[:60].strip()
    made = mc.call("POST", "/api/sessions", {
        "name": name, "cwd": WORKDIR, "kind": "claude", "allow_duplicate": True, "skip_permissions": True, "model": MODEL,
    })  # fmt: skip
    sid = made["id"]
    try:
        for _ in range(45):  # Claude Code up and waiting for input
            time.sleep(2)
            tmux = mc.session(sid).get("tmux") or {}
            state = (tmux.get("status") or {}).get("state")
            if tmux.get("claude_process") and state in ("waiting", "idle"):
                break
            if state == "permission":
                raise RuntimeError("Claude Code opened on a question, not the prompt box")
        else:
            raise RuntimeError("Claude Code didn't start within 90 s")
        time.sleep(3)
        mc.call("POST", f"/api/sessions/{sid}/chat", {
            "text": f"Read {prompt} and follow it exactly. This is an automated job for a request someone at home "
                    "gave Penelope (the request box); Mitchell may be watching here.",
            "submit": True,
        })  # fmt: skip
        for _ in range(30):  # confirm the turn started
            time.sleep(2)
            if ((mc.session(sid).get("tmux") or {}).get("status") or {}).get("state") == "working":
                return sid
        raise RuntimeError("the prompt didn't start a turn")
    except Exception:
        try:
            mc.terminate(sid)
        except Exception:  # noqa: BLE001
            pass
        raise


def run_headless(job: str) -> None:
    """The fallback when Mission Control can't start the session: `claude -p`, no live view."""
    folder = job_dir(job)
    prompt = render_prompt(job).read_text(encoding="utf-8")
    with open(folder / "stream.jsonl", "wb") as out, open(folder / "stderr.log", "wb") as err:
        try:
            subprocess.run(
                [str(CLAUDE), "-p", prompt, "--dangerously-skip-permissions", "--model", MODEL, "--output-format", "stream-json", "--verbose"],
                cwd=WORKDIR, stdin=subprocess.DEVNULL, stdout=out, stderr=err, timeout=JOB_HOURS * 3600, check=False,
            )  # fmt: skip
        except subprocess.TimeoutExpired:
            log(f"{job}: ran past {JOB_HOURS} h and was stopped")
        except OSError as exc:
            log(f"{job}: couldn't start Claude Code: {exc}")


def run_job(job: str, status: dict) -> None:
    """Run one job, in Mission Control if possible, else headless, and wait for it: until
    result.json appears, the session ends, or JOB_HOURS pass."""
    folder = job_dir(job)
    deadline = time.time() + JOB_HOURS * 3600
    try:
        mc = MissionControl()
        sid = start_session(mc, job, str(request_of(job).get("summary") or ""))
    except Exception as exc:  # noqa: BLE001
        log(f"{job}: Mission Control session failed ({type(exc).__name__}: {exc}); running headless instead")
        run_headless(job)
        return
    status["session"] = sid
    write_json(folder / "status.json", status)
    log(f"{job}: running in Mission Control session {sid}")
    watch(mc, job, sid, deadline)


def watch(mc: MissionControl, job: str, sid: str, deadline: float) -> None:
    """Wait for a job's session: until result.json appears, the session ends, or `deadline`
    (a time.time() value) passes, when the session is stopped."""
    result = job_dir(job) / "result.json"
    while time.time() < deadline:
        time.sleep(30)
        if result.exists():
            time.sleep(30)  # let it finish its last words
            return
        try:
            if mc.session(sid).get("state") != "running":
                log(f"{job}: its session ended before a result")
                return
        except Exception as exc:  # noqa: BLE001 - Mission Control restarting: keep waiting
            log(f"{job}: couldn't read its session: {type(exc).__name__}")
    log(f"{job}: no result after {JOB_HOURS} h; stopping its session")
    try:
        mc.terminate(sid)
    except Exception:  # noqa: BLE001
        pass


def cut_off() -> list[tuple[str, dict]]:
    """Jobs an earlier run started and never finished: that run was cut off in the middle
    (the server or WSL restarted, the unit was stopped). Read with the lock held, so no
    run is at work on any of them."""
    found = []
    for path in sorted(JOBS.glob("*/status.json")):
        status = read_json(path)
        if JOB_ID.fullmatch(path.parent.name) and status.get("started") and not status.get("finished"):
            found.append((path.parent.name, status))
    return found


def pick_up(job: str, status: dict) -> None:
    """A cut-off job whose session is still at work in Mission Control (only the run that
    was waiting for it died) is waited for like any other, for what is left of its
    JOB_HOURS. One whose session is gone has nothing left to wait for."""
    sid = status.get("session")
    if not sid or (job_dir(job) / "result.json").exists():
        return
    try:
        deadline = dt.datetime.fromisoformat(str(status.get("started"))).timestamp() + JOB_HOURS * 3600
        mc = MissionControl()
        if mc.session(sid).get("state") != "running":
            return
    except Exception as exc:  # noqa: BLE001 - no such session any more, or no Mission Control
        log(f"{job}: its session can't be asked after ({type(exc).__name__})")
        return
    log(f"{job}: its session {sid} is still at work; waiting for it")
    watch(mc, job, sid, deadline)


def finish_cut_off() -> None:
    """Finish every job an earlier run was cut off from, so its request doesn't vanish: the
    status, the stand-in email if the job sent none, and the alert. Until 2026-12-13 nothing
    looked at such a job again: no email, no alert, and `box status` said "running" for good."""
    for job, status in cut_off():
        log(f"{job}: an earlier run was cut off in the middle of this job")
        status["cut_off"] = True
        try:
            pick_up(job, status)
        except (Exception, SystemExit) as exc:  # noqa: BLE001
            log(f"{job}: waiting for it failed: {type(exc).__name__}: {exc}")
        try:
            finish(job, status)
        except (Exception, SystemExit) as exc:  # noqa: BLE001 - the next run tries again
            log(f"{job}: couldn't be finished: {type(exc).__name__}: {exc}")


def close_old_sessions() -> None:
    """Close finished jobs' sessions after KEEP_SESSION_HOURS (the conversations stay in
    Mission Control's history)."""
    cutoff = now() - dt.timedelta(hours=KEEP_SESSION_HOURS)
    old = []
    for path in sorted(JOBS.glob("*/status.json")):
        status = read_json(path)
        try:
            done = dt.datetime.fromisoformat(str(status.get("finished")))
        except ValueError:
            continue
        if status.get("session") and done < cutoff:
            old.append((path, status))
    if not old:
        return
    try:
        mc = MissionControl()
        for path, status in old:
            try:
                if mc.session(status["session"]).get("state") == "running":
                    mc.terminate(status["session"])
            except urllib.error.HTTPError as exc:
                if exc.code != 404:
                    raise
            status["session_closed"] = status.pop("session")
            write_json(path, status)
    except Exception as exc:  # noqa: BLE001
        log(f"couldn't close old sessions: {type(exc).__name__}")


# ---------------------------------------------------------------------------- the queue

def waiting() -> list[Path]:
    """The requests in the inbox, oldest first."""
    try:
        found = [(p.stat().st_mtime_ns, p.name, p) for p in INBOX.iterdir() if p.suffix == ".json" and not p.name.startswith(".")]
    except OSError:
        return []
    return [path for _when, _name, path in sorted(found)]


def hold() -> int:
    """Paused: move everything out of the inbox until `box resume`. Returns how many are held."""
    HELD.mkdir(parents=True, exist_ok=True)
    for path in waiting():
        try:
            path.replace(HELD / path.name)
        except FileNotFoundError:
            pass  # another command moved it in the meantime (`pause` and `resume` take no lock)
    return sum(1 for item in HELD.iterdir() if item.suffix == ".json")


def release() -> int:
    """Resumed: what was held goes back in the inbox (which starts a run). Returns how many."""
    try:
        held = sorted(item for item in HELD.iterdir() if item.suffix == ".json")
    except OSError:
        return 0
    INBOX.mkdir(parents=True, exist_ok=True)
    back = 0
    for path in held:
        try:
            path.replace(INBOX / path.name)
            back += 1
        except FileNotFoundError:
            pass  # another command moved it in the meantime
    return back


def strays() -> bool:
    """Deal with anything in the inbox that isn't a request (a half-written file, something
    left by a crash): the watching unit would start a run for it again and again. True when
    the inbox should be looked at once more."""
    try:
        others = [item for item in INBOX.iterdir() if item not in waiting()]
    except OSError:
        return False
    if not others:
        return False
    for item in others:
        try:
            age = time.time() - item.stat().st_mtime
        except OSError:
            continue  # gone already: it was a request being written
        if age > STRAY_SECONDS:
            BAD.mkdir(parents=True, exist_ok=True)
            item.replace(BAD / f"{now():%Y%m%d-%H%M%S}-{item.name.lstrip('.')}")
            log(f"set aside {item.name}: not a request")
    time.sleep(1.0)
    return True


def take(path: Path) -> str | None:
    """Move a request out of the inbox into its own job folder. None (and the file set
    aside) when it isn't a request this tool can read, and None when the file has gone
    since the inbox was listed (`box pause` moved it to held/): it is not this run's."""
    request = read_json(path)
    job = str(request.get("id") or "")
    good = JOB_ID.fullmatch(job) and path.stem == job and request.get("kind") in KINDS and request.get("summary") and request.get("details")
    folder = JOBS / job if good else None
    try:
        if folder is None:
            if not path.exists():
                return None
            BAD.mkdir(parents=True, exist_ok=True)
            path.replace(BAD / f"{now():%Y%m%d-%H%M%S}-{path.name}")
            log(f"set aside {path.name}: not a request")
            return None
        folder.mkdir(parents=True, exist_ok=True)
        path.replace(folder / "request.json")
    except FileNotFoundError:
        log(f"{path.name}: gone from the inbox before it was taken")
        if folder is not None:
            try:
                folder.rmdir()  # the folder just made for it, still empty
            except OSError:
                pass
        return None
    return job


def wait_for_other_automation() -> None:
    """Hold while Maryann's email automation is in the middle of a job of its own (its
    five-minute mail checks last seconds and are not waited for)."""
    busy_since = None
    for _ in range(JOB_HOURS * 120):
        try:
            state = subprocess.run(
                ["systemctl", "--user", "show", OTHER_AUTOMATION, "-p", "ActiveState", "--value"],
                capture_output=True, text=True, timeout=20, check=False,
            ).stdout.strip()  # fmt: skip
        except (OSError, subprocess.TimeoutExpired):
            return
        if state != "activating":
            return
        busy_since = busy_since or time.time()
        if time.time() - busy_since > 90:
            log(f"{OTHER_AUTOMATION} is at work on a job; waiting for it")
        time.sleep(30)


def finish(job: str, status: dict) -> None:
    """Record how the job ended, make sure the family got an email, and alert Mitchell.
    Whatever goes wrong with the email, the status is written and the alert sent."""
    folder = job_dir(job)
    request = read_json(folder / "request.json")
    result = read_json(folder / "result.json")
    outcome = result.get("outcome")
    summary = str(result.get("summary") or "")
    if outcome not in OUTCOMES:
        outcome, summary = "needs_mitchell", "The job ended without a result. Open its session in Mission Control to see how far it got."
    emailed = (folder / "sent.json").exists()
    if not emailed and outcome != "not_a_request":
        try:
            if not request:
                raise RuntimeError("its request can't be read")
            fallback_email(job, request, "the helper stopped before it could finish" if not result else "the helper didn't send its own email")
            emailed = True
        except (Exception, SystemExit) as exc:  # noqa: BLE001 - SystemExit: `settings()` found the settings file wanting
            log(f"{job}: the fallback email failed: {type(exc).__name__}: {exc}")
    status.update({"finished": now().isoformat(timespec="seconds"), "outcome": outcome, "summary": summary, "emailed": emailed})
    write_json(folder / "status.json", status)
    # Read at a glance (Mitchell, 2026-12-14): a short title, what was asked under it, and the
    # email mentioned only when none went out.
    title = {
        "shipped": "Done for Penelope",
        "asked": "Penelope's helper asked a question",
        "needs_mitchell": "A Penelope request needs you",
        "not_a_request": "Penelope skipped a request",
    }[outcome]
    asked = " ".join(str(request.get("summary") or "").split())
    if len(asked) > 120:
        asked = asked[:120].rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"
    tail = "" if emailed or outcome == "not_a_request" else " No email went out."
    alert(title, (asked or "A request") + tail)
    log(f"{job}: {outcome}; emailed={emailed}")


def cmd_run(_args: argparse.Namespace) -> int:
    DATA.mkdir(parents=True, exist_ok=True)
    INBOX.mkdir(parents=True, exist_ok=True)
    with open(LOCK, "w", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            # Not "leave it to the other one": with a request still in the inbox, the unit
            # that watches it would start this run again at once, until systemd gives up.
            log("another run is at work: waiting for it to finish")
            fcntl.flock(lock, fcntl.LOCK_EX)
        close_old_sessions()
        finish_cut_off()
        if not PAUSED.exists():
            release()  # nothing stays in held/ once the pause is over (see below)
        while True:
            if PAUSED.exists():
                held = hold()
                if not PAUSED.exists():
                    # `box resume` came in while the inbox was being emptied: what was just
                    # held would sit in held/ with nothing left to bring it back.
                    release()
                    continue
                log(f"paused: {held} held until `box resume`")
                while strays():
                    pass
                return 0
            queue = waiting()
            if not queue:
                if strays():
                    continue
                return 0
            job = take(queue[0])
            if job is None:
                continue
            status = {"started": now().isoformat(timespec="seconds")}
            write_json(job_dir(job) / "status.json", status)
            log(f"{job}: starting ({len(queue) - 1} more waiting)")
            try:
                wait_for_other_automation()
                run_job(job, status)
            except (Exception, SystemExit) as exc:  # noqa: BLE001 - one bad job must not stop the queue
                log(f"{job}: failed: {type(exc).__name__}: {exc}")
            finish(job, status)


# ---------------------------------------------------------------------------- other commands

def cmd_show(args: argparse.Namespace) -> int:
    sys.stdout.write(request_text(request_of(args.job)))
    return 0


def cmd_status(_args: argparse.Namespace) -> int:
    held = sum(1 for item in HELD.iterdir() if item.suffix == ".json") if HELD.is_dir() else 0
    print(f"waiting: {len(waiting()) + held}" + (f"  (PAUSED, {held} held)" if PAUSED.exists() else ""))
    for path in sorted(JOBS.glob("*/status.json"), reverse=True)[:20]:
        status, request = read_json(path), read_json(path.with_name("request.json"))
        print(f"{path.parent.name}  {status.get('outcome') or 'running':15} {'emailed' if status.get('emailed') else '       '}  {request.get('summary')}")
    return 0


def cmd_add(args: argparse.Namespace) -> int:
    at = now()
    job = f"r{at:%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"
    INBOX.mkdir(parents=True, exist_ok=True)
    write_json(INBOX / f"{job}.json", {
        "id": job, "at": at.isoformat(timespec="seconds"), "kind": args.kind, "summary": args.summary, "details": args.details,
        "from": {"name": args.asker} if args.asker else None, "where": "typed in by hand",
    })  # fmt: skip
    print(job)
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    """Can this machine sign in to the account the emails are sent from? Sends nothing,
    unless --send: then one short test email, to the sending address only."""
    conf = settings()
    try:
        password = conf["password_file"].read_text(encoding="utf-8").strip().replace(" ", "")
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=60) as smtp:
            smtp.login(conf["from"], password)
            if args.send:
                message = EmailMessage()
                message["From"] = formataddr((conf["name"], conf["from"]))
                message["To"] = conf["from"]
                message["Subject"] = "Penelope's request box: test"
                message.set_content(
                    "This is a test from Penelope's request box on the home server.\n\n"
                    "It shows that the box can send email. Real emails about a request go to everyone on its list.\n"
                )
                smtp.send_message(message)
    except (smtplib.SMTPException, OSError) as exc:
        print(f"The mail sign-in did not work: {type(exc).__name__}: {str(exc)[:120]}", file=sys.stderr)
        return 1
    print(
        f"The mail sign-in works. Emails about a request go to {len(conf['to'])} address(es)."
        + (" A test email went to the sending address only." if args.send else "")
    )
    return 0


def cmd_pause(args: argparse.Namespace) -> int:
    DATA.mkdir(parents=True, exist_ok=True)
    if args.command == "pause":
        PAUSED.write_text(now().isoformat(timespec="seconds"), encoding="utf-8")
        print(f"paused: requests are held until `box resume` ({hold()} held now; a job already running finishes)")
    else:
        PAUSED.unlink(missing_ok=True)
        back = release()
        print("resumed" + (f": {back} held request(s) are back in line and start now" if back else ""))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="box", description="Penelope's request box (README.md).")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run").set_defaults(run=cmd_run)
    show = commands.add_parser("show")
    show.add_argument("job")
    show.set_defaults(run=cmd_show)
    email = commands.add_parser("email")
    email.add_argument("job")
    subject = email.add_mutually_exclusive_group(required=True)
    subject.add_argument("--subject")
    subject.add_argument("--subject-file")
    email.add_argument("--body-file", required=True)
    email.set_defaults(run=cmd_email)
    commands.add_parser("status").set_defaults(run=cmd_status)
    add = commands.add_parser("add")
    add.add_argument("--kind", choices=sorted(KINDS), required=True)
    add.add_argument("--summary", required=True)
    add.add_argument("--details", required=True)
    add.add_argument("--from", dest="asker", default="")
    add.set_defaults(run=cmd_add)
    check = commands.add_parser("check")
    check.add_argument("--send", action="store_true")
    check.set_defaults(run=cmd_check)
    commands.add_parser("pause").set_defaults(run=cmd_pause)
    commands.add_parser("resume").set_defaults(run=cmd_pause)
    args = parser.parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
