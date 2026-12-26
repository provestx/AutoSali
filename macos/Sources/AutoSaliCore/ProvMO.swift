import Foundation

/// 研究线清单的只读投影。没有预测、策略或委托入口。
public struct ProvMO: Decodable, Sendable {
  public struct Artifact: Decodable, Sendable {
    public let sha256: String
    public let bytes: Int
  }
  public struct Compatibility: Decodable, Sendable {
    public let adapter, minReader, beforeReader, minPython, format: String
  }
  public struct Lineage: Decodable, Sendable {
    public let source, trainingCommit, evaluationCommit, snapshotSha256: String
  }
  public struct Window: Decodable, Sendable {
    public let fromUtc, untilUtc: String
    public let planned, usable: Int
    public let auc, brier, errorRate, referenceBrier: Double
    public var delta: Double { brier - referenceBrier }
  }
  public struct Manifest: Decodable, Sendable {
    public let product, name, version, scope, schema, algorithm, frozenAtUtc: String
    public let dependencies, features: [String]
    public let evaluation: [String: Window]
    public let files: [String: Artifact]
    public let lineage: Lineage
    public let compatible: Compatibility
  }
  public struct Training: Decodable, Sendable {
    public let positives, rows, steps: Int
    public let baseRate, initialLogLoss, finalLogLoss, l2, stepSize: Double
    public let penalizeIntercept: Bool
    public let initial: String
    public let trainedAtUtc: String?
  }
  public struct Coefficients: Decodable, Sendable {
    public let features: [String]
    public let version, purpose, input, target, output: String
    public let center, scale, weights: [Double]
    public let intercept, clip: Double
    public let fit: Training
  }
  public struct Calibration: Decodable, Sendable {
    public let bin, n: Int
    public let frequency, mean: Double?
  }
  public struct Block: Decodable, Sendable {
    public let index, n: Int
    public let brierDiff: Double
  }
  public struct Score: Decodable, Sendable {
    public let errorCount, n: Int
    public let logLoss, auc, brier, errorRate: Double
  }
  public struct Evidence: Decodable, Sendable {
    public let part: String
    public let eligible, positive, ties: Int
    public let candidate, trainingRate: Score
    public let blocks: [Block]
    public let calibration: [Calibration]
    public let omitBlockMin, omitBlockMax: Double
  }
  public struct Weight: Identifiable, Sendable {
    public let id: String
    public let coefficient, center, scale: Double
    public var meaning: String {
      switch id {
      case "log_1h": return "1 小时对数收益"
      case "log_6h": return "6 小时对数收益"
      case "log_24h": return "24 小时对数收益"
      case "rms_24h": return "24 个小时对数收益的均方根"
      case "up_fraction_24h": return "24 个小时中严格上涨的比例"
      case "range_position_24h": return "末价在 25 个收盘价极差中的位置减 0.5，极差为零时取 0"
      default: return "定义待验证"
      }
    }
  }

  public let manifest: Manifest
  public let model: Coefficients
  public let evaluation: Evidence
  public let size: Int
  public let digest: String
  public var weights: [Weight] {
    zip(zip(model.features, model.weights), zip(model.center, model.scale)).map { row in
      Weight(id: row.0.0, coefficient: row.0.1, center: row.1.0, scale: row.1.1)
    }
  }
  public static let sections = [
    ("fit24", "训练"), ("validation24", "验证"), ("holdout24", "保留期"), ("forward26", "时间外推"),
  ]
  public static var source: URL? {
    Bundle.main.url(forResource: "ProvMO-0.1.model", withExtension: "json")
      ?? Bundle.module.url(forResource: "ProvMO-0.1.model", withExtension: "json")
  }
  public func checked() throws -> Self {
    guard manifest.scope == "offline_history_only", model.purpose == manifest.scope,
      manifest.name == "ProvMO", manifest.product == "AutoSali",
      manifest.schema == "autosali.offline.probability.v1",
      manifest.compatible.adapter == "research-only",
      model.version == manifest.version, model.features == manifest.features,
      weights.count == model.features.count, Set(model.features).count == weights.count,
      weights.count == model.weights.count, (1...4096).contains(weights.count),
      model.scale.count == weights.count, model.center.count == weights.count,
      model.scale.allSatisfy({ $0 > 0 }), evaluation.part == "holdout24",
      evaluation.candidate.n == manifest.evaluation["holdout24"]?.usable,
      Self.sections.allSatisfy({ manifest.evaluation[$0.0] != nil })
    else { throw ClientError.mismatch }
    return self
  }
  public static func reference() throws -> Self {
    guard
      let url = Bundle.main.url(forResource: "ProvMO", withExtension: "json")
        ?? Bundle.module.url(forResource: "ProvMO", withExtension: "json")
    else { throw ClientError.unavailable }
    let decoder = JSONDecoder()
    decoder.keyDecodingStrategy = .convertFromSnakeCase
    return try decoder.decode(Self.self, from: Data(contentsOf: url)).checked()
  }
}
