"""Static checks on the proposed contract data, not a runtime adapter."""
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
DATA = json.loads(Path(__file__).with_name("admission.json").read_text())
CASES = {c["id"]: c for c in DATA["cases"]}


class ContractVectors(unittest.TestCase):
    def test_control_matrix(self):
        self.assertIn("resource_limits", DATA["requires"]["start"])
        rows = (ROOT / "docs/workbench/contracts.md").read_text().splitlines()
        for op, required in DATA["requires"].items():
            row, = [r for r in rows if r.startswith(f"| {op} |")]
            self.assertEqual(row.split("|")[3].strip().split(", "), required)
            allowed = [c for c in CASES.values() if c["expect"] == "allow"
                       and c["request"]["op"] == op]
            for control in required:
                with self.subTest(op=op, control=control):
                    self.assertTrue(any(
                        c["expect"] == "enforcement_unavailable"
                        and set(DATA["controls"]) - set(c.get("controls", [])) == {control}
                        and any((c["session"], c["request"]) == (ok["session"], ok["request"])
                                for ok in allowed) for c in CASES.values()))

    def test_principal_boundaries(self):
        self.assertEqual(set(DATA["callers"].values()), {"owner", "agent-a", "agent-b"})
        for agent, own, other in [("agent-a", "w1", "w2"), ("agent-b", "w2", "w1")]:
            for target, decision in [(own, "allow"), (other, "forbidden")]:
                self.assertTrue(any(
                    DATA["callers"].get(c["session"]) == agent
                    and c["request"] == dict(version=1, op="inspect", target=target, grant=agent)
                    and c["expect"] == decision for c in CASES.values()))
        for prefix in ("run-", "no-deadline-"):
            group = [CASES[prefix + client] for client in ("cli", "mcp", "browser")]
            for c in group:
                self.assertEqual(DATA["callers"][c["session"]], "owner")
                self.assertEqual(c["request"], group[0]["request"])
    def test_request_shapes(self):
        self.assertEqual(len(CASES), len(DATA["cases"]))
        invalid = set()
        for name, c in CASES.items():
            r = c["request"]
            op = r.get("op")
            fields = {"version", "op", "target", "grant", *DATA["inputs"].get(op, [])}
            floors = {"version": 1, "wall_ms": 1, "after": 0}
            valid = (op in DATA["inputs"] and set(r) == fields and r.get("version") == 1
                     and all((type(v) is int and v >= floors[k]) if k in floors
                             else isinstance(v, str) and v for k, v in r.items()))
            if not valid:
                invalid.add(name)
                self.assertEqual(c["expect"], "invalid_request", name)
            elif c["expect"] == "invalid_request":
                self.assertEqual(op, "events", name)
                self.assertGreater(r["after"], DATA["workspaces"][r["target"]]["last_seq"], name)
        self.assertTrue("future-cursor" in CASES, "missing future cursor")
        future = CASES["future-cursor"]
        self.assertNotIn("future-cursor", invalid)
        self.assertEqual(future["request"], dict(CASES["resume"]["request"], after=5))
        self.assertEqual(future["expect"], "invalid_request")
        self.assertTrue({"unknown-version", "unknown-operation", "missing", "extra",
                         "wrong-type", "zero-wall", "negative-cursor"} <= invalid)

    def test_state_preconditions(self):
        self.assertIn("workspaces", DATA)
        w = DATA["workspaces"]
        for base in ("save", "rollback", "run-cli"):
            allowed = CASES[base]
            op = allowed["request"]["op"]
            foreign = w["w2"]["head"]
            self.assertNotIn(foreign, w["w1"]["revisions"])
            self.assertTrue(any(c["request"] == dict(allowed["request"], head=foreign)
                                and c["session"] == allowed["session"] and c["expect"] == "forbidden"
                                for c in CASES.values()), f"missing foreign head: {op}")
            for error in ("busy", "stale_revision"):
                self.assertTrue(any(c["request"]["op"] == op and c["expect"] == error
                                    for c in CASES.values()))
        for field, collection in [("checkpoint", "checkpoints"), ("from", "revisions"),
                                  ("to", "revisions")]:
            c = CASES["foreign-" + field]
            self.assertEqual(c["expect"], "forbidden")
            self.assertEqual(c["request"]["target"], "w1")
            self.assertIn(c["request"][field], w["w2"][collection])
            self.assertNotIn(c["request"][field], w["w1"][collection])
        self.assertTrue("unknown-head" in CASES)
        unknown = CASES["unknown-head"]
        head = unknown["request"]["head"]
        self.assertFalse(any(head in ws["revisions"] for ws in w.values()))
        self.assertEqual(unknown["request"], dict(CASES["save"]["request"], head=head))
        self.assertEqual(unknown["session"], CASES["save"]["session"])
        self.assertEqual(unknown["expect"], "forbidden")

    def test_stop_loss(self):
        flows = [v for v in DATA.get("lifecycle", []) if v["trigger"] == "tree_stop_lost"]
        self.assertEqual({v["cancel"] for v in flows}, {None, "cancel-no-tree_stop"})
        for v in flows:
            if v["cancel"]:
                case = CASES[v["cancel"]]
                self.assertEqual(case.get("active"), v["active"])
                self.assertEqual(case["expect"], "enforcement_unavailable")
            self.assertEqual(v["expect"]["states"], ["stopping", "unknown"])
            for key in ("internal_stop", "quarantine", "reserved"):
                self.assertIs(v["expect"][key], True)
            self.assertIs(v["expect"]["published"], False)

    def test_control_and_resource_stops(self):
        for trigger in ("offline_lost", "resource_breach"):
            with self.subTest(trigger=trigger):
                flows = [v for v in DATA["lifecycle"] if v["trigger"] == trigger]
                self.assertEqual(len(flows), 1)
                self.assertIsNone(flows[0]["cancel"])
                self.assertEqual(flows[0]["expect"], dict(
                    states=["stopping", "failed"], internal_stop=True,
                    quarantine=False, reserved=False, published=False))

    def test_indeterminate_commit(self):
        flows = [v for v in DATA["lifecycle"] if v["trigger"] == "exit_zero_commit_indeterminate"]
        self.assertEqual(len(flows), 1)
        self.assertEqual(flows[0]["expect"], dict(
            states=["unknown"], internal_stop=False, quarantine=True, reserved=True,
            published="unknown", further_publication_allowed=False))


if __name__ == "__main__":
    unittest.main()
