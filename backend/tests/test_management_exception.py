"""G4 exact-identity management exception (deploy/contabo/management_exception.py + the gate's `management` hook), shipped disabled.

Driven with the gate's own scripted World plus one Coolify-like peer that mounts the Docker socket."""
from __future__ import annotations

import copy
import json
import os
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_gateway_startup_gate import CFG, CID_OTHER, UID, World, files, g, labels  # noqa: E402
import management_exception as me  # noqa: E402
import gateway_start as gs  # noqa: E402

CID_PROXY, FULL_PROXY, IMAGE = "d" * 12, "d" * 64, "e" * 64
NOW = 1_800_000_000
SOCK = {"Type": "bind", "Source": "/var/run/docker.sock", "Destination": "/var/run/docker.sock", "RW": True}
PROXY_HC = {"Privileged": False, "PidMode": "", "CapAdd": None, "UsernsMode": "", "IpcMode": "private", "NetworkMode": "bridge",
            "SecurityOpt": None, "Devices": [], "Binds": ["/var/run/docker.sock:/var/run/docker.sock"], "RestartPolicy": {"Name": "always"}}
PROXY_CFG = dict(CFG, Image="coolify-proxy:latest", Env=["A=1"], Cmd=["proxy"])
GENERIC = ("no container mounts the Docker socket, the host root, a system path or an opaque volume (a container that can reach the host "
           "can start the gateway)")
ESCAPE = "no container can escape to the host (privileged, host pid or user namespace, escape capability)"
EXC = "every host-reaching peer has exactly its reviewed identity and permitted role"


def world(tmp_path, *, hc=None, cfg=None, mounts=None, image=IMAGE):
    w = World(tmp_path)
    w.containers[CID_PROXY] = "coolify-proxy"
    w.inspect.update({
        (CID_PROXY, "{{.Config.Image}}"): "coolify-proxy:latest", (CID_PROXY, "{{json .Config.Labels}}"): json.dumps({"coolify.managed": "true"}),
        (CID_PROXY, "{{json .Mounts}}"): json.dumps([SOCK] if mounts is None else mounts),
        (CID_PROXY, "{{json .HostConfig}}"): json.dumps(hc or PROXY_HC), (CID_PROXY, "{{json .Config}}"): json.dumps(cfg or PROXY_CFG),
        (CID_PROXY, "{{.Id}}"): FULL_PROXY, (CID_PROXY, "{{.Image}}"): "sha256:" + image})
    return w


def live_row(w):
    return me.identity(FULL_PROXY, "coolify-proxy", IMAGE, json.loads(w.inspect[(CID_PROXY, "{{json .HostConfig}}")]),
                       json.loads(w.inspect[(CID_PROXY, "{{json .Config}}")]), json.loads(w.inspect[(CID_PROXY, "{{json .Mounts}}")]))


def approved(w, **over):
    row = {**live_row(w), "role": me.ROLE}
    row.update(over)
    return me._rows([row])


def audit(w, f, approved_rows=None, enabled=True):
    kw = {"management": me, "management_approved": approved_rows} if enabled else {}
    return g.audit(w, f["marker"], owner_uid=UID, cron_dirs=(), crontab_file=f["crontab_file"], boot_paths=(), linger_dir=f["linger_dir"],
                   context_dirs=(), docker_daemon_json=f["docker_daemon_json"], docker_unit_paths=(), **kw)


def failed(res):
    return {k for k, ok in res.results.items() if not ok}


def test_without_the_exception_module_the_audit_is_unchanged(tmp_path):
    w = world(tmp_path)
    f = files(tmp_path, w)
    res = audit(w, f, enabled=False)
    assert GENERIC in failed(res)                                      # the existing refusal of a docker-socket peer, unchanged
    assert res.management == "none"


def test_the_exception_is_enabled_but_without_the_owners_file_it_changes_nothing(tmp_path, monkeypatch):
    assert me.MANAGEMENT_EXCEPTION_ENABLED is True
    monkeypatch.setattr(me, "load_snapshot", lambda: None)             # no, expired, loose or malformed approval file
    kw = g.management_kwargs()
    assert kw == {"management": me, "management_approved": None, "management_cron": None}
    w = world(tmp_path)
    f = files(tmp_path, w)
    res = g.audit(w, f["marker"], owner_uid=UID, cron_dirs=(), crontab_file=f["crontab_file"], boot_paths=(), linger_dir=f["linger_dir"],
                  context_dirs=(), docker_daemon_json=f["docker_daemon_json"], docker_unit_paths=(), **kw)
    assert EXC in failed(res) and GENERIC in failed(res) and "management approval document is valid" in failed(res)
    assert res.management == "none"


