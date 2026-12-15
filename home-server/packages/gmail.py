"""Gmail, read only, over its REST API with the standard library (no Google packages).

The sign-in (`sign_in`) is Google's installed-app flow with PKCE, the same one
endurance-tools uses: the consent address is printed, the browser then goes to
http://127.0.0.1:<port>/?code=..., which usually doesn't load on the laptop, and that
address is pasted back here (the port is listened on too, for a browser on this machine).

Nothing here logs or raises with a response body: Gmail's could echo mail. Errors carry
the HTTP status and, for Google's token endpoint, its one-word OAuth error code.
"""

from __future__ import annotations

import base64
import getpass
import hashlib
import http.server
import json
import queue
import re
import secrets
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://gmail.googleapis.com/gmail/v1/users/me"
SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
TIMEOUT = 12
#: Most message ids one run lists (newest first).
LIST_CAP = 400

#: Printed when Google refuses the OAuth client for this account (a Workspace-internal
#: client, the usual case when the business's client is reused for a personal Gmail).
CLIENT_HINT = """\
If Google said "Error 403: org_internal" or "access_denied", the OAuth client's consent
screen is limited to its own Google Workspace and can't sign in a personal Gmail. Make a
client that can:
  1. console.cloud.google.com: a project whose OAuth consent screen has user type
     "External" (in testing, with this Gmail address added as a test user, is enough).
  2. APIs & Services > Library: enable the Gmail API.
  3. Credentials > Create credentials > OAuth client ID, type "Desktop app".
Then run `packages auth --new-client` and enter that client's ID and secret."""


class GmailError(Exception):
    """A Gmail or Google sign-in call failed. Carries the status, never a body."""

    def __init__(self, what: str, status: int | None = None, code: str | None = None) -> None:
        super().__init__(what)
        self.what, self.status, self.code = what, status, code

    def __str__(self) -> str:
        extra = f" (HTTP {self.status}" + (f", {self.code}" if self.code else "") + ")" if self.status else ""
        return self.what + extra


class SignInExpired(GmailError):
    """The saved refresh token no longer works: `packages auth` again."""


def request(method: str, url: str, *, data: bytes | None = None, headers: dict | None = None, timeout: float = TIMEOUT) -> tuple[int, bytes]:
    """One HTTP call. Returns (status, body); network failures raise (URLError, TimeoutError...)."""
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        with exc:
            try:
                body = exc.read()
            except Exception:
                body = b""
        return exc.code, body


def oauth_error(body: bytes) -> str | None:
    """Google's OAuth error code (`invalid_grant`...) from a token response, nothing else."""
    try:
        code = json.loads(body).get("error")
    except (ValueError, AttributeError):
        return None
    return code if isinstance(code, str) and re.fullmatch(r"[a-z_]{1,40}", code) else None


def _form(url: str, fields: dict) -> tuple[int, bytes]:
    return request("POST", url, data=urllib.parse.urlencode(fields).encode(), headers={"Content-Type": "application/x-www-form-urlencoded"})


class Gmail:
    """A read-only Gmail client for one saved sign-in ({client_id, client_secret, refresh_token})."""

    def __init__(self, creds: dict) -> None:
        self.creds = creds
        self._token: str | None = None
        self._expires = 0.0

    def _access_token(self) -> str:
        if self._token and time.time() < self._expires - 60:
            return self._token
        status, body = _form(TOKEN_URL, {
            "client_id": self.creds.get("client_id", ""),
            "client_secret": self.creds.get("client_secret", ""),
            "refresh_token": self.creds.get("refresh_token", ""),
            "grant_type": "refresh_token",
        })  # fmt: skip
        if status != 200:
            code = oauth_error(body)
            if code in ("invalid_grant", "invalid_client", "unauthorized_client"):
                raise SignInExpired("the Gmail sign-in no longer works; run `packages auth`", status, code)
            raise GmailError("Google token refresh failed", status, code)
        try:
            data = json.loads(body)
            self._token = str(data["access_token"])
            self._expires = time.time() + float(data.get("expires_in", 3600))
        except (ValueError, KeyError, TypeError):
            raise GmailError("Google token refresh answered oddly", status) from None
        return self._token

    def get(self, path: str, params: dict | None = None) -> dict:
        """GET a Gmail API path (under users/me). One retry with a fresh token on 401."""
        url = API + path + ("?" + urllib.parse.urlencode(params, doseq=True) if params else "")
        for attempt in (0, 1):
            status, body = request("GET", url, headers={"Authorization": f"Bearer {self._access_token()}", "Accept": "application/json"})
            if status == 200:
                try:
                    return json.loads(body)
                except ValueError:
                    raise GmailError("Gmail answered oddly", status) from None
            if status == 401 and attempt == 0:
                self._token = None
                continue
            raise GmailError("Gmail read failed", status)
        raise GmailError("Gmail read failed")  # not reached

    def profile(self) -> dict:
        return self.get("/profile")

    def list_messages(self, query: str, cap: int = LIST_CAP) -> list[dict]:
        """[{id, threadId}] for a search, newest first, at most `cap`."""
        found: list[dict] = []
        token = None
        while len(found) < cap:
            params = {"q": query, "maxResults": min(100, cap - len(found))}
            if token:
                params["pageToken"] = token
            page = self.get("/messages", params)
            found.extend(m for m in page.get("messages") or [] if isinstance(m, dict) and m.get("id"))
            token = page.get("nextPageToken")
            if not token:
                break
        return found[:cap]

    def message(self, msg_id: str) -> dict:
        return self.get("/messages/" + urllib.parse.quote(msg_id, safe=""), {"format": "full"})


