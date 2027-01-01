import XCTest
@testable import AutoSaliCore

final class DemoModulesTests: XCTestCase {
  private let pin = String(repeating: "a", count: 64)
  private func choice(_ budget: String = "strategy.default") -> ModuleChoice {
    ModuleChoice(module: pin, policy: pin, engine: "directional.v1", grant: pin,
      protocol: "1.0.0", budget: budget)
  }
  func testExplicitBudgetAndSingleSeat() throws {
    var plan = PairPlan(version: "0.2.2", manifest: pin, strategy: "example 3.4.5", seats: 1)
    XCTAssertFalse(plan.valid)
    plan.module = choice()
    XCTAssertTrue(plan.valid)
    XCTAssertEqual(plan.module?.cash, false)
    plan.module = choice(DemoSessionStatus.cashContract)
    let bytes = try DemoSessionRequest.pair(plan, finish: false).encode(revision: String(pin.prefix(32)))
    let request = try XCTUnwrap(JSONSerialization.jsonObject(with: bytes) as? [String:Any])
    let module = try XCTUnwrap(request["moduleChoice"] as? [String:String])
    XCTAssertEqual(module["budget"], DemoSessionStatus.cashContract)
    XCTAssertEqual(module["protocol"], "1.0.0")
    XCTAssertEqual(request["op"] as? String, "demoPair")
    XCTAssertTrue(plan.budget.contains("模拟"))
    plan.module = choice("unknown")
    XCTAssertFalse(plan.valid)
  }
  func testModuleListAndNoImplicitCash() async throws {
    let request = DemoModules.Request(version: "0.2.2", manifest: pin, action: "list",
      generation: nil, key: nil, confirmed: nil)
    let data = try JSONEncoder().encode(choice())
    let text = String(decoding: data, as: UTF8.self)
    let reply = Data("""
      {"ok":true,"modules":{"generation":0,"active":"","prior":"","canRollback":false,
      "options":[{"label":"third-example 3.4.5","choice":\(text),"limit":5,"bps":300,"cash":true}]}}
      """.utf8)
    let result = try await DemoModules.load(request) { _ in reply }
    XCTAssertEqual(result.options.first?.choice.cash, false)
    XCTAssertTrue(result.options[0].cash)
    XCTAssertEqual(result.options[0].minimum, 1)
  }
}
