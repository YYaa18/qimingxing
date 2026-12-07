import SwiftUI

enum VeinNodeEditorMode: Identifiable, Equatable {
    case editRoot(VeinMap)
    case editNode(VeinNode)
    case createBranch
    case createContentLeaf(parentBranchID: String, parentBranchTitle: String)
    case createSynth(sourceNodeIDs: [String], sourceTitles: [String])

    var id: String {
        switch self {
        case .editRoot(let m): return "root:\(m.id)"
        case .editNode(let n): return "node:\(n.id)"
        case .createBranch: return "create:branch"
        case .createContentLeaf(let bid, _): return "create:leaf:\(bid)"
        case .createSynth(let ids, _): return "create:synth:\(ids.joined(separator: ","))"
        }
    }
}

struct VeinNodeEditorResult {
    var title: String
    var desc: String
    var sub: String
    var tag: String
    var accent: VeinAccent
    var status: VeinStatus
    var kind: VeinNodeKind
    var parentId: String?
    var content: String
    var note: String
}

struct VeinNodeEditorSheet: View {
    let mode: VeinNodeEditorMode
    let branches: [VeinNode]
    var onSave: (VeinNodeEditorResult) -> Void

    @Environment(\.dismiss) private var dismiss

    @State private var title: String
    @State private var desc: String
    @State private var sub: String
    @State private var tag: String
    @State private var accent: VeinAccent
    @State private var status: VeinStatus
    @State private var kind: VeinNodeKind
    @State private var parentId: String
    @State private var content: String
    @State private var note: String

    init(
        mode: VeinNodeEditorMode,
        branches: [VeinNode],
        onSave: @escaping (VeinNodeEditorResult) -> Void
    ) {
        self.mode = mode
        self.branches = branches
        self.onSave = onSave

        switch mode {
        case .editRoot(let m):
            _title = State(initialValue: m.title)
            _desc = State(initialValue: m.desc)
            _sub = State(initialValue: "")
            _tag = State(initialValue: "")
            _accent = State(initialValue: m.accent)
            _status = State(initialValue: m.status)
            _kind = State(initialValue: .custom)
            _parentId = State(initialValue: "")
            _content = State(initialValue: m.desc)
            _note = State(initialValue: m.note)
        case .editNode(let n):
            _title = State(initialValue: n.title)
            _desc = State(initialValue: "")
            _sub = State(initialValue: n.sub)
            _tag = State(initialValue: n.tag)
            _accent = State(initialValue: n.accent)
            _status = State(initialValue: .active)
            _kind = State(initialValue: n.kind)
            _parentId = State(initialValue: n.parentId ?? branches.first?.id ?? "")
            _content = State(initialValue: n.content)
            _note = State(initialValue: n.note)
        case .createBranch:
            _title = State(initialValue: "")
            _desc = State(initialValue: "")
            _sub = State(initialValue: "")
            _tag = State(initialValue: "")
            _accent = State(initialValue: VeinAccent.allCases[branches.count % VeinAccent.allCases.count])
            _status = State(initialValue: .active)
            _kind = State(initialValue: .custom)
            _parentId = State(initialValue: "")
            _content = State(initialValue: "")
            _note = State(initialValue: "")
        case .createContentLeaf(let parentBranchID, _):
            _title = State(initialValue: "")
            _desc = State(initialValue: "")
            _sub = State(initialValue: "")
            _tag = State(initialValue: "")
            _accent = State(initialValue: .cyan)
            _status = State(initialValue: .active)
            _kind = State(initialValue: .req)
            _parentId = State(initialValue: parentBranchID)
            _content = State(initialValue: "")
            _note = State(initialValue: "")
        case .createSynth(_, let titles):
            let suggested = titles.prefix(2).joined(separator: " × ") + " 联合方案"
            _title = State(initialValue: suggested)
            _desc = State(initialValue: "")
            _sub = State(initialValue: "跨分支组合 · \(titles.count) 项来源")
            _tag = State(initialValue: "")
            _accent = State(initialValue: .violet)
            _status = State(initialValue: .active)
            _kind = State(initialValue: .custom)
            _parentId = State(initialValue: "")
            _content = State(initialValue: "")
            _note = State(initialValue: "")
        }
    }