def test_enabling_the_exception_enables_nothing_else():
    import cutover_gate
    import firewall_apply
    assert gs.START_ENABLED is False and firewall_apply.APPLY_ENABLED is False and cutover_gate.CUTOVER_AUTHORIZED is False


def test_an_exactly_reviewed_peer_is_accepted_and_nothing_else_is_relaxed(tmp_path):
    w = world(tmp_path)
    f = files(tmp_path, w)
    res = audit(w, f, approved(w))
    assert GENERIC not in failed(res) and ESCAPE not in failed(res) and EXC not in failed(res)
    assert not failed(res), failed(res)
    assert res.management != "none" and len(res.management) == 64
    assert any("accepted by exact identity" in line and line.startswith("[MANUAL]") for line in res.lines)
    assert "d" * 12 not in "\n".join(res.lines)                         # never prints container ids


@pytest.mark.parametrize("change", [
    lambda w: w.inspect.__setitem__((CID_PROXY, "{{.Image}}"), "sha256:" + "f" * 64),                       # an updated image
    lambda w: w.inspect.__setitem__((CID_PROXY, "{{json .Config}}"), json.dumps(dict(PROXY_CFG, Cmd=["other"]))),
    lambda w: w.inspect.__setitem__((CID_PROXY, "{{json .HostConfig}}"), json.dumps(dict(PROXY_HC, PidMode="host"))),
    lambda w: w.inspect.__setitem__((CID_PROXY, "{{json .HostConfig}}"), json.dumps(dict(PROXY_HC, Privileged=True))),
    lambda w: w.inspect.__setitem__((CID_PROXY, "{{json .HostConfig}}"), json.dumps(dict(PROXY_HC, CapAdd=["SYS_ADMIN"]))),
    lambda w: w.inspect.__setitem__((CID_PROXY, "{{json .HostConfig}}"), json.dumps(dict(PROXY_HC, IpcMode="host"))),
    lambda w: w.inspect.__setitem__((CID_PROXY, "{{json .Mounts}}"), json.dumps([SOCK, {"Type": "bind", "Source": "/", "Destination": "/host"}])),
    lambda w: w.inspect.__setitem__((CID_PROXY, "{{.Id}}"), "9" * 64),                                      # a different container
    lambda w: w.containers.__setitem__(CID_PROXY, "coolify-proxy-2"),                                       # a renamed one
])
def test_any_change_to_the_reviewed_peer_voids_the_exception(tmp_path, change):
    w = world(tmp_path)
    f = files(tmp_path, w)
    rows = approved(w)
    change(w)
    res = audit(w, f, rows)
    assert EXC in failed(res) and res.management == "none"


def test_a_risky_peer_that_is_not_approved_is_refused(tmp_path):
    w = world(tmp_path)
    f = files(tmp_path, w)
    other = {"d" * 64: {**live_row(w), "id": "a1" * 32, "role": me.ROLE}}
    res = audit(w, f, other)
    assert EXC in failed(res) and GENERIC in failed(res)
    assert EXC in failed(audit(w, f, None))                              # no approval at all


def test_an_approved_row_with_no_live_risky_peer_refuses(tmp_path):
    w = world(tmp_path)
    f = files(tmp_path, w)
    rows = approved(w)
    w.containers.pop(CID_PROXY)
    assert EXC in failed(audit(w, f, rows))
    # an ordinary (non-risky) peer listed as management is refused too
    w2 = world(tmp_path, hc=dict(PROXY_HC, Binds=None), mounts=[])
    res = audit(w2, f, {FULL_PROXY: {"id": FULL_PROXY, "name": "coolify-proxy", "image_id": IMAGE, "config_sha256": "0" * 64,
                                      "risks": ["docker_socket"], "role": me.ROLE}})
    assert EXC in failed(res)


