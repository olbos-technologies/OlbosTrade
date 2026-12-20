import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy" / "contabo"))
import management_exception as me
from shared_management_review import review


def peer(n, name, **host):
    return dict(Id=str(n)*64, Name="/"+name, Image="sha256:"+"a"*64,
                HostConfig={"Privileged": False, **host}, Config={}, Mounts=[])


def capture(rows, when=100, total=None, ids=None):
    return dict(captured_at=when, total=len(rows) if total is None else total,
                container_ids=[r["Id"] for r in rows] if ids is None else ids,
                inspect=copy.deepcopy(rows))


def approved(row):
    return {**me.identity(row["Id"], row["Name"][1:], row["Image"].removeprefix("sha256:"),
                          row["HostConfig"], row["Config"], row["Mounts"]), "role": me.ROLE}


class SharedTrustTests(unittest.TestCase):
    def setUp(self):
        self.peers = [peer(1, "coolify-proxy", Binds=["/var/run/docker.sock:/var/run/docker.sock"]),
                      peer(2, "application")]
        self.approved = [approved(self.peers[0])]

    def result(self, rows=None, after=None, expected=None, names=None):
        rows = self.peers if rows is None else rows
        after = rows if after is None else after
        return review(capture(rows), capture(after, 102),
                      self.approved if expected is None else expected,
                      ["coolify-proxy"] if names is None else names)

    def test_exact_match_is_not_authority(self):
        out = self.result()
        self.assertTrue(out["reviewed_management_matches"])
        self.assertFalse(out["startup_authorized"])
        self.assertFalse(out["cutover_authorized"])

    def test_identity_and_risk_drift(self):
        for field, value in [("Id", "3"*64), ("Name", "/new"), ("Image", "sha256:"+"c"*64),
                             ("Config", {"Env": ["SECRET=value"]}), ("HostConfig", {"Privileged": True})]:
            changed = copy.deepcopy(self.peers)
            changed[0][field] = value
            with self.subTest(field=field):
                self.assertFalse(self.result(changed)["reviewed_management_matches"])
                self.assertFalse(self.result(after=changed)["inventory_consistent"])

    def test_unapproved_risky_ordinary_peer(self):
        for cfg in [{"IpcMode":"host"}, {"UTSMode":"host"}, {"CgroupnsMode":"host"},
                    {"SecurityOpt":["seccomp=unconfined"]}, {"Binds":["/var/lib/docker:/host"]},
                    {"CapAdd":["SYS_ADMIN"]}, {"Privileged":True}]:
            changed = copy.deepcopy(self.peers)
            changed[1]["HostConfig"].update(cfg)
            with self.subTest(cfg=cfg):
                self.assertFalse(self.result(changed)["reviewed_management_matches"])

    def test_completeness_and_distinct_time(self):
        a = capture(self.peers)
        for b in (a, capture(self.peers, 100.5), capture(self.peers[:1], 102, total=2),
                  capture(self.peers[:1], 102, ids=[self.peers[1]["Id"]]),
                  capture([self.peers[0]]*2, 102), capture([], 102)):
            self.assertFalse(review(a, b, self.approved, ["coolify-proxy"])["inventory_consistent"])
        incomplete = capture(self.peers[:1], 100, total=2)
        self.assertFalse(review(incomplete, {**incomplete, "captured_at":102}, self.approved,
                                ["coolify-proxy"])["reviewed_management_matches"])

    def test_expected_names_and_approval_fields(self):
        for names in ([], ["other"], ["coolify-proxy", "application"], ["coolify-proxy"]*2):
            self.assertFalse(self.result(names=names)["reviewed_management_matches"])
        for field, value in [("risks", []), ("image_id", "sha256:"+"a"*64), ("name", True),
                             ("id", 1), ("risks", ["unknown"]), ("name", "application")]:
            expected = [{**self.approved[0], field:value}]
            self.assertFalse(self.result(expected=expected)["reviewed_management_matches"])
        ordinary = {**approved(self.peers[1]), "risks":["docker_socket"]}
        self.assertFalse(self.result(expected=[ordinary], names=["application"])["reviewed_management_matches"])

    def test_malformed_raw_input_and_ordinary_drift(self):
        for field, value in [("HostConfig", None), ("Mounts", [None]), ("Config", 1), ("Name", True)]:
            changed = copy.deepcopy(self.peers)
            changed[1][field] = value
            self.assertFalse(self.result(changed)["reviewed_management_matches"])
        changed = copy.deepcopy(self.peers)
        changed[1]["Config"] = {"Env":["SECRET=value"]}
        self.assertFalse(self.result(after=changed)["inventory_consistent"])

