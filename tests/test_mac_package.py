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
    path = source.parent / "dist" / "AutoSali-Mac-0.6.26.zip"
    original = path.read_bytes()
    with ZipFile(path) as files:
        prefix = "AutoSali-Mac-0.6.26/"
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
    assert not (source.parent / "dist" / "AutoSali-Mac-0.6.26.zip").exists()


def test_no_links_to_external_swift_files(source):
    example = source.parent / "outside.swift"
    example.write_text("outside")
    (source / "Scripts" / "link.swift").symlink_to(example)
    assert build(source).returncode != 0
    assert not (source.parent / "dist" / "AutoSali-Mac-0.6.26.zip").exists()


def test_model_selection_works_without_swiftui_state_macro(source):
    # 仅装 CLT 的 Swift 6.4 / SDK 27 可能不包含 SwiftUIMacros.StateMacro。
    page = (source / "Sources/AutoSali/DemoSessionPage.swift").read_text()
    assert not re.search(r"@State\b", page)
    assert "@ObservedObject var desk: ReleaseDesk" in page
    assert 'op: "installUnified"' not in page
    assert "demo.pair.select" not in page and "使用此模型" not in page
    assert "desk.loadInstalledIfNeeded()" in page
    assert "model.demo.pairSelection = item" in page
    assert 'accessibilityIdentifier("demo.pair.seats")' in page
    assert "demo.horizon" not in page and "desk.name(for: status)" in page
    assert "guard hasSession, let status else { return .pair }" in page
    assert "model.demo.mode == sessionMode" in page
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
        and 'budget("备用止损风险"' in home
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
    for name in ("portfolio", "fifteen.scan"):
        assert f"demo.{name}" in home


def test_strategy_center_and_brand_are_accessible_before_configuration(source):
    app = source / "Sources" / "AutoSali"
    console = (app / "Console.swift").read_text()
    page = (app / "DemoSessionPage.swift").read_text()
    center = (app / "ModelStrategy.swift").read_text()
    assert (
        "AutoSaliLogo(" in console
        and "CFBundleVersion" in console
        and "CFBundleShortVersionString" in console
    )
    assert 'DisclosureGroup("离线研究与演练")' not in console
    assert page.index('Button("策略详情")') < page.index("if canChooseMode")
    assert 'accessibilityIdentifier("strategy.center")' in page
    assert '.keyboardShortcut("s", modifiers: [.command, .shift])' in page
    assert "flow.strategy" in center and "status.frozenPair" in center
    assert "state.versions" not in center
    updates = (app / "UpdateCenter.swift").read_text()
    assert "ModelStrategy(desk: desk)" in updates and "ModelStrategy(desk: desk)" in page
    scanner = (app / "DemoWorkspace.swift").read_text()
    assert "status.pairName != nil" in scanner
    assert "resident" not in scanner and "threeScan" not in scanner
    assert "demoObserve($0)" in page
    browser = (app / "DemoObservePage.swift").read_text()
    assert "全部会话" in browser and "query.forModel(scope)" in browser
    flow = (source / "Sources/AutoSaliCore/FlowCheck.swift").read_text()
    assert ".installed" not in flow and 'lookup: "installed"' not in flow
    assert "displayedVersion" not in flow + updates + page
    assert ".before(active.version)" in updates and "result == item" in updates
    assert "flow = result" in updates and "candidate = result" in updates
    assert "配对模型" not in updates + page
    assert "checkComponents" not in updates and "modelPanel" not in updates
    for prompt in ("验证已安装模型", "模型需单独确认", "正在检查模型", "将重新验证此版本", "验证详情"):
        assert prompt not in updates + page
    restore = updates.split("func loadInstalledIfNeeded()", 1)[1].split("func requestFlow(", 1)[0]
    assert "requestFlow()" not in restore and "flowProgress = " not in restore
    assert "select(try await Client().checkFlow(lookup: lookup))" in restore
    assert "!loadingInstalled" in restore and "defer { loadingInstalled = false }" in restore
    assert "guard !modelBusy" in updates and "else if !desk.loadingInstalled" in page
    assert "desk.loadInstalledIfNeeded()" in updates
    assert "flow == nil, candidate == nil, flowProgress == nil" in updates
    assert '.local(saved ?? "")' in restore and ".selected(" not in restore
    assert "mode != .pair && mode != .monitor" in page
    assert "result.manifest == flow?.manifest" in updates
    assert 'Button("检查更新") { desk.requestFlow(latest: true) }' in updates
    for control in ("install", "confirm"):
        assert f'accessibilityIdentifier("model.flow.{control}")' in updates
    assert "if desk.approval?.request.channel == channel" in updates
    assert "PairedColumns(" in page