def test_the_exception_does_not_relax_any_other_check(tmp_path):
    w = world(tmp_path)
    f = files(tmp_path, w)
    rows = approved(w)
    os.remove(f["marker"])
    assert "manual-start marker is a regular file (not a symlink), root-owned, not group/other writable" in failed(audit(w, f, rows))
    w2 = world(tmp_path)
    f2 = files(tmp_path, w2)
    rows2 = approved(w2)
    w2.inspect[(CID_OTHER, "{{json .HostConfig}}")] = json.dumps({"Privileged": True, "PidMode": "", "CapAdd": None})   # another peer escapes
    res = audit(w2, f2, rows2)
    assert ESCAPE in failed(res) or EXC in failed(res)


def test_an_unreadable_peer_refuses_when_the_exception_is_in_use(tmp_path):
    w = world(tmp_path)
    f = files(tmp_path, w)
    rows = approved(w)
    w.inspect[(CID_PROXY, "{{json .Config}}")] = "not json"
    assert EXC in failed(audit(w, f, rows))


def test_the_accepted_set_is_part_of_the_verified_state_and_the_activation(tmp_path):
    w = world(tmp_path)
    f = files(tmp_path, w)
    plain = g.gate(w, **f, owner_uid=UID)
    assert plain.pinned["management"] == "none"
    rows = approved(w)
    with_exc = g.gate(w, **f, owner_uid=UID, management=me, management_approved=rows)
    assert with_exc.pinned["management"] == me.digest(rows) != "none"
    # gate() verifies the management state; gateway_start._verified() adds the
    # namespace identity and the fresh seed receipt before activation.
    gate_only = dict(with_exc.pinned, holder_netns="net:[1]")
    with pytest.raises(KeyError, match="seed"):
        gs.activation_digest(gate_only, NOW)
    pinned = dict(gate_only, seed="1" * 64)
    other = dict(pinned, management="0" * 64)
    assert gs.activation_digest(pinned, NOW) != gs.activation_digest(other, NOW)
    assert gs.activation_digest(pinned, NOW) != gs.activation_digest(dict(pinned, seed="2" * 64), NOW)
    assert "management" in gs.DIGEST_KEYS and "management" in gs.PINNED_KEYS
    assert "seed" in gs.DIGEST_KEYS


# ── the approval file ───────────────────────────────────────────────────────────────────────────────────────────────────

def doc(rows, **over):
    d = {"decision": me.DECISION, "expires": NOW + 3600, "peers": rows}
    d.update(over)
    return d


def write(tmp_path, content, mode=0o600):
    path = tmp_path / "approval.json"
    path.write_text(content if isinstance(content, str) else json.dumps(content))
    os.chmod(path, mode)
    return str(path)


def good_row(**over):
    row = {"id": "a" * 64, "name": "coolify-proxy", "image_id": "b" * 64, "config_sha256": "c" * 64, "risks": ["docker_socket"], "role": me.ROLE}
    row.update(over)
    return row


def load(path, **kw):
    return me.load(path, owner_uid=UID, clock=lambda: NOW, **kw)


def test_a_trusted_current_approval_file_loads(tmp_path):
    rows = load(write(tmp_path, doc([good_row()])))
    assert list(rows) == ["a" * 64] and rows["a" * 64]["risks"] == ["docker_socket"]
    assert load(write(tmp_path, doc([good_row()]), mode=0o400))


@pytest.mark.parametrize("make", [
    lambda t: str(t / "missing"),
    lambda t: write(t, doc([good_row()]), mode=0o644), lambda t: write(t, doc([good_row()]), mode=0o660),
    lambda t: write(t, "not json"), lambda t: write(t, ""), lambda t: write(t, "[]"),
    lambda t: write(t, doc([good_row()], decision="the owner agrees")), lambda t: write(t, doc([good_row()], extra=1)),
    lambda t: write(t, doc([good_row()], expires=NOW)), lambda t: write(t, doc([good_row()], expires=NOW - 1)),
    lambda t: write(t, doc([good_row()], expires=NOW + me.MAX_VALIDITY_SECONDS + 1)), lambda t: write(t, doc([good_row()], expires=True)),
    lambda t: write(t, doc([good_row()], expires="9999999999")), lambda t: write(t, doc([])), lambda t: write(t, doc("x")),
    lambda t: write(t, doc([good_row(), good_row()])), lambda t: write(t, doc([good_row(), good_row(id="d" * 64)])),   # duplicate id / name
    lambda t: write(t, doc([good_row(role="other")])), lambda t: write(t, doc([good_row(risks=[])])),
    lambda t: write(t, doc([good_row(risks=["docker_socket", "docker_socket"])])), lambda t: write(t, doc([good_row(risks=["made_up"])])),
    lambda t: write(t, doc([good_row(id="sha256:" + "a" * 64)])), lambda t: write(t, doc([good_row(image_id="B" * 64)])),
    lambda t: write(t, doc([good_row(name="../x")])), lambda t: write(t, doc([{k: v for k, v in good_row().items() if k != "name"}])),
    lambda t: write(t, doc([good_row(extra=1)])),
])
def test_a_missing_loose_stale_or_malformed_approval_is_no_approval(tmp_path, make):
    assert load(make(tmp_path)) is None


