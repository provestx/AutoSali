#if os(macOS)
  import AutoSaliCore
  import Combine
  import SwiftUI

  @MainActor private final class StrategyDesk: ObservableObject {
    @Published var state: StrategyState?
    @Published var busy = false
    @Published var notice = ""
    @Published var failed = false
    @Published var pending: Approval?

    struct Approval: Identifiable {
      let id = UUID()
      let row: StrategyEntry
      let action: StrategyRequest.Action
      let state: StrategyState

      var verb: String {
        switch action {
        case .install: return "下载安装"
        case .rollback: return "回退选择"
        default: return "选择策略"
        }
      }
    }

    func send(_ request: StrategyRequest, client: StrategyClient) {
      guard !busy else { return }
      busy = true
      failed = false
      notice = ""
      let audit = OperationsAudit.Action(rawValue: request.op.rawValue) ?? .unknown
      OperationsLog.note(.strategy, audit, .started)
      Task {
        defer { busy = false }
        do {
          let snapshot = try await client.run(request)
          state = snapshot
          let selected = request.op == .select || request.op == .rollback
          OperationsLog.note(.strategy, audit, .succeeded,
            version: selected ? snapshot.choice?.rule.version : nil)
          switch request.op {
          case .check:
            notice =
              snapshot.available == 0 ? "已检查，没有可安装的新策略。" : "已检查，有 \(snapshot.available) 项可安装。"
          case .install: notice = "已安装，无需重启。选择保持不变。"
          case .select, .rollback: notice = "已保存下次选择。当前会话保持原策略。"
          case .status: break
          }
        } catch {
          OperationsLog.note(.strategy, audit, .failed)
          failed = true
          notice = (error as? ClientError)?.errorDescription ?? "策略库暂时不可用，请刷新后重试。"
        }
      }
    }
  }

  /// 嵌入模拟会话页。只维护下次偏好，不能发起或恢复会话。
  @MainActor struct StrategyLibraryView: View {
    @StateObject private var desk = StrategyDesk()
    let client: StrategyClient

    let changed: (RunStrategy?) -> Void
    init(
      client: StrategyClient = StrategyClient(),
      changed: @escaping (RunStrategy?) -> Void = { _ in }
    ) {
      self.client = client
      self.changed = changed
    }

    var body: some View {
      Panel("交易策略", "仅限 3 分钟虚拟实验 · Daily 不适用 · 未证明盈利优势") {
        HStack {
          VStack(alignment: .leading, spacing: 4) {
            Text("下次选择").font(.caption).foregroundStyle(.secondary)
            Text(desk.state?.choice?.label ?? "尚未选择").font(.title3.bold())
          }
          Spacer()
          if desk.busy { ProgressView().controlSize(.small) }
          Button("刷新") { desk.send(.status, client: client) }
            .accessibilityIdentifier("strategy.refresh")
          Button("检查新策略") { desk.send(.check, client: client) }
            .buttonStyle(.borderedProminent)
            .accessibilityIdentifier("strategy.check")
        }.padding(12).background(Style.teal.opacity(0.08), in: RoundedRectangle(cornerRadius: 8))
        Text("选好策略后，回到启动区勾选「使用策略库」并选择本场币种上限。已启动的场次不变。")
          .font(.callout).foregroundStyle(.secondary)
        if !desk.notice.isEmpty {
          Text(desk.notice).foregroundStyle(desk.failed ? Style.loss : Style.teal)
            .accessibilityIdentifier("strategy.notice")
        }
        if let state = desk.state {
          Text("AutoSali \(state.app)   ·   " + (state.revision.map { "策略目录 v\($0)" } ?? "本机策略库"))
            .font(.caption).foregroundStyle(.secondary)
          let exits = state.rows.filter { $0.rule.exits && $0.compatible }
          let newest = state.rows.filter { $0.rule.five && !$0.rule.exits && $0.compatible }
          let current = state.rows.filter { $0.rule.multi && !$0.rule.five && $0.compatible }
          if !exits.isEmpty {
            Text("标记价达到止盈或止损线时，后台尝试只减仓退出该币全部余仓。未扣费用与滑点，断线时本机规则可能延迟。原保护和硬风控优先。")
              .font(.callout).foregroundStyle(.secondary)
            section("策略 0.4 · 分档止盈止损 · 可选 1–5 币", rows: exits, state: state)
            DisclosureGroup("原五币组合与回退") { section("五币组合", rows: newest, state: state) }
          } else if !newest.isEmpty {
            section("五币组合 · 可选 1–5 币", rows: newest, state: state)
          }
          let legacy = state.rows.filter { !$0.rule.multi && $0.compatible }
          if current.isEmpty {
            Text("检查新策略可获取支持多币的 2.0.0 规则。").font(.callout)
            section("单仓策略", rows: legacy, state: state)
          } else {
            section("组合策略 · 启动前可选 1–3 币", rows: current, state: state)
            DisclosureGroup("旧版单仓与回退") { section("单仓策略", rows: legacy, state: state) }
          }
          section("暂不兼容", rows: state.rows.filter { !$0.installed && !$0.compatible }, state: state)
        }
        Divider()
        Label("费用与组合约束", systemImage: "shield.lefthalf.filled").font(.headline)
        Text("双边费用对照 10 bp，不含价差、滑点或资金费。低于费用仍可能出现实验信号。").font(.callout)
        Text("每币一个净仓，逐仓、按确认预算、不加仓。正常 / 兜底风险上限为单币 0.5% / 1%，组合 2.5% / 5%。原有风控与熔断优先。")
          .font(.callout).foregroundStyle(.secondary)
      }
      .disabled(desk.busy)
      .onChange(of: desk.state?.token, initial: true) { _, _ in
        changed(desk.state?.choice.map { RunStrategy($0) })
      }
      .fixedSize(horizontal: false, vertical: true)
      .onAppear {
        #if !AUTOSALI_MAC_CHECK
          desk.send(.status, client: client)
        #endif
      }
      // 主窗口已有会话 Alert。独立 sheet 避免策略确认被其覆盖。
      .sheet(item: $desk.pending) { approval in
        let row = approval.row
        VStack(alignment: .leading, spacing: 12) {
          Text(approval.verb + " · " + row.label).font(.title2.bold())
          Text(row.source).foregroundStyle(.secondary)
          Text(row.rule.thresholds)
          Text(row.rule.scope)
          Text("SHA-256 " + row.digest).font(.system(.caption, design: .monospaced))
            .textSelection(.enabled)
          Text(
            approval.action == .install
              ? "仅写入本机策略库，不会自动选择。"
              : "只保存下次选择，当前会话不变。模拟实验须另行确认。")
          Text("仅限 3 分钟虚拟实验，未证明优势。").foregroundStyle(Style.violet)
          Divider()
          HStack {
            Spacer()
            Button("取消") { desk.pending = nil }.keyboardShortcut(.cancelAction)
            Button("确认" + approval.verb) {
              desk.pending = nil
              if let request = try? approval.state.confirmation(approval.action, row: row) {
                desk.send(request, client: client)
              }
            }.buttonStyle(.borderedProminent).accessibilityIdentifier("strategy.confirm")
          }
        }.padding(24).frame(width: 520)
      }
    }

    @ViewBuilder private func section(_ name: String, rows: [StrategyEntry], state: StrategyState)
      -> some View
    {
      if !rows.isEmpty {
        Text(name + " · " + String(rows.count)).font(.subheadline.bold()).foregroundStyle(
          .secondary)
        ForEach(rows) { row in
          card(row, state: state).padding(12)
            .background(Color.primary.opacity(0.035), in: RoundedRectangle(cornerRadius: 8))
            .overlay(
              RoundedRectangle(cornerRadius: 8).strokeBorder(
                state.selected == row.digest ? Style.teal : Color.secondary.opacity(0.16)))
        }
      }
    }

    private func card(_ row: StrategyEntry, state: StrategyState) -> some View {
      let selected = state.selected == row.digest
      let rollback = state.previous == row.digest
      return VStack(alignment: .leading, spacing: 6) {
        HStack {
          Text(row.label).font(.headline)
          if row.newerAvailable { Text("有新版").foregroundStyle(Style.violet) }
          if selected {
            Label("下次已选", systemImage: "checkmark.circle.fill").foregroundStyle(Style.teal)
          }
          Spacer()
          if !row.compatible {
            Text("版本不兼容").foregroundStyle(Style.loss)
          } else if !selected {
            Button(row.installed ? (rollback ? "回退到此策略…" : "选择…") : "下载安装…") {
              desk.pending = .init(
                row: row,
                action: row.installed ? (rollback ? .rollback : .select) : .install, state: state)
            }.accessibilityIdentifier("strategy.\(row.rule.id).\(row.rule.version)")
          }
        }
        Text(row.rule.thresholds).monospacedDigit()
        Text(row.rule.scope + " · 摘要 " + String(row.digest.prefix(12)))
          .font(.caption.bold()).foregroundStyle(Style.teal).help(row.digest)
        Text("\(row.source)  ·  \(row.installed ? "已安装" : "未安装")  ·  \(row.rule.horizonSeconds) 秒")
          .foregroundStyle(.secondary).font(.callout)
        DisclosureGroup("版本与校验信息") {
          VStack(alignment: .leading, spacing: 4) {
            Text("\(row.rule.id)  ·  \(row.rule.engine)  ·  \(row.bytes) 字节")
            Text("适用软件 ≥ \(row.rule.minApp) 且 < \(row.rule.maxAppExclusive)")
            if let commit = row.commit { Text("来源提交 " + commit) }
            Text("SHA-256 " + row.digest).font(.system(.caption, design: .monospaced))
          }.textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
        }.font(.caption)
      }
    }
  }
#endif
