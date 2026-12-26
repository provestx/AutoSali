import AutoSaliContracts
import Foundation

@main
enum CheckRunner {
  static func main() async {
    let checks = ContractCheck.allCases
    var passed = 0
    for check in checks {
      do {
        try await check.run()
        passed += 1
        print("通过 · \(check.rawValue)")
      } catch {
        // 不输出底层错误中的文件路径和响应内容。
        let reason = (error as? CheckFailure)?.reason ?? "请检查快照资源及临时服务"
        print("失败 · \(check.rawValue) · \(reason)")
      }
    }
    print("独立检查通过 \(passed)/\(checks.count) 项")
    guard passed == checks.count else { exit(1) }
    print("AUTOSALI_CHECKS_OK")
  }
}
