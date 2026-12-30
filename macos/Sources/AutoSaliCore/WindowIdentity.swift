import Foundation

/// 仅随本次受管进程传递。后台另核对服务器代号、私有目录和内核报告的对端 PID。
public enum WindowIdentity {
  static let prefix = "--autosali-window="

  static func token(_ arguments: [String]) throws -> String? {
    let found = arguments.filter { $0.hasPrefix(prefix) }
    guard let argument = found.first else { return nil }
    guard found.count == 1, let uuid = UUID(uuidString: String(argument.dropFirst(prefix.count)))
    else { throw ClientError.mismatch }
    return uuid.uuidString.lowercased()
  }

  static func authorize(
    _ request: Data, directory: URL, arguments: [String] = CommandLine.arguments
  ) throws -> Data {
    guard let id = try token(arguments) else { return request }
    // 原样保留业务报文字节，避免重编码数值。目录由 Client.exchange 单独验证。
    guard request.first == 123, request.count > 2, directory.isFileURL else {
      throw ClientError.mismatch
    }
    var data = Data("{\"_window\":\"\(id)\",".utf8)
    data.append(request.dropFirst())
    return data
  }

  public static func focusRequest(
    client: Client = Client(), arguments: [String] = CommandLine.arguments
  ) -> URL? {
    guard let id = try? token(arguments) else { return nil }
    let file = client.directory.appendingPathComponent("run/focus-" + id)
    guard FileManager.default.fileExists(atPath: file.path) else { return nil }
    return file
  }
}
