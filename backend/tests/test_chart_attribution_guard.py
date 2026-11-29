"""The charting library's licence attribution must not be lost.

The charts are drawn by TradingView's Lightweight Charts (Apache 2.0). Its licence asks for an attribution notice and a
link to tradingview.com on a page users can reach. The library's own logo on each chart does that; it may be switched off
only when the credit is shown another way. This reads the frontend source (the frontend's own test environment cannot read
files) and fails if the logo is off without the credit wired into the terminal shell, or if the credit stops linking to
TradingView. See docs/THIRD_PARTY_NOTICES.md.
"""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "frontend" / "src"


def read(rel: str) -> str:
    p = SRC / rel
    assert p.exists(), f"{rel} is missing: the guard would pass vacuously"
    return p.read_text()


def test_the_logo_is_only_off_when_the_credit_is_in_the_shell():
    chart = read("components/CandlestickChart.tsx")
    logo_off = re.search(r"attributionLogo:\s*false", chart) is not None
    shell = read("components/TerminalLayout.tsx")
    credited = "ChartCredit" in shell and re.search(r"<ChartCredit\b", shell) is not None
    assert (not logo_off) or credited, (
        "CandlestickChart switches the library's logo off but TerminalLayout no longer renders <ChartCredit/>: the licence "
        "attribution would be missing. Put the credit back or switch the logo on."
    )


def test_the_credit_is_in_both_the_status_bar_and_the_navigation_menu():
    shell = read("components/TerminalLayout.tsx")
    assert len(re.findall(r"<ChartCredit\b", shell)) >= 2, (
        "the credit must appear in the status bar (hidden on phones) AND in the navigation menu (the phone's menu)"
    )


def test_the_credit_links_to_tradingview_and_names_the_library_and_licence():
    credit = read("components/ChartCredit.tsx")
    assert 'CHART_CREDIT_URL = "https://www.tradingview.com/"' in credit
    assert "Lightweight Charts" in credit
    assert "Apache License 2.0" in credit
    assert 'rel="noopener noreferrer"' in credit


def test_the_notices_file_describes_the_arrangement():
    notes = (ROOT / "docs" / "THIRD_PARTY_NOTICES.md").read_text()
    assert "attributionLogo: false" in notes and "ChartCredit" in notes
