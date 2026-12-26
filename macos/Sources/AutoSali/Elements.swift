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
      VStack(alignment: .leading, spacing: 15) {
        VStack(alignment: .leading, spacing: 5) {
          Text(title).font(.system(size: 15, weight: .semibold))
          if let subtitle {
            Text(subtitle).font(.callout).foregroundStyle(.secondary).fixedSize(
              horizontal: false, vertical: true)
          }
        }
        content
      }.padding(18).frame(maxWidth: .infinity, alignment: .leading)
        .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 14))
        .overlay(
          RoundedRectangle(cornerRadius: 14).strokeBorder(
            Color.primary.opacity(0.075), lineWidth: 1))
    }
  }

  struct Tag: View {
    let name: String
    var tint: Color = Style.teal
    var body: some View {
      Text(name).lineLimit(1).font(.system(size: 11, weight: .semibold))
        .foregroundStyle(tint).padding(.horizontal, 8).padding(.vertical, 4)
        .background(tint.opacity(0.1), in: Capsule())
    }
  }

  struct Metric: View {
    let name: String
    let value: String
    let caption: String
    var tint: Color = .primary
    var body: some View {
      VStack(alignment: .leading, spacing: 9) {
        Text(name).font(.callout).foregroundStyle(.secondary)
        Text(value).font(.system(size: 25, weight: .semibold, design: .rounded))
          .monospacedDigit().lineLimit(1).minimumScaleFactor(0.66).foregroundStyle(tint)
        Text(caption).font(.caption).foregroundStyle(.secondary).lineLimit(2)
      }.padding(16).frame(maxWidth: .infinity, alignment: .leading)
        .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 13))
        .overlay(RoundedRectangle(cornerRadius: 13).strokeBorder(.primary.opacity(0.07)))
        .accessibilityElement(children: .combine)
    }
  }

  struct Heading: View {
    let title: String
    let detail: String
    var body: some View {
      VStack(alignment: .leading, spacing: 6) {
        Text(title).font(.system(size: 25, weight: .bold))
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
        Text(emptyText).foregroundStyle(.secondary)
      } else {
        Grid(alignment: .leading, horizontalSpacing: 16, verticalSpacing: 12) {
          ForEach(Array(items.enumerated()), id: \.offset) { pair in
            GridRow {
              if relative {
                Text("\(pair.offset + 1)").font(.caption.monospacedDigit()).foregroundStyle(
                  .secondary)
              }
              Text(
                relative
                  ? pair.element.elapsed
                  : Style.date(pair.element.at)
              )
              .font(.caption.monospacedDigit()).foregroundStyle(.secondary)
              Text(pair.element.detail).font(.callout).textSelection(.enabled)
            }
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
