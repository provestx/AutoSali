#if os(macOS)
  import AppKit
  import AutoSaliCore
  import Charts
  import SwiftUI

  private func decimal(_ n: Double) -> String { String(format: "%.6f", n) }
  private func signed(_ n: Double) -> String { String(format: "%+.6f", n) }
  private func interval(_ part: ProvMO.Window) -> String {
    ShanghaiClock.instant(part.fromUtc) + " 至 " + ShanghaiClock.instant(part.untilUtc)
  }
  private struct DetailRow: View {
    let label, value: String
    init(_ label: String, _ value: String) {
      self.label = label
      self.value = value
    }
    var body: some View {
      HStack(alignment: .firstTextBaseline, spacing: 14) {
        Text(label).foregroundStyle(.secondary).frame(width: 105, alignment: .leading)
        Text(value).fixedSize(horizontal: false, vertical: true).monospacedDigit().textSelection(
          .enabled)
        Spacer(minLength: 0)
      }.accessibilityElement(children: .combine)
    }
  }

  struct ProvMOPage: View {
    @ObservedObject var desk: ReleaseDesk
    var body: some View {
      VStack(alignment: .leading, spacing: 18) {
        if desk.info?.unifiedReady == true {
          HStack {
            Label("ProvMO 0.1 · 双周期 r1 已核验", systemImage: "checkmark.seal.fill")
              .font(.headline).foregroundStyle(Style.teal)
            Spacer()
            Text("在模拟盘会话页选择 24 小时或 180 秒").foregroundStyle(.secondary)
          }.padding(14).panelSurface()
        }
        if let card = desk.current {
          HStack {
            Heading(
              title: "ProvMO  " + card.manifest.version,
              detail: "未来 24 小时上涨概率  /  池化二元逻辑回归  /  L2 正则化")
            Tag(name: "仅离线研究", tint: Style.violet)
            Tag(name: "已校验本机副本")
          }
          Picker("模型信息", selection: $desk.selected) {
            Text("模型卡").tag(0)
            Text("特征与权重").tag(1)
            Text("样本与验证").tag(2)
            Text("版本与更新").tag(3)
          }.pickerStyle(.segmented).labelsHidden()
          switch desk.selected {
          case 1: CoefficientsView(card: card, offset: $desk.offset)
          case 2:
            ReplayView(card: card, desk: desk)
            EvaluationView(card: card, split: $desk.split)
          case 3:
            UpdateControls(desk: desk, channel: .model)
            ComparisonView(card: card, previous: desk.previous)
          default: ModelSummary(card: card, path: desk.info?.modelPath)
          }
        } else {
          Heading(title: "ProvMO", detail: "本机离线研究  /  模型与软件分别更新")
          Panel(desk.info?.damaged == true ? "模型校验未通过" : "可选的原版 Daily 历史资料") {
            Text(desk.info?.unifiedReady == true
              ? "双周期模型已就绪。仅在需要完整历史复算时另行检查 Daily 历史资料。"
              : "下方可安装双周期。仅在需要完整历史复算时另行检查 Daily 历史资料。")
            Text("安装后可核对权重、评估与历史样本。模型不会启用策略或发送订单。")
              .foregroundStyle(.secondary)
          }
          UpdateControls(desk: desk, channel: .model)
        }
      }.onAppear { desk.refresh() }
    }
  }

  private struct ModelSummary: View {
    let card: ProvMO
    let path: String?
    var body: some View {
      let m = card.manifest
      let train = card.model.fit
      LazyVGrid(
        columns: Array(repeating: GridItem(.flexible(), spacing: 12), count: 3), spacing: 12
      ) {
        Metric(
          name: "训练样本", value: String(train.rows), caption: "正例 " + String(train.positives) + " 行")
        Metric(
          name: "可学习参数", value: String(card.weights.count + 1),
          caption: "\(card.weights.count) 个权重和 1 个截距", tint: Style.violet)
        Metric(
          name: "模型文件", value: String(m.files["model.json"]?.bytes ?? 0) + " B",
          caption: "原始包 " + String(card.size) + " 字节")
      }
      Panel(
        "区间误差与基准",
        "Brier 衡量概率预测误差，越低越好。基准对每个样本都预测 " + Style.percent(train.baseRate) + " 的上涨概率。"
      ) {
        Chart {
          ForEach(ProvMO.sections, id: \.0) { item in
            if let sample = m.evaluation[item.0] {
              BarMark(x: .value("区间", item.1), y: .value("分数", sample.brier))
                .position(by: .value("方法", "ProvMO")).foregroundStyle(Style.violet)
              BarMark(x: .value("区间", item.1), y: .value("分数", sample.referenceBrier))
                .position(by: .value("方法", "固定基准")).foregroundStyle(Style.teal)
            }
          }
        }.frame(height: 158).chartLegend(.hidden)
        HStack {
          Label("ProvMO", systemImage: "square.fill").foregroundStyle(Style.violet)
          Label("固定基准", systemImage: "square.fill").foregroundStyle(Style.teal)
          Spacer()
          Text("校验指标 · 不代表收益").foregroundStyle(.secondary)
        }.font(.caption)
        ForEach(["holdout24", "forward26"], id: \.self) { key in
          if let sample = m.evaluation[key] {
            HStack {
              Text(key == "holdout24" ? "2024 保留期" : "2026 外推期").fontWeight(.medium)
              Spacer()
              Text("模型 " + decimal(sample.brier) + "  ·  基准 " + decimal(sample.referenceBrier))
                .monospacedDigit()
              Tag(
                name: signed(sample.delta)
                  + (sample.delta > 0 ? "  误差更大" : sample.delta < 0 ? "  误差更小" : "  相同"),
                tint: sample.delta > 0 ? Style.amber : Style.teal)
            }
          }
        }
        DisclosureGroup("如何理解 Brier 分数？") {
          VStack(alignment: .leading, spacing: 8) {
            Text("上涨记为 1，未上涨记为 0。每次用预测概率减去实际结果再平方，最后取平均。")
            Text("例如，预测上涨概率为 70%。如果上涨，误差为 0.09。如果没有上涨，误差为 0.49。预测越自信，判断错时惩罚越大。")
            Text("基准来自训练样本中的上涨比例。保留期检验同年未参与训练的后续样本，外推期检验更晚的市场数据。差值为模型分数减去基准分数。")
          }.fixedSize(horizontal: false, vertical: true).foregroundStyle(.secondary)
            .frame(maxWidth: .infinity, alignment: .leading).padding(.top, 6)
        }
      }
      Panel("来源与兼容性", "训练窗口和冻结时刻按北京时间显示，只有日期的来源保留原日期。") {
        if let period = m.evaluation["fit24"] { DetailRow("训练数据", interval(period) + "  北京时间，右端不含") }
        DetailRow("训练日期", train.trainedAtUtc.map(ShanghaiClock.instant) ?? "未单独记录，待验证")
        DetailRow("冻结时间（北京）", ShanghaiClock.instant(m.frozenAtUtc))
        DetailRow("行情来源", m.lineage.source)
        DetailRow("依赖", m.dependencies.joined(separator: "、") + " ≥ " + m.compatible.minPython)
        DetailRow(
          "读取器", m.compatible.minReader + " ≤ 版本 < " + m.compatible.beforeReader + "  ·  JSON")
        DetailRow("包格式", m.schema)
        DetailRow("包 SHA-256", card.digest)
        DetailRow("模型 SHA-256", m.files["model.json"]?.sha256 ?? "待验证")
        DetailRow("数据快照", m.lineage.snapshotSha256)
        DetailRow("训练提交", m.lineage.trainingCommit)
        DetailRow("评估提交", m.lineage.evaluationCommit)
        if let path {
          let url = URL(fileURLWithPath: path)
          Button("在访达中查看真实模型文件") { NSWorkspace.shared.activateFileViewerSelecting([url]) }
        }
      }
      Panel("研究局限") {
        if m.version == "0.1" {
          Text("0.1 在验证、保留和外推区间的概率误差均高于固定基准，尚未证明预测优势或盈利。")
            .foregroundStyle(Style.amber).fixedSize(horizontal: false, vertical: true)
        }
        Text(
          "模型按小时历史数据构造每日样本，只预测方向概率。时间外推同时改变市场时期与合约构成。历史评估没有模拟滑点、手续费和仓位执行，不能换算成收益。研究线其他规则的资金曲线不属于 ProvMO。"
        )
        .fixedSize(horizontal: false, vertical: true).foregroundStyle(.secondary)
      }
    }
  }

  private struct CoefficientsView: View {
    let card: ProvMO
    @Binding var offset: Int
    private let count = 12
    private var rows: [ProvMO.Weight] { Array(card.weights.dropFirst(offset).prefix(count)) }
    var body: some View {
      let positive = card.weights.filter { $0.coefficient > 0 }.count
      let negative = card.weights.filter { $0.coefficient < 0 }.count
      Panel(
        "标准化系数分布",
        "正权重 \(positive) 个，负权重 \(negative) 个，零权重 \(card.weights.count-positive-negative) 个。截距 "
          + signed(card.model.intercept) + "。相同标准化幅度下，系数方向表示对预测对数几率的影响。"
      ) {
        Chart(rows) { row in
          BarMark(x: .value("系数", row.coefficient), y: .value("特征", row.id))
            .foregroundStyle(row.coefficient >= 0 ? Style.teal : Style.violet)
            .annotation(position: row.coefficient >= 0 ? .trailing : .leading) {
              Text(signed(row.coefficient)).monospacedDigit().font(.caption2)
            }
          RuleMark(x: .value("零", 0.0)).foregroundStyle(Color.secondary.opacity(0.25))
        }.chartXScale(range: .plotDimension(startPadding: 64, endPadding: 64))
          .frame(height: CGFloat(max(4, rows.count) * 38))
        Text("正值与负值分别标出，系数不代表因果关系。").font(.caption).foregroundStyle(.secondary)
      }
      Panel(
        "逐项权重",
        "显示第 \(offset+1) 至 \(min(offset+count,card.weights.count)) 项，共 \(card.weights.count) 项。原始精度可在模型卡中打开本地文件查看。"
      ) {
        Grid(alignment: .leading, horizontalSpacing: 16, verticalSpacing: 12) {
          GridRow {
            Text("特征")
            Text("权重")
            Text("训练均值")
            Text("标准差")
          }.foregroundStyle(.secondary)
          ForEach(rows) { row in
            GridRow {
              Text(row.id).fontWeight(.medium)
              Text(signed(row.coefficient)).foregroundStyle(
                row.coefficient >= 0 ? Style.teal : Style.violet)
              Text(decimal(row.center))
              Text(decimal(row.scale))
            }
            Text(row.meaning).font(.caption).foregroundStyle(.secondary).frame(
              maxWidth: .infinity, alignment: .leading)
          }
        }.monospacedDigit().textSelection(.enabled)
        if card.weights.count > count {
          HStack {
            Button("上一页") { offset = max(0, offset - count) }.disabled(offset == 0)
            Spacer()
            Button("下一页") { offset += count }.disabled(offset + count >= card.weights.count)
          }
        }
      }
      Panel("输入、标准化与输出") {
        DetailRow("特征输入", "每个合约在北京时间 08:00 取样。使用 t−26 至 t−2 的 25 根连续正数小时收盘价。")
        DetailRow("标准化", "按训练集均值和标准差归一化，截断至 ±" + String(card.model.clip) + "。")
        DetailRow("输出", card.model.output + "  ·  0 到 1 的概率，缺少合格输入时为空。")
        DetailRow("标签", "t+23 小时收盘价严格高于 t 时刻开盘价记为上涨，相等时记为未上涨。")
      }
    }
  }

  private struct ReplayView: View {
    let card: ProvMO
    @ObservedObject var desk: ReleaseDesk

    var body: some View {
      let output = card.replay
      Panel("本机离线推理", "只读取包内保留期的历史样本。预测使用 25 根收盘价，标签用于事后核对。") {
        DetailRow("样本", output.sampleId)
        DetailRow(
          "24 小时上涨概率", Style.percent(output.probability) + (output.up ? "  ·  实际上涨" : "  ·  实际未上涨"))
        DetailRow(
          "本机复算",
          String(output.count) + " 行  ·  Brier " + decimal(output.brier)
            + "  ·  基准 " + decimal(output.referenceBrier))
        HStack {
          TextField("合约@日期，例如 BTC-USDT-SWAP@2024-09-01", text: $desk.sampleID)
            .textFieldStyle(.roundedBorder)
          Button("离线计算") {
            var request = UpdateRequest(op: "predict", channel: .model)
            request.digest = card.digest
            request.sample = desk.sampleID.trimmingCharacters(in: .whitespacesAndNewlines)
              .uppercased()
            desk.send(request)
          }.disabled(desk.sampleID.isEmpty || desk.busy)
        }
        if let label = desk.progress {
          Text(label).foregroundStyle(.secondary)
        } else if desk.failed, let outcome = desk.outcome {
          Text(outcome).foregroundStyle(Style.amber)
        }
      }
    }
  }

  private struct EvaluationView: View {
    let card: ProvMO
    @Binding var split: String
    var body: some View {
      let evidence = card.evaluation
      let train = card.model.fit
      Panel("时间切分与覆盖", "按北京时间显示，区间不含终点。只有保留期附带逐样本输入与标签。") {
        Picker("区间", selection: $split) {
          ForEach(ProvMO.sections, id: \.0) { item in Text(item.1).tag(item.0) }
        }.pickerStyle(.segmented).labelsHidden()
        if let sample = card.manifest.evaluation[split] {
          DetailRow("数据窗口", interval(sample))
          ProgressView(value: Double(sample.usable), total: Double(sample.planned)).tint(Style.teal)
          DetailRow(
            "可用样本", "\(sample.usable) / \(sample.planned)  ·  排除 \(sample.planned-sample.usable) 行")
          DetailRow("分类错误率", Style.percent(sample.errorRate) + "  ·  AUC " + decimal(sample.auc))
          DetailRow(
            "Brier 分数",
            decimal(sample.brier) + "  ·  基准 " + decimal(sample.referenceBrier) + "  ·  差值 "
              + signed(sample.delta))
        }
      }
      Panel("保留期分块误差", "每个点是连续五日内模型与基准的 Brier 分数差。零线以上表示模型误差更大。") {
        Chart {
          RuleMark(y: .value("基准差", 0.0)).foregroundStyle(.secondary).lineStyle(
            StrokeStyle(lineWidth: 1, dash: [4, 4]))
          ForEach(evidence.blocks, id: \.index) { block in
            LineMark(x: .value("块", block.index + 1), y: .value("分数差", block.brierDiff))
              .foregroundStyle(Style.violet)
            PointMark(x: .value("块", block.index + 1), y: .value("分数差", block.brierDiff))
              .foregroundStyle(block.brierDiff > 0 ? Style.amber : Style.teal)
          }
        }.frame(height: 175)
        DetailRow(
          "逐块剔除",
          "差值范围 " + signed(evidence.omitBlockMin) + " 至 " + signed(evidence.omitBlockMax))
      }
      Panel("保留期概率校准", "横轴为分组平均预测概率，纵轴为实际上涨频率。虚线表示完全校准。空组不绘制。") {
        Chart {
          LineMark(x: .value("预测", 0.0), y: .value("频率", 0.0)).foregroundStyle(.secondary)
            .lineStyle(StrokeStyle(lineWidth: 1, dash: [4, 4]))
          LineMark(x: .value("预测", 1.0), y: .value("频率", 1.0)).foregroundStyle(.secondary)
            .lineStyle(StrokeStyle(lineWidth: 1, dash: [4, 4]))
          ForEach(evidence.calibration, id: \.bin) { bin in
            if let mean = bin.mean, let rate = bin.frequency, bin.n > 0 {
              PointMark(x: .value("预测", mean), y: .value("频率", rate)).foregroundStyle(Style.teal)
                .symbolSize(54).annotation(position: rate > 0.84 ? .bottom : .top) {
                  Text("\(bin.n) 行").font(.caption2)
                }
            }
          }
        }.chartXScale(domain: 0.0...1.0).chartYScale(domain: 0.0...1.0).frame(height: 170)
        DetailRow("标签分布", "\(evidence.eligible) 行中上涨 \(evidence.positive) 行，平价 \(evidence.ties) 行")
        DetailRow(
          "分类错误",
          "模型 \(evidence.candidate.errorCount) 次，基准 \(evidence.trainingRate.errorCount) 次")
        DetailRow(
          "对数损失",
          decimal(evidence.candidate.logLoss) + "  ·  基准 "
            + decimal(evidence.trainingRate.logLoss))
      }
      Panel("训练配置", "仅展示研究包实际记录的起点与终点损失，未提供逐步训练曲线。") {
        DetailRow("初值", train.initial == "zero" ? "全零" : train.initial)
        DetailRow("优化过程", "全批量梯度下降 \(train.steps) 步  ·  步长 \(train.stepSize)")
        DetailRow("L2 系数", "\(train.l2)  ·  " + (train.penalizeIntercept ? "惩罚截距" : "不惩罚截距"))
        DetailRow("对数损失", decimal(train.initialLogLoss) + " → " + decimal(train.finalLogLoss))
      }
    }
  }

  private struct ComparisonView: View {
    let card: ProvMO
    let previous: ProvMO?
    var body: some View {
      Panel("版本对比", "优先比较相同数据窗口。差值为当前版本减上次版本。") {
        if let old = previous, old.digest != card.digest {
          DetailRow("版本", old.manifest.version + " → " + card.manifest.version)
          DetailRow("特征数量", "\(old.weights.count) → \(card.weights.count)")
          ForEach(ProvMO.sections, id: \.0) { item in
            if let a = card.manifest.evaluation[item.0], let b = old.manifest.evaluation[item.0] {
              if a.fromUtc == b.fromUtc && a.untilUtc == b.untilUtc && a.usable == b.usable
                && card.manifest.lineage.snapshotSha256 == old.manifest.lineage.snapshotSha256
              {
                DetailRow(
                  item.1,
                  "Brier  " + decimal(b.brier) + " → " + decimal(a.brier) + "  ·  "
                    + signed(a.brier - b.brier))
              } else {
                DetailRow(item.1, "样本范围不同，暂不比较")
              }
            }
          }
        } else {
          Text("只有一个可核实的模型版本，导入另一版本后显示对比。").foregroundStyle(.secondary)
        }
      }
    }
  }
#endif
