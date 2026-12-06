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
            editorialSection("环境检测") {
                editorialRow(title: "Google Chrome") {
                    Text(chromeInstalled ? "已安装" : "未找到（需安装 Chrome 以启用浏览器自动化）")
                        .font(QMXTypography.caption)
                        .foregroundStyle(chromeInstalled ? QMXTheme.success : QMXTheme.warning)
                }
                Divider().opacity(0.55)
                editorialRow(title: "浏览器驱动") {
                    Text(playwrightInstalled ? "已就绪" : "尚未安装（需安装浏览器自动化组件）")
                        .font(QMXTypography.caption)
                        .foregroundStyle(playwrightInstalled ? QMXTheme.success : QMXTheme.warning)
                }
                Divider().opacity(0.55)
                editorialRow(title: "独立浏览器缓存") {
                    HStack(spacing: 10) {
                        Text(profileSizeText)
                            .font(QMXTypography.monoLabel)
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

            editorialSection("连接你正在使用的浏览器") {
                VStack(alignment: .leading, spacing: 12) {
                    HStack(spacing: 12) {
                        Text("本机连接地址")
                            .font(QMXTypography.label)
                            .foregroundStyle(QMXTheme.textPrimary)
                            .frame(width: 84, alignment: .leading)
                        TextField("http://127.0.0.1:9222", text: $store.cdpEndpoint)
                            .textFieldStyle(.roundedBorder)
                            .font(QMXTypography.monoLabel)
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
                            .font(QMXTypography.caption)
                            .foregroundStyle(cdpReady ? QMXTheme.success : QMXTheme.warning)
                            .fixedSize(horizontal: false, vertical: true)
                    }

                    Text("修改地址后请点击右下角「保存更改」。仅连接本机端口，不会向外暴露你的浏览器。")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .padding(.vertical, 14)
            }

            editorialSection("安全边界") {
                Text("默认使用独立的隐私浏览器环境，与你日常使用的浏览器数据完全隔离。若连接你正在使用的浏览器，仅限访问你授权的网站，任务结束后自动断开，不会关闭你的窗口。")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.vertical, 14)
            }

            editorialSection("缓存管理") {
                editorialRow(
                    title: "独立浏览器缓存",
                    subtitle: message.isEmpty ? "清理独立浏览器中的登录状态与缓存，不影响你的个人浏览器" : message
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
        .alert("清理独立浏览器缓存？", isPresented: $confirmClear) {
            Button("清理", role: .destructive) {
                Task { await clearProfile() }
            }
            Button("取消", role: .cancel) {}
        } message: {
            Text("会清理独立浏览器中的登录状态与缓存，不影响你的个人浏览器。")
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
