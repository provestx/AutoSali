#if os(macOS)
  import AutoSaliCore
  import Combine
  import SwiftUI

  @MainActor struct ModePicker: View {
    private final class Selection: ObservableObject {
      @Published var mode = "15min"
      @Published var choices: ModeParts?
      @Published var selected = ["", "", ""]
      @Published var seats = 5
      @Published var busy = false
      @Published var message = "只影响下一次离线回放，不改变模拟会话或账户权限。"
    }
    @StateObject private var pick = Selection()
    private let roles = ["model", "weights", "strategy"]
    private let titles = ["模型", "权重", "策略"]

    var body: some View {
      Panel("离线组件", pick.message) {
        Picker("运行模式", selection: $pick.mode) {
          ForEach(["3min", "15min", "1d"], id: \.self) { Text($0) }
        }.pickerStyle(.segmented).onChange(of: pick.mode) { _, _ in
          pick.choices = nil
          pick.message = "请读取当前模式的签名目录。"
        }
        HStack {
          Button("读取签名目录") { request() }.accessibilityIdentifier("mode.list")
          if pick.busy { ProgressView().controlSize(.small) }
        }
        if let p = pick.choices, p.mode == pick.mode {
          let missing = roles.indices.filter { i in !p.options.contains { $0.role == roles[i] } }
          if !missing.isEmpty {
            Text("当前模式未提供可选的" + missing.map { titles[$0] }.joined(separator: "、") + "。其他模式的模型不可代用。")
              .accessibilityIdentifier("mode.unavailable")
          }
          ForEach(roles.indices, id: \.self) { i in
            Picker(titles[i], selection: $pick.selected[i]) {
              Text("请选择").tag("")
              ForEach(p.options.filter { $0.role == roles[i] }) { item in
                Text(item.label + (p.current.contains(item.pin) ? " · 当前" : "")).tag(item.pin)
              }
            }
          }
          Stepper("最多同时占用 \(pick.seats) 席", value: $pick.seats, in: 1...5)
          HStack {
            Button("确认切换离线组合") { request(p) }
              .disabled(pick.selected.contains("") || (pick.selected == p.current && pick.seats == p.seats))
            Button("回退到本模式前一组合") { request(p, rollback: true) }
              .disabled(!p.canRollback || !missing.isEmpty)
          }
        }
      }.disabled(pick.busy)
    }

    private func request(_ prior: ModeParts? = nil, rollback: Bool = false) {
      guard !pick.busy else { return }
      pick.busy = true
      Task {
        defer { pick.busy = false }
        do {
          let state = try await Client().modeParts(pick.mode, confirmed: prior,
            pins: prior == nil || rollback ? [] : pick.selected, seats: pick.seats, rollback: rollback)
          if let prior {
            pick.choices = nil
            pick.message = state.generation > prior.generation ? "已更新本模式离线选择，其他模式保持不变。" : "选择未变化。"
          } else {
            pick.choices = state
            pick.seats = state.seats
            pick.selected = roles.map { role in
              state.options.first { $0.role == role && state.current.contains($0.pin) }?.pin ?? ""
            }
            pick.message = pick.selected.contains("") && !state.current.isEmpty
              ? "原选择有不可用的组件，请核对后再切换。" : "选择仅用于离线回放。"
          }
        } catch {
          pick.choices = nil
          pick.message = "未能核实目录或选择。请检查后台、空场状态和发行来源后刷新。"
        }
      }
    }
  }
#endif
