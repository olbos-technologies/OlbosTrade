"""BROKER_WRITES_ENABLED=host-approval: a root-owned file on the host decides, at every write, for this container and paper only."""
from __future__ import annotations

import os
import time

import pytest

from app.broker import write_guard as wg

OWN = "ab12cd34ef56" + "0" * 52


@pytest.fixture
def host(monkeypatch, tmp_path):
    monkeypatch.setenv(wg.ENV_FLAG, "host-approval")
    monkeypatch.setenv(wg.ENV_MARKER_DIR, str(tmp_path))
    monkeypatch.setenv("IBKR_TRADING_MODE", "paper")
    monkeypatch.setattr(wg, "_APPROVAL_OWNER", os.geteuid())
    monkeypatch.setattr(wg.socket, "gethostname", lambda: OWN[:12])
    wg.reset_refused_count_for_tests()
    return tmp_path / wg.APPROVAL_NAME


def approve(path, backend=OWN, expires=None, mode=0o444):
    path.unlink(missing_ok=True)
    path.write_text(f"backend={backend}\nexpires={int(expires if expires is not None else time.time() + 3600)}\n")
    path.chmod(mode)


def test_the_file_turns_writes_on_and_deleting_it_turns_them_off_at_the_next_write(host):
    assert wg.writes_enabled() is False
    with pytest.raises(wg.BrokerWritesDisabledError):
        wg.require_writes("x")
    approve(host)
    assert wg.writes_enabled() is True
    wg.require_writes("x")
    host.unlink()
    with pytest.raises(wg.BrokerWritesDisabledError):
        wg.require_writes("x")
    assert wg.refused_count() == 2


@pytest.mark.parametrize("change", [
    lambda p: approve(p, backend="f" * 64), lambda p: approve(p, expires=time.time() - 1), lambda p: approve(p, expires=time.time() + 40 * 86400),
    lambda p: approve(p, mode=0o464), lambda p: approve(p, mode=0o446), lambda p: p.write_text(""), lambda p: p.write_text("yes\n"),
    lambda p: p.write_text(f"backend={OWN}\n"), lambda p: p.write_text(f"backend={OWN}\nexpires={int(time.time()) + 60}\nextra=1\n"),
    lambda p: p.write_text(f"expires={int(time.time()) + 60}\nbackend={OWN}\n"), lambda p: p.write_bytes(b"\xff" * 100),
    lambda p: p.write_text(f"backend={OWN[:12]}\nexpires={int(time.time()) + 60}\n"), lambda p: p.mkdir(), lambda p: os.mkfifo(p)])
def test_anything_but_an_exact_current_approval_for_this_container_is_off(host, change):
    change(host)
    assert wg.writes_enabled() is False


def test_a_symlink_another_owner_or_an_unreadable_directory_is_off(host, monkeypatch, tmp_path):
    real = tmp_path / "elsewhere"
    approve(real)
    host.symlink_to(real)
    assert wg.writes_enabled() is False
    host.unlink()
    approve(host)
    monkeypatch.setattr(wg, "_APPROVAL_OWNER", os.geteuid() + 1)
    assert wg.writes_enabled() is False
    monkeypatch.setattr(wg, "_APPROVAL_OWNER", os.geteuid())
    monkeypatch.setenv(wg.ENV_MARKER_DIR, str(tmp_path / "missing"))
    assert wg.writes_enabled() is False


@pytest.mark.parametrize("name,value", [("IBKR_TRADING_MODE", "live"), ("IBKR_TRADING_MODE", ""), (wg.ENV_MARKER_DIR, ""), (wg.ENV_FLAG, "host_approval"),
                                        (wg.ENV_FLAG, "false"), (wg.ENV_FLAG, "")])
def test_a_valid_file_is_not_enough_without_paper_the_directory_and_the_exact_setting(host, monkeypatch, name, value):
    approve(host)
    assert wg.writes_enabled() is True
    monkeypatch.setenv(name, value)
    assert wg.writes_enabled() is False


def test_a_host_name_that_is_not_a_container_id_is_off(host, monkeypatch):
    approve(host)
    for name in ("backend", "", "ab12cd34ef5", "AB12CD34EF56"):
        monkeypatch.setattr(wg.socket, "gethostname", lambda name=name: name)
        assert wg.writes_enabled() is False


def test_startup_accepts_the_marker_in_this_mode_only_and_needs_the_directory(host, monkeypatch, tmp_path):
    (tmp_path / wg.MARKER_NAME).write_text("")
    wg.check_startup()                                     # not approved: starts, watching only
    approve(host)
    wg.check_startup()
    monkeypatch.setenv(wg.ENV_FLAG, "true")
    with pytest.raises(wg.WriteGuardStartupError):
        wg.check_startup()
    monkeypatch.setenv(wg.ENV_FLAG, "host-approval")
    monkeypatch.setenv(wg.ENV_MARKER_DIR, "")
    with pytest.raises(wg.WriteGuardStartupError):
        wg.check_startup()


def test_the_application_never_writes_or_names_the_approval_file_elsewhere():
    app = os.path.join(os.path.dirname(wg.__file__), "..")
    users = [os.path.join(d, f) for d, _, files in os.walk(app) for f in files if f.endswith(".py")
             and "trading-approval" in open(os.path.join(d, f), errors="ignore").read()]
    assert [os.path.basename(u) for u in users] == ["write_guard.py"]
