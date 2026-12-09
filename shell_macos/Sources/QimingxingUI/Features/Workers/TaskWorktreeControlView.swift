import SwiftUI

/// Live mid-flight Steer bar + Git Worktree Diff / Merge / Revert controls for a background task.
struct TaskWorktreeControlView: View {
    enum DisplayMode {
        case all
        case steerOnly
        case gitOnly
    }

    let taskId: String
    let taskStatus: String
    @ObservedObject var brainClient: BrainClient
    var displayMode: DisplayMode = .all

    @State private var steerText = ""
    @State private var isSteering = false
    @State private var diffSummary: WorkerGitDiffSummary? = nil
    @State private var isLoadingDiff = false
    @State private var isMutatingGit = false
    @State private var gitState: TaskGitState = .empty
    @State private var feedbackMessage = ""
    @State private var feedbackIsError = false

    private var isActiveTask: Bool {
        ["queued", "planning", "running", "verifying", "waiting_input", "waiting_approval"]
            .contains(taskStatus)
    }

    private var showsSteer: Bool {
        displayMode != .gitOnly && isActiveTask
    }

    private var showsGit: Bool {
        displayMode != .steerOnly
    }

    private var apiTaskID: String {
        TraceTaskID.normalize(taskId)
    }

    var body: some View {
        let hasGitContent = showsGit && (
            (diffSummary?.hasChanges == true)
            || gitState.canRevert
            || !gitState.revertedCommit.isEmpty
        )
        if showsSteer || hasGitContent || !feedbackMessage.isEmpty {
            VStack(alignment: .leading, spacing: QMXSpacing.ms) {
                if showsSteer {
                    steerBar
                }

                if showsGit {
                    if let diff = diffSummary, diff.hasChanges {
                        gitDiffCard(diff)
                    } else if gitState.canRevert {
                        mergedRevertCard
                    } else if !gitState.revertedCommit.isEmpty {
                        revertedCard
                    }
                }

                if !feedbackMessage.isEmpty {
                    HStack(spacing: QMXSpacing.xs) {
                        Image(systemName: feedbackIsError ? "exclamationmark.triangle.fill" : "checkmark.circle.fill")
                            .font(QMXTypography.caption)
                            .foregroundStyle(feedbackIsError ? QMXTheme.warning : QMXTheme.success)
                        Text(feedbackMessage)
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textSecondary)
                        Spacer()
                    }
                }
            }
            .task(id: "\(taskId):\(taskStatus):\(displayMode == .steerOnly)") {
                guard showsGit else { return }
                await loadDiff()
            }
        } else if showsGit {
            Color.clear
                .frame(height: 0)
                .task(id: "\(taskId):\(taskStatus)") {
                    await loadDiff()
                }
        }
    }

    private var steerBar: some View {
        HStack(spacing: QMXSpacing.sm) {
            TextField("中途补充要求，调整后续执行方向…", text: $steerText)
                .textFieldStyle(.plain)
                .font(QMXTypography.body)
                .onSubmit { sendSteer() }
            Button(isSteering ? "发送中…" : "发送补充") {
                sendSteer()
            }
            .buttonStyle(.qmxProminent)
            .disabled(isSteering || steerText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
        }
        .padding(.horizontal, QMXSpacing.ms)
        .padding(.vertical, QMXSpacing.sm)
        .background(
            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                .fill(QMXTheme.listSurface)
        )
        .overlay(
            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                .strokeBorder(QMXTheme.borderSubtle, lineWidth: 0.75)
        )
    }

    private func gitDiffCard(_ diff: WorkerGitDiffSummary) -> some View {
        VStack(alignment: .leading, spacing: QMXSpacing.sm) {
            HStack(alignment: .firstTextBaseline, spacing: QMXSpacing.sm) {
                Text("文件改动")
                    .font(QMXTypography.sectionTitle)
                    .foregroundStyle(QMXTheme.textPrimary)
                Spacer()
                Text("\(diff.files.count) 个 · +\(diff.totalInsertions) / -\(diff.totalDeletions)")
                    .font(QMXTypography.monoLabel)
                    .foregroundStyle(QMXTheme.textTertiary)
                    .monospacedDigit()
            }

            Divider().opacity(0.6)

            VStack(alignment: .leading, spacing: QMXSpacing.xs) {
                ForEach(diff.files.prefix(8)) { file in
                    HStack(spacing: QMXSpacing.sm) {
                        Text(file.status)
                            .font(QMXTypography.monoValue)
                            .foregroundStyle(file.status == "A" ? QMXTheme.success : QMXTheme.accent)
                            .frame(width: 14, alignment: .leading)
                        Text(file.path)
                            .font(QMXTypography.monoLabel)
                            .foregroundStyle(QMXTheme.textSecondary)
                            .lineLimit(1)
                            .truncationMode(.middle)
                        Spacer(minLength: QMXSpacing.xs)
                        HStack(spacing: QMXSpacing.xs) {
                            Text("+\(file.insertions)")
                                .foregroundStyle(QMXTheme.success)
                            Text("-\(file.deletions)")
                                .foregroundStyle(QMXTheme.danger)
                        }
                        .font(QMXTypography.monoLabel)
                        .monospacedDigit()
                    }
                    .padding(.vertical, 2)
                }
            }

            Divider().opacity(0.6)

            Button(isMutatingGit ? "处理中…" : (taskStatus == "completed" ? "应用到正式文件" : "任务完成后可应用")) {
                Task { await performMerge() }
            }
            .buttonStyle(.qmxProminent)
            .disabled(isMutatingGit || taskStatus != "completed")
        }
    }

    private var mergedRevertCard: some View {
        VStack(alignment: .leading, spacing: QMXSpacing.xs) {
            HStack(spacing: 10) {
                Image(systemName: "checkmark.circle.fill")
                    .foregroundStyle(QMXTheme.success)
                Text("已应用到正式文件")
                    .font(QMXTypography.body)
                    .foregroundStyle(QMXTheme.textPrimary)
                Spacer()
                Button(isMutatingGit ? "撤销中…" : "撤销改动") {
                    Task { await performRevert() }
                }
                .buttonStyle(.qmxSecondary)
                .disabled(isMutatingGit)
            }
            if !gitState.mergedCommit.isEmpty {
                DisclosureGroup("查看技术详情") {
                    Text("版本记录：\(String(gitState.mergedCommit.prefix(12)))")
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(QMXTheme.textTertiary)
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.textTertiary)
            }
        }
        .padding(QMXSpacing.ms)
        .qmxCard(radius: QMXTheme.cardRadius, fill: QMXTheme.listSurface)
    }

    private var revertedCard: some View {
        VStack(alignment: .leading, spacing: QMXSpacing.xs) {
            HStack(spacing: 10) {
                Image(systemName: "arrow.uturn.backward.circle.fill")
                    .foregroundStyle(QMXTheme.textSecondary)
                Text("已撤销本次文件改动")
                    .font(QMXTypography.body)
                    .foregroundStyle(QMXTheme.textPrimary)
                Spacer()
            }
            if !gitState.revertedCommit.isEmpty {
                DisclosureGroup("查看技术详情") {
                    Text("撤销记录：\(String(gitState.revertedCommit.prefix(12)))")
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(QMXTheme.textTertiary)
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.textTertiary)
            }
        }
        .padding(QMXSpacing.ms)
        .qmxCard(radius: QMXTheme.cardRadius, fill: QMXTheme.listSurface)
    }

    private func sendSteer() {
        let text = steerText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return }
        isSteering = true
        Task { @MainActor in
            let res = await brainClient.steerBackgroundTask(taskId: apiTaskID, instruction: text)
            isSteering = false
            feedbackMessage = res.message
            feedbackIsError = !res.ok
            if res.ok {
                steerText = ""
            }
        }
    }

    @MainActor
    private func loadDiff() async {
        guard !QMXTheme.isHeadlessDump else { return }
        isLoadingDiff = true
        async let fetchedState = brainClient.fetchTaskGitState(taskId: apiTaskID)
        async let fetchedDiff = brainClient.fetchTaskGitDiff(taskId: apiTaskID)
        gitState = await fetchedState
        diffSummary = await fetchedDiff
        isLoadingDiff = false
    }

    @MainActor
    private func performMerge() async {
        isMutatingGit = true
        let res = await brainClient.mergeTaskWorktree(taskId: apiTaskID)
        isMutatingGit = false
        feedbackMessage = res.message.isEmpty ? (res.ok ? "已应用到正式文件" : "文件存在冲突，已自动中止") : res.message
        feedbackIsError = !res.ok
        if res.ok {
            gitState = TaskGitState(mergedCommit: res.commit, revertedCommit: "", canRevert: true)
            diffSummary = nil
        }
    }

    @MainActor
    private func performRevert() async {
        isMutatingGit = true
        let res = await brainClient.revertTaskMerge(taskId: apiTaskID)
        isMutatingGit = false
        feedbackMessage = res.message.isEmpty ? (res.ok ? "已撤销本次文件改动" : "撤销失败") : res.message
        feedbackIsError = !res.ok
        if res.ok {
            gitState = TaskGitState(mergedCommit: "", revertedCommit: res.commit, canRevert: false)
        }
    }
}
