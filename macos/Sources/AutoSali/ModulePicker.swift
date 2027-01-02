#if os(macOS)
  import AutoSaliCore
  import SwiftUI
  import Combine

  @MainActor struct ModulePicker: View {
    @EnvironmentObject var model: ConsoleModel
    let item: FlowCheck
    private final class PanelState: ObservableObject {
      @Published var proposed: String?
      @Published var rollback = false
    }
    @StateObject private var panel = PanelState()

    private var catalog: ModuleCatalog { model.demo.moduleCatalog }
    private var issue: String? { catalog.issue(at: model.demoStatus?.revision) }
    private var locked: Bool { issue != nil || model.demoStatus?.processing == true }

    var body: some View {
      VStack(alignment: .leading, spacing: 10) {
        HStack {
          Text("模拟策略").font(.headline)
          Spacer()
          if catalog.requestID != nil { ProgressView().controlSize(.small) }
          Button("检查策略目录") { request() }
            .disabled(catalog.requestID != nil).accessibilityIdentifier("modules.check")
        }
        if let saved = catalog.library {
          if !saved.active.isEmpty && !model.demo.hasModuleSelection {
            Text("上次选择的策略已撤销、过期或与当前模型不兼容。请明确选择其他策略。")
              .foregroundStyle(Style.amber)
          }
          row(item.strategy + " · 双腿", option: nil)
        } else if catalog.failure != nil {
          Text("未能读取已保存的策略，未切换为双腿。请重新检查。").foregroundStyle(Style.amber)
        }
        if let library = catalog.library {
          ForEach(library.options) { option in
            row(option.label + (option.choice.directional ? " · 独立多空" : " · 双腿"), option: option)
          }
          if library.canRollback {
            Button("回退到上一策略") { panel.rollback = true; panel.proposed = library.prior }
              .disabled(locked)
              .accessibilityIdentifier("modules.rollback")
          }
        }
        if let issue {
          Text("策略目录 · " + issue).font(.callout).foregroundStyle(Style.amber).fixedSize(horizontal: false, vertical: true)
        } else if let library = catalog.library {
          Text(library.options.isEmpty ? "可检查策略目录以选择其他策略。" : "已核对发行来源和兼容范围。").font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
        }
        if let option = model.demo.moduleOption, option.choice.directional {
          Text("逐币判断方向，允许全部做多、全部做空或空仓。每 15 分钟复评。")
            .font(.callout).foregroundStyle(.secondary)
        }
        if let bounded = model.demo.moduleOption?.choice.bounded {
          Text(bounded.summary(seats: model.demo.pairSeats)).font(.callout)
        } else {
          Toggle("满仓探索 · 仅限模拟专户", isOn: $model.demo.moduleCash)
            .disabled(!model.demo.canChooseModuleCash || model.demoStatus?.processing == true)
            .accessibilityIdentifier("modules.cash")
          Text(model.demo.moduleOption?.cash == true
            ? (model.demo.moduleOption?.explore?.summary ?? "按可用 USDT 分配保证金，仍受每币上限、深度和风险约束。")
            : "当前策略或模型授权未开放这项预算。")
            .font(.caption).foregroundStyle(.secondary)
        }
      }
      .onChange(of: model.connected && !model.replacedWindow, initial: true) { _, connected in
        if connected && catalog.library == nil { request(restore: true) }
      }
      .disabled(model.disabled)
      .confirmationDialog("确认更换模拟策略？", isPresented: Binding(
        get: { panel.proposed != nil }, set: { if !$0 { panel.proposed = nil } }), presenting: panel.proposed
      ) { key in
        Button(panel.rollback ? "确认回退" : "确认安装并选择") { request(key, undo: panel.rollback) }
        Button("取消", role: .cancel) {}
      } message: { key in
        Text((catalog.library?.options.first { $0.id == key }?.label ?? item.strategy)
          + "。只影响新场次。不会启动、提交委托或更换模型。")
      }
    }

    private func row(_ label: String, option: DemoModules.Option?) -> some View {
      HStack {
        Text(label).fontWeight(.medium)
        Spacer()
        if model.demo.hasModuleSelection && model.demo.moduleOption == option {
          Label("已选择", systemImage: "checkmark.circle").foregroundStyle(Style.teal)
        } else if let option, catalog.library?.active != option.id {
          Button("安装并选择") { panel.rollback = false; panel.proposed = option.id }
        } else {
          Button("选择") {
            if option == nil, let library = catalog.library, !library.active.isEmpty {
              panel.rollback = false; panel.proposed = ""
            } else {
              model.demo.moduleOption = option
            }
          }
        }
      }.disabled(locked)
    }

    private func request(_ key: String? = nil, undo: Bool = false, restore: Bool = false) {
      guard catalog.requestID == nil, key == nil || !locked else { return }
      let confirmed = key == nil ? nil : catalog.library
      let revision = model.demoStatus?.revision
      let id = model.demo.moduleCatalog.begin(revision: revision, changingSelection: key != nil)
      if key != nil { model.demo.cancel() }
      Task {
        do {
          let result = try await Client().demoModules(item, confirmed: confirmed, key: key, rollback: undo, restore: restore)
          guard model.demo.pairSelection == item, catalog.requestID == id else { return }
          model.demo.finishModules(id, result: .success(result))
        } catch {
          model.demo.finishModules(id, result: .failure(error))
        }
      }
    }
  }
#endif
