import Foundation

extension DemoResearch {
  /// 后台字符串仅作精确分类。不得把拒绝正文、文件路径或其他底层错误带入提示。
  enum Failure: Error {
    case review, contract, record, source, cursor, day, tooLarge, refused, localFolder, exists, write

    init(reply: String?) {
      switch reply {
      case "续持契约异常", "续持记录未核实": self = .review
      case "十五分钟意图或续持契约异常", "十五分钟契约与来源不符",
        "旧十五分钟记录不能附带策略授权", "满仓预算标识异常", "名义预算契约异常", "场次上限与授权不符":
        self = .contract
      case "15 分钟意图与预测不符", "15 分钟意图记录不完整", "十五分钟标签时间或方向异常", "十五分钟预测时钟、来源或数值异常", "十五分钟意图与预测不符",
        "十五分钟窗口记录异常", "十五分钟窗口计数异常", "十五分钟数值异常", "十五分钟数值越界",
        "十五分钟意图缺失", "十五分钟意图索引不符", "组合快照异常", "重复成交记录冲突，待核实", "到期标签合约不符", "标签提前":
        self = .record
      case "日导出记录来源异常", "此会话环境、来源或时间待核实，已隔离", "十五分钟预测来源或时间异常", "行情来源未核实", "三分钟记录来源不符":
        self = .source
      case "研究导出游标异常", "研究导出范围无效", "日导出游标异常", "日导出范围无效", "日导出记录不完整":
        self = .cursor
      case "导出日期无效", "须选择北京时间自然日": self = .day
      case "研究导出页面过大": self = .tooLarge
      default: self = .refused
      }
    }
  }

  public static func failureMessage(_ error: Error) -> String {
    let prefix = "未生成新文件。"
    switch error {
    case Failure.review:
      return prefix + "续持契约不兼容。请核对客户端与本机后台版本，保留原场次记录。"
    case Failure.contract:
      return prefix + "续持、策略或预算契约不兼容。请核对客户端与本机后台版本，保留原场次记录。"
    case Failure.record:
      return prefix + "预测、意图、持仓、成交或标签记录未通过核对，请在模拟盘观察中复核。"
    case Failure.source:
      return prefix + "记录来源未核实，请核对场次和模拟盘环境。"
    case Failure.cursor:
      return prefix + "分页范围已变化、记录重复或总数不符。请从第一页重新导出。"
    case Failure.day:
      return prefix + "日期无效，请核对北京时间和本机时钟。"
    case Failure.tooLarge, ClientError.oversized:
      return prefix + "单页超过安全上限，请核对本机后台版本。"
    case Failure.refused:
      return prefix + "本机后台拒绝导出，请核对场次和本机运行日志。"
    case Failure.localFolder:
      return prefix + "请选择本地非同步目录，使用新的 JSONL 文件名。"
    case Failure.exists:
      return prefix + "同名文件已存在，原文件未更改。请换用新文件名。"
    case Failure.write:
      return prefix + "无法安全写入，请检查本地目录权限、可用空间和文件系统。"
    case ClientError.mismatch, is DecodingError:
      return prefix + "导出格式、来源或摘要未通过核对。请检查客户端与本机后台版本。"
    case is CancellationError: return prefix + "导出已取消。"
    default: return prefix + "未能读取本机记录，请核对后台连接和本场日志。"
    }
  }
}
