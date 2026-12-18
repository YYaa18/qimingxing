import Combine
import SwiftUI

/// Today Hub card for event-triggered Workers parked in `waiting_approval`.
/// Enforces ADR-0005 UI invariant: never renders a "Remember / Always Allow" checkbox.
struct TodayAsyncApprovalCard: View {
    @ObservedObject var brainClient: BrainClient
    let tasks: [BackgroundTaskItem]

    @State private var busyTaskIds: Set<String> = []
    @State private var feedbackMessage: String = ""
    @State private var feedbackIsError: Bool = false
    @State private var now: Date = Date()

    var body: some View {
        if !tasks.isEmpty {
            VStack(alignment: .leading, spacing: 0) {
                HStack(alignment: .firstTextBaseline, spacing: QMXSpacing.sm) {
                    Image(systemName: "hand.raised.fill")
                        .font(QMXTypography.label)
                        .foregroundStyle(QMXTheme.warning)
                    Text("事件任务待审批")
                        .font(QMXTypography.rowTitle)
                        .foregroundStyle(QMXTheme.textPrimary)
                    Text("\(tasks.count) 项")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.warning)
                        .monospacedDigit()
                    Spacer(minLength: QMXSpacing.sm)
                    Text("零缓存 · 仅本次生效")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                .padding(.horizontal, QMXSpacing.md)
                .padding(.vertical, QMXSpacing.ms)

                Rectangle()
                    .fill(QMXTheme.hairline)
                    .frame(height: 0.75)

                if !feedbackMessage.isEmpty {
                    QMXInlineStatusBanner(
                        message: feedbackMessage,
                        isError: feedbackIsError,
                        onDismiss: { feedbackMessage = "" }
                    )
                    .padding(.horizontal, QMXSpacing.md)
                    .padding(.top, QMXSpacing.sm)
                }

                VStack(spacing: 0) {
                    ForEach(
                        Array(tasks.enumerated()),
                        id: \.element.approvalRowIdentity
                    ) { idx, task in
                        if idx > 0 {
                            Rectangle()
                                .fill(QMXTheme.hairline)
                                .frame(height: 0.75)
                        }
                        approvalRow(task)
                    }
                }
            }
            .qmxCard()
            .overlay(
                RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                    .strokeBorder(QMXTheme.warning.opacity(0.45), lineWidth: 1)
            )
            .onReceive(Timer.publish(every: 1, on: .main, in: .common).autoconnect()) { date in
                now = date
            }
        }
    }

    private func approvalRow(_ task: BackgroundTaskItem) -> some View {
        let approval = task.pendingApproval
        let provenance = task.triggerProvenance
        let isBusy = busyTaskIds.contains(task.taskId)
        let isExpired = approval?.isExpired(at: now) ?? false

        return VStack(alignment: .leading, spacing: QMXSpacing.sm) {
            HStack(alignment: .firstTextBaseline, spacing: QMXSpacing.sm) {
                Text(task.title)
                    .font(QMXTypography.cardTitle)
                    .foregroundStyle(QMXTheme.textPrimary)
                    .lineLimit(1)
                Spacer(minLength: QMXSpacing.sm)
                if let approval {
                    Text(approval.remainingLabel(at: now))
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(QMXTheme.textTertiary)
                        .monospacedDigit()
                }
            }

            if let provenance {
                HStack(spacing: QMXSpacing.sm) {
                    Text(provenance.trustTierBadge)
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.warning)
                        .padding(.horizontal, QMXSpacing.sm)
                        .padding(.vertical, 2)
                        .background(Capsule().fill(QMXTheme.warning.opacity(0.12)))
                    if !provenance.verifiedIdentity.isEmpty {
                        Text("来源：\(provenance.verifiedIdentity)")
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textSecondary)
                            .lineLimit(1)
                    }
                }
            }

            if let approval {
                Text("待审工具：\(approval.toolName) · \(approval.riskReason)")
                    .font(QMXTypography.body)
                    .foregroundStyle(QMXTheme.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)

                if !approval.egressPreview.isEmpty {
                    VStack(alignment: .leading, spacing: QMXSpacing.xs) {
                        Text("外发 / 写入预览")
                            .font(QMXTypography.label)
                            .foregroundStyle(QMXTheme.warning)
                        Text(approval.egressPreview)
                            .font(QMXTypography.monoLabel)
                            .foregroundStyle(QMXTheme.textPrimary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .padding(QMXSpacing.sm)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                            .fill(QMXTheme.warning.opacity(0.08))
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                            .strokeBorder(QMXTheme.warning.opacity(0.35), lineWidth: 0.75)
                    )
                }
            }

            HStack(spacing: QMXSpacing.sm) {
                Spacer(minLength: 0)
                Button(isBusy ? "处理中…" : (isExpired ? "已超时" : "拒绝并中止")) {
                    submitDecision(taskId: task.taskId, approved: false, approval: approval)
                }
                .buttonStyle(.qmxDestructive)
                .disabled(isBusy || isExpired)

                Button(isBusy ? "处理中…" : (isExpired ? "已超时" : "批准执行")) {
                    submitDecision(taskId: task.taskId, approved: true, approval: approval)
                }
                .buttonStyle(.qmxProminent)
                .disabled(isBusy || isExpired)
            }
        }
        .padding(.horizontal, QMXSpacing.md)
        .padding(.vertical, QMXSpacing.ms)
    }

    /// Pure binding helper capturing the exact `approval_id` visible on the card when the user clicks,
    /// without re-querying `BrainClient.backgroundTasks` for any newer approval round.
    nonisolated static func prepareSubmission(
        taskId: String,
        approved: Bool,
        approval: AsyncParkedApprovalInfo?,
        now: Date = Date()
    ) -> (ok: Bool, taskId: String, approved: Bool, approvalId: String?, errorMessage: String?) {
        guard let approval, !approval.isExpired(at: now) else {
            return (false, taskId, approved, nil, "审批已过期，无法提交。请刷新任务状态。")
        }
        let trimmedId = approval.approvalId.trimmingCharacters(in: .whitespacesAndNewlines)
        return (true, taskId, approved, trimmedId.isEmpty ? nil : trimmedId, nil)
    }

    private func submitDecision(
        taskId: String,
        approved: Bool,
        approval: AsyncParkedApprovalInfo?
    ) {
        let prepared = Self.prepareSubmission(
            taskId: taskId,
            approved: approved,
            approval: approval,
            now: Date()
        )
        guard prepared.ok else {
            feedbackIsError = true
            feedbackMessage = prepared.errorMessage ?? "审批已过期，无法提交。请刷新任务状态。"
            return
        }
        guard !busyTaskIds.contains(taskId) else { return }
        busyTaskIds.insert(taskId)
        Task { @MainActor in
            let (ok, msg) = await brainClient.resolveAsyncTaskApproval(
                taskId: prepared.taskId,
                approved: prepared.approved,
                approvalId: prepared.approvalId
            )
            busyTaskIds.remove(taskId)
            feedbackIsError = !ok
            feedbackMessage = msg
        }
    }
}

private extension BackgroundTaskItem {
    var approvalRowIdentity: String {
        "\(taskId)::\(pendingApproval?.approvalId ?? "")"
    }
}
