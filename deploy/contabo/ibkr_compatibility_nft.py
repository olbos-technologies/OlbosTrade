"""Scoped nft guard planning and recovery contract, with no live write runner.

Only a disposable scratch namespace is mutated by this module. The production
adapter must supply verified observations, identity and quarantine checks, and
an authorized command runner before this can be used. Initial installation
deliberately refuses pre-existing owned tables; their provenance is unknown.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
import re
import subprocess
import sys

import ibkr_br_netfilter_candidate as candidate
import ibkr_compatibility_plan as planner
import ibkr_guard
import ibkr_namespace_policy as namespace

HOST = (("inet", "olbos_ibkr_guard"), ("bridge", "olbos_ibkr_l2"))
NS = (("inet", "olbos_ibkr_namespace"),)
TABLES = HOST + NS
LIVE_APPLY_ENABLED = False
SAFE_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}
SCRATCH = r"""
import json, os, subprocess, sys
if os.readlink("/proc/self/ns/net") == sys.argv[1]:
    raise SystemExit("not a disposable namespace")
data = json.load(sys.stdin)
if data["tables"] not in [[["inet","olbos_ibkr_guard"],["bridge","olbos_ibkr_l2"]],
                          [["inet","olbos_ibkr_namespace"]]]:
    raise SystemExit("unexpected scope")
def run(*args, input=None):
    return subprocess.run(args, input=input, check=True, capture_output=True,
                          text=True, timeout=10).stdout
if [x["ifname"] for x in json.loads(run("ip","-j","link","show"))] != ["lo"]:
    raise SystemExit("unexpected interfaces")
if any("table" in x for x in json.loads(run("nft","-j","list","tables"))["nftables"]):
    raise SystemExit("unexpected existing table")
run("nft","-f","-",input=data["policy"])
actual = json.loads(run("nft","-j","list","tables"))["nftables"]
if sorted([x["table"]["family"], x["table"]["name"]] for x in actual if "table" in x) != sorted(data["tables"]):
    raise SystemExit("unexpected resulting table set")
