import SwiftUI

/// Live mid-flight Steer bar + Git Worktree Diff / Merge / Revert controls for a background task.
struct TaskWorktreeControlView: View {
    let taskId: String
    let taskStatus: String
    @ObservedObject var brainClient: BrainClient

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

    private var apiTaskID: String {
        TraceTaskID.normalize(taskId)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if isActiveTask {
                steerBar
            }

            if let diff = diffSummary, diff.hasChanges {
                gitDiffCard(diff)
            } else if gitState.canRevert {
                mergedRevertCard
            } else if !gitState.revertedCommit.isEmpty {
                revertedCard
            }

            if !feedbackMessage.isEmpty {
                HStack(spacing: 6) {
                    Image(systemName: feedbackIsError ? "exclamationmark.triangle.fill" : "checkmark.circle.fill")
                        .font(.system(size: 11.5))
                        .foregroundStyle(feedbackIsError ? QMXTheme.warning : QMXTheme.success)
                    Text(feedbackMessage)
                        .font(.system(size: 12))
                        .foregroundStyle(QMXTheme.textSecondary)
                    Spacer()
                }
            }
        }
        .task(id: "\(taskId):\(taskStatus)") {
            await loadDiff()
        }
    }

    private var steerBar: some View {
        HStack(spacing: 8) {
            Image(systemName: "arrow.triangle.turn.up.right.diamond.fill")
                .font(.system(size: 12.5))
                .foregroundStyle(QMXTheme.accent)
            TextField("实时纠偏（Steer）：立即插队调整正在执行的步骤…", text: $steerText)
                .textFieldStyle(.plain)
                .font(.system(size: 12.5))
                .onSubmit { sendSteer() }
            Button(isSteering ? "发送中…" : "发送纠偏") {
                sendSteer()
            }
            .buttonStyle(.qmxProminent)
            .disabled(isSteering || steerText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 8)
        .background(
            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                .fill(QMXTheme.listSurface)
        )
        .overlay(
            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                .strokeBorder(QMXTheme.accent.opacity(0.35), lineWidth: 0.75)
        )
    }

    private func gitDiffCard(_ diff: WorkerGitDiffSummary) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                Image(systemName: "arrow.triangle.branch")
                    .font(.system(size: 12.5, weight: .semibold))
                    .foregroundStyle(QMXTheme.accent)
                Text("隔离工作树变更（\(diff.files.count) 个文件）")
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)
                Text("+\(diff.totalInsertions) / -\(diff.totalDeletions)")
                    .font(.system(size: 11.5, design: .monospaced))
                    .foregroundStyle(QMXTheme.textTertiary)
                Spacer()
                Button(isMutatingGit ? "处理中…" : (taskStatus == "completed" ? "一键合并到主工作区" : "任务完成后可合并")) {
                    Task { await performMerge() }
                }
                .buttonStyle(.qmxProminent)
                .disabled(isMutatingGit || taskStatus != "completed")
            }

            VStack(alignment: .leading, spacing: 4) {
                ForEach(diff.files.prefix(8)) { file in
                    HStack(spacing: 8) {
                        Text(file.status)
                            .font(.system(size: 11, weight: .semibold, design: .monospaced))
                            .foregroundStyle(file.status == "A" ? QMXTheme.success : QMXTheme.accent)
                            .frame(width: 14, alignment: .leading)
                        Text(file.path)
                            .font(.system(size: 12, design: .monospaced))
                            .foregroundStyle(QMXTheme.textSecondary)
                            .lineLimit(1)
                            .truncationMode(.middle)
                        Spacer()
                        Text("+\(file.insertions) -\(file.deletions)")
                            .font(.system(size: 11, design: .monospaced))
                            .foregroundStyle(QMXTheme.textTertiary)
                    }
                }
            }
        }
        .padding(14)
        .background(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .fill(QMXTheme.listSurface)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .strokeBorder(QMXTheme.hairline, lineWidth: 0.75)
        )
    }

    private var mergedRevertCard: some View {
        HStack(spacing: 10) {
            Image(systemName: "checkmark.circle.fill")
                .foregroundStyle(QMXTheme.success)
            Text("已合并至主工作区（\(String(gitState.mergedCommit.prefix(7)))）")
                .font(.system(size: 12.5, weight: .medium))
                .foregroundStyle(QMXTheme.textPrimary)
            Spacer()
            Button(isMutatingGit ? "回滚中…" : "一键回滚") {
                Task { await performRevert() }
            }
            .buttonStyle(.qmxSecondary)
            .disabled(isMutatingGit)
        }
        .padding(12)
        .background(
            RoundedRectangle(cornerRadius: 9, style: .continuous)
                .fill(QMXTheme.listSurface)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 9, style: .continuous)
                .strokeBorder(QMXTheme.hairline, lineWidth: 0.75)
        )
    }

    private var revertedCard: some View {
        HStack(spacing: 10) {
            Image(systemName: "arrow.uturn.backward.circle.fill")
                .foregroundStyle(QMXTheme.textSecondary)
            Text("已回滚本次合并（\(String(gitState.revertedCommit.prefix(7)))）")
                .font(.system(size: 12.5, weight: .medium))
                .foregroundStyle(QMXTheme.textPrimary)
            Spacer()
        }
        .padding(12)
        .background(
            RoundedRectangle(cornerRadius: 9, style: .continuous)
                .fill(QMXTheme.listSurface)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 9, style: .continuous)
                .strokeBorder(QMXTheme.hairline, lineWidth: 0.75)
        )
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
        feedbackMessage = res.message.isEmpty ? (res.ok ? "已合并到主工作区" : "合并存在冲突，已自动中止") : res.message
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
        feedbackMessage = res.message.isEmpty ? (res.ok ? "已回滚本次合并" : "回滚失败") : res.message
        feedbackIsError = !res.ok
        if res.ok {
            gitState = TaskGitState(mergedCommit: "", revertedCommit: res.commit, canRevert: false)
        }
    }
}
