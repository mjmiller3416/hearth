"""Hearth's Packages tile, the home server's half (README.md beside this file).

Reads shipping emails from one Gmail account (read-only) and pushes a tiny summary of the
packages on their way to Hearth (`POST /api/packages`). A systemd user timer runs `run`
every five minutes.

  packages auth [--new-client]   one-time Gmail sign-in (gmail.readonly only)
  packages token                 new push key; prints only its SHA-256 digest
  packages run                   one pass: read mail, work out the packages, push
  packages show                  the summary `run` would push, printed, nothing pushed
  packages check                 what isn't set up yet

Standard library only. Settings and the sign-in live outside the repo
(~/.config/hearth-packages/, mode 600); nothing here holds an address. Logs carry counts
only: never a subject, sender, item, tracking number or address.
"""

from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import secrets
import sys
import urllib.parse
from pathlib import Path

import gmail
import shipping

CONFIG_DIR = Path(os.environ.get("HEARTH_PACKAGES_CONFIG_DIR", Path.home() / ".config/hearth-packages"))
DATA_DIR = Path(os.environ.get("HEARTH_PACKAGES_DATA_DIR", Path.home() / ".local/share/hearth-packages"))
CONFIG = CONFIG_DIR / "config.json"
CREDS = CONFIG_DIR / "gmail.json"
STATE = DATA_DIR / "state.json"
LOCK = DATA_DIR / "lock"
#: Another program's Gmail OAuth client, reused by `auth` when present (never printed).
SHARED_CLIENT = Path.home() / ".config/endurance-tools/gmail.json"

DEFAULTS = {
    "account": "",
    "hearth_url": "https://hearth-production-e964.up.railway.app",
    "push_key": "",
    "exclude_addresses": [],
    "show_store": False,
    "days": 21,
}
SCHEMA = 1
TIMEOUT = 12
_ADDRESS = re.compile(r"[^\s\"'(){}<>@,;:\\]+@[^\s\"'(){}<>@,;:\\]+\.[A-Za-z]{2,}")

#: Words the Gmail search looks for in a subject; the parser decides what really counts.
SUBJECT_WORDS = (
    "shipped", "shipping", "shipment", "delivered", "delivery", '"out for delivery"', '"on its way"',
    '"on the way"', "arriving", "arrives", "arrived", "tracking", "package", "ordered", "order",
    '"daily digest"', "delayed",
)  # fmt: skip
CARRIER_SENDERS = ("ups.com", "usps.com", "fedex.com", "dhl.com", "ontrac.com", "lasership.com")


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def log(message: str) -> None:
    """One line for the journal. Callers pass counts and fixed words only."""
    print(f"{dt.datetime.now().astimezone().isoformat(timespec='seconds')} {message}", flush=True)


# --- files ---------------------------------------------------------------------------------


def read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_private(path: Path, data: dict) -> None:
    """Write JSON readable by this user only (folder 700, file 600), atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    temp = path.with_name("." + path.name + ".tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        json.dump(data, out, indent=2, ensure_ascii=False)
    os.chmod(temp, 0o600)
    temp.replace(path)


def load_config() -> dict:
    """The settings with defaults filled in (the file is not written)."""
    cfg = dict(DEFAULTS)
    cfg.update(read_json(CONFIG))
    cfg["exclude_addresses"] = [a.strip().lower() for a in cfg.get("exclude_addresses") or [] if isinstance(a, str) and a.strip()]
    try:
        cfg["days"] = max(1, min(60, int(cfg.get("days") or 21)))
    except (TypeError, ValueError):
        cfg["days"] = 21
    cfg["show_store"] = cfg.get("show_store") is True
    return cfg


def save_config(cfg: dict) -> None:
    current = read_json(CONFIG)
    merged = dict(DEFAULTS)
    merged.update(current)
    merged.update({k: cfg[k] for k in DEFAULTS if k in cfg})
    write_private(CONFIG, merged)


def token_digest(token: str) -> str:
    """The SHA-256 hex Hearth keeps (`HEARTH_PACKAGES_TOKEN_SHA256`)."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


# --- Gmail search --------------------------------------------------------------------------