    private var canSave: Bool {
        !title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    private var headerTitle: String {
        switch mode {
        case .editRoot: return "编辑根节点与备注"
        case .editNode(let n): return "编辑\(n.nodeRole.badgeLabel)与备注"
        case .createBranch: return "添加下级分支节点"
        case .createContentLeaf(_, let bTitle): return "在「\(bTitle)」下新建内容 / 需求节点"
        case .createSynth: return "组合为跨分支节点"
        }
    }

    private var badgeInfo: (icon: String, label: String, color: Color) {
        switch mode {
        case .editRoot:
            return ("point.3.connected.trianglepath.dotted", "根节点", accent.color)
        case .editNode(let n):
            switch n.nodeRole {
            case .branch: return ("rhombus.fill", "分支大节点", accent.color)
            case .leaf: return (kind.icon, kind.label, kind.accentColor)
            case .synth: return ("sparkles", "跨分支组合", QMXTheme.spaceConversations)
            case .float: return ("dashed", "自由空白节点", QMXTheme.spaceVeins)
            }
        case .createBranch:
            return ("rhombus.fill", "新建分支", accent.color)
        case .createContentLeaf:
            return (kind.icon, kind.label, QMXTheme.spaceVeins)
        case .createSynth:
            return ("sparkles", "跨分支组合", QMXTheme.spaceConversations)
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            // Header
            HStack(spacing: 10) {
                HStack(spacing: 5) {
                    Image(systemName: badgeInfo.icon)
                        .font(QMXTypography.caption)
                    Text(badgeInfo.label)
                        .font(QMXTypography.monoLabel)
                }
                .foregroundStyle(badgeInfo.color)
                .padding(.horizontal, 8)
                .frame(height: 22)
                .background(
                    Capsule(style: .continuous)
                        .fill(badgeInfo.color.opacity(0.14))
                )

                Text(headerTitle)
                    .font(QMXTypography.cardTitle)
                    .foregroundStyle(QMXTheme.textPrimary)
                    .lineLimit(1)

                Spacer()

                Button {
                    dismiss()
                } label: {
                    Image(systemName: "xmark")
                        .font(QMXTypography.caption)
                }
                .buttonStyle(.qmxIcon)
            }
            .padding(.horizontal, 20)
            .padding(.vertical, 14)

            Divider().opacity(0.5)

            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    // Title input
                    VStack(alignment: .leading, spacing: 6) {
                        Text("节点标题")
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textSecondary)
                        TextField("输入清晰、易检索的节点标题…", text: $title)
                            .qmxField()
                    }

                    // Role-specific attribute bar
                    roleAttributesSection

                    // Multiline Content editor with live char count
                    VStack(alignment: .leading, spacing: 6) {
                        HStack {
                            Text(contentFieldTitle)
                                .font(QMXTypography.caption)
                                .foregroundStyle(QMXTheme.textSecondary)
                            Spacer()
                            Text("\(content.count) 字")
                                .font(QMXTypography.monoLabel)
                                .foregroundStyle(QMXTheme.textTertiary)
                        }
                        ZStack(alignment: .topLeading) {
                            if content.isEmpty {
                                Text(contentPlaceholder)
                                    .font(QMXTypography.body)
                                    .foregroundStyle(QMXTheme.textTertiary)
                                    .padding(.horizontal, 10)
                                    .padding(.vertical, 9)
                                    .allowsHitTesting(false)
                            }
                            TextEditor(text: $content)
                                .font(QMXTypography.body)
                                .scrollContentBackground(.hidden)
                                .padding(6)
                                .frame(minHeight: 108, maxHeight: 160)
                        }
                        .background(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius + 1, style: .continuous)
                                .fill(QMXTheme.surfaceMuted.opacity(0.45))
                        )
                        .overlay(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius + 1, style: .continuous)
                                .strokeBorder(QMXTheme.borderSubtle, lineWidth: 0.75)
                        )
                    }

