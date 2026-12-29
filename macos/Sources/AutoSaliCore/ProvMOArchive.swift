import Foundation

/// 只调用随安装包提供的本地导出器，不继承凭据或代理变量。
public enum ProvMOArchive {
  public struct ClockSummary: Decodable, Sendable {
    public let recorded, distinctTargets, unobserved, onTime, late, failed, skipped: Int
    public let unsealed, invalidClock, pending, missing, mature, completePairs, pairedInputs: Int
    public let challengerPairs: Int?

    public var consistent: Bool {
      let counts = [recorded, distinctTargets, unobserved, onTime, late, failed, skipped,
                    unsealed, invalidClock, pending, missing, mature, completePairs, pairedInputs]
      guard counts.allSatisfy({ (0...1_000_000).contains($0) }) else { return false }
      let issued = onTime + late + unsealed + invalidClock
      return recorded == issued + skipped + failed && issued == mature + pending + missing
        && completePairs <= min(onTime, mature) && pairedInputs <= onTime
        && (challengerPairs ?? 0) >= 0 && (challengerPairs ?? 0) <= completePairs
        && distinctTargets <= min(480, recorded) && unobserved <= 960
    }
  }

  public struct Report: Decodable, Sendable {
    public let clock: ClockSummary?
    public let samples, pending, revision, cutoff, quotes, validQuotes: Int
  }
  public static func utcDay(_ date: Date) -> String {
    let f = DateFormatter()
    f.locale = Locale(identifier: "en_US_POSIX")
    f.calendar = Calendar(identifier: .gregorian)
    f.timeZone = TimeZone(secondsFromGMT: 0)
    f.dateFormat = "yyyy-MM-dd"
    return f.string(from: date)
  }

  public static func save(_ date: Date, to destination: URL, root: URL? = nil,
                          home: URL? = Client.location()) async throws -> Report {
    let base = UpdateClient(root: root).root
    return try await Task.detached(priority: .utility) {
      let python = base.appendingPathComponent(".venv/bin/python")
      guard let home, destination.isFileURL, destination.pathExtension == "zip",
            !FileManager.default.fileExists(atPath: destination.path),
            FileManager.default.isExecutableFile(atPath: python.path),
            FileManager.default.fileExists(atPath: base.appendingPathComponent("src/autosali/provmo3m/__main__.py").path)
      else { throw ClientError.rejected("请从完整安装的 AutoSali 导出，并使用新文件名。") }
      let p = Process()
      let output = Pipe()
      p.currentDirectoryURL = base
      p.executableURL = python
      p.arguments = ["-I", "-B", "-m", "autosali.provmo3m", "export", utcDay(date), destination.path]
      p.environment = ["AUTOSALI_HOME": home.path, "AUTOSALI_ENV": "demo", "PATH": "/usr/bin:/bin"]
      p.standardInput = FileHandle.nullDevice
      p.standardOutput = output
      p.standardError = FileHandle.nullDevice
      try p.run()
      let data = output.fileHandleForReading.readDataToEndOfFile()
      p.waitUntilExit()
      if p.terminationStatus == 2 { throw ClientError.rejected("所选 UTC 日尚无记录，或保存目录不可用。") }
      guard p.terminationStatus == 0, data.count < 4096 else { throw ClientError.mismatch }
      let report = try JSONDecoder().decode(Report.self, from: data)
      guard report.clock?.consistent != false, report.revision > 0, report.samples >= 0,
            report.pending >= 0, report.quotes >= 0,
            report.validQuotes >= 0, report.validQuotes <= report.quotes,
            report.cutoff > 0, FileManager.default.fileExists(atPath: destination.path)
      else { throw ClientError.mismatch }
      return report
    }.value
  }
}
