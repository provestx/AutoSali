#if os(macOS)
  import AppKit
  import AutoSaliCore
  import SwiftUI
  import UniformTypeIdentifiers

  @MainActor struct ProvMOExport: View {
    private final class Selection: ObservableObject {
      @Published var visible = false
      @Published var day = Date()
      @Published var busy = false
      @Published var message = ""
    }
    @StateObject private var choice = Selection()

    var body: some View {
      Button("导出 3M 研究包…") {
        choice.day = Date()
        choice.message = ""
        choice.visible = true
      }.accessibilityIdentifier("provmo.export").sheet(isPresented: $choice.visible) {
        VStack(alignment: .leading, spacing: 14) {
          Text("ProvMO · 180 秒研究包").font(.title2.bold())
          Text("按 UTC 日分段，北京时间当天 08:00 至次日 08:00。含公开行情、模型输入、预测、决策、标签和采集状态。跨日证据可能来自相邻日期。")
          DatePicker("UTC 日期", selection: $choice.day, in: ...Date(), displayedComponents: .date)
            .environment(\.timeZone, TimeZone(secondsFromGMT: 0)!)
            .environment(\.calendar, Calendar(identifier: .gregorian))
            .onChange(of: choice.day) { _, _ in choice.message = "" }
          Text("仅保存到本地。模拟订单与逐笔成交单独留在本机，不进研究包。数据用途须获许可，未授予训练或盲测资格。").foregroundStyle(.secondary)
          if !choice.message.isEmpty { Text(choice.message) }
          HStack {
            Spacer()
            Button("关闭") { choice.visible = false }.keyboardShortcut(.cancelAction)
            Button("保存 ZIP…") { save() }.keyboardShortcut(.defaultAction)
          }
        }.disabled(choice.busy).frame(width: 420).padding(22).interactiveDismissDisabled(choice.busy)
      }
    }

    private func save() {
      let date = choice.day
      let panel = NSSavePanel()
      panel.allowedContentTypes = [.zip]
      panel.nameFieldStringValue = "ProvMO-3M-UTC-" + ProvMOArchive.utcDay(date) + ".zip"
      guard !choice.busy, panel.runModal() == .OK, let url = panel.url else { return }
      choice.busy = true
      choice.message = "正在核对本机快照与文件摘要…"
      Task {
        defer { choice.busy = false }
        do {
          let r = try await ProvMOArchive.save(date, to: url)
          choice.message = "修订 \(r.revision) · 样本 \(r.samples) 条（含跳过）· 有效报价 \(r.validQuotes)/\(r.quotes) · 待定标签 \(r.pending) 条。截止北京时间 " + ShanghaiClock.event(r.cutoff)
        } catch let e as ClientError {
          choice.message = e.localizedDescription
        } catch {
          choice.message = "未能导出。请核对本机可用空间和目录权限。"
        }
      }
    }
  }
#endif
