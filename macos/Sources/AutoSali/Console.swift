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
    private struct BackendState {
      var snapshot: Snapshot?
      var demo = DemoSessionControls()
      var connected = false
    }
    @Published private var backend = BackendState()
    private var monitor = OperationsLog.Monitor()
    init() {
      backend.snapshot = archive
      OperationsLog.note(.application, .launch, .observed,
        version: Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String)
    }
    var snapshot: Snapshot? { backend.snapshot }
    var connected: Bool { backend.connected }
    var demo: DemoSessionControls {
      get { backend.demo }
      set { backend.demo = newValue }
    }
    @Published var page: Page? = .demoSession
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
      guard !disabled, let request = demo.confirm(proposal, at: now, modelReady: modelReady)
      else {
        demo.fault = .conflict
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

    private func receive(_ reply: Snapshot?) {
      monitor.sample(reply)
      var next = backend
      if let reply { next.snapshot = reply }
      next.connected = reply != nil
      next.demo.receive(reply?.demo, at: reply?.at ?? 0)
      var update = Transaction(animation: nil)
      update.disablesAnimations = true
      withTransaction(update) { backend = next }
    }

    func refresh(manual: Bool = false) async {
      let prior = generation
      guard refreshing != prior else { return }
      refreshing = prior
      defer { if refreshing == prior { refreshing = nil } }
      do {
        let reply = try await client.request(.snapshot)
        guard prior == generation else { return }
        guard let new = reply.data else { throw ClientError.mismatch }
        if notifications {
          for alert in new.alerts where alert.at > lastAlert {
            await notify(alert.detail)
          }
        }
        guard prior == generation else { return }
        lastAlert = max(lastAlert, new.alerts.map(\.at).max() ?? 0)
        receive(new)
        if manual { notice = "已同步本机后台" }
      } catch {
        if prior != generation { return }
        if notifications && connected { await notify("本机管理服务断开，请核查后台") }
        if prior != generation { return }
        if manual || connected { notice = "连接中断，已保留最近一次快照。后台操作已停用。" }
        if connected || demo.status != nil { receive(nil) } else { monitor.sample(nil) }
        if pending != nil { pending = nil }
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
          receive(nil)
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
              ForEach([Page.demoSession, .scanner, .executions, .safety, .funds, .demoObserve]) { item in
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
              Text(model.connected ? "本机后台已连接" : "离线快照").fontWeight(.medium)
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
            HStack {
              Label("后台未连接 · 模拟盘操作已停用", systemImage: "externaldrive.badge.exclamationmark")
                .foregroundStyle(Style.amber)
              Spacer()
              Button("重试连接") { Task { await model.refresh(manual: true) } }
              Button("连接说明") {
                model.notice = "请从访达重新打开完整安装的 AutoSali。源码版可运行 start.command。旧版只读专户不能启动模拟交易。"
              }
            }.font(.callout).padding(.horizontal, 24).padding(.vertical, 10)
              .background(Color.orange.opacity(0.10))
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
                case .executions: DemoObservePage(focus: .executions) { try await Client().demoObserve($0) }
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
            }.help(model.notifications ? "停用本次运行的系统通知" : "开启本次运行的系统通知")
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
            let state = model.demoStatus
            let needsProof = state?.processing == true || state?.pending == true
              || state?.finishing == true || state?.recoveryChecks != nil
            let visible = [Page.demoSession, .scanner, .safety].contains(model.page ?? .demoSession)
            let delay = needsProof ? 1 : (visible || state?.canPause == true ? 3 : 10)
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
