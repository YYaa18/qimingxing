import AppKit
import ApplicationServices
import AVFoundation
import ServiceManagement
import Speech
import SwiftUI

struct BrowserSettingsPane: View {
    @ObservedObject var brainClient: BrainClient
    @ObservedObject var store: SettingsViewStore
    @State private var chromeInstalled = false
    @State private var playwrightInstalled = false
    @State private var profileSizeBytes = 0
    @State private var cdpReady = false
    @State private var cdpMessage = ""
    @State private var busy = false
    @State private var message = ""
    @State private var confirmClear = false

    var body: some View {
        Group {
            editorialSection("运行时检测") {
                editorialRow(title: "Google Chrome") {
                    Text(chromeInstalled ? "已安装" : "未找到（需安装 Chrome 以启用隔离/接管模式）")
                        .font(.system(size: 12))
                        .foregroundStyle(chromeInstalled ? QMXTheme.success : QMXTheme.warning)
                }
                Divider().opacity(0.55)
                editorialRow(title: "Playwright") {
                    Text(playwrightInstalled ? "已就绪" : "未安装（可在终端执行 pip install playwright && playwright install）")
                        .font(.system(size: 12))
                        .foregroundStyle(playwrightInstalled ? QMXTheme.success : QMXTheme.warning)
                }
                Divider().opacity(0.55)
                editorialRow(title: "隔离缓存") {
                    HStack(spacing: 10) {
                        Text(profileSizeText)
                            .font(.system(size: 12, design: .monospaced))
                            .monospacedDigit()
                            .foregroundStyle(QMXTheme.textSecondary)
                        Button {
                            Task { await reload() }
                        } label: {
                            HStack(spacing: 6) {
                                if busy {
                                    ProgressView().controlSize(.small)
                                }
                                Text("重新检测")
                            }
                        }
                        .buttonStyle(.qmxSecondary)
                        .disabled(busy)
                    }
                }
            }

            editorialSection("复用主浏览器（live）") {
                VStack(alignment: .leading, spacing: 12) {
                    HStack(spacing: 12) {
                        Text("CDP 地址")
                            .font(.system(size: 13, weight: .medium))
                            .foregroundStyle(QMXTheme.textPrimary)
                            .frame(width: 76, alignment: .leading)
                        TextField("http://127.0.0.1:9222", text: $store.cdpEndpoint)
                            .textFieldStyle(.roundedBorder)
                            .font(.system(size: 12, design: .monospaced))
                            .multilineTextAlignment(.leading)
                        Button {
                            Task { await testCDP() }
                        } label: {
                            HStack(spacing: 6) {
                                if busy {
                                    ProgressView().controlSize(.small)
                                }
                                Text(cdpReady ? "已连接 · 重测" : "测试连接")
                            }
                        }
                        .buttonStyle(.qmxSecondary)
                        .disabled(busy)
                    }
                    .labelsHidden()

                    if !cdpMessage.isEmpty {
                        Text(cdpMessage)
                            .font(.system(size: 12))
                            .foregroundStyle(cdpReady ? QMXTheme.success : QMXTheme.warning)
                            .fixedSize(horizontal: false, vertical: true)
                    }

                    Text("修改 CDP 地址后请点击右下角「保存更改」。live 模式仅连接本机 127.0.0.1 调试端口；Chrome 136+ 必须使用独立的 --user-data-dir 启动协作窗口。")
                        .font(.system(size: 12))
                        .foregroundStyle(QMXTheme.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .padding(.vertical, 14)
            }

            editorialSection("安全边界") {
                Text("默认使用隔离浏览器 browser_profile/，与个人浏览器物理隔离。live 模式必须在任务派发审批中绑定 allowed_domains；跨域跳转会由代码层阻断，任务结束只断开连接，不关闭你的浏览器窗口。")
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.vertical, 14)
            }

            editorialSection("缓存管理") {
                editorialRow(
                    title: "隔离浏览器缓存",
                    subtitle: message.isEmpty ? "删除 browser_profile/ 中的登录态与缓存，不影响个人浏览器和 live 窗口" : message
                ) {
                    Button("清理缓存…", role: .destructive) {
                        confirmClear = true
                    }
                    .buttonStyle(.qmxDestructive)
                    .disabled(busy)
                }
            }
        }
        .task { await reload() }
        .alert("清理隔离浏览器缓存？", isPresented: $confirmClear) {
            Button("清理", role: .destructive) {
                Task { await clearProfile() }
            }
            Button("取消", role: .cancel) {}
        } message: {
            Text("会删除 browser_profile/ 中的登录态与缓存，不影响个人浏览器和 live 协作窗口。")
        }
    }

    private func editorialSection<Content: View>(
        _ title: String,
        @ViewBuilder content: () -> Content
    ) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(title)
                .font(.system(size: 18.5, weight: .semibold))
                .foregroundStyle(QMXTheme.textPrimary)
            VStack(alignment: .leading, spacing: 0) {
                Divider().opacity(0.65)
                content()
                Divider().opacity(0.65)
            }
        }
    }

    private func editorialRow<Control: View>(
        title: String,
        subtitle: String? = nil,
        @ViewBuilder control: () -> Control
    ) -> some View {
        HStack(alignment: .center, spacing: 16) {
            VStack(alignment: .leading, spacing: 3) {
                Text(title)
                    .font(.system(size: 14.5, weight: .medium))
                    .foregroundStyle(QMXTheme.textPrimary)
                if let subtitle, !subtitle.isEmpty {
                    Text(subtitle)
                        .font(.system(size: 12))
                        .foregroundStyle(QMXTheme.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            Spacer(minLength: 12)
            control()
        }
        .padding(.vertical, 13)
    }

    private var profileSizeText: String {
        if profileSizeBytes <= 0 { return "空" }
        let mb = Double(profileSizeBytes) / 1024.0 / 1024.0
        if mb >= 1024 { return String(format: "%.1f GB", mb / 1024.0) }
        return String(format: "%.1f MB", mb)
    }

    private func reload() async {
        busy = true
        defer { busy = false }
        guard let status = await brainClient.fetchBrowserStatus() else {
            message = "无法读取浏览器状态，Brain 可能未连接。"
            return
        }
        chromeInstalled = (status["chrome_installed"] as? Bool) ?? false
        playwrightInstalled = (status["playwright_installed"] as? Bool) ?? false
        profileSizeBytes = (status["profile_size_bytes"] as? Int) ?? 0
        if let endpoint = status["cdp_endpoint"] as? String, !endpoint.isEmpty {
            store.cdpEndpoint = endpoint
        }
        cdpReady = (status["cdp_ok"] as? Bool) ?? false
    }

    private func testCDP() async {
        busy = true
        defer { busy = false }
        guard let result = await brainClient.testBrowserCDP(endpoint: store.cdpEndpoint) else {
            cdpReady = false
            cdpMessage = "测试请求失败"
            return
        }
        cdpReady = (result["ok"] as? Bool) ?? false
        if cdpReady {
            let browser = (result["browser"] as? String) ?? ""
            let tabs = (result["tabs"] as? [[String: Any]])?.count ?? 0
            cdpMessage = "\(browser) · \(tabs) 个标签页"
        } else {
            cdpMessage = (result["error"] as? String) ?? "连接失败"
        }
    }

    private func clearProfile() async {
        busy = true
        defer { busy = false }
        guard let result = await brainClient.clearBrowserProfile() else {
            message = "清理失败"
            return
        }
        let freed = (result["freed_bytes"] as? Int) ?? 0
        message = "已清理 \(ByteCountFormatter.string(fromByteCount: Int64(freed), countStyle: .file))"
        await reload()
    }
}
