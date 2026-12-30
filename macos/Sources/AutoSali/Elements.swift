#if os(macOS)
  import AutoSaliCore
  import SwiftUI

  enum Style {
    private static func adaptive(_ day: UInt32, _ night: UInt32) -> Color {
      Color(nsColor: NSColor(name: nil) { appearance in
        let rgb = appearance.bestMatch(from: [.aqua, .darkAqua]) == .darkAqua ? night : day
        return NSColor(srgbRed: CGFloat((rgb >> 16) & 255) / 255,
          green: CGFloat((rgb >> 8) & 255) / 255, blue: CGFloat(rgb & 255) / 255, alpha: 1)
      })
    }

    static let canvas = adaptive(0xF6F5F2, 0x191918)
    static let surface = adaptive(0xFFFFFF, 0x252523)
    static let inset = adaptive(0xF8F6F2, 0x30302D)
    static let ink = adaptive(0x301D12, 0xFAEEE3)
    static let copper = adaptive(0x92502B, 0xF3B484)
    static let navigationIcon = adaptive(0x745946, 0xD9C2AD)
    static let line = adaptive(0xE7E3DD, 0x41403D)
    static let teal = adaptive(0x006E5B, 0x65D5BB)
    static let violet = adaptive(0x5C50A1, 0xBEB3FF)
    static let loss = adaptive(0xBE3337, 0xFF8580)
    static let amber = adaptive(0x945609, 0xFFC671)

    static func percent(_ value: Double) -> String {
      DemoNumber.formatted(value * 100, digits: 2) + "%"
    }
    static func money(_ value: Double) -> String {
      DemoNumber.formatted(value, digits: 2)
    }
    static func pnl(_ raw: String?) -> String {
      guard let raw, let value = Double(raw), value.isFinite else { return "待核实" }
      if value != 0 && abs(value) < 0.000001 { return raw }
      return (value == 0 ? 0 : value).formatted(.number.precision(.fractionLength(2...6)))
    }
    static func decimal(_ raw: String) -> String {
      guard let exact = Decimal(string: raw, locale: Locale(identifier: "en_US_POSIX")) else {
        return "—"
      }
      return NSDecimalNumber(decimal: exact).stringValue
    }
    static func date(_ ms: Int) -> String {
      guard ms > 0 else { return "—" }
      return ShanghaiClock.short(Date(timeIntervalSince1970: Double(ms / 1000))) + " 北京"
    }
    static func eventTime(_ ms: Int) -> String { ShanghaiClock.event(ms) }
  }

  extension View {
    func panelSurface() -> some View {
      let shape = RoundedRectangle(cornerRadius: 15, style: .continuous)
      return background(Style.surface, in: shape)
        .overlay(shape.strokeBorder(Style.line))
        .shadow(color: Color.black.opacity(0.035), radius: 4, y: 2)
    }

    func quietGroup() -> some View {
      padding(12).frame(maxWidth: .infinity, alignment: .leading)
        .background(Style.inset, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
    }
  }

  struct AutoSaliLogo: View {
    let size: CGFloat
    private static let logo = Brand.logoURL.flatMap { NSImage(contentsOf: $0) }

    var body: some View {
      let shape = RoundedRectangle(cornerRadius: size * 0.24, style: .continuous)
      Group {
        if let logo = Self.logo {
          Image(nsImage: logo).resizable().interpolation(.high).scaledToFit()
        } else {
          Text("A").bold().foregroundStyle(.black)
        }
      }
      .frame(width: size, height: size)
      .background(Color(red: 0.995, green: 0.989, blue: 0.98), in: shape)
      .overlay(shape.strokeBorder(.black.opacity(0.09)))
      .shadow(color: Color.black.opacity(0.06), radius: 2, y: 1)
      .accessibilityHidden(true)
    }
  }

  struct FilterField: View {
    let prompt: String
    @Binding var text: String

    var body: some View {
      HStack(spacing: 7) {
        Image(systemName: "magnifyingglass").foregroundStyle(.secondary).accessibilityHidden(true)
        TextField(prompt, text: $text).textFieldStyle(.plain).accessibilityLabel(prompt)
        if !text.isEmpty {
          Button { text = "" } label: {
            Image(systemName: "xmark.circle.fill").foregroundStyle(.secondary)
          }.buttonStyle(.plain).help("清空搜索").accessibilityLabel("清空搜索")
        }
      }.padding(.horizontal, 10).frame(minHeight: 31)
        .background(Style.surface, in: RoundedRectangle(cornerRadius: 8))
        .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(Style.line))
    }
  }

  /// 只在有足够空间时并排，超宽窗口仍然保持两栏。按每一行最高的内容排下一行。
  struct PairedColumns: Layout {
    let minimum: CGFloat
    var spacing: CGFloat = 16

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
      let available = proposal.width ?? minimum
      let width = available.isFinite ? available : minimum * 2 + spacing
      return CGSize(width: width, height: arrange(width, subviews: subviews, at: nil))
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
      _ = arrange(bounds.width, subviews: subviews, at: bounds.origin)
    }

    private func arrange(_ width: CGFloat, subviews: Subviews, at origin: CGPoint?) -> CGFloat {
      let paired = width >= minimum * 2 + spacing && subviews.count > 1
      let column = paired ? (width - spacing) / 2 : width
      let proposal = ProposedViewSize(width: column, height: nil)
      var y: CGFloat = 0
      var rowHeight: CGFloat = 0
      for (index, child) in subviews.enumerated() {
        let second = paired && index % 2 == 1
        if index > 0 && !second {
          y += rowHeight + spacing
          rowHeight = 0
        }
        rowHeight = max(rowHeight, child.sizeThatFits(proposal).height)
        if let origin {
          let x = origin.x + (second ? column + spacing : 0)
          child.place(at: CGPoint(x: x, y: origin.y + y), anchor: .topLeading, proposal: proposal)
        }
      }
      return y + rowHeight
    }
  }

  struct SectionTitle: View {
    let name: String
    var body: some View {
      HStack(spacing: 9) {
        Capsule().fill(Style.copper).frame(width: 3, height: 15).accessibilityHidden(true)
        Text(name).font(.system(size: 16, weight: .semibold)).foregroundStyle(Style.ink)
          .fixedSize(horizontal: false, vertical: true).accessibilityAddTraits(.isHeader)
      }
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
          SectionTitle(name: title)
          if let subtitle {
            Text(subtitle).font(.callout).lineSpacing(3).foregroundStyle(.secondary).fixedSize(
              horizontal: false, vertical: true)
          }
        }
        content
      }.padding(18).frame(maxWidth: .infinity, alignment: .leading).panelSurface()
    }
  }

  struct Tag: View {
    let name: String
    var tint: Color = Style.teal
    var body: some View {
      let shape = RoundedRectangle(cornerRadius: 7, style: .continuous)
      Text(name).font(.callout.weight(.semibold)).monospacedDigit()
        .foregroundStyle(tint).fixedSize(horizontal: false, vertical: true)
        .padding(.horizontal, 8).padding(.vertical, 4)
        .background(tint.opacity(0.095), in: shape)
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
        Text(value).font(.system(size: 23, weight: .semibold, design: .rounded)).monospacedDigit()
          .lineLimit(1).minimumScaleFactor(0.60).allowsTightening(true)
          .foregroundStyle(tint).frame(minHeight: 27, alignment: .leading).help(value)
        Text(caption).font(.callout.monospacedDigit()).foregroundStyle(.primary.opacity(0.75))
          .lineLimit(1).minimumScaleFactor(0.8).help(caption)
      }.padding(.vertical, 4)
        .frame(maxWidth: .infinity, alignment: .topLeading)
        .accessibilityElement(children: .combine)
    }
  }

  struct Heading: View {
    let title: String
    let detail: String
    var body: some View {
      VStack(alignment: .leading, spacing: 6) {
        Text(title).font(.system(size: 26, weight: .bold)).foregroundStyle(Style.ink).accessibilityAddTraits(.isHeader)
        Text(detail).font(.callout).foregroundStyle(.secondary).lineSpacing(3).fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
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
              Text("时间（北京时间）")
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
