import AutoSaliCore
import Foundation

@main struct ModeLink {
  static func main() async throws {
    guard let dir = ProcessInfo.processInfo.environment["AUTOSALI_HOME"],
      dir.hasPrefix("/tmp/mode-link-"), readLine() == "ready"
    else { throw ClientError.unavailable }
    let client = Client(directory: URL(fileURLWithPath: dir))
    let list = try await client.modeParts("15min")
    guard list.generation == 0, list.current.isEmpty else { throw ClientError.mismatch }
    var pins = try ["model", "weights", "strategy"].map { role in
      guard let pin = list.options.first(where: { $0.role == role })?.pin else {
        throw ClientError.mismatch
      }
      return pin
    }
    let one = try await client.modeParts("15min", confirmed: list, pins: pins)
    guard let second = list.options.first(where: { $0.role == "model" && $0.pin != pins[0] })
    else { throw ClientError.mismatch }
    pins[0] = second.pin
    let two = try await client.modeParts("15min", confirmed: one, pins: pins)
    let three = try await client.modeParts("15min", confirmed: two, rollback: true)
    guard three.generation == 3, three.current == one.current,
      two.current.dropFirst() == one.current.dropFirst()
    else { throw ClientError.mismatch }
    print("离线选择、单模型更新与回退完成")
  }
}
