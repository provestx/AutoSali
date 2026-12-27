#if os(macOS)
  import AutoSaliCore
  import Combine
  import SwiftUI
  import UserNotifications

  enum Page: String, CaseIterable, Identifiable {
    case overview = "总览"
    case pool = "币池评分"
    case orders = "委托与成交"
    case risk = "风险与演练"
    case study = "组合研究"
    case versions = "版本记录"
    case logs = "运行日志"
    case provmo = "ProvMO"
    case updates = "更新中心"
    var id: Self { self }
    var icon: String {
      switch self {
      case .overview: return "rectangle.grid.2x2"
      case .pool: return "chart.bar.xaxis"
      case .orders: return "list.bullet.rectangle"
      case .risk: return "shield.lefthalf.filled"
      case .study: return "chart.xyaxis.line"
      case .versions: return "clock.arrow.circlepath"
      case .logs: return "terminal"
      case .provmo: return "point.3.connected.trianglepath.dotted"
      case .updates: return "arrow.down.circle"
      }
    }
  }

  struct Checkpoint: Identifiable {
    let id = UUID()
    let token: String
    let detail: String
  }

  @MainActor final class ConsoleModel: ObservableObject {
    private let client = Client()
    let desk = ReleaseDesk()
    private let archive = try? Snapshot.archived()
    @Published var snapshot: Snapshot? = nil
    init() { snapshot = archive }
    @Published var page: Page? = .overview
    @Published var connected = false
    @Published var pending: Checkpoint?
    @Published var busy = false
    @Published var notice: String?
    @Published var period = "保留期"
    @Published var group = "B2"
    @Published var draft = Parameters()
    @Published var notifications = false
    var study: Study? { snapshot?.study(period, fallback: archive) }
    var experiment: Experiment? { study?.cases.first { $0.id == group } }
    var disabled: Bool { !connected || busy }
    private var lastAlert = 0
    private var refreshing = false
    private var generation = 0

    func refresh(manual: Bool = false) async {
      guard !refreshing else { return }
      refreshing = true
      defer { refreshing = false }
      let prior = generation
      do {
        let reply = try await client.request(.snapshot)
        guard prior == generation, let new = reply.data else { return }
        if notifications {
          for alert in new.alerts where alert.at > lastAlert {
            await notify(alert.detail)
          }
        }
        lastAlert = max(lastAlert, new.alerts.map(\.at).max() ?? 0)
        snapshot = new
        connected = true
        if manual { notice = "已同步本机后台" }
      } catch {
        if prior != generation { return }
        if notifications && connected { await notify("本机管理服务断开，请核查后台") }
        if manual || connected { notice = "连接中断，已保留最近一次快照。后台操作已停用。" }
        connected = false
        pending = nil
      }
    }

    func perform(_ request: Request) {
      guard !disabled else { return }
      busy = true
      generation += 1
      Task {
        defer { busy = false }
        do {
          let reply = try await client.request(request)
          if let token = reply.token, let detail = reply.detail {
            pending = Checkpoint(token: token, detail: detail)
            return
          }
          notice = reply.message ?? "已完成"
          await refresh()
        } catch ClientError.rejected(let reason) {
          notice = reason
          await refresh()
        } catch {
          connected = false
          pending = nil
          notice = "操作结果未核实。请刷新并核对日志，勿重复提交。"
        }
      }
    }

    func enableNotifications() {
      if notifications {
        notifications = false
        return
      }
      Task {
        let current = UNUserNotificationCenter.current()
        notifications =
          (try? await current.requestAuthorization(options: [.alert, .sound])) == true
        notice = notifications ? "本次运行已开启系统通知" : "未能开启，请核对系统通知权限"
      }
    }
    private func notify(_ text: String) async {
      let content = UNMutableNotificationContent()
      content.title = "AutoSali · 本机演练"
      content.body = text
      content.sound = .default
      try? await UNUserNotificationCenter.current().add(
        UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil))
    }
  }

  struct ConsoleView: View {
    @EnvironmentObject var model: ConsoleModel
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    private var version: String {
      Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "开发版"
    }
    #if AUTOSALI_MAC_CHECK
      @Environment(\.colorScheme) private var renderedScheme
    #endif

    private func navigationItem(_ item: Page) -> some View {
      Label {
        Text(item.rawValue)
      } icon: {
        Image(systemName: item.icon)
          .symbolRenderingMode(.monochrome)
          .foregroundStyle(model.page == item ? Color.primary : Style.navigationIcon)
      }.tag(item)
    }

    var body: some View {
      NavigationSplitView {
        VStack(spacing: 0) {
          HStack(spacing: 11) {
            Image(systemName: "waveform.path.ecg").font(.system(size: 21, weight: .bold))
              .frame(width: 37, height: 37).foregroundStyle(.white)
              .background(
                LinearGradient(
                  colors: [Style.teal, Style.ink], startPoint: .topLeading,
                  endPoint: .bottomTrailing), in: RoundedRectangle(cornerRadius: 11))
            VStack(alignment: .leading, spacing: 3) {
              Text("AutoSali").font(.system(size: 19, weight: .bold, design: .rounded))
              Text("全球站  /  " + version).font(.caption).foregroundStyle(.secondary)
            }
            Spacer()
          }.padding(16)
            .overlay { WindowDragHandle().accessibilityHidden(true) }
            .help("拖动此处移动窗口")
          List(selection: $model.page) {
            Section("监测") {
              ForEach([Page.overview, .pool, .orders, .risk]) { item in
                navigationItem(item)
              }
            }
            Section("工作区") {
              ForEach([Page.study, .provmo, .versions, .logs, .updates]) { item in
                navigationItem(item)
              }
            }
          }.listStyle(.sidebar).environment(\.defaultMinListRowHeight, 35)
          Divider()
          VStack(alignment: .leading, spacing: 9) {
            HStack {
              Circle().fill(model.connected ? Style.teal : Color.orange).frame(width: 8, height: 8)
              Text(model.connected ? "本机后台已连接" : "离线快照").fontWeight(.medium)
              Spacer()
            }
            Label("交易所下单已禁用", systemImage: "lock.fill").foregroundStyle(.secondary).font(.caption)
          }.padding(16)
        }.navigationSplitViewColumnWidth(min: 180, ideal: 204, max: 240)
      } detail: {
        VStack(spacing: 0) {
          if let note = model.notice {
            HStack {
              Image(systemName: "info.circle")
              Text(note)
              Spacer()
              Button {
                model.notice = nil
              } label: {
                Image(systemName: "xmark")
              }.buttonStyle(.plain).help("关闭提示")
            }.padding(.horizontal, 24).padding(.vertical, 10).background(
              Color.accentColor.opacity(0.09))
          }
          if !model.connected {
            HStack {
              Label("后台未连接 · 交易操作已锁定", systemImage: "externaldrive")
              Spacer()
              Button("连接说明") {
                model.notice = "在版本包中运行 start.command。已有模拟专户配置时可改用 account.command。"
              }
            }.font(.callout).padding(.horizontal, 24).padding(.vertical, 10)
              .background(Color.orange.opacity(0.10))
          }
          ScrollView {
            VStack(alignment: .leading, spacing: 19) {
              switch model.page ?? .overview {
              case .overview: Overview()
              case .pool: PoolView()
              case .orders: OrdersView()
              case .risk: RiskView()
              case .study: ResearchView()
              case .versions: VersionsView()
              case .logs: LogsView()
              case .provmo: ProvMOPage(desk: model.desk)
              case .updates: UpdateCenter(desk: model.desk)
              }
            }.frame(maxWidth: 1450, alignment: .leading).padding(24)
          }
          #if AUTOSALI_MAC_CHECK
            .onAppear { [page = model.page] in MacCheck.presented = page }
          #endif
          .id(model.page)
        }
        .background(Color(nsColor: .windowBackgroundColor))
        .navigationTitle("AutoSali · " + (model.page ?? .overview).rawValue)
        .toolbar {
          ToolbarItemGroup(placement: .primaryAction) {
            if [.overview, .pool, .orders, .study, .risk].contains(model.page ?? .overview) {
              Picker("研究区间", selection: $model.period) {
                Text("前段").tag("前段")
                Text("保留期").tag("保留期")
              }.pickerStyle(.segmented).frame(width: 145).labelsHidden()
              Picker("研究组别", selection: $model.group) {
                ForEach(Parameters.groups, id: \.self) { Text($0).tag($0) }
              }.frame(width: 76).labelsHidden().help("切换冻结回放组别")
            }
            Button {
              model.enableNotifications()
            } label: {
              Image(systemName: model.notifications ? "bell.badge.fill" : "bell")
            }.help(model.notifications ? "停用本次运行的系统通知" : "开启本次运行的系统通知")
            Button {
              Task { await model.refresh(manual: true) }
            } label: {
              Image(systemName: "arrow.clockwise")
            }.help("刷新状态  ⌘R")
          }
        }
      }
      .tint(Style.teal)
      .animation(reduceMotion ? nil : .easeOut(duration: 0.18), value: model.notice)
      #if AUTOSALI_MAC_CHECK
        .allowsHitTesting(false)
        .onChange(of: renderedScheme, initial: true) { _, scheme in
          MacCheck.renderedScheme = scheme
        }
        .task { await MacCheck.run(model: model) }
      #else
        .task {
          while !Task.isCancelled {
            await model.refresh()
            do { try await Task.sleep(for: .seconds(10)) } catch { return }
          }
        }
        .alert(item: $model.pending) { checkpoint in
          Alert(
            title: Text("再次确认离线操作"), message: Text(checkpoint.detail),
            primaryButton: .destructive(Text("确认执行")) { model.perform(.confirm(checkpoint.token)) },
            secondaryButton: .cancel(Text("取消")))
        }
      #endif
    }
  }
#endif
