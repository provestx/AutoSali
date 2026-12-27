import AutoSaliCore
import XCTest

final class DemoSessionInputTests: XCTestCase {
  private func complete() -> DemoSessionInput {
    var input = DemoSessionInput()
    input.uid = "123456"
    input.key = "fixture-identifier"
    input.secret = "fixture-private"
    input.passphrase = "fixture words"
    input.acknowledged = true
    return input
  }

  func testRequiresThreeCredentialsAndExplicitDemoAcknowledgement() {
    var input = complete()
    XCTAssertNil(input.issue)
    input.acknowledged = false
    XCTAssertNil(input.take())
    for field in [\DemoSessionInput.key, \.secret, \.passphrase] {
      for invalid in ["", " ", "a ", " b", "\n", "ab\tcd", "中", String(repeating: "x", count: 513)]
      {
        var invalidInput = complete()
        invalidInput[keyPath: field] = invalid
        XCTAssertNil(invalidInput.take())
      }
    }
    for invalid in [" ", "0", "000123", "-1", "１２３", "1e3", String(repeating: "1", count: 33)] {
      input = complete()
      input.uid = invalid
      XCTAssertNil(input.take())
    }
  }

  func testOptionalUIDRequiresConfirmedDemoCredentials() throws {
    var input = complete()
    input.uid = ""
    input.acknowledged = false
    XCTAssertNil(input.take())
    input.acknowledged = true
    let submission = try XCTUnwrap(input.take())
    XCTAssertTrue(submission.uid.isEmpty)
    XCTAssertNil(input.take())
  }

  func testSubmissionClearsAllInputsAndCannotRepeat() throws {
    var input = complete()
    let submission = try XCTUnwrap(input.take())
    XCTAssertNil(submission.issue)
    XCTAssertTrue(
      input.uid.isEmpty && input.key.isEmpty && input.secret.isEmpty && input.passphrase.isEmpty)
    XCTAssertFalse(input.acknowledged)
    XCTAssertNil(input.take())
  }

  func testDiagnosticRepresentationsDoNotContainInput() {
    let input = complete()
    var report = ""
    dump(input, to: &report)
    report += String(describing: input) + String(reflecting: input)
    for field in [input.uid, input.key, input.secret, input.passphrase] {
      XCTAssertFalse(report.contains(field))
    }
  }
}
