"""Approval-file drafting helper (deploy/contabo/management_approval_draft.py): turns the inventory proposal into the file the audit loads."""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "deploy" / "contabo"))
from test_gateway_startup_gate import UID  # noqa: E402
import management_approval_draft as mad  # noqa: E402
import management_exception as me  # noqa: E402
import management_inventory as mi  # noqa: E402

NOW = 1_800_000_000
ROUTE = b"# route fix\n@reboot root ip route replace default via 10.0.0.1 dev eth0\n"
H = hashlib.sha256(ROUTE).hexdigest()
CRON = mad.APPROVED_CRON


def row(name, n, risks=("docker_socket",)):
    return {"id": f"{n}" * 64, "name": name, "image_id": "b" * 64, "config_sha256": "c" * 64, "risks": sorted(risks)}


PEERS = [row("coolify-proxy", 1), row("coolify", 2, ("management_ssh_key",)),
         row("coolify-sentinel", 3, ("docker_socket", "host_pid", "host_userns", "unconfined_security")), row("mcfinancial-app-1", 4, ("host_system_mount",))]


def proposal(tmp_path, peers=None, mode=0o600, **over):
    peers = PEERS if peers is None else peers
    doc = {"proposal_only": True, "generated": NOW, "peers": peers, "digest": mi.digest(peers)}
    doc.update(over)
    p = tmp_path / "proposal.json"
    p.write_text(json.dumps(doc))
    os.chmod(p, mode)
    return str(p)


def cron(tmp_path, content=ROUTE, mode=0o644):
    p = tmp_path / "staticroute"
    p.write_bytes(content)
    os.chmod(p, mode)
    return str(p)


DIG = mi.digest(PEERS)


def build(tmp_path, prop=None, cron_path=None, sha=H, days=7, digest=DIG, **kw):
    """The helper only lists /etc/cron.d/staticroute; tests point it at a temp file through the approved-path constant."""
    return mad.build(prop or proposal(tmp_path), mad.APPROVED_CRON, sha, digest, days, owner_uid=UID, clock=lambda: NOW, **kw)


@pytest.fixture(autouse=True)
def temp_cron(tmp_path, monkeypatch):
    path = cron(tmp_path)
    monkeypatch.setattr(mad, "APPROVED_CRON", path)
    monkeypatch.setattr(me, "CRON_FILE", re.compile(re.escape(path)))               # the real pattern only accepts /etc/cron* paths
    return path


def test_the_four_approved_peers_and_the_reported_cron_hash_make_a_valid_draft(tmp_path):
    doc, error = build(tmp_path)
    assert error is None and doc["expires"] == NOW + 7 * 86400
    assert doc["decision"] == me.DECISION and [r["name"] for r in doc["peers"]] == sorted(r["name"] for r in PEERS)
    roles = {r["name"]: r["role"] for r in doc["peers"]}
    assert roles == {"coolify": me.ROLE, "coolify-proxy": me.ROLE, "coolify-sentinel": me.ROLE, "mcfinancial-app-1": "reviewed_readonly_app_bind"}
    assert doc["cron_files"] == [{"path": mad.APPROVED_CRON, "sha256": H}]


