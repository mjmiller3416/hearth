"""The program around the parser: config, the cache, a run, the push, the logs."""

from __future__ import annotations

import contextlib
import hashlib
import http.server
import io
import json
import os
import stat
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from helpers import FakeGmail, at, message

import packages
import shipping

UPS_NO = "1Z999AA10123456784"
NOW = at("2026-12-14 12:00")


def sample_mail() -> list[dict]:
    return [
        message('Shipped: "Secret Lego Castle"', "Order # 111-1234567-1234567\nArriving Wednesday", sender='"Amazon.com" <shipment-tracking@amazon.com>', when="2026-12-14 08:00"),
        message("UPS Update: Package Scheduled for Delivery Tomorrow", f"Tracking Number: {UPS_NO}", sender="UPS <mcinfo@ups.com>", when="2026-12-14 07:00"),
        message("Weekly newsletter", "Nothing to see", when="2026-12-13 07:00"),
    ]


class Hearth:
    """A stand-in Hearth on 127.0.0.1 that records pushes and answers with `status`."""

    def __init__(self, status: int = 200) -> None:
        self.status = status
        self.pushes: list[tuple[str, dict]] = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                body = self.rfile.read(int(self.headers["Content-Length"]))
                outer.pushes.append((self.headers.get("Authorization", ""), json.loads(body)))
                self.send_response(outer.status)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802
                self.send_response(200 if self.path == "/health" else 404)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args: object) -> None:
                return

        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        conf, data = self.tmp / "conf", self.tmp / "data"
        patches = {
            "CONFIG_DIR": conf, "DATA_DIR": data, "CONFIG": conf / "config.json", "CREDS": conf / "gmail.json",
            "STATE": data / "state.json", "LOCK": data / "lock", "SHARED_CLIENT": self.tmp / "none.json",
        }  # fmt: skip
        for name, value in patches.items():
            p = mock.patch.object(packages, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.hearth = Hearth()
        self.addCleanup(self.hearth.close)

    def configure(self, **extra: object) -> dict:
        cfg = {"account": "me@example.net", "hearth_url": self.hearth.url, "push_key": "key-123", "exclude_addresses": ["owner@business.example"]}
        cfg.update(extra)
        packages.write_private(packages.CONFIG, cfg)
        packages.write_private(packages.CREDS, {"client_id": "c", "client_secret": "s", "refresh_token": "r"})
        return cfg

    def run_once(self, client: FakeGmail) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = packages.run_once(client, NOW)
        return code, out.getvalue()


class Query(unittest.TestCase):
    def test_query_excludes_addresses_and_promotions(self) -> None:
        cfg = packages.load_config()
        cfg.update(days=21, exclude_addresses=["owner@business.example", "not an address"])
        q = packages.build_query(cfg)
        self.assertIn("newer_than:21d", q)
        self.assertIn("-category:promotions", q)
        self.assertIn("-to:owner@business.example -from:owner@business.example -deliveredto:owner@business.example -cc:owner@business.example", q)
        self.assertNotIn("not an address", q)

    def test_push_url_is_https_unless_local(self) -> None:
        self.assertEqual(packages.push_url({"hearth_url": "https://hearth.example/"}), "https://hearth.example/api/packages")
        self.assertEqual(packages.push_url({"hearth_url": "http://localhost:3000"}), "http://localhost:3000/api/packages")
        with self.assertRaises(packages.NotReady):
            packages.push_url({"hearth_url": "http://hearth.example"})


class Run(Base):
    def test_run_pushes_only_the_summary(self) -> None:
        self.configure()
        code, out = self.run_once(FakeGmail(sample_mail()))
        self.assertEqual(code, 0)
        self.assertEqual(len(self.hearth.pushes), 1)
        auth, body = self.hearth.pushes[0]
        self.assertEqual(auth, "Bearer key-123")
        self.assertEqual(set(body), {"schema", "generated_at", "packages"})
        self.assertEqual(body["schema"], 1)
        self.assertEqual(body["generated_at"], "2026-12-14T17:00:00Z")
        self.assertEqual(sorted(p["carrier"] for p in body["packages"]), ["amazon", "ups"])
        self.assertTrue(all(p["store"] is None for p in body["packages"]))
        self.assertIn("read 3 new emails (3 in the window), 2 packages, pushed", out)

    def test_logs_and_state_hold_no_mail(self) -> None:
        self.configure()
        _, out = self.run_once(FakeGmail(sample_mail()))
        state = packages.STATE.read_text()
        for secret in ("Lego", "Castle", UPS_NO, "111-1234567-1234567", "amazon.com", "mcinfo", "newsletter"):
            self.assertNotIn(secret, out)
            self.assertNotIn(secret, state)

    def test_each_message_is_read_once(self) -> None:
        self.configure()
        client = FakeGmail(sample_mail())
        self.run_once(client)
        self.run_once(client)
        self.assertEqual(len(client.reads), 3)
        self.assertEqual(len(self.hearth.pushes), 2)  # pushed every run, changed or not
        self.assertEqual(self.hearth.pushes[0][1]["packages"], self.hearth.pushes[1][1]["packages"])

    def test_changed_exclusions_read_again(self) -> None:
        self.configure()
        client = FakeGmail(sample_mail())
        self.run_once(client)
        self.configure(exclude_addresses=["someone@else.example"])
        self.run_once(client)
        self.assertEqual(len(client.reads), 6)

    def test_exclusions_reach_the_query(self) -> None:
        self.configure()
        client = FakeGmail(sample_mail())
        self.run_once(client)
        self.assertIn("-deliveredto:owner@business.example", client.queries[0])

    def test_bad_email_does_not_stop_the_run(self) -> None:
        self.configure()
        mails = sample_mail()
        real = shipping.notices_from_message

        def flaky(msg: dict, exclude: set[str]) -> list[dict]:
            if msg["id"] == mails[0]["id"]:
                raise ValueError("boom")
            return real(msg, exclude)

        with mock.patch.object(shipping, "notices_from_message", flaky):
            code, out = self.run_once(FakeGmail(mails))
        self.assertEqual(code, 0)
        self.assertEqual(len(self.hearth.pushes[0][1]["packages"]), 1)
        self.assertNotIn("boom", out)

    def test_unreadable_message_is_tried_again(self) -> None:
        self.configure()
        mails = sample_mail()
        client = FakeGmail(mails, failing={mails[0]["id"]})
        code, out = self.run_once(client)
        self.assertEqual(code, 0)
        self.assertIn("1 unreadable", out)
        client.failing.clear()
        self.run_once(client)
        self.assertEqual(len(self.hearth.pushes[-1][1]["packages"]), 2)

    def test_not_connected_is_not_a_failure(self) -> None:
        self.configure()
        packages.CREDS.unlink()
        code, out = self.run_once(None)  # type: ignore[arg-type]
        self.assertEqual(code, 0)
        self.assertIn("not connected to Gmail yet", out)
        self.assertEqual(self.hearth.pushes, [])

    def test_no_push_key_is_not_a_failure(self) -> None:
        self.configure(push_key="")
        code, out = self.run_once(FakeGmail(sample_mail()))
        self.assertEqual(code, 0)
        self.assertIn("no push key", out)
        self.assertEqual(self.hearth.pushes, [])

    def test_404_is_told_once(self) -> None:
        self.configure()
        self.hearth.status = 404
        client = FakeGmail(sample_mail())
        code1, out1 = self.run_once(client)
        code2, out2 = self.run_once(client)
        self.assertEqual((code1, code2), (0, 0))
        self.assertIn("404", out1)
        self.assertEqual(out2, "")

    def test_refused_key(self) -> None:
        self.configure()
        self.hearth.status = 401
        code, out = self.run_once(FakeGmail(sample_mail()))
        self.assertEqual(code, 1)
        self.assertIn("HTTP 401", out)

    def test_gmail_failure_pushes_nothing(self) -> None:
        self.configure()

        class Broken(FakeGmail):
            def list_messages(self, query: str, cap: int = 400) -> list[dict]:
                import gmail

                raise gmail.GmailError("Gmail read failed", 503)

        code, out = self.run_once(Broken([]))
        self.assertEqual(code, 1)
        self.assertIn("HTTP 503", out)
        self.assertEqual(self.hearth.pushes, [])

    def test_show_store_when_configured(self) -> None:
        self.configure(show_store=True)
        self.run_once(FakeGmail(sample_mail()))
        stores = sorted(str(p["store"]) for p in self.hearth.pushes[0][1]["packages"])
        self.assertEqual(stores, ["Amazon", "None"])


class Files(Base):
    def test_token_prints_only_the_digest(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(packages.main(["token"]), 0)
        cfg = json.loads(packages.CONFIG.read_text())
        self.assertEqual(out.getvalue().strip(), hashlib.sha256(cfg["push_key"].encode()).hexdigest())
        self.assertNotIn(cfg["push_key"], out.getvalue())
        self.assertEqual(stat.S_IMODE(os.stat(packages.CONFIG).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(packages.CONFIG_DIR).st_mode), 0o700)
        self.assertEqual(cfg["hearth_url"], packages.DEFAULTS["hearth_url"])

    def test_token_keeps_other_settings(self) -> None:
        self.configure()
        with contextlib.redirect_stdout(io.StringIO()):
            packages.main(["token"])
        cfg = json.loads(packages.CONFIG.read_text())
        self.assertEqual(cfg["exclude_addresses"], ["owner@business.example"])
        self.assertNotEqual(cfg["push_key"], "key-123")

    def test_state_is_private(self) -> None:
        self.configure()
        self.run_once(FakeGmail(sample_mail()))
        self.assertEqual(stat.S_IMODE(os.stat(packages.STATE).st_mode), 0o600)

    def test_check_reports_what_is_missing(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = packages.main(["check"])
        self.assertEqual(code, 1)
        text = out.getvalue()
        self.assertIn("MISSING push key", text)
        self.assertIn("MISSING gmail", text)

    def test_check_hearth_reachable(self) -> None:
        self.configure()
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch("gmail.Gmail.profile", return_value={"emailAddress": "me@example.net"}):
            code = packages.main(["check"])
        self.assertIn("ok   hearth", out.getvalue())
        self.assertIn("ok   gmail", out.getvalue())
        self.assertEqual(code, 0, out.getvalue())


if __name__ == "__main__":
    unittest.main()
