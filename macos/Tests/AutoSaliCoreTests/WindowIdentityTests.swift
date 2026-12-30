import Foundation
import XCTest

@testable import AutoSaliCore

final class WindowIdentityTests: XCTestCase {
  func testOnlyTheCurrentWindowMayPresentItsToken() throws {
    let dir = FileManager.default.temporaryDirectory
    let id = UUID().uuidString.lowercased()
    let input = Data("{\"op\":\"snapshot\",\"sample\":0.0000000012300}\n".utf8)
    let arg = "--autosali-window=" + id
    let tagged = try WindowIdentity.authorize(input, directory: dir, arguments: [arg])
    XCTAssertEqual(
      String(decoding: tagged, as: UTF8.self),
      "{\"_window\":\"\(id)\",\"op\":\"snapshot\",\"sample\":0.0000000012300}\n"
    )
    XCTAssertEqual(try WindowIdentity.authorize(input, directory: dir, arguments: []), input)
    for args in [[arg, arg], ["--autosali-window=../x"]] {
      XCTAssertThrowsError(try WindowIdentity.authorize(input, directory: dir, arguments: args))
    }
  }
}