def test_the_written_draft_reloads_exactly_as_the_audit_reads_it_and_is_never_the_approval_path(tmp_path):
    doc, _ = build(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    os.chmod(out, 0o755)
    path = str(out / "draft.json")
    error, loaded = mad.write(path, doc, owner_uid=UID, clock=lambda: NOW)
    assert error is None and oct(os.stat(path).st_mode & 0o7777) == "0o600"
    peers, cron_rows = loaded
    assert sorted(r["name"] for r in peers.values()) == sorted(mad.APPROVED_NAMES) and cron_rows == {mad.APPROVED_CRON: H}
    assert mad.write(str(out / "draft.json"), doc, owner_uid=UID)[0].startswith("refused: the destination exists")             # never overwritten
    assert mad.write(str(out / "management-exception.json"), doc, owner_uid=UID)[0].startswith("refused: this tool never writes the approval")
    assert mad.write(me.APPROVAL_FILE, doc, owner_uid=UID)[0].startswith("refused: this tool never writes the approval")
    link = out / "link.json"
    link.symlink_to(out / "elsewhere.json")
    assert mad.write(str(link), doc, owner_uid=UID)[0].startswith("refused") and not (out / "elsewhere.json").exists()
    open_dir = tmp_path / "open"
    open_dir.mkdir()
    os.chmod(open_dir, 0o777)
    assert mad.write(str(open_dir / "d.json"), doc, owner_uid=UID)[0].startswith("refused: the destination directory")


def test_a_changed_or_wrong_cron_hash_refuses(tmp_path, temp_cron):
    assert build(tmp_path, sha="0" * 64)[1].startswith("the cron file's SHA-256 is not the one the owner reported")
    pathlib.Path(temp_cron).write_bytes(ROUTE + b"# changed\n")
    os.chmod(temp_cron, 0o644)
    assert "SHA-256" in build(tmp_path)[1]


@pytest.mark.parametrize("content,mode,why", [
    (ROUTE + b"@reboot root docker start ibkr-gateway\n", 0o644, "cannot be accepted"),
    (b"\xff\xfe", 0o644, "cannot be accepted"),
    (ROUTE, 0o666, "not a stable, trusted regular file"),
])
def test_an_untrusted_or_gateway_mentioning_cron_file_refuses(tmp_path, temp_cron, content, mode, why):
    pathlib.Path(temp_cron).write_bytes(content)
    os.chmod(temp_cron, mode)
    assert why in build(tmp_path, sha=hashlib.sha256(content).hexdigest())[1]


def test_only_the_approved_cron_path_is_accepted(tmp_path):
    assert mad.build(proposal(tmp_path), "/etc/cron.d/other", H, DIG, 7, owner_uid=UID)[1] == "only the approved cron file may be listed"


@pytest.mark.parametrize("peers", [
    PEERS[:3], PEERS + [row("another-app", 5)], PEERS[:3] + [row("mcfinancial-app-2", 4)], PEERS + [PEERS[0]],
])
def test_the_proposal_must_name_exactly_the_four_approved_containers(tmp_path, peers):
    error = build(tmp_path, proposal(tmp_path, peers), digest=mi.digest(peers) if len({p["id"] for p in peers}) == len(peers) else DIG)[1]
    assert error is not None and ("not exactly the four approved containers" in error or "no permitted role" in error or "row validators" in error)


def test_a_tampered_or_foreign_proposal_refuses(tmp_path):
    assert "digest does not match its rows" in build(tmp_path, proposal(tmp_path, digest="0" * 64))[1]
    assert "not an inventory proposal" in build(tmp_path, proposal(tmp_path, proposal_only=False))[1]
    bad = [dict(PEERS[0], extra=1)] + PEERS[1:]
    assert "unexpected fields" in build(tmp_path, proposal(tmp_path, bad), digest=mi.digest(PEERS))[1]
    assert "stable, private" in build(tmp_path, proposal(tmp_path, mode=0o644))[1]
    p = tmp_path / "junk.json"
    p.write_text("not json")
    os.chmod(p, 0o600)
    assert "valid JSON" in build(tmp_path, str(p))[1]


def test_the_independently_recorded_digest_must_match_and_have_the_right_shape(tmp_path):
    assert "not the one the owner reviewed" in build(tmp_path, digest="0" * 64)[1]
    for bad in ("", "xyz", DIG.upper(), DIG[:-1], None, 5):
        assert "--expect-proposal-digest must be the 64-hex digest" in build(tmp_path, digest=bad)[1]
    tampered = [dict(PEERS[0], config_sha256="d" * 64)] + PEERS[1:]                  # a self-consistent proposal for a DIFFERENT identity
    assert "not the one the owner reviewed" in build(tmp_path, proposal(tmp_path, tampered))[1]


@pytest.mark.parametrize("bad", [
    dict(PEERS[0], id="not-hex"), dict(PEERS[0], id=5), dict(PEERS[0], risks="docker_socket"), dict(PEERS[0], risks=[5]), dict(PEERS[0], risks=["bogus"]),
    dict(PEERS[0], image_id="b" * 63), dict(PEERS[0], name=None), dict(PEERS[0], config_sha256=None),
])
def test_malformed_rows_refuse_before_any_digest_is_computed(tmp_path, bad):
    peers = [bad] + PEERS[1:]
    p = tmp_path / "raw.json"
    p.write_text(json.dumps({"proposal_only": True, "generated": NOW, "peers": peers, "digest": "0" * 64}))
    os.chmod(p, 0o600)
    doc, error = build(tmp_path, str(p))
    assert doc is None and ("unexpected fields" in error or "row validators" in error)           # refused by the row checks, never by a crash in the digest


def test_duplicate_json_keys_refuse(tmp_path):
    p = tmp_path / "dup.json"
    good = json.dumps({"proposal_only": True, "generated": NOW, "peers": PEERS, "digest": DIG})
    p.write_text(good[:-1] + ', "generated": 1}')
    os.chmod(p, 0o600)
    assert "repeats a key" in build(tmp_path, str(p))[1]


@pytest.mark.parametrize("generated", [NOW - 73 * 3600, NOW + 3600, None, "now", True, 1.5])
def test_a_stale_future_or_malformed_generation_time_refuses(tmp_path, generated):
    assert "not recent" in build(tmp_path, proposal(tmp_path, generated=generated))[1]
    assert build(tmp_path, proposal(tmp_path, generated=NOW - 71 * 3600))[0] is not None
    assert build(tmp_path, proposal(tmp_path, generated=NOW - 100 * 3600), max_age_hours=120)[0] is not None


def test_the_reloaded_approval_must_equal_the_drafted_rows_exactly_not_just_by_name(tmp_path):
    doc, _ = build(tmp_path)
    exact = ({r["id"]: dict(r) for r in doc["peers"]}, {c["path"]: c["sha256"] for c in doc["cron_files"]})
    assert mad.same(doc, exact) is True
    other_id = {k: dict(v) for k, v in exact[0].items()}
    first = next(iter(other_id))
    other_id["9" * 64] = {**other_id.pop(first), "id": "9" * 64}                     # same names, a different valid full id
    assert mad.same(doc, (other_id, exact[1])) is False
    changed = {k: dict(v) for k, v in exact[0].items()}
    changed[first]["config_sha256"] = "e" * 64
    assert mad.same(doc, (changed, exact[1])) is False
    assert mad.same(doc, (exact[0], {CRON: "0" * 64})) is False and mad.same(doc, (exact[0], {})) is False
    assert mad.same(doc, None) is False and mad.same(doc, (exact[0], None)) is False


def test_show_prints_the_rows_and_the_digest_and_writes_nothing(tmp_path):
    lines = mad.show(proposal(tmp_path), owner_uid=UID, clock=lambda: NOW)
    text = "\n".join(lines)
    assert f"proposal digest={DIG}" in text and "coolify-proxy" in text and "1" * 12 in text and "1" * 64 not in text
    assert mad.show(proposal(tmp_path, generated=1), owner_uid=UID, clock=lambda: NOW)[0].startswith("refused: the proposal is not recent")


@pytest.mark.parametrize("days", [0, -1, 15, 100, "7", None, 7.5, True])
def test_the_expiry_is_between_one_and_fourteen_days(tmp_path, days):
    assert build(tmp_path, days=days)[1] == "the expiry must be between 1 and 14 days"
    assert build(tmp_path, days=14)[0]["expires"] == NOW + 14 * 86400


def test_a_row_the_audits_validators_reject_refuses(tmp_path):
    bad = [dict(PEERS[0], risks=["not_a_risk"])] + PEERS[1:]
    assert build(tmp_path, proposal(tmp_path, bad), digest=mi.digest(PEERS))[1] == "a proposal row does not pass the audit's own row validators"


def test_main_needs_root_and_the_helper_never_enables_anything():
    if os.geteuid() != 0:
        assert mad.main(["--proposal", "/x", "--expect-cron-sha256", "0" * 64, "--out", "/y"]) == 2
    src = pathlib.Path(mad.__file__).read_text()
    code = "\n".join(l for l in src.split('"""', 2)[2].splitlines() if not l.lstrip().startswith("#"))
    for banned in ("subprocess", "os.system", "unlink", "remove(", "docker", "nft ", "shutil"):
        assert banned not in code, banned


def test_main_refuses_to_report_success_when_the_reloaded_draft_differs(tmp_path, monkeypatch, capsys):
    doc, _ = build(tmp_path)
    exact = ({r["id"]: dict(r) for r in doc["peers"]}, {c["path"]: c["sha256"] for c in doc["cron_files"]})
    wrong = ({k: dict(v, config_sha256="e" * 64) for k, v in exact[0].items()}, exact[1])
    monkeypatch.setattr(mad.os, "geteuid", lambda: 0)
    monkeypatch.setattr(mad, "build", lambda *a, **k: (doc, None))
    args = ["--proposal", "/x", "--expect-cron-sha256", H, "--expect-proposal-digest", DIG, "--out", str(tmp_path / "out.json")]
    monkeypatch.setattr(mad, "write", lambda *a, **k: (None, wrong))
    assert mad.main(args) == 1 and "does not re-load exactly" in capsys.readouterr().out
    monkeypatch.setattr(mad, "write", lambda *a, **k: (None, exact))
    assert mad.main(args) == 0 and "draft written" in capsys.readouterr().out
    assert mad.main(["--proposal", "/x"]) == 1 and "all required" in capsys.readouterr().out
