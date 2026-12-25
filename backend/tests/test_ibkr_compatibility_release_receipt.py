"""Activation draft, review draft and disabled publication, ending in the real release verifier."""
import functools
import hashlib
import json
import os
import pathlib
import stat
import unittest
from types import SimpleNamespace

import test_ibkr_compatibility_install as base
import gateway_startup_gate as gate
import ibkr_compatibility_receipt as receipt
import ibkr_compatibility_release_receipt as pub
import quarantine_apply as qa


class ReceiptFlowTests(base.InstallFixture):
    def setUp(self):
        super().setUp()
        root = pathlib.Path(self.tmp.name)
        self.review_dir, self.etc = str(root / "review"), root / "etc"
        self.etc.mkdir(mode=0o700)
        self.patch(qa, "FILTER_BASELINE", str(self.etc / "filter-baseline.iptables"))
        self.patch(qa, "FILTER_OWNED", str(self.etc / "filter-owned.iptables"))
        self.patch(qa, "ENDPOINT_BINDING", str(self.etc / "binding.json"))
        self.draft = str(pathlib.Path(self.review_dir) / receipt.DRAFT_NAME)

    def command(self, argv):
        nets = {n["Name"]: n for n in self.host.inputs["networks"]}
        if argv[:len(gate.DOCKER)] == gate.DOCKER and argv[-1] in nets:
            return SimpleNamespace(returncode=0, stdout=json.dumps([nets[argv[-1]]]), stderr="")
        return self.host.command(argv)

    def installed(self):
        out = self.apply(review_dir=self.review_dir)
        self.assertEqual(out.status, "verified_quarantined", out.lines)
        self.assertIn("grants nothing", " ".join(out.lines))
        return out

    def publish(self, **kw):
        defaults = dict(draft=self.draft, ids=self.host.ids, owner_uid=os.geteuid(), readlink=self.host.readlink,
                        run_dir=self.run_dir)
        return pub.publish(self.command, **(defaults | kw))

    def confirm(self):
        return self.publish().lines[0].split()[-1][:12]

    def published(self):
        return sorted(p.name for p in self.etc.iterdir())

    def test_disabled_dry_run_and_wrong_confirm_publish_nothing(self):
        self.assertTrue(receipt.PUBLICATION_ENABLED)
        self.installed()
        self.assertEqual(self.publish().status, "dry_run")
        out = self.publish(execute=True, confirm=self.confirm(), enabled=False)
        self.assertIn("PUBLICATION_ENABLED", " ".join(out.lines))
        self.assertEqual(self.publish(execute=True, confirm="0" * 12, enabled=True).status, "refused")
        self.assertEqual(self.published(), [])

    def test_published_receipt_satisfies_the_release_verifier(self):
        self.installed()
        writes = len(self.host.writes)
        out = self.publish(execute=True, confirm=self.confirm(), enabled=True)
        self.assertEqual(out.status, "published", out.lines)
        for path in self.etc.iterdir():
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o400)
        self.assertEqual(len(self.published()), 3)
        self.assertEqual(len(self.host.writes), writes)          # no rule, and no quarantine, was touched
        policy = out.lines[-1].split("\n", 1)[1] + "\n"
        self.patch(gate, "_read_text", lambda path, *a: policy)
        # The verifier reads namespace links with the real readlink; point it at the synthetic host's.
        self.patch(qa, "verify_endpoint_binding",
                   functools.partial(qa.verify_endpoint_binding, readlink=self.host.readlink))
        problems, verified = qa.verify_state(
            self.command, self.host.ids, owner_uid=os.geteuid(), want_fp=self.quarantine_fp(), expect="present")
        self.assertEqual(problems, [])
        self.assertIsNotNone(verified)

    def quarantine_fp(self):
        return gate._fingerprint_of([self.host.quarantine_tables_template()[k] for k in qa.TABLES])

    def test_drift_after_the_install_refuses_publication(self):
        cases = {
            "endpoint": lambda: self.host.containers[self.host.ids["backend_id"]]["State"].update(StartedAt="2026-12-22T02:00:00Z"),
            "filter": lambda: setattr(self.host, "filter", self.host.filter + "-A UFW -j ACCEPT\n"),
            "guard": lambda: self.host.host_tables.pop(next(iter(self.host.host_tables))),
            "quarantine": lambda: self.host.quarantine_tables.clear(),
        }
        for name, drift in cases.items():
            with self.subTest(name):
                self.setUp()
                self.installed()
                confirm = self.confirm()
                drift()
                out = self.publish(execute=True, confirm=confirm, enabled=True)
                self.assertEqual(out.status, "refused", out.lines)
                self.assertEqual(self.published(), [])

    def test_existing_receipt_is_never_overwritten(self):
        self.installed()
        confirm = self.confirm()
        pathlib.Path(qa.FILTER_OWNED).write_text("earlier")
        out = self.publish(execute=True, confirm=confirm, enabled=True)
        self.assertEqual(out.status, "refused", out.lines)
        self.assertEqual(self.published(), ["filter-owned.iptables"])
        self.assertEqual(pathlib.Path(qa.FILTER_OWNED).read_text(), "earlier")

    def test_edited_or_loose_draft_is_refused(self):
        self.installed()
        confirm = self.confirm()
        os.chmod(self.draft, 0o644)
        self.assertEqual(self.publish(execute=True, confirm=confirm, enabled=True).status, "refused")
        os.chmod(self.draft, 0o600)
        body = json.loads(pathlib.Path(self.draft).read_text())
        original = dict(body)
        body["status"] = "approved"
        self.rewrite(body)
        # Confirmed with the edited file's own digest, so only the content check can refuse it.
        confirm = hashlib.sha256(pathlib.Path(self.draft).read_bytes()).hexdigest()[:12]
        self.assertEqual(self.publish(execute=True, confirm=confirm, enabled=True).status, "refused")
        binding = json.loads(original["fields"]["endpoint_binding"])
        binding["filter_layout"] = "0" * 64
        original["fields"]["endpoint_binding"] = json.dumps(binding, sort_keys=True, separators=(",", ":")) + "\n"
        self.rewrite(original)
        confirm = hashlib.sha256(pathlib.Path(self.draft).read_bytes()).hexdigest()[:12]
        self.assertEqual(self.publish(execute=True, confirm=confirm, enabled=True).status, "refused")
        self.assertEqual(self.published(), [])

    def rewrite(self, body):
        os.chmod(self.draft, 0o600)
        pathlib.Path(self.draft).write_text(json.dumps(body))

    def recreate_gateway(self, new="7" * 64):
        old = self.host.ids["gateway_id"]
        row = self.host.containers.pop(old)
        row["Id"] = new
        self.host.containers[new] = row
        self.host.ids["gateway_id"] = new
        return old, new

    def test_a_recreated_gateway_needs_a_rebound_draft_that_passes_every_live_check(self):
        self.installed()
        new_draft = str(pathlib.Path(self.review_dir) / "rebound.json")
        rebind = functools.partial(pub.rebind_gateway, self.draft, new_draft, owner_uid=os.geteuid())
        with self.assertRaises(ValueError):
            rebind(gateway_id=self.host.ids["gateway_id"])       # unchanged: nothing to rebind
        with self.assertRaises(ValueError):
            rebind(gateway_id=self.host.ids["holder_id"])
        with self.assertRaises(ValueError):                      # never into the directory the release reads
            pub.rebind_gateway(self.draft, str(self.etc / "x"), "7" * 64, owner_uid=os.geteuid())
        self.assertFalse(os.path.exists(new_draft))
        _, new = self.recreate_gateway()
        self.assertEqual(self.publish().status, "refused")       # the old draft names the removed container
        before = json.loads(pathlib.Path(self.draft).read_text())
        rebind(gateway_id=new)
        after = json.loads(pathlib.Path(new_draft).read_text())
        old_binding, binding = (json.loads(b["fields"].pop("endpoint_binding")) for b in (before, after))
        self.assertEqual(before, after)
        self.assertEqual(binding, {**old_binding, "gateway_id": new})
        with self.assertRaises(FileExistsError):
            rebind(gateway_id=new)
        confirm = self.publish(draft=new_draft).lines[0].split()[-1][:12]
        out = self.publish(draft=new_draft, execute=True, confirm=confirm, enabled=True)
        self.assertEqual(out.status, "published", out.lines)
        self.assertEqual(json.loads(pathlib.Path(qa.ENDPOINT_BINDING).read_text())["gateway_id"], new)

    def test_docker_network_changes_need_the_explicit_option_and_then_pass_the_live_checks(self):
        self.installed()
        _, new = self.recreate_gateway()
        rule = "-A DOCKER-FORWARD -i br-dashboard -j ACCEPT"
        self.host.filter += rule + "\n"
        plain, fresh = (str(pathlib.Path(self.review_dir) / n) for n in ("plain.json", "fresh.json"))
        self.assertEqual(pub.rebind_gateway(self.draft, plain, new, owner_uid=os.geteuid()), [])
        self.assertEqual(self.publish(draft=plain).status, "refused")
        changes = pub.rebind_gateway(self.draft, fresh, new, observed=self.host.filter, owner_uid=os.geteuid())
        self.assertEqual(changes, ["added:   " + rule])
        self.assertEqual(self.publish(draft=fresh).status, "dry_run")
        self.host.filter += "-A UFW -j ACCEPT\n"                 # anything after the draft still stops the publication
        self.assertEqual(self.publish(draft=fresh).status, "refused")
        with self.assertRaises(ValueError):
            pub.rebind_gateway(self.draft, str(pathlib.Path(self.review_dir) / "no.json"), new, observed=self.host.filter,
                               owner_uid=os.geteuid())

    def test_a_rebound_draft_for_a_container_that_is_not_there_or_has_started_is_refused(self):
        self.installed()
        _, new = self.recreate_gateway()
        ghost = str(pathlib.Path(self.review_dir) / "ghost.json")
        pub.rebind_gateway(self.draft, ghost, "8" * 64, owner_uid=os.geteuid())
        self.assertEqual(self.publish(draft=ghost).status, "refused")
        rebound = str(pathlib.Path(self.review_dir) / "rebound.json")
        pub.rebind_gateway(self.draft, rebound, new, owner_uid=os.geteuid())
        self.assertEqual(self.publish(draft=rebound).status, "dry_run")
        self.host.containers[new]["State"].update(Status="exited", StartedAt="2026-12-24T23:03:52Z")
        self.assertEqual(self.publish(draft=rebound).status, "refused")

    def test_activation_draft_is_a_draft_the_install_accepts_once_installed(self):
        path = str(pathlib.Path(self.tmp.name) / "draft-activation")
        official = str(self.etc / "compatibility-activation")
        self.host.plan_for_allow = self.plan()
        out = self.call(activation_draft=path, minutes=10, activation_file=official)
        self.assertEqual(out.status, "dry_run", out.lines)
        self.assertFalse(os.path.exists(official))
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o400)
        activate, expires = pathlib.Path(path).read_text().split()
        self.activation = (activate.split("=")[1], int(expires.split("=")[1]))
        self.assertEqual(self.activation[1], base.NOW + 600)
        sealed = next(x for x in out.lines if x.startswith("sealed")).split()[-1]
        self.assertEqual(self.call(execute=True, confirm=sealed[:12], enabled=True,
                                   review_dir=self.review_dir).status, "verified_quarantined")

    def test_activation_draft_refuses_official_location_long_validity_and_overwrite(self):
        official = str(self.etc / "compatibility-activation")
        self.host.plan_for_allow = self.plan()
        existing = pathlib.Path(self.tmp.name) / "existing"
        existing.write_text("keep")
        for path, minutes in ((official, 10), (str(self.etc / "other"), 10), (str(existing), 10),
                              (str(pathlib.Path(self.tmp.name) / "d"), 61), (str(pathlib.Path(self.tmp.name) / "e"), 0)):
            out = self.call(activation_draft=path, minutes=minutes, activation_file=official)
            self.assertEqual(out.status, "dry_run", out.lines)
            self.assertIn("REFUSED", out.lines[-1])
            self.assertNotIn("DRAFT written", " ".join(out.lines))
        self.assertEqual(self.published(), [])
        self.assertEqual(existing.read_text(), "keep")