docs = [json.loads(run("nft","-j","list","table",family,name)) for family,name in data["tables"]]
print(json.dumps(docs))
"""


def _doc_fingerprint(key, doc):
    """Validate that each JSON item belongs to the one requested table."""
    family, name = key
    if not isinstance(doc, dict) or not isinstance(doc.get("nftables"), list):
        raise ValueError("invalid guard documentation")
    tables = 0
    for item in doc["nftables"]:
        if not isinstance(item, dict) or len(item) != 1:
            raise ValueError("invalid guard item")
        kind, payload = next(iter(item.items()))
        if kind == "metainfo":
            continue
        if not isinstance(payload, dict) or payload.get("family") != family:
            raise ValueError("foreign guard family")
        if kind == "table":
            if payload.get("name") != name:
                raise ValueError("foreign table")
            tables += 1
        elif payload.get("table") != name:
            raise ValueError("foreign rule or object")
    if tables != 1:
        raise ValueError("guard table missing or duplicated")
    return ibkr_guard.fingerprint(doc)


def snapshot_fingerprints(docs):
    """None means positively confirmed absent by the caller, not a failed read."""
    if not isinstance(docs, dict) or set(docs) != set(TABLES):
        raise ValueError("incomplete exact guard snapshot")
    return tuple(None if docs[key] is None else _doc_fingerprint(key, docs[key]) for key in TABLES)


def _combined(docs):
    return ibkr_guard.fingerprint({"nftables": [entry for doc in docs for entry in doc["nftables"]]})


@dataclass(frozen=True)
class GuardProof:
    plan_digest: str
    per_table: tuple[str, str, str]
    combined: tuple[str, str]


def _check_render(plan):
    ident = json.loads(plan.identity_json)
    actual, records = ident["endpoints"], ident["records"]
    rendered = candidate.render(records, actual, actual)
    roles = {"diag": actual["backend"], "gateway": actual["gateway"]}
    host = planner._replace("inet", "olbos_ibkr_guard", rendered["inet_guard"]) + rendered["l2_guard"]
    ns = planner._replace("inet", namespace.TABLE,
                          namespace.render(records, expected=roles, actual=roles, interface=ident["interface"]))
    if host != plan.host_nft or ns != plan.namespace_nft:
        raise ValueError("guard text differs from renderer")


def expected_proof(plan, *, run=subprocess.run, readlink=os.readlink):
    """Compute expectations only in separate, empty namespaces; never on host."""
    _check_render(plan)
    parent = readlink("/proc/self/ns/net")
    if not isinstance(parent, str) or not re.fullmatch(r"net:\[[1-9][0-9]*\]", parent):
        raise ValueError("parent namespace unavailable")
    docs = {}
    groups = []
    for keys, policy in ((HOST, plan.host_nft), (NS, plan.namespace_nft)):
        result = run(["unshare", "--net", "--", sys.executable, "-I", "-c", SCRATCH, parent],
                     input=json.dumps({"tables": keys, "policy": policy}), text=True, capture_output=True,
                     timeout=60, env=SAFE_ENV)
        if result.returncode != 0:
            raise ValueError("isolated guard render failed")
        group = json.loads(result.stdout)
        if not isinstance(group, list) or len(group) != len(keys):
            raise ValueError("incomplete scratch output")
        for key, doc in zip(keys, group):
            _doc_fingerprint(key, doc)
            docs[key] = doc
        groups.append(_combined(group))
    return GuardProof(plan.digest, snapshot_fingerprints(docs), tuple(groups))


def _state(plan, proof, docs):
    if (proof.plan_digest != plan.digest or len(proof.per_table) != 3 or len(proof.combined) != 2
            or not all(isinstance(v, str) and re.fullmatch(r"[0-9a-f]{64}", v) for v in (*proof.per_table, *proof.combined))):
        raise ValueError("proof belongs to another plan or is malformed")
    seen = snapshot_fingerprints(docs)
    # Host tables must be absent together or installed together in one atomic
    # transaction. An unexpected partial state cannot establish ownership.
    if seen[:2] not in ((None, None), proof.per_table[:2]) or seen[2] not in (None, proof.per_table[2]):
        raise ValueError("unexpected or unowned guard state")
    return seen


def initial_absent(plan, proof, docs):
    if _state(plan, proof, docs) != (None, None, None):
        raise ValueError("reserved guard tables already exist")


def expected_installed(plan, proof, docs):
    if _state(plan, proof, docs) != proof.per_table:
        raise ValueError("guard installation incomplete")
    combined = (_combined([docs[k] for k in HOST]), _combined([docs[k] for k in NS]))
    if combined != proof.combined:
        raise ValueError("combined fingerprint mismatch")
    return combined


def recovery_batches(plan, proof, docs):
    """Return exact inverse nft texts, never execute them.

    Re-read identity, verified quarantine and the state before AND after
    each transaction; abort on drift. Never restore arbitrary prior text.
    Only the initial-absent installer can use these batches, when its own
    attempted write is recorded and the current tables match its proof.
    """
    seen = _state(plan, proof, docs)
    batches = []
    if seen[2] is not None:
        batches.append(("namespace", "delete table inet olbos_ibkr_namespace\n"))
    if seen[:2] != (None, None):
        batches.append(("host", "delete table inet olbos_ibkr_guard\ndelete table bridge olbos_ibkr_l2\n"))
    return tuple(batches)


def capture(plan, *, read=subprocess.run, readlink=os.readlink):
    """Read only the exact scoped tables, with positive absence proof.

    A successful nft table-list observation establishes absence. An error
    from a table-specific read (including nsenter failure) never does.
    The holder process/namespace identity must be revalidated by the outer
    transaction; this reader additionally checks it before and after.
    """
    ident = json.loads(plan.identity_json)
    pid, netns = ident["holder_pid"], ident["holder_netns"]
    if not isinstance(pid, str) or not re.fullmatch(r"[1-9][0-9]{1,6}", pid) or int(pid) <= 1:
        raise ValueError("holder PID not verified")
    if not isinstance(netns, str) or not re.fullmatch(r"net:\[[1-9][0-9]*\]", netns):
        raise ValueError("holder namespace not verified")
    prefix = ["nsenter", "-t", pid, "-n"]

    def check_namespace():
        own = readlink("/proc/self/ns/net")
        if (not isinstance(own, str) or not re.fullmatch(r"net:\[[1-9][0-9]*\]", own)
                or readlink(f"/proc/{pid}/ns/net") != netns or own == netns):
            raise ValueError("holder namespace identity changed")

    def read_json(args):
        r = read(args, capture_output=True, text=True, timeout=30, env=SAFE_ENV)
        if r.returncode != 0:
            raise ValueError("guard observation unavailable")
        doc = json.loads(r.stdout)
        if not isinstance(doc, dict) or not isinstance(doc.get("nftables"), list):
            raise ValueError("invalid nft observation")
        return doc

    def present(pref, keys):
        entries = read_json(pref + ["nft", "-j", "list", "tables"])["nftables"]
        found = set()
        for item in entries:
            if not isinstance(item, dict) or len(item) != 1:
                raise ValueError("malformed table list")
            if "metainfo" in item:
                continue
            table = item.get("table")
            if not isinstance(table, dict) or not all(isinstance(table.get(k), str) for k in ("family", "name")):
                raise ValueError("malformed table declaration")
            key = (table["family"], table["name"])
            if key in found:
                raise ValueError("duplicate table declaration")
            found.add(key)
        return found.intersection(keys)

    def once():
        check_namespace()
        docs = {}
        for pref, keys in (([], HOST), (prefix, NS)):
            observed = present(pref, keys)
            for key in keys:
                docs[key] = read_json(pref + ["nft", "-j", "list", "table", *key]) if key in observed else None
            if present(pref, keys) != observed:
                raise ValueError("guard table membership drifted")
        check_namespace()
        snapshot_fingerprints(docs)
        return docs

    first = once()
    second = once()
    if snapshot_fingerprints(first) != snapshot_fingerprints(second):
        raise ValueError("guard fingerprints drifted")
    return second
