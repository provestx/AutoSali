// 独立进程，只接受一次 snapshot。撤掉监听路径后才发送快照，便于验收断线。
import Foundation

#if os(Linux)
  import Glibc
#else
  import Darwin
#endif

func require(_ condition: Bool) {
  if !condition {
    print("一次性快照服务未完成")
    exit(1)
  }
}

func serve(_ path: String, payload: Data) {
  #if os(Linux)
    let listener = socket(AF_UNIX, Int32(SOCK_STREAM.rawValue), 0)
  #else
    let listener = socket(AF_UNIX, SOCK_STREAM, 0)
  #endif
  require(listener >= 0)
  defer { _ = close(listener) }
  var address = sockaddr_un()
  address.sun_family = sa_family_t(AF_UNIX)
  #if os(macOS)
    address.sun_len = UInt8(MemoryLayout<sockaddr_un>.size)
  #endif
  let bytes = path.utf8CString
  require(bytes.count <= MemoryLayout.size(ofValue: address.sun_path))
  withUnsafeMutableBytes(of: &address.sun_path) {
    $0.copyBytes(from: bytes.map { UInt8(bitPattern: $0) })
  }
  let status = withUnsafePointer(to: &address) { ptr in
    ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) {
      bind(listener, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
    }
  }
  require(status == 0 && chmod(path, 0o600) == 0 && listen(listener, 1) == 0)
  // 不接受 TCP、不连接数据库。超时或不匹配时直接拒绝。
  _ = alarm(600)
  let peer = accept(listener, nil, nil)
  require(peer >= 0 && unlink(path) == 0)
  defer { _ = close(peer) }
  _ = alarm(10)
  var line = Data()
  while line.last != 10 {
    var byte: UInt8 = 0
    require(line.count < 64 && recv(peer, &byte, 1, 0) == 1)
    line.append(byte)
  }
  let body = try? JSONDecoder().decode([String: String].self, from: line)
  require(body == ["op": "snapshot"])
  payload.withUnsafeBytes { buffer in
    var sent = 0
    while sent < buffer.count {
      let count = send(peer, buffer.baseAddress!.advanced(by: sent), buffer.count - sent, 0)
      require(count > 0)
      sent += count
    }
  }
  print("SNAPSHOT_OK")
}

require(CommandLine.arguments.count == 3)
let source = try Data(contentsOf: URL(fileURLWithPath: CommandLine.arguments[2]))
let snapshot = try JSONSerialization.jsonObject(with: source) as? [String: Any]
require(snapshot?["orderAccess"] as? Bool == false && snapshot?["mode"] as? String == "offline")
require(snapshot?["accountVerified"] as? Bool == false && snapshot?["account"] == nil)
let reply = try JSONSerialization.data(
  withJSONObject: ["ok": true, "data": snapshot!] as [String: Any])
serve(CommandLine.arguments[1], payload: reply + Data([10]))
