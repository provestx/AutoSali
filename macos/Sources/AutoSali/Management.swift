#if os(macOS)
  import AutoSaliCore
  import Combine
  import SwiftUI

  struct RiskView: View {
    @EnvironmentObject var model: ConsoleModel
    var body: some View {
      if let s = model.snapshot {
        Heading(title: "风险与演练", detail: "离线三级熔断只作用于构造案例。这里的平仓与恢复均不操作官方模拟仓位。")
        Button("前往官方模拟盘持仓与收尾") { model.page = .safety }.buttonStyle(.link)
        HStack(spacing: 12) {
          Metric(
            name: "演练熔断", value: levelName(s.level), caption: "当前离线状态",
            tint: (s.level ?? 0) > 0 ? Style.amber : .primary)
          Metric(
            name: "演练持仓", value: model.connected ? "\(s.positions.count) / 5" : "—",
            caption: "含池外余仓与原版仓位")
          Metric(
            name: "待核实委托", value: model.connected ? "\(s.pending.count)" : "—", caption: "发出意图后仍需核实"
          )
        }
        if model.connected, s.checks != nil { DispatchPanel(drill: s.drill) }
        Panel("构造案例", "可载入部分成交案例，核对两道保护，再请求紧急退出。退出意图须另行注入成交才会释放仓位。") {
          if s.positions.isEmpty {
            Text(model.connected ? "当前演练账本无仓位" : "连接本机管理服务后可演练").foregroundStyle(.secondary)
          }
          ForEach(s.positions) { p in
            HStack {
              VStack(alignment: .leading) {
                Text("\(p.symbol) · \(p.side)仓 \(p.qty) 张").fontWeight(.semibold)
                Text("均价 \(p.price)  ·  版本 \(p.version)  ·  已加 \(p.added) 张").foregroundStyle(
                  .secondary)
              }
              Spacer()
              Text("服务止损 \(p.stop)  /  兜底 \(p.backup)").monospacedDigit()
              Tag(
                name: p.protected ? "演练已核实" : "保护待核实", tint: p.protected ? Style.teal : Style.amber)
            }
          }
          ForEach(s.pending) { p in
            Label("\(p.symbol) · \(p.qty) 张 · \(p.reduce ? "只减仓":"新增") · 待核实", systemImage: "clock")
              .foregroundStyle(Style.amber).help(p.id)
          }
          Divider()
          HStack {
            Button("载入持仓案例") { model.perform(.prepare(.exercise, version: nil)) }
              .disabled(!s.positions.isEmpty || s.level != 0)
            Spacer()
            Button("注入退出成交") { model.perform(.prepare(.settle, version: nil)) }
              .disabled(!s.pending.contains { $0.reduce })
            Button("紧急平仓演练", role: .destructive) {
              model.perform(.prepare(.emergency, version: nil))
            }
            .buttonStyle(.borderedProminent).tint(Style.loss).disabled(
              s.positions.isEmpty || !s.pending.isEmpty)
          }.disabled(model.disabled)
        }
        Panel("三级恢复", "冷却满 6 小时后仍保持锁定。须核对无实际余仓和挂单，并再次确认。") {
          if s.cooldown > 0 {
            Label("最低冷却截止  \(Style.date(s.cooldown))", systemImage: "timer")
          }
          HStack {
            Button("载入冷却届满案例") { model.perform(.prepare(.lock, version: nil)) }
              .disabled(s.level != 0 || !s.positions.isEmpty || !s.pending.isEmpty)
            Spacer()
            Button("核对并恢复演练") { model.perform(.prepare(.recover, version: nil)) }
              .disabled(
                s.level != 3 || s.cooldown > s.at || !s.positions.isEmpty || !s.pending.isEmpty)
          }.disabled(model.disabled)
        }
        if let c = model.experiment {
          Panel("组合预算峰值 · \(c.id)", "所选\(model.period)的离线预占峰值，按当时权益计。") {
            meter("正常止损", value: c.normal, cap: 0.025)
            meter("兜底止损", value: c.backup, cap: 0.05)
          }
          Panel("历史熔断 · \(model.period)") { MessageList(items: Array((c.events ?? []).reversed())) }
        }
      }
    }
    func levelName(_ value: Int?) -> String {
      guard model.connected, let value else { return "未连接" }
      return ["正常", "一级", "二级", "三级"][value]
    }
    func meter(_ label: String, value: Double, cap: Double) -> some View {
      HStack {
        Text(label).frame(width: 82, alignment: .leading)
        ProgressView(value: min(value, cap), total: cap).tint(value > cap ? Style.loss : Style.teal)
        Text(Style.percent(value) + " / " + Style.percent(cap)).font(.body.monospacedDigit()).frame(
          width: 134, alignment: .trailing)
      }
    }
  }

  struct ResearchView: View {
    @EnvironmentObject var model: ConsoleModel
    var body: some View {
      Heading(title: "离线组合研究", detail: "每组独立更新仓位与权益 · 修改草稿只影响新的前段试验")
      if let study = model.study {
        Text("当前冻结结果 " + study.period + " · " + Style.date(study.start) + " 至 " + Style.date(study.end))
          .font(.callout).foregroundStyle(.secondary)
      }
      if let study = model.study, !study.cases.isEmpty {
        Panel(
          "冻结九组 · \(study.period)",
          "A、B、C 分别限制单币 / 组合为 25% / 100%、50% / 150%、100% / 200%。1 立即减仓，2 分级处理，3 只冻结。"
        ) {
          Matrix(cases: study.cases, selected: $model.group)
          if study.identicalLimitResults {
            Label("本期九组均未超限，表中指标相同，无法据此选定上限。", systemImage: "info.circle")
              .font(.callout).foregroundStyle(.secondary)
          }
        }
      }
      Panel("候选参数", "当前设置用于离线前段样本。保留期只展示已冻结的结果。") {
        LazyVGrid(
          columns: [GridItem(.adaptive(minimum: 245), spacing: 22)], alignment: .leading,
          spacing: 17
        ) {
          Picker("名义上限组合", selection: $model.draft.group) {
            ForEach(Parameters.groups, id: \.self) { Text($0).tag($0) }
          }
          numberPicker("方向评分线", $model.draft.score, [70, 75, 80], " 分")
          numberPicker("相关性窗口", $model.draft.length, [72, 168], " 小时")
          numberPicker("正相关惩罚", $model.draft.penalty, [10, 20], " 分")
          numberPicker("名单更新", $model.draft.refresh, [6, 24, 168], " 小时")
          numberPicker("候补确认", $model.draft.confirmations, [1, 2], " 期")
          numberPicker("单轮加仓", $model.draft.adds, [0, 1, 2, 4], " 次")
          Picker("限价偏差", selection: $model.draft.capBps) {
            ForEach([10, 20, 30, 50], id: \.self) { i in
              Text(Style.percent(Double(i) / 10000)).tag(i)
            }
          }
        }
        Divider()
        HStack {
          Button("重置草稿") { model.draft = Parameters() }
          Spacer()
          Button("保存草稿") { model.perform(.save(model.draft)) }.disabled(model.disabled)
          Group {
            Button("比较九组") { model.perform(.run(model.draft, grid: true)) }
            Button("回测当前组") { model.perform(.run(model.draft, grid: false)) }.buttonStyle(
              .borderedProminent)
          }.disabled(
            model.disabled || model.snapshot?.jobState == "running"
              || model.snapshot?.researchAvailable == false)
        }
        if model.connected && model.snapshot?.researchAvailable == false {
          Label("未安装历史日包。可保存草稿，运行 history.command 后可重新回测。", systemImage: "externaldrive").font(
            .callout
          ).foregroundStyle(.secondary)
        }
      }
      if let s = model.snapshot, let state = s.jobState {
        Panel("独立任务 #\(s.jobId ?? 0)", "研究任务不占用行情连接。") {
          switch state {
          case "running":
            HStack {
              ProgressView().controlSize(.small)
              Text("正在后台回放前段样本")
            }
          case "complete": Matrix(cases: s.comparisons, selected: $model.group)
          case "interrupted": Text("任务已中断，未采用不完整结果。")
          default: Text("试验失败，请核查研究依赖、数据覆盖与后台日志。")
          }
        }
      }
    }
    func numberPicker(_ label: String, _ selection: Binding<Int>, _ values: [Int], _ unit: String)
      -> some View
    {
      Picker(label, selection: selection) {
        ForEach(values, id: \.self) { value in Text("\(value)\(unit)").tag(value) }
      }
    }
  }

  struct Matrix: View {
    let cases: [Experiment]
    @Binding var selected: String
    var body: some View {
      Grid(alignment: .leading, horizontalSpacing: 18, verticalSpacing: 11) {
        GridRow {
          Text("组别")
          Text("净收益率")
          Text("最大回撤")
          Text("开仓成交")
          Text("部分成交")
          Text("超限时长")
          Text("期末三级")
        }.font(.caption).foregroundStyle(.secondary)
        Divider()
        ForEach(cases) { c in
          GridRow {
            Button {
              selected = c.id
            } label: {
              Text(c.id).fontWeight(.semibold).frame(width: 38, height: 22)
                .foregroundStyle(selected == c.id ? Style.teal : Color.primary)
                .background(
                  selected == c.id ? Style.teal.opacity(0.14) : Color.clear,
                  in: RoundedRectangle(cornerRadius: 5))
            }.buttonStyle(.plain).accessibilityLabel("选择组合 " + c.id)
            Text(Style.percent(c.net)).foregroundStyle(c.net < 0 ? Style.loss : Style.teal)
            Text(Style.percent(c.drawdown))
            Text("\(c.trades) 笔")
            Text("\(c.partial) 笔")
            Text("\(c.over) 分钟")
            Text(c.locked ? "锁定" : "未锁定").foregroundStyle(c.locked ? Style.amber : Color.secondary)
          }
        }
      }.monospacedDigit()
    }
  }

  struct VersionsView: View {
    @EnvironmentObject var model: ConsoleModel
    var body: some View {
      Heading(title: "离线演练 · 版本记录", detail: "发布与回滚只写入离线演练账本。每次产生新标识，已持仓合约继续由原版管理。")
      if let s = model.snapshot, !s.versions.isEmpty {
        ForEach(s.versions) { v in
          Panel(
            "#\(v.id) · \(v.title)", Style.date(v.at) + (v.parent.map { "  ·  来源 #\($0)" } ?? "")
          ) {
            let p = v.params
            Text(
              "组合 \(p.group)    评分 \(p.score)    \(p.length) 小时相关性    惩罚 \(p.penalty) 分    \(p.adds) 次加仓"
            )
            Text(
              "\(p.refresh) 小时换池    连续 \(p.confirmations) 期确认    限价偏差 \(Style.percent(Double(p.capBps)/10000))"
            ).foregroundStyle(.secondary)
            HStack {
              Button("复制到草稿") {
                model.draft = p
                model.notice = "已复制到组合研究的候选参数"
                model.page = .study
              }
              Spacer()
              Button(v.kind == "draft" ? "发布至演练" : "回滚到此版本") {
                model.perform(.prepare(v.kind == "draft" ? .publish : .rollback, version: v.id))
              }.disabled(model.disabled)
            }
          }
        }
      } else {
        ContentUnavailableView {
          Label(model.connected ? "尚无版本" : "版本记录尚未同步", systemImage: "doc.badge.plus")
        } description: {
          Text(model.connected ? "在组合研究中保存草稿后，可以在这里查看版本。" : "连接本机后台后可查看和管理研究版本。")
        } actions: {
          Button("前往组合研究") { model.page = .study }.buttonStyle(.borderedProminent)
        }.frame(maxWidth: .infinity, minHeight: 250).panelSurface()
      }
    }
  }

  struct LogsView: View {
    @EnvironmentObject var model: ConsoleModel
    @MainActor private final class LogFilter: ObservableObject {
      @Published var query = ""
    }
    @StateObject private var filter = LogFilter()
    var body: some View {
      Heading(title: "运行日志", detail: "本机审计与离线脚本分开显示，时间线不会作为模拟盘交易回报。")
      OperationsExport()
      if let s = model.snapshot {
        if !s.alerts.isEmpty { Panel("待核实告警") { MessageList(items: s.alerts) } }
        Panel("后台日志") {
          if !model.connected && s.events.isEmpty {
            Label("尚未连接后台，当前快照不含运行日志。", systemImage: "externaldrive")
              .foregroundStyle(.secondary)
          } else {
            FilterField(prompt: "筛选事件", text: $filter.query)
            MessageList(
              items: s.events.filter {
                filter.query.isEmpty || $0.detail.localizedCaseInsensitiveContains(filter.query)
              }, emptyText: filter.query.isEmpty ? "暂无记录" : "没有匹配的事件")
          }
        }
        Panel("离线故障回放", "构造多仓 · 时间从开仓意图开始，平仓以实仓核对为准。") {
          MessageList(items: s.timeline, relative: true)
        }
      }
    }
  }
#endif