def test_a_symlinked_or_foreign_owned_approval_is_refused(tmp_path):
    real = write(tmp_path, doc([good_row()]))
    link = tmp_path / "link"
    link.symlink_to(real)
    assert load(str(link)) is None
    assert me.load(real, owner_uid=UID + 1, clock=lambda: NOW) is None


def test_main_loads_approvals_only_when_enabled(tmp_path, monkeypatch):
    monkeypatch.setattr(me, "MANAGEMENT_EXCEPTION_ENABLED", False)
    assert g.management_kwargs() == {}                                 # a later disable stops the load altogether
    monkeypatch.setattr(me, "MANAGEMENT_EXCEPTION_ENABLED", True)
    calls = []
    def snapshot():
        calls.append(1)
        return ({"x": 1}, {"/etc/cron.d/x": "a" * 64})
    monkeypatch.setattr(me, "load_snapshot", snapshot)
    assert g.management_kwargs() == {"management": me, "management_approved": {"x": 1}, "management_cron": {"/etc/cron.d/x": "a" * 64}}
    assert calls == [1]


def test_source_never_acts_and_is_not_imported_by_the_gate_itself():
    src = pathlib.Path(me.__file__).read_text()
    code = "\n".join(l for l in src.split('"""', 2)[2].splitlines() if not l.lstrip().startswith("#"))
    for banned in ("subprocess", "os.system", "unlink", "remove(", "write_text", "docker start", "docker stop", "nft"):
        assert banned not in code, banned
    gate_src = pathlib.Path(g.__file__).read_text()
    assert gate_src.count("import management_exception") == 1             # only the lazy, flag-guarded loader


def test_a_peer_whose_mounts_cannot_be_read_refuses_even_with_an_approval(tmp_path):
    w = world(tmp_path)
    f = files(tmp_path, w)
    rows = approved(w)
    w.inspect[(CID_PROXY, "{{json .Mounts}}")] = "not json"
    res = audit(w, f, rows)
    assert EXC in failed(res) and "unreadable" in " ".join(res.lines)


# ── reviewed cron files (a boot entry accepted by exact path and content) ────────────────────────────────────────────

import hashlib  # noqa: E402

ROUTE = b"# route fix\n@reboot root ip route replace default via 10.0.0.1 dev eth0\n"


def cron_world(tmp_path, content=ROUTE, mode=0o644):
    w = world(tmp_path)
    f = files(tmp_path, w)
    d = tmp_path / "cron.d"
    d.mkdir(exist_ok=True)
    entry = d / "staticroute"
    entry.write_bytes(content)
    os.chmod(entry, mode)
    return w, f, d, entry


def cron_audit(w, f, d, cron, rows=None):
    kw = {"management": me, "management_approved": rows, "management_cron": cron}
    return g.audit(w, f["marker"], owner_uid=UID, cron_dirs=(str(d),), crontab_file=f["crontab_file"], boot_paths=(),
                   linger_dir=f["linger_dir"], context_dirs=(), docker_daemon_json=f["docker_daemon_json"], docker_unit_paths=(), **kw)


def cron_label(d):
    return f"no gateway/ibkr/@reboot entry in {d}"


def sha(b):
    return hashlib.sha256(b).hexdigest()


def test_a_boot_entry_is_refused_without_an_approval_and_accepted_with_the_exact_reviewed_file(tmp_path):
    w, f, d, entry = cron_world(tmp_path)
    rows = approved(w)
    assert cron_label(d) in failed(cron_audit(w, f, d, None, rows))                       # the audit's keyword refusal is unchanged
    assert cron_label(d) in failed(cron_audit(w, f, d, {}, rows))
    res = cron_audit(w, f, d, {str(entry): sha(ROUTE)}, rows)
    assert cron_label(d) not in failed(res) and not failed(res), failed(res)
    assert any("cron file(s) with a boot entry accepted by exact content" in line and line.startswith("[MANUAL]") for line in res.lines)
    assert res.management == me.digest(rows, {str(entry): sha(ROUTE)}) != me.digest(rows)


