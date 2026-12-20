"""peer_risk.labels: the shared, derived classification of host-reaching peers. Pure; never raises."""
from __future__ import annotations

import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "deploy" / "contabo"))
import peer_risk as pr  # noqa: E402

CLEAN = {"Privileged": False, "PidMode": "", "UsernsMode": "", "IpcMode": "private", "UTSMode": "", "CgroupnsMode": "private",
         "NetworkMode": "bridge", "CapAdd": None, "SecurityOpt": None, "Devices": [], "Binds": None}


def hc(**kw):
    return {**CLEAN, **kw}


def labels(host_config=None, mounts=None):
    return pr.labels(CLEAN if host_config is None else host_config, [] if mounts is None else mounts)


def test_an_ordinary_peer_has_no_labels():
    assert labels() == []
    vol = {"Type": "volume", "Source": "/var/lib/docker/volumes/data/_data", "Destination": "/data"}
    assert labels(mounts=[vol, {"Type": "tmpfs", "Destination": "/tmp"}, {"Type": "bind", "Source": "/srv/app/data", "Destination": "/d"}]) == []


@pytest.mark.parametrize("change,label", [
    ({"Privileged": True}, "privileged"), ({"Privileged": None}, "privileged"), ({"PidMode": "host"}, "host_pid"),
    ({"UsernsMode": "host"}, "host_userns"), ({"IpcMode": "host"}, "host_ipc"), ({"UTSMode": "host"}, "host_uts"),
    ({"CgroupnsMode": "host"}, "host_cgroupns"), ({"NetworkMode": "host"}, "host_network"),
    ({"CapAdd": ["SYS_ADMIN"]}, "escape_capability"), ({"CapAdd": ["CAP_SYS_PTRACE"]}, "escape_capability"), ({"CapAdd": ["all"]}, "escape_capability"),
    ({"CapAdd": "SYS_ADMIN"}, "escape_capability"),
    ({"SecurityOpt": ["apparmor=unconfined"]}, "unconfined_security"), ({"SecurityOpt": ["seccomp=unconfined"]}, "unconfined_security"),
    ({"SecurityOpt": ["label=disable"]}, "unconfined_security"), ({"SecurityOpt": ["label:disable"]}, "unconfined_security"),
    ({"SecurityOpt": [5]}, "unconfined_security"), ({"Devices": [{"PathOnHost": "/dev/sda"}]}, "host_device"),
    ({"Binds": ["/var/run/docker.sock:/var/run/docker.sock"]}, "docker_socket"), ({"Binds": ["/:/host:ro"]}, "host_system_mount"),
    ({"Binds": ["/etc:/e"]}, "host_system_mount"), ({"Binds": ["/var/lib/docker:/x"]}, "host_system_mount"),
    ({"Binds": ["/root/.ssh:/k"]}, "management_ssh_key"), ({"Binds": ["/home/a/.ssh/authorized_keys:/k"]}, "management_ssh_key"),
    ({"Binds": ["//run//docker.sock:/s"]}, "docker_socket"), ({"Binds": ["/etc/../etc/x:/e"]}, "host_system_mount"),
])
def test_each_risk_is_derived_from_the_inspect_data(change, label):
    assert label in labels(hc(**change))


@pytest.mark.parametrize("mount,label", [
    ({"Type": "bind", "Source": "/var/run/docker.sock", "Destination": "/var/run/docker.sock"}, "docker_socket"),
    ({"Type": "bind", "Source": "/srv/x", "Destination": "/run/docker.sock"}, "docker_socket"),
    ({"Type": "bind", "Source": "/", "Destination": "/host"}, "host_system_mount"),
    ({"Type": "bind", "Source": "/proc", "Destination": "/p"}, "host_system_mount"),
    ({"Type": "bind", "Source": "/root/.ssh", "Destination": "/k"}, "management_ssh_key"),
    ({"Type": "bind", "Source": "relative", "Destination": "/d"}, "host_system_mount"),
    ({"Type": "volume", "Source": "/srv/elsewhere", "Destination": "/d"}, "opaque_volume"),
    ({"Type": "volume", "Source": None, "Destination": "/d"}, "opaque_volume"),
    ({"Type": "npipe", "Source": "x", "Destination": "/d"}, "opaque_volume"),
])
def test_mount_risks_are_derived(mount, label):
    assert label in labels(mounts=[mount])


def test_labels_are_sorted_unique_and_inside_the_closed_vocabulary():
    out = labels(hc(Privileged=True, PidMode="host", Binds=["/var/run/docker.sock:/s", "/var/run/docker.sock:/t"]),
                 [{"Type": "bind", "Source": "/var/run/docker.sock", "Destination": "/var/run/docker.sock"}])
    assert out == sorted(set(out)) and set(out) <= pr.VOCAB and {"privileged", "host_pid", "docker_socket"} <= set(out)


@pytest.mark.parametrize("bad", [(None, []), ({}, None), ("x", []), (CLEAN, "x"), (CLEAN, [None]), (CLEAN, [{"Type": "bind"}]),
                                 (CLEAN, [{"Destination": 5}]), (hc(Binds=5), []), (hc(Binds=[None]), [])])
def test_unreadable_input_returns_none_or_a_label_and_never_raises(bad):
    out = pr.labels(*bad)
    assert out is None or set(out) <= pr.VOCAB


def test_the_vocabulary_covers_what_the_g4_audit_already_refuses():
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
    import gateway_startup_gate as g
    assert g._ESCAPE_CAPS == pr.ESCAPE_CAPS
    assert {"privileged", "host_pid", "host_userns", "escape_capability", "docker_socket", "host_system_mount", "host_device"} <= pr.VOCAB
    for root in g._PEER_DANGEROUS_ROOTS:
        assert "host_system_mount" in labels(hc(Binds=[f"{root}/x:/m"])), root


VOL = {"Type": "volume", "Name": "app_data", "Source": "/var/lib/docker/volumes/app_data/_data", "Destination": "/data"}


def test_a_named_volume_in_binds_is_not_a_host_path_but_only_when_the_mounts_confirm_it():
    assert labels(hc(Binds=["app_data:/data:rw"]), [VOL]) == []
    assert labels(hc(Binds=["app_data:/data"]), []) == ["host_system_mount"]                      # no matching volume mount: stay conservative
    assert labels(hc(Binds=["other:/data"]), [VOL]) == ["host_system_mount"]                      # a different name
    assert labels(hc(Binds=["app_data:/data"]), [dict(VOL, Type="bind")]) == ["host_system_mount"]
    assert "host_system_mount" in labels(hc(Binds=["../etc:/data"]), [dict(VOL, Name="../etc")])   # a path is never a volume name
    assert "docker_socket" in labels(hc(Binds=["app_data:/data", "/var/run/docker.sock:/s"]), [VOL])
    assert labels(hc(Binds=["app_data:/data"]), [dict(VOL, Source="/srv/elsewhere")]) == ["opaque_volume"]   # the mount itself is still judged


@pytest.mark.parametrize("path", ["/data/coolify/ssh", "/data/coolify/ssh/keys", "/root/.ssh", "/srv/ssh/id_ed25519"])
def test_ssh_key_directories_are_labelled_with_or_without_a_dot(path):
    assert "management_ssh_key" in labels(hc(Binds=[f"{path}:/k"]))
    assert "management_ssh_key" in labels(mounts=[{"Type": "bind", "Source": path, "Destination": "/k"}])
