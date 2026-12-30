import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

import pytest


@pytest.fixture
def source(tmp_path):
    root = Path(__file__).resolve().parents[1]
    mac = tmp_path / "macos"
    for folder in ("Scripts", "Tests", "Sources"):
        shutil.copytree(root / "macos" / folder, mac / folder)
    for name in ("verify.command", "Package.swift", "README.md"):
        shutil.copy(root / "macos" / name, mac / name)
    (tmp_path / "scripts").mkdir()
    shutil.copy(root / "scripts" / "package_mac.py", tmp_path / "scripts")
    return mac


def build(mac):
    return subprocess.run(
        [sys.executable, "scripts/package_mac.py"],
        cwd=mac.parent,
        capture_output=True,
        timeout=15,
        check=False,
    )


def test_only_expected_payload_and_no_overwrite(source):
    (source / "AutoSali-report-local.zip").write_bytes(b"local")
    (source / "Scripts" / ".env").write_bytes(b"local")
    (source / "Sources" / "report.json").write_bytes(b"local")
    assert build(source).returncode == 0
    path = source.parent / "dist" / "AutoSali-Mac-0.6.13.zip"
    original = path.read_bytes()
    with ZipFile(path) as files:
        prefix = "AutoSali-Mac-0.6.13/"
        assert files.testzip() is None
        logo = files.read(prefix + "Sources/AutoSaliCore/Resources/AutoSali.png")
        assert logo.startswith(b"\x89PNG") and logo[16:24] == (1600).to_bytes(4, "big") * 2
        assert b"AutoSali.png" in files.read(prefix + "Scripts/build-mac.sh")
        assert b"NSImage" in files.read(prefix + "Scripts/make-icon.swift")
        manifest = files.read(prefix + "SHA256SUMS").decode().splitlines()
        assert len(manifest) + 1 == len(files.namelist())
        assert files.getinfo(prefix + "verify.command").external_attr >> 16 & 0o100
        for line in manifest:
            digest, name = line.split("  ", 1)
            data = files.read(prefix + name)
            assert data != b"local"
            assert hashlib.sha256(data).hexdigest() == digest
    assert build(source).returncode != 0
    assert path.read_bytes() == original


@pytest.mark.parametrize(
    "change",
    [{"mode": "live"}, {"orderAccess": True}, {"accountVerified": True}, {"account": {}}],
)
def test_no_account_in_review(source, change):
    review = source / "Sources" / "AutoSaliCore" / "Resources" / "review.json"
    review.write_text(json.dumps(json.loads(review.read_text()) | change))
    assert build(source).returncode != 0
    assert not (source.parent / "dist" / "AutoSali-Mac-0.6.13.zip").exists()


def test_no_links_to_external_swift_files(source):
    example = source.parent / "outside.swift"
    example.write_text("outside")
    (source / "Scripts" / "link.swift").symlink_to(example)
    assert build(source).returncode != 0
    assert not (source.parent / "dist" / "AutoSali-Mac-0.6.13.zip").exists()


def test_unified_install_works_without_swiftui_state_macro(source):
    # 仅装 CLT 的 Swift 6.4 / SDK 27 可能不包含 SwiftUIMacros.StateMacro。
    page = (source / "Sources/AutoSali/DemoSessionPage.swift").read_text()
    assert not re.search(r"@State\b", page)
    assert "@ObservedObject var desk: ReleaseDesk" in page
    assert 'op: "installUnified"' in page
    assert "NSOpenPanel" not in page and "3M 研究包" not in page
    consent = (source / "Sources/AutoSali/SessionConsent.swift").read_text()
    assert "resumeExits" in page and "exitsOnly" in consent
    assert "remainingSeconds" in consent and "model.confirmDemo(proposal)" in consent


def test_home_dashboard_bound_to_verified_account(source):
    app = source / "Sources" / "AutoSali"
    page = (app / "DemoSessionPage.swift").read_text()
    home = (app / "DemoHome.swift").read_text()
    assert "status.verified, status.source == .official" in page
    assert 'DisclosureGroup("资金明细与时间记录")' in page
    assert home.count(".fundCard()") == 4 and not re.search(r"@State\b", home)
    assert "ViewThatFits" in home and "GridRow" in home and "TimelineView" in home
    chart = (app / "DemoEquity.swift").read_text()
    assert (
        home.index("metrics(columns: 4)")
        < home.index("DemoEquity(status:")
        < home.index("PortfolioPanel(book:")
    )
    assert "DemoEquity(" not in page and home.count("DemoEquity(") == 1
    assert "DemoAssets" not in home and not (app / "DemoAssets.swift").exists()
    assert "DemoEquityPeriod.allCases" in chart and ".chartXSelection" in chart
    assert "Client().demoEquity(query)" in chart and "回到最新" in chart
    assert "DemoHoldings(status: status, account: account)" in page
    details = home.index('DisclosureGroup("预算与委托明细", isExpanded: $showDetails)')
    assert "private var showDetails = false" in home
    assert (
        home.index("if !legs.isEmpty || status.horizonSeconds != 900 { limits }") < details
        and home.index("if legs.isEmpty && status.horizonSeconds == 900 { limits }") > details
        and 'budget("兜底风险"' in home
        and home.index("book.verificationMessage") < details
    )
    for item in (
        "status.targetSummary",
        "book.cashDetail",
        "status.utilization",
        "item.sizing",
        "item.capsSummary",
        "status.recentOrder",
    ):
        assert home.index(item) > details
    for name in ("portfolio", "scan", "candidates"):
        assert f"demo.{name}" in home


def test_strategy_center_and_brand_are_accessible_before_configuration(source):
    app = source / "Sources" / "AutoSali"
    console = (app / "Console.swift").read_text()
    page = (app / "DemoSessionPage.swift").read_text()
    center = (app / "StrategyLibraryView.swift").read_text()
    assert "AutoSaliLogo(" in console and "Powered by ProvMO 0.x" in console
    assert page.index("StrategyButton(desk: library)") < page.index("if canChooseMode")
    assert 'accessibilityIdentifier("strategy.center")' in center
    assert '.keyboardShortcut("s", modifiers: [.command, .shift])' in center
    assert (
        "accessibilityReduceMotion" in center and "state.options(version: desk.version)" in center
    )
    assert "ForEach(state.versions" in center and "state.unsupported" in center
    updates = (app / "UpdateCenter.swift").read_text()
    assert "StrategyLibraryView(desk: library)" in updates
    assert 'UpdateRequest(op: "checkComponents", channel: .model)' in updates
    assert "catalog.request(for: row)" in updates and "desk.prepareComponent(row)" in updates
    assert "if desk.approval?.request.channel == channel" in updates
    assert "PairedColumns(" in page and "PairedColumns(" in center
