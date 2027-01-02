#if os(macOS)
  import AutoSaliCore
  import SwiftUI

  extension PairPlan {
    var sessionLabel: String {
      "ProvMO " + version + " · " + strategy
    }
  }

  /// 确认内容来自同一次预览。滚动、计时和后台刷新均不重建授权。
  @MainActor struct SessionConsent: View {
    @EnvironmentObject var model: ConsoleModel
    let proposal: DemoSessionControls.Confirmation

    private struct Summary {
      let title: String
      let detail: String
      let button: String
      var sections: [(String, String)] = []
    }

    private var summary: Summary {
      let title: String
      let detail: String
      let button: String
      switch proposal.action {
      case .monitor:
        title = "启动专户观察？"
        detail = "立即记录虚拟权益、持仓和未决事项。当前仅观察专户，不调用模型或提交委托。"
        button = "启动观察"
      case .start:
        let resuming = model.demoStatus?.state == .paused && model.demoStatus?.model != nil
        title = resuming ? "继续研究观察？" : "启动专户观察和历史复算？"
        detail = "核对模拟专户后，使用 ProvMO 0.1 复算历史数据。不会提交委托。暂停研究后仍会刷新专户。"
        button = resuming ? "确认继续" : "确认启动"
      case .three:
        if proposal.exitsOnly {
          title = "只处理原会话的剩余仓位？"
          let scope: String
          if let frozen = proposal.exitStrategy {
            scope = "\(frozen.allocation) · \(frozen.fingerprint)。"
          } else {
            scope = ""
          }
          detail = scope + proposal.exitScope + "仅对归属和数量已核实的原仓立即尝试只减仓，不等到期。先查询未确认的委托，不重复提交。未认领仓位仅观察，不再开仓。"
          button = "恢复收尾"
          break
        }
        if let pair = proposal.pair {
          let observation = proposal.newPair ? PairPlan.warmup : (proposal.originalPairHistory
            ? "继续使用历史行情和实时数据，分别记录。"
            : "继续只使用实时收到并验证的数据。")
          let sections = [
            ("本次授权", "仅限本人 OKX 官方模拟专户和虚拟资金。确认后允许后台连续评估并提交模拟委托。"),
            ("版本与策略", pair.sessionLabel + "。本场沿用所选模型、策略和持仓上限。清单 SHA-256 " + pair.manifest),
            ("持仓和预算", "从合格合约中选择多仓和空仓，最多 \(pair.seats) 席。" + pair.budget + "使用逐仓模式，按净持仓计算。不加仓，条件不满足时保持空仓。"),
            ("行情与评估", observation + "每 15 分钟评估一次。只有信号和风险检查均通过时才可能提交模拟委托。"),
            ("费用与风险", pair.module?.bounded != nil ? "计入手续费、滑点和资金费。预算允许时，即使预计净收益为负也可能开仓。" : "预计收益须覆盖手续费、滑点和资金费。多空仓位可能无法同时成交。其他币种的预测效果尚未验证，扣费后可能亏损。"),
            ("保护与退出", (pair.module?.bounded == nil ? "每个仓位独立止盈止损。" : "按新信号复评，不设固定止盈。保留本机与模拟盘两层止损。") + "暂停、关机或断网可中断本机保护，请核对专户余仓、挂单和有效保护。收尾只减仓，不重复提交未知委托。"),
          ]
          let resume = !proposal.newPair
          return Summary(title: resume ? "继续原会话？" : "启动 ProvMO 模拟交易？",
            detail: "", button: resume ? "确认继续模拟交易" : "确认启动模拟交易", sections: sections)
        }
        if let digest = proposal.fifteenDigest {
          let full = proposal.notionalPercent == DemoSessionStatus.fullBudgetChoice
          let plan = proposal.strategy
          let summary = plan.map { $0.allocation + " · " + $0.fingerprint + "\n" + $0.rule.thresholds } ?? ""
          let limits = full ? DemoSessionStatus.fullLimits : "名义总额与保证金预占分别不超过权益的 25%，多空不抵扣"
          let review = proposal.fifteenReview?.terms ?? "沿用原场同向续持条件与最小张数。"
          let next = proposal.nextTarget.map(DemoSessionStatus.eventTime) ?? "待核实"
          let last = proposal.lastTarget.map(DemoSessionStatus.eventTime) ?? "待核实"
          let coverage = proposal.deployment?.coverage ?? "目标范围待核实"
          let opening = proposal.fifteenReview == .strict ? "每次开仓复核预计成本。" :
            (plan?.rule.coverCosts == true ? "策略检查对照成本，实际成本可能更高。" : "首次进入可能低于预计成本。")
          let sections = [
            ("策略与持仓额度", summary + "。从符合条件的合约中选择，留有持仓额度时才会开仓，原仓不会因其他币排名较高而换出。"),
            ("有效目标", "下一格 " + next + "。模型和策略共同覆盖的最后一格 " + last + "。过期停止新增，自动接续不替换本场。"),
            ("资金预算", "\(proposal.budget)。\(limits)。策略上限与风险保护仍生效，可少持或空仓。"),
            ("行情与时效", "启动立即扫描。按 900 秒目标逐币核验已确认行情，迟到不补。" + coverage + "。多个币可能同向亏损。"),
            ("成本与收益", opening + "模型均值、概率及区间均为预测。对照成本、实际费用和盘口滑点须分别核对。"),
            ("保护范围", "本机监测常规止损与止盈，模拟盘另核对标记价触发的备用止损。暂停、关机或断网可中断本机保护，须自行核对有效止损和余仓。离线三级熔断演练不代表本场自动熔断。"),
            ("持仓与退出", "\(review) 逐仓净仓，不加仓。保护失效、过期或复核失败只减仓。"),
            ("本次授权", "只用 OKX 官方模拟资金。扣费后可能亏损。暂停或断网须自行核对余仓。\n模型摘要 " + digest),
          ]
          return Summary(title: full ? "确认启动 15 分钟满仓探索？" : "启动 15 分钟官方模拟探索？",
                         detail: "", button: full ? "确认满仓探索" : "确认启动模拟探索", sections: sections)
        }
        let rule: String
        if let strategy = proposal.strategy {
          let digest = String(strategy.digest.prefix(12))
          let threshold = strategy.rule.thresholds
          rule = "\(strategy.label) · 摘要 \(digest) · 最多 \(strategy.capacity) 个币种，每币单向净仓\n\(threshold)"
        } else {
          rule = "内置组合 · 上涨概率至少 55% 且预计收益为正做多，至多 45% 且收益为负做空，否则空仓。最多三个币种，可同时持有不同币的多仓和空仓"
        }
        let feed = proposal.publicInput
          ? "预测和标签使用匿名公开成交线。只读，不连真实账户。模拟标记价偏离参考价超过 20 基点时不新增。"
          : "预测和标签使用官方模拟行情。"
        let trialTerms = proposal.usesPreviousTrial ? DemoSessionStatus.trialTerms : DemoSessionStatus.dynamicTerms
        let terms = proposal.strictCost ? DemoSessionStatus.costTerms : trialTerms
        let review = proposal.rolling && proposal.costAware ? terms : proposal.rolling
          ? "每 180 秒按原策略复评，同向且风险、费用、盘口与保护合格才续持，最多十个窗口。反向、缺数或超时只减仓退出，核实平仓后再等新信号。"
          : "目标到期只减仓退出。"
        let full = proposal.notionalPercent == DemoSessionStatus.fullBudgetChoice
        let limits = full ? DemoSessionStatus.fullLimits : "名义总额与保证金预占各限权益的 25%，多空不抵扣"
        title = full ? "确认启动满仓探索？仅限模拟资金" : "确认启动三分钟模拟探索？"
        let sections = [
          ("本次授权", "仅限本人 OKX 官方模拟盘虚拟资金。ProvMO 0.1 仅提供 180 秒预测。"),
          ("评估窗口", "立即读取 31 根完整分钟线，每 180 秒评估一次。目标从最近收盘整分钟起算 180 秒，中途启动时剩余时间更短。"),
          ("行情与盘口", "\(feed) 按模拟盘口最多 100 档、入场限价 5 基点和退出侧 20 基点核对深度。"),
          ("外推范围", "分批扫描合格 USDT 永续。BTC、ETH 为原域，其他币种未经验证，同意用外推结果尝试模拟交易。10 bp 费用对照，预计收益可能低于成本，尚未证明优势。"),
          ("策略与持仓额度", rule),
          ("资金预算", "\(proposal.budget)。\(limits)。"),
          ("委托与保护", "逐仓 IOC，沿用 1–10 倍杠杆，不加仓。名义超限暂停新增，超出幅度大于 0.5% 时按币只减仓，损失与资金限制不放宽。约 1% 本机止损和约 2% 模拟盘备用止损。"),
          ("持仓与退出", "\(review)暂停或断网须自行核对余仓。"),
          ("数据与用途", "我确认本人非商业使用，所在地区和数据用途获准，同意本机另记 BTC、ETH 匿名公开现货与永续行情、影子预测及模拟反馈，不自动上传。"),
        ]
        return Summary(title: title, detail: "", button: "确认含外推的全市场探索", sections: sections)
      case .experiment:
        title = "启动 ProvMO 0.1 官方模拟实验？"
        let sections = [
          ("本次授权", "仅限欧易模拟专户虚拟资金。启动即记录专户，不强制成交。"),
          ("评估窗口", "启动立即回读 25 根已确认小时线，每 3 分钟评估。ProvMO 0.1 预测 24 小时，小时输入相同沿用原预测。滚动结果仅供观察。"),
          ("日频信号", "仅北京时间 07:00 至 08:00 生成的合格日频信号可进入模拟委托。上涨概率高于 50% 做多，低于 50% 做空，相等观望。"),
          ("委托范围", "北京时间 08:00 后 5 分钟内只尝试一次 BTC-USDT-SWAP 最小张数逐仓 IOC。沿用 1–10 倍杠杆，不加仓，核验失败跳过。"),
          ("保护与退出", "本机约 1% 止损，交易所约 2% 标记价备用止损。目标期结束或保护不足时仅减本会话余仓。结束键停止新增，继续监测退出，不强制清仓。暂停或断网须自行核对专户。"),
          ("数据与用途", "我确认本人非商业使用，所在地区允许，接受 OKX 数据用途限制和未经验证的实验风险。无盈利承诺。"),
        ]
        return Summary(title: title, detail: "", button: "接受并启动模拟实验", sections: sections)
      case .retire:
        title = "已在欧易模拟盘手动平仓？"
        detail = proposal.exitScope + "确认本人已手动平仓。按币只读复核全部原委托编号、每笔独立平仓记录、逐笔成交与专户空仓。全部核对完成才结束本机场次，未获回执的原请求保持未知。不发单、不撤单、不恢复交易。"
        button = "确认手动平仓并只读核对"
      case .recover:
        title = proposal.exitsOnly ? "复核并继续原场收尾？" : "复核并恢复原模拟会话？"
        detail = "仅限原 OKX 模拟账户。连续两次核对身份、原委托、成交、仓位、保护与预算。不重发原单。"
          + (proposal.exitsOnly ? "核对完成后仅继续收尾，不再开仓。" : "核对完成后按原策略和预算继续，可能产生新的模拟委托。")
        button = proposal.exitsOnly ? "确认复核并收尾" : "确认复核并恢复"
      case .end:
        title = "结束本次模拟会话？"
        detail =
          proposal.immediateFinish
          ? proposal.exitScope + "停止新增。对归属和数量已核实的原仓立即尝试只减仓，不等到期。未决币隔离核对，不重发。确认空仓且无挂单、保护或未决事项后结束。"
          : model.demoStatus?.experiment == true
          ? "停止新增，继续监测本会话退出条件并同步回执。结束操作不强制平仓，确认无仓及无未决事项后才结束。"
          : "立即停止新增，继续核对持仓、保护及未决回执。确认空仓且无待处理事项后结束。不会代为撤单或平仓。"
        button = proposal.immediateFinish ? "确认立即只减仓收尾" : "开始收尾"
      case .delete:
        title = "从本机删除模拟盘凭据？"
        detail = "只移除本机模拟交易钥匙串条目。不会撤销欧易 API、取消委托或删除历史记录。"
        button = "从本机删除"
      }
      return Summary(title: title, detail: detail, button: button)
    }

    var body: some View {
      let info = summary
      let sections = info.sections
      return VStack(alignment: .leading, spacing: 0) {
        HStack {
          Text(info.title).font(.title2.bold()).foregroundStyle(Style.ink)
            .accessibilityAddTraits(.isHeader)
          Spacer()
          Tag(name: "仅虚拟资金", tint: Style.violet)
        }.padding(20)
        Divider()
        if !sections.isEmpty {
          ScrollView {
            VStack(alignment: .leading, spacing: 16) {
              ForEach(Array(sections.enumerated()), id: \.offset) { index, paragraph in
                VStack(alignment: .leading, spacing: 7) {
                  SectionTitle(name: paragraph.0)
                  Text(paragraph.1)
                    .lineSpacing(4).monospacedDigit().fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
                }
                if index < sections.count - 1 { Divider() }
              }
            }.padding(20)
          }.frame(height: 326)
        } else {
          Text(info.detail).lineSpacing(4).fixedSize(horizontal: false, vertical: true).padding(20)
        }
        Divider()
        TimelineView(.periodic(from: .now, by: 1)) { clock in
          let seconds = proposal.remainingSeconds(at: Int(clock.date.timeIntervalSince1970 * 1000))
          HStack {
            Label(seconds > 0 ? "确认剩余 \(seconds) 秒" : "已过期，请取消后重新核对",
              systemImage: "clock").font(.callout.monospacedDigit())
              .foregroundStyle(seconds > 10 ? Color.secondary : Style.amber)
            Spacer(minLength: 10)
            Button("取消") { model.demo.cancel() }.keyboardShortcut(.cancelAction)
            Button(info.button) { model.confirmDemo(proposal) }
              .buttonStyle(.borderedProminent)
              .tint(proposal.action == .monitor || proposal.action == .start ? Style.copper : Style.loss)
              .disabled(seconds == 0 || model.disabled || model.demo.confirming?.id != proposal.id)
              .accessibilityIdentifier("demo.confirm")
          }.controlSize(.large)
        }.padding(18)
      }.frame(width: 588)
    }
  }
#endif
