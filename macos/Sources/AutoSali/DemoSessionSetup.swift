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
        VStack(alignment: .leading, spacing: 6) {
          Text("1   在欧易全球站打开「交易 → 模拟交易 → 个人中心 → 模拟交易 API」。")
          Text("2   为独立标准模拟子账户创建 API，只选读取和交易，禁用提币。")
          Text("3   核对模拟子账户 UID，填写同一组凭据。请勿输入实盘密钥。")
        }.fixedSize(horizontal: false, vertical: true)
        Grid(alignment: .leading, horizontalSpacing: 12, verticalSpacing: 11) {
          field("模拟子账户 UID", "在模拟交易中核对", $form.input.uid)
          field("API Key", "模拟 API 标识", $form.input.key)
          field("Secret Key", "创建时显示的密钥", $form.input.secret)
          field("Passphrase", "创建 API 时设置的口令", $form.input.passphrase)
        }.privacySensitive().controlSize(.large)
        VStack(alignment: .leading, spacing: 7) {
          Toggle("我确认使用模拟交易专户，凭据仅保存到这台 Mac 的钥匙串。", isOn: $form.input.acknowledged)
          Text(
            form.input.issue
              ?? (replacing
                ? "只读验证通过后，将替换本机模拟交易条目。仅监测专户，不会自动启动研究。"
                : "只读验证通过后才保存。仅监测专户，不会自动启动研究。")
          )
          .foregroundStyle(.secondary).font(.callout)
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
        }
      }.padding(24).frame(width: 548)
        .onDisappear { form.input = DemoSessionInput() }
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
