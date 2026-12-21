import SwiftUI

enum TaskDeliveryCategory: Equatable, Sendable {
    case active
    case waitingAction
    case verifiedSuccess
    case verificationFailed
    case failed
    case cancelled
}

/// Single source of truth for task and deliverable status across Sidebar,
/// Today desk, Timeline, Task Detail, Deliverables, Copy/Export, and Retry.
struct TaskDeliveryAssessment: Equatable {
    let category: TaskDeliveryCategory
    let isDraft: Bool
    let statusLabel: String
    let shortBadgeLabel: String
    let statusColor: Color
    let deliverablesTitle: String
    let draftBannerTitle: String
    let usablePartsSummary: String
    let failureReasons: [String]
    let nextStepGuidance: String

    static func assess(
        _ item: WorkspaceItem,
        deliverableCount: Int = 0
    ) -> TaskDeliveryAssessment {
        let verStatus = (item.verificationStatus ?? "").trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let rawIssues = (item.verificationIssues ?? [])
            .map { sanitizedTaskReason($0) }
            .filter { !$0.isEmpty }
        let blockOrWatchdog = [item.blockReason ?? "", item.watchdogReason ?? ""]
            .map { sanitizedTaskReason($0) }
            .filter { !$0.isEmpty }

        let inferredVerificationFailed: Bool = {
            // Explicit structured verification result always takes precedence over prose heuristics.
            if verStatus == "passed" || verStatus == "ok" || verStatus == "verified" {
                return false
            }
            if verStatus == "failed" { return true }
            if !rawIssues.isEmpty { return true }
            // Only fall back to text heuristics when no structured verificationStatus was supplied.
            guard verStatus.isEmpty else { return false }
            let combined = (blockOrWatchdog + [item.body]).joined(separator: " ")
            return combined.contains("验收未通过") || combined.contains("verifier_rejected")
        }()

        let category: TaskDeliveryCategory
        switch item.status {
        case "queued", "planning", "running", "verifying":
            category = .active
        case "waiting_approval", "waiting_input":
            category = .waitingAction
        case "cancelled":
            category = .cancelled
        case "completed":
            category = inferredVerificationFailed ? .verificationFailed : .verifiedSuccess
        case "failed", "stalled", "interrupted":
            category = inferredVerificationFailed ? .verificationFailed : .failed
        default:
            category = inferredVerificationFailed ? .verificationFailed : .active
        }

        let hasBody = !item.body.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        let hasFiles = deliverableCount > 0 || !item.path.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            || !(item.resultRefs?.isEmpty ?? true)

        let reasons: [String] = {
            if !rawIssues.isEmpty { return rawIssues }
            if !blockOrWatchdog.isEmpty { return [blockOrWatchdog[0]] }
            return []
        }()

        let usableParts: String = {
            if hasFiles && hasBody {
                let countText = deliverableCount > 0 ? "\(deliverableCount) 份" : "已有"
                return "已保留\(countText)草稿文件与阶段正文，可作为底稿核对或修订，请勿直接当作正式稿使用。"
            }
            if hasFiles {
                let countText = deliverableCount > 0 ? "\(deliverableCount) 份" : "已有"
                return "已保留\(countText)草稿文件，请核对内容后再决定是否采用。"
            }
            if hasBody {
                return "已保留阶段正文内容，尚未产出正式落盘文件。"
            }
            return "本次任务未生成可用正文或落盘文件。"
        }()

        let nextStep: String = {
            switch category {
            case .verificationFailed:
                return "建议保留现有草稿文件，在重试指令中仅针对未通过要求补充修订，避免重复执行已完成的写入操作。"
            case .failed:
                return hasFiles || hasBody
                    ? "建议先查看「执行过程」定位中止点，再基于现有草稿补充重试，避免重复执行已完成的写入操作。"
                    : "建议先查看「执行过程」确认失败原因，补充上下文或权限后重新发起。"
            case .cancelled:
                return hasFiles || hasBody
                    ? "任务由你手动取消；已生成的阶段内容仅作草稿保留，如需继续请基于原稿发起续跑。"
                    : "任务已按你的要求取消，如需执行请重新发起。"
            case .waitingAction:
                return "请先处理当前拦截或审批项，确认后任务会继续推进。"
            case .active:
                return "任务正在后台推进，完成后会经过验收检查。"
            case .verifiedSuccess:
                return ""
            }
        }()

        switch category {
        case .verifiedSuccess:
            return TaskDeliveryAssessment(
                category: .verifiedSuccess,
                isDraft: false,
                statusLabel: "已完成",
                shortBadgeLabel: "已完成",
                statusColor: QMXTheme.success,
                deliverablesTitle: "交付文件",
                draftBannerTitle: "",
                usablePartsSummary: "",
                failureReasons: [],
                nextStepGuidance: ""
            )
        case .verificationFailed:
            return TaskDeliveryAssessment(
                category: .verificationFailed,
                isDraft: true,
                statusLabel: "草稿 · 验收未通过",
                shortBadgeLabel: "验收未通过",
                statusColor: QMXTheme.danger,
                deliverablesTitle: "草稿文件（验收未通过）",
                draftBannerTitle: "草稿 · 验收检查未通过（不可直接作为正式稿）",
                usablePartsSummary: usableParts,
                failureReasons: reasons.isEmpty
                    ? ["未记录具体未通过条目，请在「执行过程」中查看验收详情。"]
                    : reasons,
                nextStepGuidance: nextStep
            )
        case .failed:
            let base = item.status == "stalled" ? "已停滞" : "执行失败"
            return TaskDeliveryAssessment(
                category: .failed,
                isDraft: true,
                statusLabel: (hasFiles || hasBody) ? "草稿 · \(base)" : base,
                shortBadgeLabel: base,
                statusColor: QMXTheme.danger,
                deliverablesTitle: "中止前产出（草稿）",
                draftBannerTitle: (hasFiles || hasBody)
                    ? "草稿 · 任务\(base)（内容未完成验收）"
                    : "任务\(base)（未产出交付文件）",
                usablePartsSummary: usableParts,
                failureReasons: reasons.isEmpty
                    ? ["未记录明确失败原因，请在「执行过程」查看最后一步轨迹。"]
                    : reasons,
                nextStepGuidance: nextStep
            )
        case .cancelled:
            return TaskDeliveryAssessment(
                category: .cancelled,
                isDraft: true,
                statusLabel: (hasFiles || hasBody) ? "草稿 · 已取消" : "已取消",
                shortBadgeLabel: "已取消",
                statusColor: QMXTheme.textTertiary,
                deliverablesTitle: "取消前产出（草稿）",
                draftBannerTitle: (hasFiles || hasBody)
                    ? "草稿 · 任务已由用户取消（未完成验收）"
                    : "任务已由用户取消",
                usablePartsSummary: usableParts,
                failureReasons: reasons.isEmpty
                    ? ["任务在完成前被手动取消。"]
                    : reasons,
                nextStepGuidance: nextStep
            )
        case .waitingAction:
            let label = item.status == "waiting_approval" ? "待审批" : "待确认"
            return TaskDeliveryAssessment(
                category: .waitingAction,
                isDraft: false,
                statusLabel: label,
                shortBadgeLabel: label,
                statusColor: QMXTheme.warning,
                deliverablesTitle: "交付文件",
                draftBannerTitle: "已拦截，等待你的下一步确认",
                usablePartsSummary: "",
                failureReasons: reasons,
                nextStepGuidance: nextStep
            )
        case .active:
            let activeLabel: String = {
                switch item.status {
                case "queued": return "排队中"
                case "planning": return "规划中"
                case "verifying": return "验收中"
                default: return "运行中"
                }
            }()
            return TaskDeliveryAssessment(
                category: .active,
                isDraft: false,
                statusLabel: activeLabel,
                shortBadgeLabel: activeLabel,
                statusColor: QMXTheme.accent,
                deliverablesTitle: "交付文件",
                draftBannerTitle: "",
                usablePartsSummary: "",
                failureReasons: [],
                nextStepGuidance: nextStep
            )
        }
    }

