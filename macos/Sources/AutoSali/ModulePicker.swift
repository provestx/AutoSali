#if os(macOS)
  import AutoSaliCore
  import SwiftUI

  @MainActor struct ModulePicker: View {
    @EnvironmentObject var model: ConsoleModel
    let item: FlowCheck
    @State private var library: DemoModules?
    @State private var busy = false
    @State private var note = ""
    @State private var proposed: String?
    @State private var rollback = false

    var body: some View {
      VStack(alignment: .leading, spacing: 10) {
        HStack {
          Text("模拟策略").font(.headline)
          Spacer()
          if busy { ProgressView().controlSize(.small) }
          Button("检查策略目录") { request() }.accessibilityIdentifier("modules.check")
        }
        row(item.strategy + " · 双腿", option: nil)
        if let library {
          ForEach(library.options) { option in
            row(option.label + (option.choice.directional ? " · 独立多空" : " · 双腿"), option: option)
          }
          if library.canRollback {
            Button("回退到上一策略") { rollback = true; proposed = library.prior }
              .accessibilityIdentifier("modules.rollback")
          }
        }
        if !note.isEmpty {
          Text(note).font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
        }
        if let option = model.demo.moduleOption, option.choice.directional {
          Text("逐币判断方向，允许全部做多、全部做空或空仓。每 15 分钟复评。")
            .font(.callout).foregroundStyle(.secondary)
        }
        Toggle("满仓探索 · 仅限模拟专户", isOn: $model.demo.moduleCash)
          .disabled(model.demo.moduleOption?.cash != true)
          .accessibilityIdentifier("modules.cash")
        Text(model.demo.moduleOption?.cash == true
          ? "按可用 USDT 分配保证金，仍受每币上限、深度和风险约束。"
          : "当前策略或模型授权未开放这项预算。")
          .font(.caption).foregroundStyle(.secondary)
      }
      .disabled(busy || model.disabled || model.demoStatus?.processing == true)
      .confirmationDialog("确认更换模拟策略？", isPresented: Binding(
        get: { proposed != nil }, set: { if !$0 { proposed = nil } }), presenting: proposed
      ) { key in
        Button(rollback ? "确认回退" : "确认安装并选择") { request(key, undo: rollback) }
        Button("取消", role: .cancel) {}
      } message: { key in
        Text((library?.options.first { $0.id == key }?.label ?? item.strategy)
          + "。只影响新场次。不会启动、提交委托或更换模型。")
      }
    }

    private func row(_ label: String, option: DemoModules.Option?) -> some View {
      HStack {
        Text(label).fontWeight(.medium)
        Spacer()
        if model.demo.moduleOption == option {
          Label("已选择", systemImage: "checkmark.circle").foregroundStyle(Style.teal)
        } else if let option, library?.active != option.id {
          Button("安装并选择") { rollback = false; proposed = option.id }
        } else {
          Button("选择") {
            if option == nil, let library, !library.active.isEmpty {
              rollback = false; proposed = ""
            } else {
              model.demo.moduleOption = option
            }
          }
        }
      }
    }

    private func request(_ key: String? = nil, undo: Bool = false) {
      guard !busy else { return }
      busy = true
      model.demo.cancel()
      Task {
        defer { busy = false }
        do {
          let result = try await Client().demoModules(item, confirmed: key == nil ? nil : library,
            key: key, rollback: undo)
          guard model.demo.pairSelection == item, model.demoStatus?.startedAt == nil else { return }
          library = result
          if let key {
            model.demo.moduleOption = result.options.first { $0.id == key }
            model.demo.moduleCash = false
          }
          note = result.options.isEmpty ? "当前模型没有其他兼容策略。" :
            key == nil ? "已核对发行来源和兼容范围。" : "已更新选择，启动前还需确认预算。"
        } catch {
          library = nil
          note = error.localizedDescription
        }
      }
    }
  }
#endif
