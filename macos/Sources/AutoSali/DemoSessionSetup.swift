#if os(macOS)
  import AutoSaliCore
  import Combine
  import SwiftUI

  /// 只在本次设置窗口保存未提交的内容。窗口关闭即丢弃，绝不读取已存凭据。
  @MainActor struct DemoSessionSetup: View {
    private final class Form: ObservableObject {
      @Published var input = DemoSessionInput()
    }

    @StateObject private var form = Form()
    @Environment(\.dismiss) private var dismiss
    let replacing: Bool
    let submit: (DemoSessionInput) -> Void

    var body: some View {
      VStack(alignment: .leading, spacing: 16) {
        HStack {
          Label(replacing ? "更换模拟盘 API" : "连接欧易模拟盘", systemImage: "lock.shield")
            .font(.title2.bold())
          Spacer()
          Tag(name: "仅虚拟资金")
        }
        VStack(alignment: .leading, spacing: 9) {
          step(1, "欧易全球站 → 交易 → 模拟交易 → 个人中心 → 模拟交易 API")
          step(2, "仅供本程序独占的普通模拟账户，只选读取和交易，关闭提币。勿与其他程序共用。")
          step(3, "填写同一组模拟凭据。UID 留空自动核对，填写后必须匹配。")
        }.fixedSize(horizontal: false, vertical: true).quietGroup()
        Grid(alignment: .leading, horizontalSpacing: 12, verticalSpacing: 11) {
          field("API Key", "模拟 API 标识", $form.input.key)
          field("Secret Key", "创建时显示的密钥", $form.input.secret)
          field("Passphrase", "创建 API 时设置的口令", $form.input.passphrase)
          field("模拟账户 UID", "选填，留空自动核对", $form.input.uid)
        }.privacySensitive().controlSize(.large)
        VStack(alignment: .leading, spacing: 7) {
          Toggle("我确认使用本人模拟盘 API，禁止实盘密钥。仅保存到本机钥匙串。", isOn: $form.input.acknowledged)
          Text(
            form.input.issue
              ?? (replacing
                ? "只读验证通过后，将替换本机模拟交易条目。仅监测专户，不会自动启动研究。"
                : "只读验证通过后才保存。仅监测专户，不会自动启动研究。")
          )
          .foregroundStyle(form.input.issue == nil ? Style.teal : Style.amber).font(.callout)
          .fixedSize(horizontal: false, vertical: true)
        }
        Divider()
        HStack {
          if let url = URL(string: "https://www.okx.com/docs-v5/en/#overview-demo-trading-services")
          {
            Link("欧易模拟交易说明 ↗", destination: url)
          }
          Spacer()
          Button("取消") { dismiss() }.keyboardShortcut(.cancelAction)
          Button(replacing ? "验证并替换" : "验证并保存") {
            guard let input = form.input.take() else { return }
            dismiss()
            submit(input)
          }.buttonStyle(.borderedProminent).disabled(form.input.issue != nil)
        }.controlSize(.large)
      }.padding(24).frame(width: 548)
        .onDisappear { form.input = DemoSessionInput() }
    }

    private func step(_ index: Int, _ hint: String) -> some View {
      HStack(alignment: .firstTextBaseline, spacing: 10) {
        Text(String(index)).font(.callout.bold()).foregroundStyle(Style.copper)
          .frame(width: 20, height: 20).background(Style.copper.opacity(0.1), in: Circle())
        Text(hint).lineSpacing(2)
      }.accessibilityElement(children: .combine)
    }

    private func field(_ name: String, _ hint: String, _ text: Binding<String>) -> some View {
      GridRow {
        Text(name).fontWeight(.medium)
        SecureField(name, text: text, prompt: Text(hint))
          .labelsHidden().accessibilityLabel(name).autocorrectionDisabled()
      }
    }
  }
#endif