    /// Copy / export formatter that NEVER silently drops draft/failure warnings.
    static func copyableConclusionText(for item: WorkspaceItem, deliverableCount: Int = 0) -> String {
        let fullBody = item.resultBody?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let body = fullBody.isEmpty
            ? item.body.trimmingCharacters(in: .whitespacesAndNewlines)
            : fullBody
        guard !body.isEmpty else { return "" }
        let assessment = assess(item, deliverableCount: deliverableCount)
        guard assessment.isDraft else { return body }
        let reasonsText = assessment.failureReasons.joined(separator: "；")
        return """
        > [草稿警示 · \(assessment.statusLabel)] 以下内容尚未通过最终验收，仅供核对与修订参考，请勿直接作为正式稿使用。
        > 未通过/中止原因：\(reasonsText)

        \(body)
        """
    }

    /// Generates a safe retry prompt that preserves the existing draft and
    /// instructs the agent not to repeat already-completed write operations.
    static func retryPrompt(for item: WorkspaceItem, deliverableCount: Int = 0) -> String {
        let assessment = assess(item, deliverableCount: deliverableCount)
        let reasons = assessment.failureReasons.joined(separator: "；")
        let draftRef: String = {
            if !item.path.isEmpty { return "原草稿文件：\(item.path)。" }
            if let bundle = item.bundlePath, !bundle.isEmpty { return "原草稿目录：\(bundle)。" }
            return ""
        }()
        return "请基于已有草稿继续修订任务「\(item.title)」（原状态：\(assessment.statusLabel)）。\(draftRef)请保留原稿内容，仅针对未通过项（\(reasons)）补充修改，不要重复执行已完成的外部写入操作。"
    }
}