                    // Independent Note block (amber-bordered visual separation)
                    VStack(alignment: .leading, spacing: 6) {
                        HStack(spacing: 6) {
                            Image(systemName: "text.bubble.fill")
                                .font(QMXTypography.caption)
                                .foregroundStyle(QMXTheme.spaceToday)
                            Text("备注（批注 / 待确认问题 / 风险提醒）")
                                .font(QMXTypography.caption)
                                .foregroundStyle(QMXTheme.spaceToday)
                            Spacer()
                            if !note.isEmpty {
                                Text("\(note.count) 字")
                                    .font(QMXTypography.monoLabel)
                                    .foregroundStyle(QMXTheme.spaceToday.opacity(0.8))
                            }
                        }
                        ZStack(alignment: .topLeading) {
                            if note.isEmpty {
                                Text("例如：有 2 笔机票改签费需补发票抬头；或在日常对话检索时自动提醒的注意点…")
                                    .font(QMXTypography.body)
                                    .foregroundStyle(QMXTheme.textTertiary)
                                    .padding(.horizontal, 10)
                                    .padding(.vertical, 9)
                                    .allowsHitTesting(false)
                            }
                            TextEditor(text: $note)
                                .font(QMXTypography.body)
                                .scrollContentBackground(.hidden)
                                .padding(6)
                                .frame(minHeight: 74, maxHeight: 112)
                        }
                        .background(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius + 1, style: .continuous)
                                .fill(QMXTheme.spaceToday.opacity(0.06))
                        )
                        .overlay(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius + 1, style: .continuous)
                                .strokeBorder(QMXTheme.spaceToday.opacity(0.42), lineWidth: 1)
                        )
                    }
                }
                .padding(20)
            }

            Divider().opacity(0.5)

            // Footer
            HStack(spacing: 10) {
                Text("⌘↵ 保存 · Esc 取消")
                    .font(QMXTypography.monoLabel)
                    .foregroundStyle(QMXTheme.textTertiary)
                Spacer()
                Button("取消") { dismiss() }
                    .buttonStyle(.qmxSecondary)
                    .keyboardShortcut(.cancelAction)
                Button("保存") {
                    commitSave()
                }
                .buttonStyle(.qmxProminent)
                .disabled(!canSave)
                .keyboardShortcut(.return, modifiers: .command)
            }
            .padding(.horizontal, 20)
            .padding(.vertical, 12)
        }
        .frame(width: 560)
        .frame(minHeight: 460, maxHeight: 620)
        .background(QMXTheme.surface)
    }

    @ViewBuilder
    private var roleAttributesSection: some View {
        switch mode {
        case .editRoot:
            HStack(spacing: 14) {
                VStack(alignment: .leading, spacing: 5) {
                    Text("脉络状态")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textSecondary)
                    QMXSegmentedControl(
                        options: [
                            (VeinStatus.active, "进行中"),
                            (VeinStatus.archived, "已归档"),
                        ],
                        selection: $status
                    )
                }
                Spacer()
                accentSwatchRow
            }

        case .createBranch:
            branchAttributesRow

        case .editNode(let node) where node.nodeRole == .branch:
            branchAttributesRow

        case .createContentLeaf:
            VStack(alignment: .leading, spacing: 10) {
                HStack(spacing: 14) {
                    VStack(alignment: .leading, spacing: 5) {
                        Text("内容形态")
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textSecondary)
                        QMXSegmentedControl(
                            options: [
                                (VeinNodeKind.req, "📋 需求内容"),
                                (VeinNodeKind.custom, "💡 想法 / 要点"),
                            ],
                            selection: $kind
                        )
                    }
                    Spacer()
                    branchPickerField
                }
            }

        case .editNode(let node) where node.nodeRole == .leaf:
            VStack(alignment: .leading, spacing: 10) {
                if let ref = node.resourceRef {
                    HStack(spacing: 8) {
                        Image(systemName: node.kind.icon)
                            .font(QMXTypography.caption)
                            .foregroundStyle(node.kind.accentColor)
                        Text(ref.path)
                            .font(QMXTypography.monoLabel)
                            .foregroundStyle(QMXTheme.textSecondary)
                            .lineLimit(1)
                            .truncationMode(.middle)
                        Spacer()
                        Text("工作区来源（只读）")
                            .font(QMXTypography.monoLabel)
                            .foregroundStyle(QMXTheme.textTertiary)
                    }
                    .padding(.horizontal, 10)
                    .frame(height: 30)
                    .background(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                            .fill(QMXTheme.surfaceMuted.opacity(0.45))
                    )
                } else {
                    HStack(spacing: 14) {
                        VStack(alignment: .leading, spacing: 5) {
                            Text("内容形态")
                                .font(QMXTypography.caption)
                                .foregroundStyle(QMXTheme.textSecondary)
                            QMXSegmentedControl(
                                options: [
                                    (VeinNodeKind.req, "📋 需求内容"),
                                    (VeinNodeKind.custom, "💡 想法 / 要点"),
                                ],
                                selection: $kind
                            )
                        }
                        Spacer()
                    }
                }
                branchPickerField
            }

        case .createSynth(_, let sourceTitles):
            VStack(alignment: .leading, spacing: 6) {
                Text("汇聚来源节点（\(sourceTitles.count) 项）")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textSecondary)
                QMXFlowLayout(spacing: 6) {
                    ForEach(sourceTitles, id: \.self) { t in
                        Text(t)
                            .font(QMXTypography.monoLabel)
                            .foregroundStyle(QMXTheme.spaceConversations)
                            .padding(.horizontal, 8)
                            .frame(height: 22)
                            .background(
                                Capsule(style: .continuous)
                                    .fill(QMXTheme.spaceConversations.opacity(0.14))
                            )
                    }
                }
            }

        case .editNode:
            EmptyView()
        }
    }

    private var branchAttributesRow: some View {
        HStack(alignment: .top, spacing: 14) {
            VStack(alignment: .leading, spacing: 5) {
                Text("分支标签（可选）")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textSecondary)
                TextField("例如：财务、规划、素材", text: $tag)
                    .qmxField()
                    .frame(width: 170)
            }
            Spacer()
            accentSwatchRow
        }
    }

    private var accentSwatchRow: some View {
        VStack(alignment: .leading, spacing: 5) {
            Text("语义色标")
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.textSecondary)
            HStack(spacing: 8) {
                ForEach(VeinAccent.allCases) { item in
                    Button {
                        accent = item
                    } label: {
                        Circle()
                            .fill(item.color)
                            .frame(width: 22, height: 22)
                            .overlay(
                                Circle()
                                    .strokeBorder(QMXTheme.surface, lineWidth: accent == item ? 2.5 : 0)
                                    .padding(2)
                            )
                            .overlay(
                                Circle()
                                    .strokeBorder(accent == item ? item.color : .clear, lineWidth: 1.5)
                            )
                    }
                    .buttonStyle(.plain)
                    .help(item.label)
                }
            }
        }
    }

    @ViewBuilder
    private var branchPickerField: some View {
        if !branches.isEmpty {
            VStack(alignment: .leading, spacing: 5) {
                Text("所属分支")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textSecondary)
                QMXSelectField(
                    selection: $parentId,
                    options: branches.map { ($0.id, $0.title) },
                    placeholder: "选择所属分支",
                    minMenuWidth: 200
                )
            }
        }
    }

    private var contentFieldTitle: String {
        switch mode {
        case .editRoot: return "脉络目标说明"
        case .editNode(let n) where n.resourceRef != nil: return "核心摘要 / 摘录"
        default: return "节点正文 / 需求内容"
        }
    }

    private var contentPlaceholder: String {
        switch mode {
        case .editRoot: return "简述此脉络的专题背景、范围与阶段目标…"
        case .editNode(let n) where n.resourceRef != nil: return "提炼这份文件/文件夹在此脉络中的核心摘要，对话召回时将优先读取…"
        default: return "填写完整需求描述、约束条件、决策结论或想法要点…"
        }
    }

    private func commitSave() {
        let cleanTitle = title.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleanTitle.isEmpty else { return }
        onSave(
            VeinNodeEditorResult(
                title: cleanTitle,
                desc: content.trimmingCharacters(in: .whitespacesAndNewlines),
                sub: sub.trimmingCharacters(in: .whitespacesAndNewlines),
                tag: tag.trimmingCharacters(in: .whitespacesAndNewlines),
                accent: accent,
                status: status,
                kind: kind,
                parentId: parentId.isEmpty ? nil : parentId,
                content: content,
                note: note
            )
        )
        dismiss()
    }
}
