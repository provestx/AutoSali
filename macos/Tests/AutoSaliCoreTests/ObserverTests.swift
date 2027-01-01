import Foundation
import XCTest
@testable import AutoSaliCore

final class ObserverTests: XCTestCase {
  func testCaptureOnly() throws {
    let reply = #"{"ok":true,"observer":{"run":"01234567-89ab-cdef-0123-456789abcdef","enabled":true,"samples":5,"missing":1,"dropped":0,"errors":1,"pending":0,"mode":"capture","clock":true}}"#
    XCTAssertEqual(try ObserverStatus.read(Data(reply.utf8)).samples, 5)
    for (key, value) in [("capture", "forecast"), ("5,", "-5,"), ("01234567", "x")] {
      XCTAssertThrowsError(try ObserverStatus.read(Data(reply.replacingOccurrences(of: key, with: value).utf8)))
    }
  }
}