def valid_address(address: str) -> bool:
    return bool(_ADDRESS.fullmatch(address))


def build_query(cfg: dict) -> str:
    """The Gmail search: recent, not promotions, shipping-ish subject or a carrier sender,
    and nothing to or from an excluded address."""
    subject = "subject:(" + " OR ".join(SUBJECT_WORDS) + ")"
    senders = "from:(" + " OR ".join(CARRIER_SENDERS) + ")"
    parts = [
        f"newer_than:{cfg['days']}d",
        "-in:sent", "-in:chats", "-in:drafts",
        "-category:promotions", "-category:social", "-category:forums",
        f"({subject} OR {senders})",
    ]  # fmt: skip
    for address in cfg["exclude_addresses"]:
        if valid_address(address):
            parts.append(f"-to:{address} -from:{address} -deliveredto:{address} -cc:{address}")
    return " ".join(parts)


# --- one pass ------------------------------------------------------------------------------


class NotReady(Exception):
    """Something isn't set up yet (the message says what); not a failure of the run."""


def open_gmail(cfg: dict) -> gmail.Gmail:
    creds = read_json(CREDS)
    if not cfg.get("account") or not creds.get("refresh_token"):
        raise NotReady("not connected to Gmail yet (run `packages auth`)")
    return gmail.Gmail(creds)


def cache_key(cfg: dict) -> str:
    """What the cached notices depend on: the parser and the excluded addresses."""
    return token_digest(json.dumps([shipping.PARSER_VERSION, sorted(cfg["exclude_addresses"])]))[:16]