# --- the one-time sign-in ------------------------------------------------------------------


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def parse_redirect(text: str) -> dict | None:
    """code/state/error from a pasted redirect address (or a bare query string)."""
    text = text.strip()
    if not text:
        return None
    query = urllib.parse.urlsplit(text).query if ("://" in text or text.startswith("/")) else text.lstrip("?")
    params = dict(urllib.parse.parse_qsl(query))
    return params if ("code" in params or "error" in params) else None


def _start_listener(port: int, results: "queue.Queue[dict]") -> http.server.HTTPServer:
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 (http.server API)
            params = parse_redirect(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            ok = bool(params and "code" in params)
            self.wfile.write(f"<p>{'Gmail is connected. You can close this tab.' if ok else 'No sign-in code in this request.'}</p>".encode())
            if params:
                results.put(params)

        def log_message(self, *args: object) -> None:
            return

    server = http.server.HTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _read_stdin(results: "queue.Queue[dict]") -> None:
    for line in sys.stdin:
        params = parse_redirect(line)
        if params:
            results.put(params)
            return
        print("That doesn't contain ?code=...; paste the whole address from the browser.", flush=True)


def ask_client(saved: dict, shared: dict, new_client: bool) -> tuple[str, str]:
    """The OAuth client to use: saved here, else endurance-tools' (unless --new-client), else asked.

    Neither value is ever printed.
    """
    sources = [] if new_client else [saved, shared]
    client_id = next((s["client_id"] for s in sources if s.get("client_id") and s.get("client_secret")), "")
    client_secret = next((s["client_secret"] for s in sources if s.get("client_id") and s.get("client_secret")), "")
    if not client_id:
        client_id = input("Google OAuth client ID (Desktop app): ").strip()
        client_secret = getpass.getpass("Client secret (not shown): ").strip()
    return client_id, client_secret


def sign_in(client_id: str, client_secret: str, account: str) -> dict | None:
    """The interactive flow. Returns {client_id, client_secret, refresh_token, scope} or None."""
    port = _free_port()
    redirect = f"http://127.0.0.1:{port}/"
    state = secrets.token_urlsafe(16)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    url = AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": client_id, "redirect_uri": redirect, "response_type": "code", "scope": SCOPE,
        "access_type": "offline", "prompt": "consent", "state": state, "login_hint": account,
        "code_challenge": challenge, "code_challenge_method": "S256",
    })  # fmt: skip
    results: "queue.Queue[dict]" = queue.Queue()
    server = _start_listener(port, results)
    threading.Thread(target=_read_stdin, args=(results,), daemon=True).start()
    print(f"\n1. Open this address in a browser signed in to {account}:\n")
    print(url)
    print("\n2. Approve read-only access to Gmail. The browser then goes to " f"{redirect}?code=... (that page may not load on another computer; that's expected).")
    print("3. Paste that whole address here and press Enter.\n")
    print("(If Google shows an error page instead, press Ctrl-C and read the note it prints.)\n", flush=True)
    try:
        params = results.get(timeout=900)
    except queue.Empty:
        print("Timed out after 15 minutes; run `packages auth` again.", file=sys.stderr)
        return None
    except KeyboardInterrupt:
        print("\n" + CLIENT_HINT, file=sys.stderr)
        return None
    finally:
        server.shutdown()
    if params.get("error"):
        error = params["error"] if re.fullmatch(r"[a-z_]{1,40}", params["error"]) else "an error"
        print(f"Google answered {error}.\n\n{CLIENT_HINT}", file=sys.stderr)
        return None
    if params.get("state") != state:
        print("The pasted address is from a different sign-in attempt; run `packages auth` again.", file=sys.stderr)
        return None
    status, body = _form(TOKEN_URL, {
        "code": params["code"], "client_id": client_id, "client_secret": client_secret,
        "redirect_uri": redirect, "grant_type": "authorization_code", "code_verifier": verifier,
    })  # fmt: skip
    if status != 200:
        code = oauth_error(body)
        print(f"Google refused the code (HTTP {status}{', ' + code if code else ''}).", file=sys.stderr)
        if code in ("invalid_client", "unauthorized_client", "org_internal", "access_denied"):
            print("\n" + CLIENT_HINT, file=sys.stderr)
        return None
    tokens = json.loads(body)
    if not tokens.get("refresh_token"):
        print("Google didn't return a refresh token; remove the app's access at myaccount.google.com/permissions and run again.", file=sys.stderr)
        return None
    granted = str(tokens.get("scope", SCOPE)).split()
    if any(s != SCOPE for s in granted):
        print("Google granted more than read-only Gmail access; refusing to keep it. Run `packages auth` again.", file=sys.stderr)
        return None
    return {"client_id": client_id, "client_secret": client_secret, "refresh_token": tokens["refresh_token"], "scope": SCOPE}
