#if os(macOS)
  import AppKit
  import AutoSaliCore
  import Combine
  import SwiftUI
  import UniformTypeIdentifiers

  @MainActor struct DemoDayExport: View {
    let load: @Sendable (DemoObserveQuery) async throws -> DemoObservation
    private final class Selection: ObservableObject {
      @Published var visible = false
      @Published var day = Date()
      @Published var writing = false
      @Published var message = ""
    }
    @StateObject private var selection = Selection()

    var body: some View {
      Button("按日导出…") {
        selection.day = Date()
        selection.message = ""
        selection.visible = true
      }.accessibilityIdentifier("demo.exportDay")
        .sheet(isPresented: $selection.visible) {
          VStack(alignment: .leading, spacing: 14) {
            Text("导出全天模拟记录").font(.title2.bold())
            Text("按北京时间落账日汇总全部场次，含本机决策和官方模拟回执，排除测试夹具。今日截至首次读取。只统计已落账记录，未同步项仍未知。")
              .fixedSize(horizontal: false, vertical: true)
            HStack {
              DatePicker("北京时间", selection: $selection.day, in: ...Date(), displayedComponents: .date)
                .environment(\.timeZone, ShanghaiClock.zone)
                .environment(\.calendar, Calendar(identifier: .gregorian))
              Button("今天") { selection.day = Date() }
            }.disabled(selection.writing)
            if let bounds = try? DemoResearch.dayBounds(selection.day) {
              Text("北京时间 " + ShanghaiClock.event(bounds.start) + " 至 " + ShanghaiClock.event(bounds.end) + "（不含）")
                .font(.caption.monospacedDigit())
            }
            Text("文件含虚拟金额，不含账户身份或凭据。仅供研究复盘，请保存到本地非同步目录。")
              .foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            if !selection.message.isEmpty {
              Text(selection.message).fixedSize(horizontal: false, vertical: true)
            }
            HStack {
              Spacer()
              Button("关闭") { selection.visible = false }.keyboardShortcut(.cancelAction)
              Button("保存 JSONL…") { save() }.keyboardShortcut(.defaultAction)
            }.disabled(selection.writing)
          }.padding(22).frame(width: 450)
            .interactiveDismissDisabled(selection.writing)
            .onChange(of: selection.day) { _, _ in selection.message = "" }
        }
    }

    private func save() {
      let date = selection.day
      guard !selection.writing, let bounds = try? DemoResearch.dayBounds(date) else { return }
      let panel = NSSavePanel()
      panel.title = "保存全天模拟记录"
      let day = String(ShanghaiClock.event(bounds.start).prefix(10))
      panel.nameFieldStringValue = "AutoSali-北京-\(day).jsonl"
      if let type = UTType(filenameExtension: "jsonl") { panel.allowedContentTypes = [type] }
      guard panel.runModal() == .OK, let file = panel.url else { return }
      selection.writing = true
      selection.message = "正在分批核对全天记录…"
      Task {
        defer { selection.writing = false }
        do {
          let result = try await DemoResearch.saveDay(date, to: file, load: load)
          if result.count == 0 {
            selection.message = "所选日期暂无本机模拟记录，未生成文件。"
          } else {
            let cutoff = ShanghaiClock.event(result.cutoff)
            selection.message = "已保存 \(result.sessions) 个场次共 \(result.count) 条，含 \(result.fills) 笔成交和 \(result.labels) 条到期标签。截止北京时间 \(cutoff)，末行附清单和摘要。"
          }
        } catch {
          selection.message = "未生成新文件。请核对本机后台、日期和记录完整性，并使用本地目录下的新文件名。"
        }
      }
    }
  }
#endif
