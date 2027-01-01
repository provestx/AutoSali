#if os(macOS)
  import SwiftUI

  struct ProvMOPage: View {
    @ObservedObject var desk: ReleaseDesk

    var body: some View {
      VStack(alignment: .leading, spacing: 18) {
        Heading(title: "ProvMO", detail: "查看模型版本和安装状态")
        UpdateControls(desk: desk, channel: .model)
      }
    }
  }
#endif