def collect(cfg: dict, state: dict, client, at: dt.datetime) -> tuple[dict, dict]:
    """Read the mail (only messages not seen before), work out the packages.

    Returns (summary to push, counts). `state` is updated in place: each message's notices
    are cached so its body is fetched once. A message that can't be read or parsed is left
    out; the run goes on.
    """
    if state.get("key") != cache_key(cfg):
        state.clear()
        state["key"] = cache_key(cfg)
    cache: dict = state.setdefault("messages", {})
    exclude = set(cfg["exclude_addresses"])
    listed = client.list_messages(build_query(cfg))
    counts = {"listed": len(listed), "new": 0, "unreadable": 0, "unparsed": 0}
    for item in listed:
        mid = item["id"]
        if mid in cache:
            continue
        try:
            msg = client.message(mid)
        except gmail.SignInExpired:
            raise
        except gmail.GmailError as exc:
            counts["unreadable"] += 1
            if exc.status == 404:  # gone since it was listed
                cache[mid] = {"notices": []}
            continue
        counts["new"] += 1
        try:
            notices = shipping.notices_from_message(msg, exclude)
        except Exception:  # a bad email never stops the run; it is skipped for good
            counts["unparsed"] += 1
            notices = []
        cache[mid] = {"notices": notices}
    listed_ids = {i["id"] for i in listed}
    for mid in [m for m in cache if m not in listed_ids]:
        del cache[mid]  # out of the search window
    notices = [n for item in listed for n in cache.get(item["id"], {}).get("notices", [])]
    packages = shipping.build_packages(notices, at, days=cfg["days"], show_store=cfg["show_store"])
    counts["packages"] = len(packages)
    summary = {"schema": SCHEMA, "generated_at": at.astimezone(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"), "packages": packages}
    return summary, counts


def push_url(cfg: dict) -> str:
    """`<hearth_url>/api/packages`, https only (http only to this machine)."""
    base = str(cfg.get("hearth_url") or "").rstrip("/")
    parts = urllib.parse.urlsplit(base)
    local = parts.hostname in ("localhost", "127.0.0.1", "::1")
    if parts.scheme != "https" and not (parts.scheme == "http" and local):
        raise NotReady("hearth_url must be https (http only for localhost)")
    return base + "/api/packages"


def push(cfg: dict, summary: dict) -> int:
    """POST the summary. Returns the HTTP status; network failures raise."""
    status, _ = gmail.request(
        "POST",
        push_url(cfg),
        data=json.dumps(summary, separators=(",", ":")).encode(),
        headers={"Authorization": f"Bearer {cfg['push_key']}", "Content-Type": "application/json"},
        timeout=TIMEOUT,
    )
    return status


class Lock:
    """One run at a time (the timer and a hand-run `show` can overlap)."""

    def __enter__(self) -> "Lock":
        LOCK.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(LOCK.parent, 0o700)
        self.fd = os.open(LOCK, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(self.fd)
            raise NotReady("another run is going; this one stops") from None
        return self

    def __exit__(self, *exc: object) -> None:
        fcntl.flock(self.fd, fcntl.LOCK_UN)
        os.close(self.fd)


def _failure(exc: BaseException) -> str:
    """An error as its type and status only (never a message that could carry mail)."""
    if isinstance(exc, gmail.GmailError):
        return str(exc)
    return type(exc).__name__


def run_once(client=None, at: dt.datetime | None = None) -> int:
    """`packages run`. Exit 0 when done or not set up yet; 1 when reading or pushing failed."""
    cfg = load_config()
    at = at or now()
    try:
        with Lock():
            if not cfg.get("push_key"):
                raise NotReady("no push key yet (run `packages token`)")
            push_url(cfg)
            client = client or open_gmail(cfg)
            state = read_json(STATE)
            try:
                summary, counts = collect(cfg, state, client, at)
            except gmail.SignInExpired as exc:
                log(f"{exc}; nothing pushed")
                return 1
            except Exception as exc:
                log(f"reading Gmail failed: {_failure(exc)}; nothing pushed")
                return 1
            state["last_read"] = at.isoformat(timespec="seconds")
            read = f"read {counts['new']} new emails ({counts['listed']} in the window"
            read += f", {counts['unreadable']} unreadable" if counts["unreadable"] else ""
            read += f", {counts['unparsed']} skipped as unreadable" if counts["unparsed"] else ""
            read += f"), {counts['packages']} packages"
            try:
                status = push(cfg, summary)
            except Exception as exc:
                write_private(STATE, state)
                log(f"{read}; push failed: {_failure(exc)}")
                return 1
            if status == 404:
                if not state.get("told_404"):
                    log(f"{read}; Hearth answered 404: it doesn't have this key's digest yet (HEARTH_PACKAGES_TOKEN_SHA256)")
                state["told_404"] = True
                write_private(STATE, state)
                return 0
            state.pop("told_404", None)
            write_private(STATE, state)
            if 200 <= status < 300:
                log(f"{read}, pushed")
                return 0
            hint = ": Hearth doesn't accept this push key" if status in (401, 403) else ""
            log(f"{read}; push refused (HTTP {status}){hint}")
            return 1
    except NotReady as exc:
        log(f"{exc}; nothing pushed")
        return 0


# --- commands ------------------------------------------------------------------------------


def cmd_run(_args: argparse.Namespace) -> int:
    return run_once()


def cmd_show(_args: argparse.Namespace) -> int:
    cfg = load_config()
    try:
        with Lock():
            client = open_gmail(cfg)
            state = read_json(STATE)
            summary, counts = collect(cfg, state, client, now())
            write_private(STATE, state)
    except NotReady as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"reading Gmail failed: {_failure(exc)}", file=sys.stderr)
        return 1
    print(json.dumps(summary, indent=2))
    print(f"({counts['listed']} emails in the window, {counts['new']} read now; nothing pushed)", file=sys.stderr)
    return 0


def cmd_token(_args: argparse.Namespace) -> int:
    cfg = load_config()
    token = secrets.token_urlsafe(32)
    cfg["push_key"] = token
    save_config(cfg)
    # The command's whole output: the digest. The key itself stays in the config file.
    sys.stdout.write(token_digest(token) + "\n")
    return 0


def cmd_auth(args: argparse.Namespace) -> int:
    cfg = load_config()
    account = str(cfg.get("account") or "").strip().lower()
    if not account:
        account = input("Which Gmail address should this read? ").strip().lower()
        if not valid_address(account):
            print("That isn't an email address.", file=sys.stderr)
            return 2
        cfg["account"] = account
        save_config(cfg)
    elif not CONFIG.exists():
        save_config(cfg)
    client_id, client_secret = gmail.ask_client(read_json(CREDS), read_json(SHARED_CLIENT), args.new_client)
    if not client_id or not client_secret:
        print("A client ID and secret are needed.\n\n" + gmail.CLIENT_HINT, file=sys.stderr)
        return 2
    creds = gmail.sign_in(client_id, client_secret, account)
    if not creds:
        return 1
    try:
        signed_in = str(gmail.Gmail(creds).profile().get("emailAddress", "")).lower()
    except Exception as exc:
        print(f"Signed in, but reading the profile failed ({_failure(exc)}); nothing saved.", file=sys.stderr)
        return 1
    if signed_in != account:
        print(f"That sign-in is {signed_in or 'an unknown account'}, not {account} (`account` in {CONFIG}). Nothing saved; sign in with the right account.", file=sys.stderr)
        return 1
    write_private(CREDS, creds)
    print(f"\nConnected (read-only). Saved {CREDS} (mode 600).")
    return 0


def cmd_check(_args: argparse.Namespace) -> int:
    cfg = load_config()
    ok = True

    def line(name: str, good: bool, detail: str) -> None:
        nonlocal ok
        ok = ok and good
        print(f"{'ok  ' if good else 'MISSING'} {name}: {detail}")

    on_disk = read_json(CONFIG)
    line("config", bool(on_disk), f"{CONFIG}" + ("" if on_disk else " doesn't exist yet (`packages auth` or `packages token` makes it)"))
    if CONFIG.exists() and CONFIG.stat().st_mode & 0o077:
        line("config mode", False, f"{CONFIG} is readable by others: chmod 600 it")
    line("account", bool(cfg["account"]), "set" if cfg["account"] else "no `account` in the config")
    bad = [a for a in cfg["exclude_addresses"] if not valid_address(a)]
    line("exclude_addresses", not bad, f"{len(cfg['exclude_addresses'])} address(es)" + (f", {len(bad)} not an address (ignored)" if bad else ""))
    try:
        url = push_url(cfg)
        line("hearth_url", True, url)
    except NotReady as exc:
        url = None
        line("hearth_url", False, str(exc))
    if cfg["push_key"]:
        line("push key", True, f"set; digest {token_digest(cfg['push_key'])} (Hearth's HEARTH_PACKAGES_TOKEN_SHA256)")
    else:
        line("push key", False, "none (`packages token`)")
    creds = read_json(CREDS)
    if not creds.get("refresh_token"):
        line("gmail", False, "not signed in (`packages auth`)")
    else:
        try:
            address = str(gmail.Gmail(creds).profile().get("emailAddress", "")).lower()
            line("gmail", address == cfg["account"], "signed in, read-only" if address == cfg["account"] else "signed in as a different account than `account`")
        except Exception as exc:
            line("gmail", False, f"sign-in doesn't work: {_failure(exc)}")
    if url:
        base = url.rsplit("/api/packages", 1)[0]
        try:
            status, _ = gmail.request("GET", base + "/health", timeout=TIMEOUT)
            line("hearth", status == 200, f"{base}/health answered {status}")
        except Exception as exc:
            line("hearth", False, f"{base} unreachable ({type(exc).__name__})")
    state = read_json(STATE)
    print(f"info last read: {state.get('last_read') or 'never'}" + ("; Hearth answered 404 to the last push (digest not set there yet)" if state.get("told_404") else ""))
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="packages", description="Shipping emails -> Hearth's Packages tile.")
    sub = parser.add_subparsers(dest="command", required=True)
    auth = sub.add_parser("auth", help="one-time Gmail sign-in (read-only)")
    auth.add_argument("--new-client", action="store_true", help="ask for an OAuth client instead of reusing a saved one")
    auth.set_defaults(func=cmd_auth)
    sub.add_parser("token", help="new push key; prints only its digest").set_defaults(func=cmd_token)
    sub.add_parser("run", help="one pass: read, work out, push").set_defaults(func=cmd_run)
    sub.add_parser("show", help="print what run would push; push nothing").set_defaults(func=cmd_show)
    sub.add_parser("check", help="what isn't set up").set_defaults(func=cmd_check)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
