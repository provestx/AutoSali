#if os(macOS)
  import AutoSaliCore
  import SwiftUI

  enum Style {
    static let teal = Color(
      nsColor: NSColor(name: nil) { appearance in
        appearance.bestMatch(from: [.aqua, .darkAqua]) == .darkAqua
          ? NSColor(srgbRed: 0.25, green: 0.83, blue: 0.73, alpha: 1)
          : NSColor(srgbRed: 0.01, green: 0.45, blue: 0.39, alpha: 1)
      })
    static let navigationIcon = Color(
      nsColor: NSColor(name: nil) { appearance in
        appearance.bestMatch(from: [.aqua, .darkAqua]) == .darkAqua
          ? NSColor(srgbRed: 0.75, green: 0.84, blue: 0.86, alpha: 1)
          : NSColor(srgbRed: 0.15, green: 0.32, blue: 0.36, alpha: 1)
      })
    static let violet = Color(
      nsColor: NSColor(name: nil) { appearance in
        appearance.bestMatch(from: [.aqua, .darkAqua]) == .darkAqua
          ? NSColor(srgbRed: 0.72, green: 0.67, blue: 1, alpha: 1)
          : NSColor(srgbRed: 0.31, green: 0.23, blue: 0.73, alpha: 1)
      })
    static let ink = Color(red: 0.06, green: 0.20, blue: 0.26)
    static let loss = Color(nsColor: .systemRed)
    static let amber = Color(nsColor: .systemOrange)
    static func percent(_ value: Double) -> String {
      String(format: "%.2f%%", value * 100)
    }
    static func money(_ value: Double) -> String {
      value.formatted(.number.precision(.fractionLength(2)))
    }
    static func decimal(_ raw: String) -> String {
      guard let exact = Decimal(string: raw, locale: Locale(identifier: "en_US_POSIX")) else {
        return "—"
      }
      return NSDecimalNumber(decimal: exact).stringValue
    }
    static func date(_ ms: Int) -> String {
      guard ms > 0 else { return "—" }
      let d = Date(timeIntervalSince1970: Double(ms) / 1000)
      return d.formatted(
        .dateTime.locale(Locale(identifier: "zh_CN")).month(.twoDigits).day(.twoDigits).hour(
          .twoDigits(amPM: .omitted)
        ).minute(.twoDigits))
    }

    // 事件按 UTC 毫秒核对，研究摘要继续用本机时间。
    private static let eventClock: DateFormatter = {
      let formatter = DateFormatter()
      formatter.locale = Locale(identifier: "en_US_POSIX")
      formatter.timeZone = TimeZone(secondsFromGMT: 0)
      formatter.dateFormat = "yyyy-MM-dd HH:mm:ss.SSS"
      return formatter
    }()
    static func eventTime(_ ms: Int) -> String {
      guard ms > 0 else { return "时间待核实" }
      return eventClock.string(from: Date(timeIntervalSince1970: Double(ms) / 1000))
    }
  }

  struct Panel<Content: View>: View {
    var title: String
    var subtitle: String?
    var content: Content
    init(_ title: String, _ subtitle: String? = nil, @ViewBuilder content: () -> Content) {
      self.title = title
      self.subtitle = subtitle
      self.content = content()
    }
    var body: some View {
      VStack(alignment: .leading, spacing: 12) {
        VStack(alignment: .leading, spacing: 5) {
          Text(title).font(.system(size: 15, weight: .semibold))
            .accessibilityAddTraits(.isHeader)
          if let subtitle {
            Text(subtitle).font(.callout).foregroundStyle(.secondary).fixedSize(
              horizontal: false, vertical: true)
          }
        }
        content
      }.padding(16).frame(maxWidth: .infinity, alignment: .leading)
        .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 10))
    }
  }

  struct Tag: View {
    let name: String
    var tint: Color = Style.teal
    var body: some View {
      let shape = RoundedRectangle(cornerRadius: 5)
      Text(name).font(.callout.weight(.semibold)).monospacedDigit()
        .foregroundStyle(.primary).fixedSize(horizontal: false, vertical: true)
        .padding(.horizontal, 7).padding(.vertical, 3)
        .background(tint.opacity(0.12), in: shape)
        .overlay(shape.strokeBorder(tint.opacity(0.35)))
        .layoutPriority(1)
    }
  }

  struct Metric: View {
    let name: String
    let value: String
    let caption: String
    var tint: Color = .primary
    var body: some View {
      VStack(alignment: .leading, spacing: 5) {
        Text(name).font(.callout.weight(.medium)).foregroundStyle(.primary)
        Text(value).font(.system(size: 22, weight: .semibold)).monospacedDigit()
          .lineLimit(1).minimumScaleFactor(0.60).allowsTightening(true)
          .foregroundStyle(tint).frame(minHeight: 27, alignment: .leading).help(value)
        Text(caption).font(.callout).foregroundStyle(.primary.opacity(0.75))
          .fixedSize(horizontal: false, vertical: true)
      }.padding(.horizontal, 6).padding(.vertical, 4)
        .frame(maxWidth: .infinity, alignment: .topLeading)
        .accessibilityElement(children: .combine)
    }
  }

  struct Heading: View {
    let title: String
    let detail: String
    var body: some View {
      VStack(alignment: .leading, spacing: 6) {
        Text(title).font(.system(size: 25, weight: .bold)).accessibilityAddTraits(.isHeader)
        Text(detail).font(.callout).foregroundStyle(.secondary).textSelection(.enabled)
      }.frame(maxWidth: .infinity, alignment: .leading)
    }
  }

  struct MessageList: View {
    let items: [Message]
    var relative = false
    var emptyText = "暂无记录"
    var body: some View {
      if items.isEmpty {
        Text(emptyText).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
          .padding(.vertical, 8).frame(maxWidth: .infinity, alignment: .leading)
      } else {
        Grid(alignment: .topLeading, horizontalSpacing: 12, verticalSpacing: 10) {
          if !relative {
            GridRow {
              Text("行号")
              Text("时间（UTC）")
              Text("事件")
            }.font(.callout).foregroundStyle(.secondary)
          }
          ForEach(Array(items.enumerated()), id: \.offset) { pair in
            GridRow(alignment: .firstTextBaseline) {
              Text("\(pair.offset + 1)").font(.callout.monospacedDigit()).fixedSize()
                .foregroundStyle(.secondary)
              Text(relative ? pair.element.elapsed : Style.eventTime(pair.element.at))
                .font(.callout.monospacedDigit()).foregroundStyle(.primary.opacity(0.75))
                .bold(!relative && pair.element.at <= 0).fixedSize()
              Text(pair.element.detail).frame(maxWidth: .infinity, alignment: .leading)
                .fixedSize(horizontal: false, vertical: true)
                .textSelection(.enabled)
            }.accessibilityElement(children: .combine)
          }
        }
      }
    }
  }

  struct Unavailable: View {
    var body: some View {
      ContentUnavailableView(
        "暂无研究报告", systemImage: "chart.xyaxis.line",
        description: Text("在后台载入已冻结的研究结果，或切换研究区间。"))
    }
  }
#endif
