"""Loopback contract with no daemon or build authority."""
from contextlib import closing
import http.client
import json
from pathlib import Path
import secrets
import sys
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools/flow"))


class FakeFlow:
    def __init__(self):
        self.data = dict(run="1" * 32, workspace="2" * 32, target="3" * 32,
                         candidate="4" * 64, files=["src/main.rs"], state="pending",
                         diff="+<script>private</script>", diagnostics="private", observed=True)
        self.calls = []

    def preview(self):
        return self.data.copy()

    def decide(self, action, run, target, candidate):
        self.calls.append((action, run, target, candidate))
        self.data["state"] = action + "ed"
        return self.preview()


class Console(unittest.TestCase):
    def setUp(self):
        from review import Review
        self.flow = FakeFlow()
        self.code = secrets.token_hex(32)
        web = self.enterContext(Review(self.flow, self.code))
        self.host = web.host
        thread = threading.Thread(target=web.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(web.shutdown)

    def request(self, path, data=None, status=200, **headers):
        with closing(http.client.HTTPConnection(self.host, timeout=3)) as conn:
            if data is None:
                conn.request("GET", path, headers=headers)
            else:
                defaults = {"Origin": "http://" + self.host, "Content-Type": "application/json"}
                body = data if isinstance(data, bytes) else json.dumps(data)
                conn.request("POST", path, body, defaults | headers)
            response = conn.getresponse()
            result = response.read().decode()
            self.assertEqual(response.status, status)
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            self.assertIsNone(response.getheader("Set-Cookie"))
            if status != 200 or data is None:
                self.assertNotIn("private", result)
                self.assertFalse(self.code in result)
                return result
            return json.loads(result)

    def unlock(self):
        return self.request("/unlock", {"code": self.code})

    def test_protected_preview_and_lock(self):
        self.assertRegex(self.host, r"^127[.]0[.]0[.]1:[0-9]+$")
        self.request("/unlock", {"code": "0" * 64}, 403)
        self.request("/preview", {}, 403)
        auth = self.unlock()
        self.assertEqual(self.request("/preview", auth)["review"], self.flow.data)
        self.request("/lock", auth)
        self.request("/preview", auth, 403)
        self.assertFalse(auth == self.unlock())

    def decision(self, action="accept"):
        auth = self.unlock()
        view = self.request("/preview", auth)
        ids = {key: view["review"][key] for key in ("workspace", "run", "target", "candidate")}
        return auth | ids | dict(ticket=view["ticket"], action=action)

    def test_exact_single_decision(self):
        body = self.decision()
        for key in ("workspace", "run", "target", "candidate", "ticket", "action"):
            self.request("/decide", body | {key: "wrong"}, 409)
        self.request("/decide", body | {"extra": 1}, 400)
        result = self.request("/decide", body)
        self.assertEqual(result["review"]["state"], "accepted")
        self.assertIsNone(result["ticket"])
        self.request("/decide", body, 409)
        self.assertEqual(self.flow.calls, [("accept", body["run"], body["target"], body["candidate"])])

    def test_failed_tests_only_allow_rejection(self):
        self.flow.data["observed"] = False
        body = self.decision()
        self.request("/decide", body, 409)
        self.assertEqual(self.request("/decide", body | {"action": "reject"})["review"]["state"], "rejected")
        self.assertEqual(len(self.flow.calls), 1)

    def test_changed_evidence_invalidates_review(self):
        body = self.decision()
        self.flow.data["diagnostics"] += " changed"
        self.request("/decide", body, 409)
        self.assertFalse(self.flow.calls)

    def test_terminal_states_no_ticket(self):
        auth = self.unlock()
        for state in ("accepted", "rejected", "stale", "unknown"):
            self.flow.data["state"] = state
            self.assertIsNone(self.request("/preview", auth)["ticket"])

    def test_exception_no_retry(self):
        def uncertain(*args):
            self.flow.calls.append(args)
            raise RuntimeError("private")

        self.flow.decide = uncertain
        body = self.decision()
        self.request("/decide", body, 503)
        self.request("/decide", body, 409)
        self.assertEqual(len(self.flow.calls), 1)

    def test_post_boundary(self):
        body = self.decision()
        self.request("/decide", status=404)
        self.request("/decide", body, 403, Host="localhost")
        self.request("/decide", body, 403, Origin="null")
        self.request("/decide", body, 400, **{"Content-Type": "text/plain"})
        self.request("/decide", b"x" * 1025, 400)
        self.request("/decide", b'{"token":"x",' + json.dumps(body)[1:].encode(), 400)
        self.unlock()
        self.request("/decide", body, 403)
        self.assertFalse(self.flow.calls)

    def test_static_shell(self):
        html = self.request("/")
        for name in "code unlock diff diagnostics accept reject lock status".split():
            self.assertIn(f'id="{name}"', html)
        self.request("/review.css")
        js = self.request("/review.js")
        self.assertIn("confirm(", js)
        self.assertNotIn("innerHTML", js)
        self.request("/?code=x", status=404)
        self.request("/", status=403, Host="localhost")

    def test_poll_preserves_decision_until_evidence_changes(self):
        body = self.decision()
        view = self.request("/preview", {"token": body["token"]})
        self.assertTrue(view["ticket"] == body["ticket"])
        self.flow.data["state"] = "stale"
        self.request("/decide", body, 409)
        self.assertFalse(self.flow.calls)

    def test_full_evidence_bound_even_beyond_display_limit(self):
        self.flow.data["diagnostics"] = "x" * 70000
        body = self.decision()
        view = self.request("/preview", {"token": body["token"]})
        self.assertIn("truncated", view["review"]["diagnostics"])
        self.flow.data["diagnostics"] += "y"
        self.request("/decide", body, 409)
        self.assertFalse(self.flow.calls)

    def test_missing_or_duplicated_authority_headers(self):
        body = json.dumps(self.decision()).encode()
        origin = "http://" + self.host
        for origins, hosts in (([], [self.host]), ([origin] * 2, [self.host]),
                               ([origin], [self.host] * 2)):
            with closing(http.client.HTTPConnection(self.host, timeout=3)) as conn:
                conn.putrequest("POST", "/decide", skip_host=True)
                for value in hosts:
                    conn.putheader("Host", value)
                for value in origins:
                    conn.putheader("Origin", value)
                conn.putheader("Content-Type", "application/json")
                conn.putheader("Content-Length", len(body))
                conn.endheaders(body)
                self.assertEqual(conn.getresponse().status, 403)
        self.assertFalse(self.flow.calls)

    def test_preview_failure_invalidates_ticket(self):
        body = self.decision()
        self.flow.data["observed"] = "false"
        self.request("/preview", {"token": body["token"]}, 503)
        self.flow.data["observed"] = True
        self.request("/decide", body, 409)
        self.assertFalse(self.flow.calls)

    def test_decision_recheck_failure_invalidates_ticket(self):
        body = self.decision()
        preview = self.flow.preview

        def fail():
            raise RuntimeError("private")

        self.flow.preview = fail
        self.request("/decide", body, 503)
        self.flow.preview = preview
        self.request("/decide", body, 409)
        self.assertFalse(self.flow.calls)


if __name__ == "__main__":
    unittest.main()
