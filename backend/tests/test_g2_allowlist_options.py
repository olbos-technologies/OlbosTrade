"""The allowlist options document must keep naming what was observed, and the reviewed record must stay primary-only until a decision."""
import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]
DOC = " ".join((ROOT / "deploy/contabo/G2_ALLOWLIST_OPTIONS.md").read_text().split())


def test_the_document_lists_every_observed_name_and_the_open_decisions():
    for name in ("ndc1.ibllc.com", "ndc1-hb1.ibllc.com", "ndc1-hb2.ibllc.com", "gw1-hb99.ibll.com", "api.ibkr.com",
                 "download2.interactivebrokers.com", "cdc1.ibllc.com", "was **not** asked for", "hypothesis", "needs an owner decision",
                 "changes no rule", "Heartbeat/backup hosts stay", "No order is placed", "50589016822"):
        assert name in DOC, name


def test_the_reviewed_record_is_still_primary_only():
    assert json.loads((ROOT / "deploy/contabo/ibkr-destinations.primary.json").read_text()) == [{"hostname": "cdc1.ibllc.com", "ipv4": "8.17.22.31"}]
