#if os(macOS)
  import AutoSaliCore
  import Combine
  import SwiftUI

  @MainActor final class StrategyDesk: ObservableObject {
    @Published var state: StrategyState?
    @Published var expanded = false
    @Published var version = ""
    @Published var busy = false
    @Published var notice = ""
    @Published var failed = false
    @Published var pending: Approval?
    private let client: StrategyClient

    init(client: StrategyClient = StrategyClient()) { self.client = client }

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

    func refresh() {
      #if !AUTOSALI_MAC_CHECK
        send(.status)
      #endif
    }

    func send(_ request: StrategyRequest) {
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
          let firstLoad = state == nil
          state = snapshot
          if firstLoad || !snapshot.versions.contains(version) || request.op == .check {
            version = (request.op == .check ? nil : snapshot.choice?.rule.version)
              ?? snapshot.versions.first ?? ""
          }
          let selected = request.op == .select || request.op == .rollback
          OperationsLog.note(.strategy, audit, .succeeded,
            version: selected ? snapshot.choice?.rule.version : nil)
          switch request.op {
          case .check:
            notice = snapshot.available == 0
              ? "已检查目录，暂无新策略可安装。" : "目录核验完成，有 \(snapshot.available) 项可安装。"
          case .install: notice = "已安装。点击「选择」可保存为下次策略。"
          case .select, .rollback: notice = "已保存下次选择。当前会话保持原策略。"
          case .status: break
          }
        } catch {
          OperationsLog.note(.strategy, audit, .failed)
          if request.op != .check { state = nil }
          failed = true
          notice = (error as? ClientError)?.errorDescription ?? "策略库暂时不可用，请刷新后重试。"
        }
      }
    }

    func approve(_ proposal: Approval) {
      pending = nil
      guard state?.token == proposal.state.token,
        let request = try? proposal.state.confirmation(proposal.action, row: proposal.row)
      else {
        failed = true
        notice = "目录已变化，请刷新后重新选择。"
        return
      }
      send(request)
    }
  }

  @MainActor struct StrategyButton: View {
    @ObservedObject var desk: StrategyDesk
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
      Button {
        withAnimation(reduceMotion ? nil : .easeOut(duration: 0.18)) {
          desk.expanded.toggle()
        }
        if desk.expanded { desk.refresh() }
      } label: {
        HStack(spacing: 12) {
          Image(systemName: "square.stack.3d.up.fill").font(.system(size: 20))
            .foregroundStyle(Color(red: 0.99, green: 0.80, blue: 0.63))
          VStack(alignment: .leading, spacing: 3) {
            Text("策略中心").font(.system(size: 16, weight: .semibold))
            Text(desk.state?.choice.map { "下次 · " + $0.label } ?? "查看可用版本")
              .font(.callout.monospacedDigit()).foregroundStyle(.white.opacity(0.84))
          }
          Spacer(minLength: 6)
          Image(systemName: "chevron.down").font(.system(size: 12, weight: .semibold))
            .rotationEffect(.degrees(desk.expanded ? 180 : 0))
        }.padding(.horizontal, 17).frame(minWidth: 222, minHeight: 60)
          .fixedSize(horizontal: true, vertical: false)
          .foregroundStyle(.white)
          .background(
            LinearGradient(colors: [Color(red: 0.36, green: 0.22, blue: 0.15),
              Color(red: 0.18, green: 0.11, blue: 0.07)], startPoint: .topLeading, endPoint: .bottomTrailing),
            in: RoundedRectangle(cornerRadius: 14, style: .continuous))
          .overlay(RoundedRectangle(cornerRadius: 14).strokeBorder(.white.opacity(0.16)))
          .contentShape(Rectangle())
      }.buttonStyle(.plain)
        .keyboardShortcut("s", modifiers: [.command, .shift])
        .accessibilityIdentifier("strategy.center")
        .accessibilityLabel("策略中心")
        .accessibilityValue(desk.expanded ? "已展开" : "已收起")
        .help((desk.expanded ? "收起" : "展开") + "策略中心  ⇧⌘S")
    }
  }

  /// 在会话页就地展开，暂停和收尾入口仍可操作。写偏好和启动会话各自确认。
  @MainActor struct StrategyLibraryView: View {
    @ObservedObject var desk: StrategyDesk

    var body: some View {
      Panel("策略中心", "先安装再选择。按策略声明的周期使用，仅限官方模拟。") {
        HStack(spacing: 10) {
          if let state = desk.state, !state.versions.isEmpty {
            Picker("策略版本", selection: $desk.version) {
              ForEach(state.versions, id: \.self) { version in
                Text(version).tag(version)
              }
            }.frame(maxWidth: 260)
          }
          Spacer(minLength: 0)
          if desk.busy { ProgressView().controlSize(.small).accessibilityLabel("正在核验策略") }
          Button("刷新本机") { desk.refresh() }.help("重新读取本机选择")
            .accessibilityIdentifier("strategy.refresh")
          Button("检查远端新策略") { desk.send(.check) }
            .buttonStyle(.borderedProminent).accessibilityIdentifier("strategy.check")
        }
        if !desk.notice.isEmpty {
          Label(desk.notice, systemImage: desk.failed ? "exclamationmark.circle" : "checkmark.circle")
            .foregroundStyle(desk.failed ? Style.loss : Style.teal)
            .fixedSize(horizontal: false, vertical: true).accessibilityIdentifier("strategy.notice")
        }
        if let state = desk.state {
          let items = state.options(version: desk.version)
          let exits = items.first?.rule.exits == true
          if let revision = state.componentRevision {
            Text("参数目录第 \(revision) 版 · 仅保存下次选择")
              .font(.callout).foregroundStyle(.secondary)
          }
          ForEach(state.unsupported ?? [], id: \.digest) { row in
            Label(row.id + " " + row.version + " · " + row.reason, systemImage: "exclamationmark.triangle")
              .foregroundStyle(Style.amber).fixedSize(horizontal: false, vertical: true)
          }
          HStack {
            Label(items.first?.rule.intent == true ? "独立意图策略" : exits ? "分币止盈止损" : "组合 · 最多五席", systemImage: "slider.horizontal.3")
              .font(.headline)
            Text("席位限制同时持有的币数").foregroundStyle(.secondary)
            Spacer()
            Text(state.choice.map { "下次已选 · " + $0.label } ?? "尚未选择").font(.callout.weight(.medium))
          }
          if items.isEmpty {
            Label("本机暂无此版本。点击「检查远端新策略」核对签名目录后，再安装所需档位。", systemImage: "tray")
              .foregroundStyle(.secondary).quietGroup()
          } else {
            PairedColumns(minimum: 345, spacing: 12) {
              ForEach(items) { row in card(row, state: state) }
            }
            if exits || items.first?.rule.intent == true {
              Label("标记价触线后尝试只减仓退出。原保护与硬风控优先，离线或暂停期间请自行核对。", systemImage: "info.circle")
                .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            }
          }
        }
        if desk.state?.choice != nil && desk.expanded {
          HStack {
            Spacer()
            Button("收起策略中心") { desk.expanded = false }
              .accessibilityIdentifier("strategy.collapse")
          }
        }
        DisclosureGroup("费用、风险与适用范围") {
          VStack(alignment: .leading, spacing: 7) {
            Text("双边费用对照 10 bp，未含价差、滑点与资金费。实验信号可能低于费用，尚未证明优势。")
            Text("每币只持一个逐仓净仓，不加仓。单币常规 / 兜底风险上限 0.5% / 1%，组合上限 2.5% / 5%。")
            Text("仅限模拟资金。Daily 不使用此目录，已启动的会话继续按原版执行。")
          }.font(.callout).foregroundStyle(.secondary).lineSpacing(3).quietGroup()
        }
      }
      .disabled(desk.busy)
      .sheet(item: $desk.pending) { approval in
        confirmation(approval)
      }
    }

    private func card(_ row: StrategyEntry, state: StrategyState) -> some View {
      let selected = state.selected == row.digest
      let rollback = state.previous == row.digest
      let shape = RoundedRectangle(cornerRadius: 11, style: .continuous)
      return VStack(alignment: .leading, spacing: 10) {
        HStack {
          Text(row.rule.title).font(.system(size: 15, weight: .semibold))
          if row.installed && !selected { Tag(name: "已安装") }
          if row.newerAvailable { Tag(name: "有新版") }
          Spacer()
          if selected {
            Label("下次已选", systemImage: "checkmark.circle.fill")
              .font(.callout.bold()).foregroundStyle(Style.teal)
          } else {
            Button(row.installed ? (rollback ? "回退…" : "选择…") : "安装…") {
              desk.pending = .init(row: row,
                action: row.installed ? (rollback ? .rollback : .select) : .install, state: state)
            }.accessibilityIdentifier("strategy.\(row.rule.id).\(row.rule.displayVersion)")
              .accessibilityHint(row.label)
          }
        }.frame(minHeight: 26)
        if row.rule.intent {
          Text(row.rule.thresholds).font(.callout)
          if let first = row.rule.validFromMs, let until = row.rule.validUntilMs {
            Text("策略起点 " + DemoSessionStatus.eventTime(first) + " · 截止（不含）" + DemoSessionStatus.eventTime(until))
              .font(.caption).foregroundStyle(.secondary)
          }
        } else {
          StrategyConditions(rule: row.rule)
        }
        Text(row.rule.scope).font(.caption).foregroundStyle(.secondary)
        DisclosureGroup("来源与校验") {
          VStack(alignment: .leading, spacing: 5) {
            Text(row.source)
            if let lower = row.rule.minProtocol, let upper = row.rule.beforeProtocol {
              Text("组件协议 ≥ \(lower) 且 < \(upper) · 逐仓净仓、只减仓退出、不加仓")
            } else if let lower = row.rule.minApp, let upper = row.rule.maxAppExclusive {
              Text("原登记适用软件 ≥ \(lower) 且 < \(upper)")
            }
            Text("规则摘要 " + row.digest)
            if let source = row.sourceDigest { Text("签名源包摘要 " + source) }
          }.font(.caption.monospaced()).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
        }.font(.callout).foregroundStyle(.secondary)
      }
      .padding(14).frame(maxWidth: .infinity, alignment: .leading)
      .background(selected ? Style.teal.opacity(0.055) : Style.inset, in: shape)
      .overlay(shape.strokeBorder(selected ? Style.teal : Style.line, lineWidth: selected ? 1.5 : 1))
    }

    private func confirmation(_ approval: StrategyDesk.Approval) -> some View {
      let row = approval.row
      return VStack(alignment: .leading, spacing: 16) {
        Text(approval.verb + " · " + row.label).font(.title2.bold())
        Text(row.source).foregroundStyle(.secondary)
        if row.rule.intent {
          Text(row.rule.thresholds).font(.callout).fixedSize(horizontal: false, vertical: true).quietGroup()
        } else {
          StrategyConditions(rule: row.rule).quietGroup()
        }
        Text(row.rule.scope + " · 仅限虚拟实验，未证明优势。")
        Text("SHA-256 " + row.digest).font(.system(.caption, design: .monospaced))
          .fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
        Text(approval.action == .install ? "仅安装到本机，不会自动选择。" : "只保存下次选择。当前会话不变，启动需单独确认。")
        Divider()
        HStack {
          Spacer()
          Button("取消") { desk.pending = nil }.keyboardShortcut(.cancelAction)
          Button("确认" + approval.verb) { desk.approve(approval) }
            .buttonStyle(.borderedProminent).accessibilityIdentifier("strategy.confirm")
        }.controlSize(.large)
      }.padding(24).frame(width: 520)
    }
  }

  struct StrategyConditions: View {
    let rule: StrategyRule
    var body: some View {
      VStack(alignment: .leading, spacing: 6) {
        condition("多头", Style.teal, rule.longSignal)
        condition("空头", Style.violet, rule.shortSignal)
        if let exits = rule.exitSummary {
          Divider()
          Text(exits).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
        }
      }.font(.callout.monospacedDigit())
    }
    private func condition(_ name: String, _ color: Color, _ text: String) -> some View {
      HStack(spacing: 12) {
        Text(name).fontWeight(.semibold).foregroundStyle(color)
        Text(text)
      }.accessibilityElement(children: .combine)
    }
  }
#endif
