"""Regression tests for the separate, disabled ordinary-app bind role."""
import os
import pathlib
import stat
from types import SimpleNamespace
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "deploy" / "contabo"))
import reviewed_app_bind as app
import management_exception as me


HOST = {"Privileged": False, "NetworkMode": "mcfinancial_default", "IpcMode": "private",
        "Binds": [f"{app.SOURCE}:{app.DEST}:ro"]}
MOUNT = {"Type": "bind", "Source": app.SOURCE, "Destination": app.DEST, "RW": False, "Propagation": "rprivate"}
BASE_MOUNTINFO = "1 0 8:1 / / rw - ext4 /dev/sda1 rw\n"


def row():
    return me.identity("a"*64, app.APP, "b"*64, HOST, {}, [MOUNT])


class AppBindTests(unittest.TestCase):
    def test_exact_config_only(self):
        self.assertTrue(app.exact_config(app.APP, HOST, [MOUNT]))
        for key, value in [("RW", True), ("Propagation", "rshared"), ("Source", "/root"),
                           ("Destination", "/etc"), ("Type", "volume")]:
            self.assertFalse(app.exact_config(app.APP, HOST, [{**MOUNT, key: value}]))
        self.assertFalse(app.exact_config(app.APP, HOST, [MOUNT, MOUNT]))
        self.assertFalse(app.exact_config("other", HOST, [MOUNT]))
        for key, value in [("Privileged", True), ("CapAdd", ["NET_ADMIN"]), ("PidMode", "host"),
                           ("NetworkMode", "container:abc"), ("IpcMode", "container:abc"),
                           ("Devices", ["/dev/sda"]), ("VolumesFrom", ["x"]),
                           ("SecurityOpt", ["seccomp=unconfined"]), ("Binds", ["/:/host:ro"])]:
            self.assertFalse(app.exact_config(app.APP, {**HOST, key: value}, [MOUNT]))

    def test_distinct_roles_and_runtime_proof(self):
        live = row()
        approved = me._rows([{**live, "role": app.ROLE}])
        self.assertIsNotNone(approved)
        self.assertIsNone(me._rows([{**live, "role": me.ROLE}]))
        self.assertIsNone(me._rows([{**live, "name": "unrelated", "role": me.ROLE}]))
        self.assertIsNone(me._rows([{**live, "risks": ["docker_socket"], "role": app.ROLE}]))
        self.assertFalse(me.accepted([live], approved)[0])
        self.assertEqual(me.accepted([live], approved, verified_app_binds={live["id"]}), ({live["id"]}, []))
        changed = {**live, "config_sha256": "f"*64}
        self.assertFalse(me.accepted([changed], approved, verified_app_binds={live["id"]})[0])
        self.assertFalse(me.MANAGEMENT_EXCEPTION_ENABLED)

    def test_mountinfo(self):
        self.assertTrue(app._mounts_clear(app.SOURCE, lambda: BASE_MOUNTINFO))
        for dest in (app.SOURCE, app.SOURCE + "/sub", app.SOURCE + "/space\\040sub"):
            self.assertFalse(app._mounts_clear(app.SOURCE, lambda: BASE_MOUNTINFO + f"2 1 8:1 / {dest} rw - ext4 /dev/sda1 rw\n"))
        for raw in ("", "garbage", "x"* (app.MAX_MOUNTINFO + 1)):
            self.assertFalse(app._mounts_clear(app.SOURCE, lambda: raw))

    def test_metadata_walk(self):
        # Temp directory ancestors in CI are not all root-owned. Isolate the
        # metadata guard while testing real fd traversal and object types.
        with tempfile.TemporaryDirectory() as tmp, patch.object(app, "_safe", return_value=True):
            tree = pathlib.Path(tmp) / "club"
            tree.mkdir()
            f = tree / "file"
            f.write_text("dummy")
            reads = lambda: BASE_MOUNTINFO
            self.assertTrue(app.metadata_safe(str(tree), os.getuid(), reads))
            symlink = tree / "link"
            symlink.symlink_to(f)
            self.assertFalse(app.metadata_safe(str(tree), os.getuid(), reads))
            symlink.unlink()
            os.link(f, symlink)
            self.assertFalse(app.metadata_safe(str(tree), os.getuid(), reads))
            symlink.unlink()
            for mode in (stat.S_IFSOCK, stat.S_IFIFO, stat.S_IFCHR, stat.S_IFBLK, stat.S_IFLNK, stat.S_IFREG | stat.S_ISUID):
                self.assertFalse(app._leaf_safe(SimpleNamespace(st_mode=mode, st_nlink=1)))
            with patch.object(app, "MAX_ENTRIES", 0):
                self.assertFalse(app.metadata_safe(str(tree), os.getuid(), reads))

    def test_owner_and_mode(self):
        with tempfile.NamedTemporaryFile() as f:
            self.assertTrue(app._safe(os.stat(f.name), os.getuid()))
            self.assertFalse(app._safe(os.stat(f.name), os.getuid()+1))
            os.chmod(f.name, 0o666)
            self.assertFalse(app._safe(os.stat(f.name), os.getuid()))


if __name__ == "__main__":
    unittest.main()
