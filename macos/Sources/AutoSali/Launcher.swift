import AutoSaliCore
import Foundation

#if os(macOS)
  import AppKit
  import Darwin
  import Dispatch
  import SwiftUI

  /// 用原生窗口拖动保留跨屏操作。只覆盖标识和留白，不拦截按钮、表格或输入框。
  struct WindowDragHandle: NSViewRepresentable {
    final class Handle: NSView {
      override func mouseDown(with event: NSEvent) {
        window?.performDrag(with: event)
      }
    }

    func makeNSView(context: Context) -> Handle { Handle() }
    func updateNSView(_ view: Handle, context: Context) {}
  }

  @MainActor
  final class ManagementDelegate: NSObject, NSApplicationDelegate {
    private var termination: DispatchSourceSignal?

    func applicationDidFinishLaunching(_ notification: Notification) {
      // 系统请求正常结束时，和点击关闭按钮共用 AppKit 关窗路径。交易守护独立决定能否退出。
      signal(SIGTERM, SIG_IGN)
      let source = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
      source.setEventHandler {
        if let window = NSApp.windows.first(where: { $0.canBecomeMain }) {
          window.performClose(nil)
        } else {
          NSApp.terminate(nil)
        }
      }
      termination = source
      source.resume()
      NSApp.setActivationPolicy(.regular)
      NSApp.activate(ignoringOtherApps: true)
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
  }

  @main
  struct AutoSaliApp: App {
    @NSApplicationDelegateAdaptor(ManagementDelegate.self) private var delegate
    @StateObject private var model = ConsoleModel()
    var body: some Scene {
      Window("AutoSali", id: "management") {
        ConsoleView()
          .environmentObject(model)
          // 顶部工具栏另占空间，允许整个内容视图缩到 920 × 640。
          .frame(minWidth: 920, minHeight: 560)
          .environment(\.locale, Locale(identifier: "zh_CN"))
          #if AUTOSALI_MAC_CHECK
            .preferredColorScheme(MacCheck.requestedScheme)
          #else
            .onAppear { Client().windowReady() }
            .onReceive(Timer.publish(every: 0.5, on: .main, in: .common).autoconnect()) { _ in
              guard let request = WindowIdentity.focusRequest(),
                let window = NSApp.windows.first(where: { $0.canBecomeMain })
              else { return }
              NSApp.unhide(nil)
              if window.isMiniaturized { window.deminiaturize(nil) }
              window.makeKeyAndOrderFront(nil)
              NSApp.activate(ignoringOtherApps: true)
              try? FileManager.default.removeItem(at: request)
            }
          #endif
      }.defaultSize(width: 1240, height: 800)
        .commands {
          CommandGroup(after: .appInfo) {
            Button("检查 AutoSali 更新…") { model.page = .updates }
            Button("查看 ProvMO 模型…") { model.page = .provmo }
          }
          CommandMenu("运行") {
            Button("模拟盘会话") { model.page = .demoSession }.keyboardShortcut("1")
            Button("模拟盘观察") { model.page = .demoObserve }.keyboardShortcut("2")
            Button("信号筛选") { model.page = .scanner }.keyboardShortcut("3")
            Button("委托与成交") { model.page = .executions }.keyboardShortcut("4")
            Button("持仓与收尾") { model.page = .safety }.keyboardShortcut("5")
            Button("资金复盘") { model.page = .funds }.keyboardShortcut("6")
            Button("刷新状态") { Task { await model.refresh(manual: true) } }.keyboardShortcut("r")
            Divider()
            Button("将窗口移到屏幕中央") { NSApp.mainWindow?.center() }
          }
        }
    }
  }
#else
  @main
  struct CheckClient {
    static func main() async throws {
      let s: Snapshot
      if CommandLine.arguments.contains("--socket") {
        guard let live = try await Client().request(.snapshot).data else {
          throw ClientError.unavailable
        }
        s = live
      } else {
        s = try Snapshot.archived()
      }
      let summary = s.demo.map { $0.source.title + " · " + $0.title } ?? "无模拟会话状态"
      print("管理协议 \(s.schema) · 研究区间 \(s.studies.count) · " + summary)
    }
  }
#endif
