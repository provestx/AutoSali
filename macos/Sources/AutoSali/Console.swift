#if os(macOS)
  import AutoSaliCore
  import Combine
  import SwiftUI
  import UserNotifications

  enum Page: String, CaseIterable, Identifiable {
    case demoSession = "模拟盘会话"
    case demoObserve = "模拟盘观察"
    case scanner = "信号筛选"
    case executions = "委托与成交"
    case safety = "持仓与收尾"
    case funds = "资金复盘"
    case overview = "回放总览"
    case pool = "币池评分"
    case orders = "回放委托与成交"
    case risk = "风险与演练"
    case study = "组合研究"
    case versions = "版本记录"
    case logs = "运行日志"
    case provmo = "ProvMO"
    case updates = "更新中心"
    var id: Self { self }
    var icon: String {
      switch self {
      case .demoSession: return "play.rectangle"
      case .demoObserve: return "chart.line.uptrend.xyaxis"
      case .scanner: return "line.3.horizontal.decrease.circle"
      case .executions: return "arrow.left.arrow.right"
      case .safety: return "checkmark.shield"
      case .funds: return "chart.bar.xaxis"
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
    // 一份回包只发布一次。同步时不让页面先看到新余额和旧会话的组合。
    @Published private var backend = SnapshotConnection()
    private var monitor = OperationsLog.Monitor()
    init() {
      backend = SnapshotConnection(archive: archive)
      OperationsLog.note(.application, .launch, .observed,
        version: Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String)
    }
    var snapshot: Snapshot? { backend.snapshot }
    var connected: Bool { backend.connected }
    var connectionSummary: String { backend.summary }
    var replacedWindow: Bool { backend.replacedWindow }
    @Published var showConnectionHelp = false
    var refreshSeconds: Int {
      let status = demoStatus
      let urgent = status?.processing == true || status?.pending == true
        || status?.finishing == true || status?.recoveryChecks != nil
      let visible = [Page.demoSession, .scanner, .safety].contains(page ?? .demoSession)
      return backend.refreshSeconds(urgent: urgent, visible: visible || status?.canPause == true)
    }
    var demo: DemoSessionControls {
      get { backend.demo }
      set { backend.demo = newValue }
    }
    struct DecisionLink {
      let session, decision, symbol: String
    }
    private(set) var linkedDecision: DecisionLink?
    func traceDecision(session: String, id: String, symbol: String) {
      linkedDecision = DecisionLink(session: session, decision: id, symbol: symbol)
      page = .executions
    }
    @Published var page: Page? = .demoSession {
      didSet { if page != .executions { linkedDecision = nil } }
    }
    @Published var demoProgress: String?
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
    private var riskSession: String?
    private var sentNotices: [String: String] = [:]
    private var refreshing: Int?
    private var generation = 0
    var now: Int { Int(Date.now.timeIntervalSince1970 * 1000) }
    var demoStatus: DemoSessionStatus? { connected ? demo.current(at: now) : nil }
    var modelReady: Bool {
      if desk.busy { return false }
      if demo.mode == .experiment || demo.mode == .three {
        return desk.info?.unifiedReady == true
      }
      return desk.info?.damaged != true && DemoSessionStatus.accepts(desk.current)
    }

    func configureDemo(_ input: DemoSessionInput) {
      guard !disabled, input.issue == nil, demoStatus?.canEdit == true else {
        demo.fault = .conflict
        return
      }
      sendDemo(.configure(input))
    }

    func verifyDemo() {
      guard demoStatus?.canVerify == true else { return }
      sendDemo(.verify)
    }

    func pauseDemo() {
      guard demoStatus?.canPause == true else { return }
      sendDemo(.pause)
    }

    func confirmDemo(_ proposal: DemoSessionControls.Confirmation) {
      guard !disabled, demo.confirming?.id == proposal.id else { return }
      guard let request = demo.confirm(proposal, at: now, modelReady: modelReady) else {
        // 仅预览失效，保留可能已有的后台故障或未知回执，不写入新的会话故障。
        notice = "确认已失效，本次未发出请求。请核对最新状态和授权范围后重新确认。"
        return
      }
      sendDemo(request)
    }

    private func sendDemo(_ request: DemoSessionRequest) {
      guard !disabled else { return }
      let revision = demoStatus?.revision
      busy = true
      generation += 1
      demo.cancel()
      demo.fault = nil
      demoProgress = "正在提交到本机后台…"
      let audit = OperationsLog.command(request)
      OperationsLog.note(.session, audit, .started)
      Task {
        defer {
          busy = false
          demoProgress = nil
        }
        do {
          try await client.demoSession(request, revision: revision)
          OperationsLog.note(.session, audit, .accepted)
        } catch let fault as DemoSessionFault {
          OperationsLog.note(.session, audit, fault == .unknown ? .unknown : .failed)
          demo.fault = fault
        } catch {
          OperationsLog.note(.session, audit, .unknown)
          demo.fault = .unknown
        }
        // 收到受理也不预判结果。让下一次快照核实验证、启动与结束状态。
        generation += 1
        demoProgress = "正在核对会话状态…"
        await refresh()
      }
    }

    private func publish(_ next: SnapshotConnection) {
      monitor.sample(next.connected ? next.snapshot : nil)
      if !next.connected && !connected && backend.issue == next.issue && pending == nil && demo.status == nil { return }
      var update = Transaction(animation: nil)
      update.disablesAnimations = true
      withTransaction(update) {
        backend = next
        if next.connected {
          if showConnectionHelp { showConnectionHelp = false }
        } else {
          pending = nil
          if notice == "已同步本机后台" { notice = nil }
        }
      }
    }

    func refresh(manual: Bool = false) async {
      let prior = generation
      guard refreshing != prior else { return }
      refreshing = prior
      defer { if refreshing == prior { refreshing = nil } }
      let reply: Result<Snapshot, SnapshotIssue>
      do {
        reply = .success(try await client.liveSnapshot())
      } catch {
        reply = .failure(error as? SnapshotIssue ?? .unavailable)
      }
      guard prior == generation else { return }
      let previouslyConnected = connected
      var next = backend
      switch reply {
      case .success(let value): next.receive(value, at: now)
      case .failure(let issue): next.disconnect(issue)
      }
      // 先撤销旧确认。通知服务即使一直无响应也不能阻塞下一次只读同步。
      publish(next)
      guard next.connected, let new = next.snapshot else {
        if notifications && previouslyConnected {
          let summary = next.summary
          Task { if notifications && !connected { await notify(summary) } }
        }
        return
      }
      if manual && notice == nil { notice = "已同步本机后台" }
      let newAlert = new.alerts.contains { $0.at > lastAlert }
      lastAlert = max(lastAlert, new.alerts.map(\.at).max() ?? 0)
      if riskSession != new.demo?.sessionId {
        riskSession = new.demo?.sessionId
        sentNotices = [:]
      }
      if notifications {
        let current = new.demo?.riskNotices ?? [:]
        let changes = Set(current.compactMap { key, note in sentNotices[key] == note ? nil : note })
        sentNotices = current
        guard !changes.isEmpty || newAlert else { return }
        let session = riskSession
        Task {
          for text in changes.sorted() {
            guard prior == generation, notifications, riskSession == session else { return }
            await notify(text)
          }
          if newAlert && prior == generation && notifications {
            await notify("收到新的运行告警，请查看运行日志。")
          }
        }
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
          var next = backend
          next.disconnect(.unavailable)
          publish(next)
          notice = "操作结果未核实。请刷新并核对日志，勿重复提交。"
        }
      }
    }

    func enableNotifications() {
      if notifications {
        notifications = false
        sentNotices = [:]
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
      content.title = "AutoSali · 运行提示"
      content.body = text
      content.sound = .default
      do {
        try await UNUserNotificationCenter.current().add(
          UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil))
      } catch {
        notice = "系统通知未送达，请核对通知权限，并查看持仓与收尾。"
      }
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
        Text(item.rawValue).fontWeight(model.page == item ? .semibold : .regular)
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
            AutoSaliLogo(size: 46)
            VStack(alignment: .leading, spacing: 3) {
              Text("AutoSali").font(.system(size: 21, weight: .bold, design: .rounded))
                .foregroundStyle(Style.ink)
              Text("v" + version).font(.callout.monospacedDigit()).foregroundStyle(.secondary)
            }
            Spacer(minLength: 0)
          }.padding(.horizontal, 17).padding(.vertical, 18)
            .overlay { WindowDragHandle().accessibilityHidden(true) }
            .help("拖动此处移动窗口")
          List(selection: $model.page) {
            Section("欧易模拟盘") {
              ForEach([Page.demoSession, .demoObserve, .scanner, .executions, .safety, .funds]) { item in
                navigationItem(item)
              }
            }
            Section("工具") {
              ForEach([Page.provmo, .logs, .updates]) { item in navigationItem(item) }
              DisclosureGroup("离线研究与演练") {
                ForEach([Page.overview, .pool, .orders, .risk, .study, .versions]) { item in
                  navigationItem(item)
                }
              }
            }
          }.listStyle(.sidebar).environment(\.defaultMinListRowHeight, 34)
            .scrollContentBackground(.hidden)
          Divider()
          VStack(alignment: .leading, spacing: 9) {
            HStack {
              Circle().fill(model.connected ? Style.teal : Color.orange).frame(width: 8, height: 8)
              Text(model.connected ? "本机后台已连接" : "仅供查看 · 自动重连中").fontWeight(.medium)
                .help("关闭窗口不代表会话结束。有未结案场次时，后台将继续守护。请从原入口重新打开。")
              Spacer()
            }
            Label("仅虚拟资金 · 实盘禁用", systemImage: "lock.fill")
              .foregroundStyle(.secondary).font(.callout)
            Text("Powered by ProvMO 0.x")
              .font(.system(size: 11, weight: .medium, design: .rounded))
              .foregroundStyle(Style.navigationIcon).padding(.top, 3)
          }.padding(.horizontal, 17).padding(.vertical, 14)
        }
        .background(Style.surface.ignoresSafeArea())
        .navigationSplitViewColumnWidth(min: 195, ideal: 218, max: 255)
      } detail: {
        VStack(spacing: 0) {
          if model.connected { DemoSessionRibbon() }
          if let note = model.notice {
            HStack {
              Image(systemName: "info.circle")
              Text(note)
              Spacer()
              Button {
                model.notice = nil
              } label: {
                Image(systemName: "xmark")
              }.buttonStyle(.plain).help("关闭提示").accessibilityLabel("关闭提示")
            }.padding(.horizontal, 24).padding(.vertical, 10).background(
              Color.accentColor.opacity(0.09))
          }
          if !model.connected {
            if let snapshot = model.snapshot, let previous = snapshot.demo, previous.source == .official {
              Text("只读旧记录 · " + DemoSessionStatus.eventTime(snapshot.at) + " · " + previous.title + "。当前委托、仓位和保护须在模拟盘另行核对。")
                .font(.callout).foregroundStyle(Style.loss).padding(.horizontal, 24)
            }
            HStack {
              Label(model.connectionSummary, systemImage: "externaldrive.badge.exclamationmark")
                .foregroundStyle(Style.amber)
              Spacer()
              Button("重试连接") { Task { await model.refresh(manual: true) } }
              Button("连接说明") { model.showConnectionHelp.toggle() }
            }.font(.callout).padding(.horizontal, 24).padding(.vertical, 10)
              .background(Color.orange.opacity(0.10))
            if model.showConnectionHelp {
              Text("每次读取失败后等两秒再重试，不会重发交易指令。关窗不代表会话结束。请核对模拟专户，若持续失败请从原入口重新打开并核对软件版本。")
                .font(.callout).foregroundStyle(.secondary).padding(.horizontal, 24)
            }
          }
          ScrollViewReader { proxy in
            ScrollView {
              VStack(alignment: .leading, spacing: 19) {
                switch model.page ?? .demoSession {
                case .demoSession:
                  DemoSessionPage(desk: model.desk) {
                    withAnimation(reduceMotion ? nil : .easeOut(duration: 0.18)) {
                      proxy.scrollTo("session.top", anchor: .top)
                    }
                  }
                case .demoObserve: DemoObservePage(load: { try await Client().demoObserve($0) })
                case .scanner: ScannerPage()
                case .safety: ProtectionPage()
                case .executions: DemoObservePage(focus: .executions, link: model.linkedDecision) { try await Client().demoObserve($0) }
                case .funds: DemoObservePage(focus: .funds) { try await Client().demoObserve($0) }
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
              }.frame(maxWidth: 1420, alignment: .leading).padding(.horizontal, 24).padding(.vertical, 20)
            }
            #if AUTOSALI_MAC_CHECK
              .onAppear { [page = model.page] in MacCheck.presented = page }
            #endif
          }
          // 只在用户切换页面时重置滚动位置，刷新快照时保留焦点和展开状态。
          .id(model.page ?? .demoSession)
        }
        .background(Style.canvas.ignoresSafeArea())
        .navigationTitle("AutoSali · " + (model.page ?? .demoSession).rawValue)
        .toolbar {
          ToolbarItemGroup(placement: .primaryAction) {
            if model.busy { ProgressView().controlSize(.small).accessibilityLabel("操作进行中") }
            if [.overview, .pool, .orders, .study, .risk].contains(model.page ?? .demoSession) {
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
            }.help(model.notifications ? "停用本次运行的系统通知" : "开启本次运行的系统通知，关闭窗口或断网后须自行核对专户")
            Button {
              Task { await model.refresh(manual: true) }
            } label: {
              Image(systemName: "arrow.clockwise")
            }.help("刷新状态  ⌘R").accessibilityLabel("刷新状态")
          }
        }
      }
      .background(Style.canvas.ignoresSafeArea())
      .tint(Style.copper)
      .animation(
        reduceMotion || model.page == .demoSession ? nil : .easeOut(duration: 0.18),
        value: model.notice)
      #if AUTOSALI_MAC_CHECK
        .allowsHitTesting(false)
        .onChange(of: renderedScheme, initial: true) { _, scheme in
          MacCheck.renderedScheme = scheme
        }
        .task { await MacCheck.run(model: model) }
      #else
        .task {
          while !Task.isCancelled {
            if !model.busy { await model.refresh() }
            let delay = model.refreshSeconds
            do { try await Task.sleep(for: .seconds(delay)) } catch { return }
          }
        }
        .sheet(item: $model.demo.confirming, onDismiss: { model.demo.cancel() }) { proposal in
          SessionConsent(proposal: proposal).environmentObject(model)
        }
        .alert(item: $model.pending) { checkpoint in
          Alert(
            title: Text("再次确认离线操作"), message: Text(checkpoint.detail),
            primaryButton: .destructive(Text("确认执行")) {
              model.perform(.confirm(checkpoint.token))
            },
            secondaryButton: .cancel(Text("取消")))
        }
      #endif
    }
  }
#endif