@pytest.mark.parametrize("change", [
    lambda e: e.write_bytes(ROUTE + b"# one more comment\n"),                                # any byte changes the digest
    lambda e: e.write_bytes(ROUTE.replace(b"10.0.0.1", b"10.0.0.2")),
    lambda e: os.chmod(e, 0o666),                                                           # group/other writable: not a trusted file
])
def test_any_change_to_the_reviewed_cron_file_voids_it(tmp_path, change):
    w, f, d, entry = cron_world(tmp_path)
    rows, cron = approved(w), {str(entry): sha(ROUTE)}
    change(entry)
    assert cron_label(d) in failed(cron_audit(w, f, d, cron, rows))


def test_a_reviewed_cron_file_never_covers_the_gateway_words_or_other_files(tmp_path):
    bad = ROUTE + b"@reboot root docker start ibkr-gateway\n"
    w, f, d, entry = cron_world(tmp_path, bad)
    assert cron_label(d) in failed(cron_audit(w, f, d, {str(entry): sha(bad)}, approved(w)))
    w, f, d, entry = cron_world(tmp_path)
    other = d / "other"
    other.write_bytes(ROUTE)
    os.chmod(other, 0o644)
    res = cron_audit(w, f, d, {str(entry): sha(ROUTE)}, approved(w))                       # same bytes, different path: not approved
    assert cron_label(d) in failed(res)


def test_a_symlinked_cron_file_is_never_accepted(tmp_path):
    w, f, d, entry = cron_world(tmp_path)
    real = tmp_path / "real"
    real.write_bytes(ROUTE)
    os.chmod(real, 0o644)
    entry.unlink()
    entry.symlink_to(real)
    assert cron_label(d) in failed(cron_audit(w, f, d, {str(entry): sha(ROUTE)}, approved(w)))


def test_an_approved_cron_file_that_is_not_present_refuses(tmp_path):
    w, f, d, entry = cron_world(tmp_path)
    ghost = {str(d / "gone"): sha(ROUTE), str(entry): sha(ROUTE)}
    assert "every approved cron file is present with exactly the reviewed content" in failed(cron_audit(w, f, d, ghost, approved(w)))


def test_the_cron_exception_is_part_of_the_verified_state(tmp_path):
    w, f, d, entry = cron_world(tmp_path)
    rows = approved(w)
    a = g.gate(w, **{**f, "cron_dirs": (str(d),)}, owner_uid=UID, management=me, management_approved=rows, management_cron={str(entry): sha(ROUTE)})
    b = g.gate(w, **{**f, "cron_dirs": (str(d),)}, owner_uid=UID, management=me, management_approved=rows, management_cron=None)
    assert a.pinned["management"] != b.pinned["management"]


def test_the_cron_rows_are_loaded_only_from_the_trusted_approval_file(tmp_path):
    row = {"path": "/etc/cron.d/staticroute", "sha256": sha(ROUTE)}
    path = write(tmp_path, doc([good_row()], cron_files=[row]))
    assert me.load_cron(path, owner_uid=UID, clock=lambda: NOW) == {row["path"]: row["sha256"]}
    assert load(path)                                                                       # the peers still load
    assert me.load_cron(write(tmp_path, doc([good_row()])), owner_uid=UID, clock=lambda: NOW) == {}
    bad = [None, [], "x", [dict(row, path="/etc/passwd")], [dict(row, path="/etc/cron.d/../shadow")], [dict(row, sha256="zz")],
           [dict(row, extra=1)], [row, row], [{"path": row["path"]}], [row] * 17]
    for cron_files in bad:
        bad_path = write(tmp_path, doc([good_row()], cron_files=cron_files))
        assert me.load_cron(bad_path, owner_uid=UID, clock=lambda: NOW) is None, cron_files
        assert load(bad_path) is None, cron_files
    assert me.load_cron(write(tmp_path, doc([good_row()], cron_files=[row]), mode=0o644), owner_uid=UID, clock=lambda: NOW) is None
    assert me.load_cron(write(tmp_path, doc([good_row()], cron_files=[row], expires=NOW - 1)), owner_uid=UID, clock=lambda: NOW) is None


