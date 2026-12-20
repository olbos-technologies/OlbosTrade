"""Read-only fresh Gateway seed verifier: no real Docker calls."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy/contabo"))
import gateway_seed_verify as v
import gateway_start as gs

CID = "a" * 64
NAME = "gateway_settings"
SRC = "/var/lib/docker/volumes/gateway_settings/_data"
MOUNT = {"Type": "volume", "Destination": v.lab.JTS_DIR, "Name": NAME, "Source": SRC, "RW": True}


class SeedFileTests(unittest.TestCase):
    def test_exact_content_and_inode(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "jts.ini"
            p.write_bytes(v.EXPECTED)
            p.chmod(0o644)
            first = v.exact_seed(str(p))
            self.assertIsNotNone(first)
            p.write_bytes(v.EXPECTED.replace(b"usr", b"eur"))
            self.assertIsNone(v.exact_seed(str(p)))
            p.write_bytes(v.EXPECTED + b"extra")
            self.assertIsNone(v.exact_seed(str(p)))
            p.write_bytes(v.EXPECTED)
            p.chmod(0o666)
            self.assertIsNone(v.exact_seed(str(p)))
            p.chmod(0o644)
            os.link(p, Path(d) / "hard")
            self.assertIsNone(v.exact_seed(str(p)))
            (Path(d) / "hard").unlink()
            (Path(d) / "sym").symlink_to(p)
            self.assertIsNone(v.exact_seed(str(Path(d) / "sym")))
            p.unlink()
            os.mkfifo(p)
            self.assertIsNone(v.exact_seed(str(p)))

    def test_parent_symlink_refused(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "real").mkdir()
            (root / "real" / "jts.ini").write_bytes(v.EXPECTED)
            (root / "link").symlink_to(root / "real", target_is_directory=True)
            self.assertIsNone(v.exact_seed(str(root / "link" / "jts.ini")))

    def test_missing_or_malformed(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "jts.ini"
            self.assertIsNone(v.exact_seed(str(p)))
            p.write_bytes(v.EXPECTED.replace(b"[Communication]", b"[Logon]"))
            self.assertIsNone(v.exact_seed(str(p)))


class InspectTests(unittest.TestCase):
    def verify(self, mounts=None, status="created", image=v.lab.IMAGE, meta=None, cid=CID, stamp=(1, 2)):
        calls = []
        def read(argv):
            calls.append(argv)
            if argv == v.gate.DOCKER + ["volume", "inspect", "-f", v.gate.VOLUME_FORMAT, NAME]:
                value = json.dumps(meta if meta is not None else ["local", None, SRC])
            else:
                assert argv[:4] == v.gate.DOCKER + ["inspect"] and argv[-1] == CID
                value = {"{{.Id}}": CID, "{{.State.Status}}": status, "{{.Config.Image}}": image,
                         "{{json .Mounts}}": json.dumps([MOUNT] if mounts is None else mounts)}[argv[5]]
            return subprocess.CompletedProcess(argv, 0, value, "")
        with patch.object(v, "exact_seed", return_value=stamp) as read_seed:
            result = v.verify(read, cid)
            if result:
                read_seed.assert_called_once_with(SRC + "/jts.ini")
            return result, calls

    def test_valid_bound_read_and_drift(self):
        digest, calls = self.verify()
        self.assertRegex(digest, r"^[a-f0-9]{64}$")
        self.assertNotEqual(digest, self.verify(stamp=(1, 3))[0])
        self.assertTrue(all(c[3] in ("inspect", "volume") for c in calls))

    def test_refusals(self):
        cases = [
            {"mounts": []}, {"mounts": [MOUNT, dict(MOUNT, Destination="/home")]},
            {"mounts": [MOUNT, dict(MOUNT, Destination=v.lab.JTS_DIR + "/jts.ini")]},
            {"mounts": [dict(MOUNT, Type="bind")]}, {"mounts": [dict(MOUNT, RW=False)]},
            {"mounts": [dict(MOUNT, Source="/other")]},
            {"meta": ["local", {"device": "/"}, SRC]}, {"status": "running"},
            {"image": "wrong"}, {"cid": CID[:12]}, {"stamp": None},
        ]
        for case in cases:
            with self.subTest(case=case):
                self.assertIsNone(self.verify(**case)[0])


class ChangeDuringReadTests(unittest.TestCase):
    """The container must still be the same, never-started one AFTER the settings file was read."""

    def run_verify(self, flip):
        state = {"Id": CID, "status": "created"}

        def read(argv):
            if argv == v.gate.DOCKER + ["volume", "inspect", "-f", v.gate.VOLUME_FORMAT, NAME]:
                value = json.dumps(["local", None, SRC])
            else:
                value = {"{{.Id}}": state["Id"], "{{.State.Status}}": state["status"], "{{.Config.Image}}": v.lab.IMAGE,
                         "{{json .Mounts}}": json.dumps([MOUNT])}[argv[5]]
            return subprocess.CompletedProcess(argv, 0, value, "")

        def seed_read(path):
            flip(state)
            return (1, 2)
        with patch.object(v, "exact_seed", side_effect=seed_read):
            return v.verify(read, CID)

    def test_unchanged_container_verifies(self):
        self.assertRegex(self.run_verify(lambda s: None), r"^[a-f0-9]{64}$")

    def test_started_or_replaced_during_the_read_refuses(self):
        self.assertIsNone(self.run_verify(lambda s: s.update(status="running")))
        self.assertIsNone(self.run_verify(lambda s: s.update(status="exited")))
        self.assertIsNone(self.run_verify(lambda s: s.update(Id="b" * 64)))


class StartIntegrationTests(unittest.TestCase):
    def test_prestart_requires_seed_and_binds_activation(self):
        pinned = dict.fromkeys(gs.PINNED_KEYS, "value")
        pinned.update(gateway_id=CID, holder_pid="1234")
        gate_result = SimpleNamespace(pinned=pinned, results={v.gate.START_LABEL: False})
        with patch.object(gs.gate, "gate_stable", return_value=gate_result):
            with patch.object(gs, "seed_verify", return_value=None):
                bad, _ = gs._verified(None, {}, 0, os.lstat, lambda _: "net:[123]")
                self.assertIn("fresh settings seed on selected Gateway volume is unverified", bad)
            with patch.object(gs, "seed_verify", return_value="1" * 64) as verifier:
                bad, first = gs._verified(None, {}, 0, os.lstat, lambda _: "net:[123]")
                self.assertFalse(bad)
                verifier.assert_called_once_with(None, CID)
            with patch.object(gs, "seed_verify", return_value="2" * 64):
                bad, second = gs._verified(None, {}, 0, os.lstat, lambda _: "net:[123]")
                self.assertFalse(bad)
            self.assertNotEqual(gs.activation_digest(first, 123), gs.activation_digest(second, 123))
        self.assertIs(gs.START_ENABLED, False)


if __name__ == "__main__":
    unittest.main()
