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
      @Published var report: ProvMOArchive.Report?
      @Published var destination: URL?

      func clearResult() {
        message = ""
        report = nil
        destination = nil
      }
    }
    @StateObject private var choice = Selection()

    var body: some View {
      Button("导出 3M 研究包…") {
        choice.day = Date()
        choice.clearResult()
        choice.visible = true
      }.accessibilityIdentifier("provmo.export").sheet(isPresented: $choice.visible) {
        VStack(alignment: .leading, spacing: 16) {
          HStack {
            Text("ProvMO · 180 秒研究包").font(.title2.bold()).foregroundStyle(Style.ink)
              .accessibilityAddTraits(.isHeader)
            Spacer()
            Tag(name: "仅本机", tint: Style.copper)
          }
          VStack(alignment: .leading, spacing: 6) {
            DatePicker("UTC 日期", selection: $choice.day, in: ...Date(), displayedComponents: .date)
              .environment(\.timeZone, TimeZone(secondsFromGMT: 0)!)
              .environment(\.calendar, Calendar(identifier: .gregorian))
              .onChange(of: choice.day) { _, _ in choice.clearResult() }
            let start = Int(floor(choice.day.timeIntervalSince1970 / 86400)) * 86_400_000
            Text("北京时间 " + ShanghaiClock.event(start) + " 至 " + ShanghaiClock.event(start + 86_400_000) + "（不含）")
              .font(.callout).foregroundStyle(.secondary)
          }
          if let report = choice.report {
            result(report)
          } else if choice.busy {
            HStack(spacing: 10) {
              ProgressView().controlSize(.small)
              Text("正在核对本机快照与文件摘要…")
            }.quietGroup()
          } else {
            VStack(alignment: .leading, spacing: 8) {
              Label("包含公开行情、输入、预测、决策、标签和采集状态。", systemImage: "archivebox")
              Label("保留跨日证据。模拟订单、成交和余额不进入研究包。", systemImage: "lock")
              Label("数据使用须获许可，未授予训练或独立验证资格。", systemImage: "info.circle")
            }.font(.callout).quietGroup()
          }
          if !choice.message.isEmpty {
            Text(choice.message).foregroundStyle(Style.loss).fixedSize(horizontal: false, vertical: true)
          }
          HStack {
            if let url = choice.destination {
              Button("在访达中显示") { NSWorkspace.shared.activateFileViewerSelecting([url]) }
            }
            Spacer()
            Button("关闭") { choice.visible = false }.keyboardShortcut(.cancelAction)
            Button(choice.report == nil ? "保存 ZIP…" : "另存一份…") { save() }
              .keyboardShortcut(.defaultAction)
          }
        }.disabled(choice.busy).frame(width: 466).padding(22).interactiveDismissDisabled(choice.busy)
      }
    }

    private func result(_ report: ProvMOArchive.Report) -> some View {
      VStack(alignment: .leading, spacing: 10) {
        HStack {
          Label("已保存 · 修订 \(report.revision)", systemImage: "checkmark.circle.fill")
            .font(.headline).foregroundStyle(Style.teal)
          Spacer()
          Text("截止北京 " + ShanghaiClock.event(report.cutoff)).foregroundStyle(.secondary)
        }
        if let c = report.clock {
          if c.recorded > 0 {
            HStack(spacing: 12) {
              Metric(name: "计划记录", value: "\(c.recorded)", caption: "\(c.distinctTargets) 个时刻")
              Metric(name: "按时封存", value: "\(c.onTime)", caption: "迟到 \(c.late)", tint: Style.teal)
              Metric(name: "完整配对", value: "\(c.completePairs)", caption: "按时且标签成熟", tint: Style.copper)
            }
            Divider()
            Text("网格标签　成熟 \(c.mature)　待定 \(c.pending)　缺失 \(c.missing)")
            Text("跳过 \(c.skipped)　失败 \(c.failed)　缺回执 \(c.unsealed)　时钟异常 \(c.invalidClock)")
            Text("未观测 \(c.unobserved)　F15 输入配齐 \(c.pairedInputs) 组，0.2 按时且已成熟的对照 \(c.challengerPairs ?? 0) 组。")
              .foregroundStyle(.secondary)
          } else {
            Text("该日尚无新版计划记录。启动评估和旧版预测单独保留。")
          }
        }
        Text("当日写入样本 \(report.samples) 条 · 有效报价 \(report.validQuotes)/\(report.quotes) · 全部待定标签 \(report.pending) 条")
          .foregroundStyle(.secondary)
      }.font(.callout).monospacedDigit().quietGroup().accessibilityIdentifier("provmo.export.summary")
    }

    private func save() {
      let date = choice.day
      let panel = NSSavePanel()
      panel.allowedContentTypes = [.zip]
      panel.nameFieldStringValue = "ProvMO-3M-UTC-" + ProvMOArchive.utcDay(date) + ".zip"
      guard !choice.busy, panel.runModal() == .OK, let url = panel.url else { return }
      choice.clearResult()
      choice.busy = true
      Task {
        defer { choice.busy = false }
        do {
          choice.report = try await ProvMOArchive.save(date, to: url)
          choice.destination = url
        } catch let e as ClientError {
          choice.message = e.localizedDescription
        } catch {
          choice.message = "未能导出。请核对本机可用空间和目录权限。"
        }
      }
    }
  }
#endif
