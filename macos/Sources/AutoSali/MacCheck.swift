#if os(macOS) && AUTOSALI_MAC_CHECK
  import AppKit
  import AutoSaliCore
  import SwiftUI

  // 只编入验收包。所有图像均来自本进程的内容视图，不截取桌面或其他窗口。
  @MainActor enum MacCheck {
    static var presented: Page?
    static var renderedScheme: ColorScheme?
    private static let theme = ProcessInfo.processInfo.environment["AUTOSALI_CHECK_THEME"]
    static var requestedScheme: ColorScheme? {
      switch theme {
      case "light": return .light
      case "dark": return .dark
      default: return nil
      }
    }
    private static var started = false

    static func run(model: ConsoleModel) async {
      guard !started else { return }
      started = true
      defer { NSApplication.shared.terminate(nil) }
      guard Bundle.main.bundleIdentifier == "local.autosali.verify",
        let home = ProcessInfo.processInfo.environment["AUTOSALI_HOME"],
        FileManager.default.fileExists(atPath: home + "/verify.marker")
      else { return }
      let output = URL(fileURLWithPath: home, isDirectory: true)
        .appendingPathComponent("views", isDirectory: true)
      do {
        try await check(model: model, output: output)
        log("MAC_CHECK_OK")
      } catch is CancellationError {
        log("中断 · 窗口在验收结束前关闭")
      } catch {
        log("未通过 · \(error.localizedDescription)")
      }
    }

    private struct Failure: LocalizedError {
      let message: String
      var errorDescription: String? { message }
    }

    private static func log(_ text: String) {
      FileHandle.standardOutput.write(Data((text + "\n").utf8))
    }

    private static func check(model: ConsoleModel, output: URL) async throws {
      let app = NSApplication.shared
      guard let theme, let expected = requestedScheme else {
        throw Failure(message: "未指定浅色或深色验收环境")
      }
      let targetName: NSAppearance.Name = expected == .light ? .aqua : .darkAqua
      guard let appearance = NSAppearance(named: targetName) else {
        throw Failure(message: "不能创建目标外观")
      }
      let initialAppearance = app.appearance
      app.appearance = appearance
      defer { app.appearance = initialAppearance }
      app.activate()
      for _ in 0..<60 {
        if app.windows.contains(where: { $0.isVisible && $0.canBecomeMain }) { break }
        try await Task.sleep(for: .milliseconds(100))
      }
      guard let window = app.windows.first(where: { $0.isVisible && $0.canBecomeMain }),
        window.contentView != nil
      else { throw Failure(message: "未检测到应用主窗口") }
      let priorWindowAppearance = window.appearance
      window.appearance = appearance
      defer { window.appearance = priorWindowAppearance }
      log("已启动 · 原生窗口可见 · \(theme)")
      guard let snapshot = model.snapshot, snapshot.studies.count == 2,
        !snapshot.orderAccess, !snapshot.accountVerified, snapshot.account == nil,
        snapshot.demo == nil, model.disabled
      else { throw Failure(message: "离线快照或初始操作权限异常") }
      for period in ["前段", "保留期"] {
        model.period = period
        guard model.study?.ranks.count == 30 else { throw Failure(message: "评分数量不符") }
        for group in Parameters.groups {
          model.group = group
          guard let experiment = model.experiment, experiment.id == group,
            !(experiment.curve ?? []).isEmpty
          else { throw Failure(message: "研究组别切换失败") }
        }
      }
      model.group = "B2"
      log("已核对 · 两个区间各九组、各 30 条评分，初始离线操作禁用")

      // 先读一次快照，再查已撤掉的套接字，核对失联时撤销待确认状态。
      await model.refresh()
      let connected =
        model.connected && model.snapshot?.orderAccess == false
        && model.snapshot?.account == nil
      if connected {
        log("已核对 · Swift 客户端收到本机测试快照")
        model.pending = Checkpoint(token: "test-only", detail: "断线检查")
        await model.refresh()
      }
      guard !model.connected, model.pending == nil, model.demoStatus == nil, model.disabled else {
        throw Failure(message: "失联后未停用操作或清除待确认状态")
      }
      log(connected ? "已核对 · 断线后操作停用，待确认状态已清除" : "未通过 · 未收到测试快照")
      model.notice = nil

      var captured = 0
      var unique = Set<Data>()
      for size in [NSSize(width: 920, height: 640), NSSize(width: 1240, height: 800)] {
        let target = dimensions(size)
        window.setContentSize(size)
        window.center()
        for (index, next) in Page.allCases.enumerated() {
          let tag = "\(theme)-\(target)-\(index + 1) \(next.rawValue)"
          model.page = next
          // SwiftUI 的页面切换、工具栏布局和外观提交可能分几个刷新周期完成。
          var issues = [String]()
          var stable = 0
          for attempt in 0..<24 {
            try await Task.sleep(for: .milliseconds(100))
            window.contentView?.layoutSubtreeIfNeeded()
            window.displayIfNeeded()
            issues = inspect(window, model, next, size, expected, targetName)
            stable = issues.isEmpty ? stable + 1 : 0
            if stable >= 3 { break }
            if attempt == 5 {
              if window.effectiveAppearance.bestMatch(from: [.aqua, .darkAqua]) != targetName {
                window.appearance = appearance
              }
              if window.contentView?.bounds.size != size { window.setContentSize(size) }
            }
          }
          if stable < 3 && issues.isEmpty { issues.append("布局尚未稳定") }
          guard let view = window.contentView, window.isVisible,
            view.bounds.width > 0, view.bounds.height > 0,
            let bitmap = view.bitmapImageRepForCachingDisplay(in: view.bounds)
          else {
            log("未通过 · \(tag) 无法创建窗口位图 \(issues.joined(separator: "、"))")
            continue
          }
          view.effectiveAppearance.performAsCurrentDrawingAppearance {
            view.cacheDisplay(in: view.bounds, to: bitmap)
          }
          guard let png = bitmap.representation(using: .png, properties: [:]) else {
            log("未通过 · \(tag) 图像编码失败")
            continue
          }
          // 即使标签与实际外观不一致也留图，只有所有条件成立才计入通过数。
          let filename = "\(theme)-\(target)-\(index + 1).png"
          try png.write(to: output.appendingPathComponent(filename), options: .atomic)
          if png.count <= 4096 || !unique.insert(png).inserted { issues.append("图像过小或重复") }
          let scale = window.backingScaleFactor
          if bitmap.pixelsWide != Int((size.width * scale).rounded())
            || bitmap.pixelsHigh != Int((size.height * scale).rounded())
          {
            issues.append("像素尺寸与目标不符")
          }
          let intensity = meanIntensity(bitmap)
          if let intensity {
            if expected == .light ? intensity < 0.60 : intensity > 0.40 {
              issues.append("画面明暗与目标不符")
            }
          } else {
            issues.append("不透明像素样本不足")
          }
          let summary =
            "视图 \(dimensions(view.bounds.size)) pt，布局 \(dimensions(window.contentLayoutRect.size)) pt"
          let pixels = "\(bitmap.pixelsWide)x\(bitmap.pixelsHigh) px @\(scale)x"
          let reading = intensity.map { String(format: "%.2f", $0) } ?? "—"
          let swiftUI = renderedScheme.map { $0 == .light ? "light" : "dark" } ?? "未知"
          let detail =
            "\(summary)，\(pixels)，SwiftUI \(swiftUI)，窗口 \(window.effectiveAppearance.name.rawValue)，视图 \(view.effectiveAppearance.name.rawValue)，亮度 \(reading)"
          if issues.isEmpty {
            captured += 1
            log("已核对 · \(tag) · \(detail)")
          } else {
            log("未通过 · \(tag) · \(issues.joined(separator: "、")) · \(detail)")
          }
        }
      }
      log("窗口检查 · \(theme) · \(captured)/\(Page.allCases.count * 2)")
      guard connected, captured == Page.allCases.count * 2 else {
        throw Failure(message: "通信或窗口检查未完整通过")
      }
    }

    private static func dimensions(_ size: NSSize) -> String {
      "\(Int(size.width.rounded()))x\(Int(size.height.rounded()))"
    }

    private static func inspect(
      _ window: NSWindow, _ model: ConsoleModel, _ page: Page, _ size: NSSize,
      _ scheme: ColorScheme, _ name: NSAppearance.Name
    ) -> [String] {
      var issues = [String]()
      guard let view = window.contentView else { return ["无内容视图"] }
      if !window.isVisible { issues.append("窗口不可见") }
      if presented != page || model.page != page { issues.append("目标页未呈现") }
      if renderedScheme != scheme { issues.append("SwiftUI 外观不符") }
      if window.effectiveAppearance.bestMatch(from: [.aqua, .darkAqua]) != name {
        issues.append("窗口外观不符")
      }
      if view.effectiveAppearance.bestMatch(from: [.aqua, .darkAqua]) != name {
        issues.append("内容外观不符")
      }
      if view.bounds.size != size { issues.append("视图尺寸不符") }
      return issues
    }

    // 在本应用的内容位图稀疏采样，防止同一深色画面被当作两种外观。
    private static func meanIntensity(_ bitmap: NSBitmapImageRep) -> Double? {
      var total = 0.0
      var count = 0
      for row in 0..<8 {
        for column in 0..<12 {
          let x = (column * 2 + 1) * bitmap.pixelsWide / 24
          let y = (row * 2 + 1) * bitmap.pixelsHigh / 16
          guard let color = bitmap.colorAt(x: x, y: y)?.usingColorSpace(.sRGB),
            color.alphaComponent >= 0.9
          else { continue }
          total +=
            Double(color.redComponent) * 0.2126
            + Double(color.greenComponent) * 0.7152 + Double(color.blueComponent) * 0.0722
          count += 1
        }
      }
      return count >= 48 ? total / Double(count) : nil
    }
  }
#endif
