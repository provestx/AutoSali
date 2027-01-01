import Foundation
@testable import AutoSaliCore
@main struct Probe {
 static func main() throws {
  let now=1800000000000
  let option=try JSONDecoder().decode(DemoModules.Option.self, from:FileHandle.standardInput.readDataToEndOfFile())
  let account:[String:Any]=["source":"okx_demo","equity":"1000","available":"1000","upl":"0","openOrders":0,"stops":0,"positions":[]]
  let rev=String(repeating:"b",count:32)
  let values:[String:Any]=["account":account,"source":"okx_demo","state":"paused","verified":true,"configured":true,"verifiedAt":now,"canStart":true,"canObserve":true,"canFifteen":true,"threeContract":DemoSessionStatus.exploreContract,"sessionId":"monitor","pending":false,"hasPosition":false,"orderAccess":false,"environment":"demo","revision":rev,"lastAccountAt":now,"observedAt":now]
  let status=try JSONDecoder().decode(DemoSessionStatus.self,from:JSONSerialization.data(withJSONObject:values)).checked()
  var c=DemoSessionControls()
  c.receive(status,at:now)
  c.mode = .pair
  c.pairSelection=FlowCheck(version:"0.2.2",commit:String(repeating:"a",count:40),strategy:"pair-net 0.1.0",manifest:CommandLine.arguments[1],operators:true)
  let installed = DemoModules(selectionIssue: nil, generation: 1, active: option.id, prior: "", canRollback: true, options: [option])
  precondition(c.selectedPair == nil)
  let token = c.moduleCatalog.begin(revision: rev)
  precondition(!c.allows(.three, at: now, modelReady: false))
  c.finishModules(token, result: .success(installed))
  precondition(c.moduleOption == option && !c.moduleCash)
  c.pairSeats=1
  print("selected",c.allows(.three,at:now,modelReady:false))
  let id=c.moduleCatalog.begin(revision:rev)
  print("refresh",c.allows(.three,at:now,modelReady:false))
  c.moduleCatalog.finish(id,result:.failure(ClientError.rejected("当前场次已启动或尚未结束，请结束后再切换策略")))
  print("failed",c.allows(.three,at:now,modelReady:false))
  precondition(c.canChooseModuleCash)
  c.moduleCash = CommandLine.arguments[2]=="cash"
  c.prepare(.three,at:now,modelReady:false)
  if let p=c.confirming, let r=c.confirm(p,at:now,modelReady:false) {
    print(String(decoding:try r.encode(revision:rev),as:UTF8.self))
  }
 }
}