def test_cron_accepts_is_exact_and_never_raises():
    p = "/etc/cron.d/staticroute"
    assert me.cron_accepts(p, ROUTE, {p: sha(ROUTE)}) is True
    assert me.cron_accepts(p, ROUTE, {p: sha(b"x")}) is False and me.cron_accepts(p, ROUTE, {}) is False and me.cron_accepts(p, ROUTE, None) is False
    assert me.cron_accepts(p, b"\xff\xfe", {p: sha(b"\xff\xfe")}) is False
    assert me.cron_accepts(p, b"#ibkr only a comment\n@reboot root true\n", {p: sha(b"#ibkr only a comment\n@reboot root true\n")}) is True


def test_an_oversized_cron_file_is_never_read_for_acceptance(tmp_path):
    big = ROUTE + b"# " + b"x" * 70000 + b"\n"
    w, f, d, entry = cron_world(tmp_path, big)
    assert cron_label(d) in failed(cron_audit(w, f, d, {str(entry): sha(big)}, approved(w)))



def test_invalid_document_refuses_even_when_no_risky_peers_or_cron(tmp_path):
    w = World(tmp_path)
    f = files(tmp_path, w)
    res = audit(w, f, None)
    assert "management approval document is valid" in failed(res)


def test_bounded_read_handles_short_reads_and_detects_mutation(tmp_path, monkeypatch):
    path = tmp_path / "cron"
    path.write_bytes(ROUTE)
    os.chmod(path, 0o644)
    original = os.read
    monkeypatch.setattr(os, "read", lambda fd, count: original(fd, min(count, 3)))
    assert g._cron_bytes(str(path), UID) == ROUTE

    def changed(fd, count):
        result = original(fd, count)
        path.write_bytes(ROUTE + b"# modified")
        return result
    monkeypatch.setattr(os, "read", changed)
    assert g._cron_bytes(str(path), UID) is None


def test_replacement_after_lstat_refuses(tmp_path, monkeypatch):
    path = tmp_path / "cron"
    replacement = tmp_path / "replacement"
    path.write_bytes(ROUTE)
    replacement.write_bytes(ROUTE)
    original = os.open
    def swapped(name, flags):
        os.replace(replacement, path)
        return original(name, flags)
    monkeypatch.setattr(os, "open", swapped)
    assert g._cron_bytes(str(path), UID) is None


def test_duplicate_json_key_refuses_whole_document(tmp_path):
    data = json.dumps(doc([good_row()]))
    path = write(tmp_path, data[:-1] + ', "cron_files": null, "cron_files": []}')
    assert load(path) is None



def test_ordinary_app_needs_distinct_role_and_live_tree_verification(tmp_path, monkeypatch):
    import reviewed_app_bind as app
    host = {"Privileged": False, "NetworkMode": "mcfinancial_default", "IpcMode": "private",
            "Binds": [f"{app.SOURCE}:{app.DEST}:ro"]}
    mount = {"Type": "bind", "Source": app.SOURCE, "Destination": app.DEST, "RW": False, "Propagation": "rprivate"}
    w = world(tmp_path, hc=host, mounts=[mount])
    w.containers[CID_PROXY] = app.APP
    f = files(tmp_path, w)
    row = me.identity(FULL_PROXY, app.APP, IMAGE, host, PROXY_CFG, [mount])
    assert me._rows([{**row, "role": me.ROLE}]) is None
    rows = me._rows([{**row, "role": app.ROLE}])
    assert rows
    original = g._bind_reason
    monkeypatch.setattr(g, "_bind_reason", lambda source: "dangerous_host_path" if source == app.SOURCE else original(source))
    monkeypatch.setattr(app, "metadata_safe", lambda: False)
    assert EXC in failed(audit(w, f, rows))
    assert GENERIC in failed(audit(w, f, rows))
    monkeypatch.setattr(app, "metadata_safe", lambda: True)
    assert not failed(audit(w, f, rows))
    assert GENERIC in failed(audit(w, f, rows, enabled=False))
    # A newly reviewed fingerprint cannot waive a gain in privileges.
    changed = {**host, "PidMode": "host"}
    w.inspect[(CID_PROXY, "{{json .HostConfig}}")] = json.dumps(changed)
    assert EXC in failed(audit(w, f, rows))
    assert ESCAPE in failed(audit(w, f, rows))
