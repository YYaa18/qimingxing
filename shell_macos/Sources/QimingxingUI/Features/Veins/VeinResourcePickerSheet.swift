import SwiftUI

struct VeinResourcePickerSheet: View {
    @ObservedObject var brainClient: BrainClient
    let mapId: String
    let targetBranch: VeinNode
    var onMount: ([VeinLibraryItem]) -> Void

    @Environment(\.dismiss) private var dismiss

    @State private var items: [VeinLibraryItem] = []
    @State private var selectedIDs: Set<String> = []
    @State private var activeKind: String = "all"
    @State private var searchQuery: String = ""
    @State private var isLoading = true

    private let categoryOptions: [(value: String, title: String)] = [
        ("all", "全部"),
        ("folder", "📁 文件夹"),
        ("sheet", "⊞ 智能表"),
        ("doc", "▤ 活文档"),
        ("chat", "◫ 对话"),
        ("file", "📎 附件"),
    ]

    private var filteredItems: [VeinLibraryItem] {
        let needle = searchQuery.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return items.filter { item in
            if activeKind != "all" && item.kind.rawValue != activeKind { return false }
            guard !needle.isEmpty else { return true }
            return item.title.lowercased().contains(needle)
                || item.path.lowercased().contains(needle)
                || item.sub.lowercased().contains(needle)
        }
    }

    private var selectedItems: [VeinLibraryItem] {
        items.filter { selectedIDs.contains($0.id) }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            // Header with locked target branch banner
            HStack(spacing: 10) {
                Image(systemName: "paperclip.circle.fill")
                    .font(QMXTypography.cardTitle)
                    .foregroundStyle(QMXTheme.spaceVeins)
                Text("引用工作区资源到分支")
                    .font(QMXTypography.sectionTitle)
                    .foregroundStyle(QMXTheme.textPrimary)
                Spacer()
                Button { dismiss() } label: {
                    Image(systemName: "xmark")
                        .font(QMXTypography.caption)
                }
                .buttonStyle(.qmxIcon)
            }
            .padding(.horizontal, 20)
            .padding(.top, 14)
            .padding(.bottom, 10)

            HStack(spacing: 8) {
                Text("挂载目标节点：")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textSecondary)
                HStack(spacing: 5) {
                    Image(systemName: "rhombus.fill")
                        .font(QMXTypography.monoLabel)
                    Text(targetBranch.title)
                        .font(QMXTypography.body.weight(.medium))
                }
                .foregroundStyle(targetBranch.accent.color)
                .padding(.horizontal, 9)
                .frame(height: 24)
                .background(
                    Capsule(style: .continuous)
                        .fill(targetBranch.accent.softFill)
                )
                Spacer()
                Text("已选 \(selectedIDs.count) 项")
                    .font(QMXTypography.monoLabel)
                    .foregroundStyle(QMXTheme.spaceVeins)
            }
            .padding(.horizontal, 20)
            .padding(.bottom, 12)

            Divider().opacity(0.5)

            // Search + Category pills
            VStack(alignment: .leading, spacing: 10) {
                QMXSearchField(
                    text: $searchQuery,
                    placeholder: "按名称或目录路径搜索工作区文件夹、活文档、智能表…",
                    width: 560
                )

                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        ForEach(categoryOptions, id: \.value) { opt in
                            let active = activeKind == opt.value
                            Button {
                                activeKind = opt.value
                            } label: {
                                Text(opt.title)
                                    .font(QMXTypography.caption)
                                    .foregroundStyle(active ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                                    .padding(.horizontal, 10)
                                    .frame(height: 26)
                                    .background(
                                        Capsule(style: .continuous)
                                            .fill(active ? QMXTheme.spaceVeins.opacity(0.18) : QMXTheme.surfaceMuted.opacity(0.45))
                                    )
                                    .overlay(
                                        Capsule(style: .continuous)
                                            .strokeBorder(active ? QMXTheme.spaceVeins.opacity(0.5) : QMXTheme.hairline, lineWidth: 0.75)
                                    )
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
            }
            .padding(.horizontal, 20)
            .padding(.vertical, 12)

            Divider().opacity(0.45)

            // Resource list
            if isLoading {
                Spacer()
                HStack {
                    Spacer()
                    QMXRingSpinner(size: 16, lineWidth: 2, color: QMXTheme.spaceVeins)
                    Text("正在扫描工作区资源库…")
                        .font(QMXTypography.body)
                        .foregroundStyle(QMXTheme.textSecondary)
                    Spacer()
                }
                Spacer()
            } else if filteredItems.isEmpty {
                Spacer()
                VStack(spacing: 8) {
                    Image(systemName: "tray")
                        .font(QMXTypography.sectionTitle)
                        .foregroundStyle(QMXTheme.textTertiary)
                    Text("当前分类下没有可挂载的工作区资源")
                        .font(QMXTypography.body)
                        .foregroundStyle(QMXTheme.textSecondary)
                }
                .frame(maxWidth: .infinity)
                Spacer()
            } else {
                ScrollView {
                    LazyVStack(spacing: 6) {
                        ForEach(filteredItems) { item in
                            resourceRow(item)
                        }
                    }
                    .padding(.horizontal, 20)
                    .padding(.vertical, 12)
                }
            }

            Divider().opacity(0.5)

            HStack {
                Text("文件夹将作为一等公民整体挂载，保留原有归属关系")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
                Spacer()
                Button("取消") { dismiss() }
                    .buttonStyle(.qmxSecondary)
                    .keyboardShortcut(.cancelAction)
                Button("挂载选中的 \(selectedIDs.count) 项资源") {
                    onMount(selectedItems)
                    dismiss()
                }
                .buttonStyle(.qmxProminent)
                .disabled(selectedIDs.isEmpty)
            }
            .padding(.horizontal, 20)
            .padding(.vertical, 12)
        }
        .frame(width: 600, height: 540)
        .background(QMXTheme.surface)
        .task {
            isLoading = true
            items = await brainClient.fetchVeinLibrary(mapId: mapId)
            isLoading = false
        }
    }

    private func resourceRow(_ item: VeinLibraryItem) -> some View {
        let alreadyMounted = item.mountedBranch != nil
        let isSelected = selectedIDs.contains(item.id)
        return Button {
            guard !alreadyMounted else { return }
            if isSelected {
                selectedIDs.remove(item.id)
            } else {
                selectedIDs.insert(item.id)
            }
        } label: {
            HStack(spacing: 10) {
                Image(systemName: alreadyMounted ? "checkmark.circle.fill" : (isSelected ? "checkmark.square.fill" : "square"))
                    .font(QMXTypography.body)
                    .foregroundStyle(
                        alreadyMounted
                            ? QMXTheme.textTertiary
                            : (isSelected ? QMXTheme.spaceVeins : QMXTheme.textTertiary)
                    )

                Image(systemName: item.kind.icon)
                    .font(QMXTypography.body)
                    .foregroundStyle(item.kind.accentColor)
                    .frame(width: 24, height: 24)
                    .background(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                            .fill(item.kind.accentColor.opacity(0.14))
                    )

                VStack(alignment: .leading, spacing: 2) {
                    Text(item.title)
                        .font(QMXTypography.body.weight(.medium))
                        .foregroundStyle(alreadyMounted ? QMXTheme.textTertiary : QMXTheme.textPrimary)
                        .lineLimit(1)
                    Text(item.path)
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(QMXTheme.textTertiary)
                        .lineLimit(1)
                        .truncationMode(.middle)
                }

                Spacer(minLength: 8)

                if let mounted = item.mountedBranch {
                    Text("已挂载 · \(mounted)")
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(QMXTheme.spaceToday)
                        .padding(.horizontal, 8)
                        .frame(height: 20)
                        .background(
                            Capsule(style: .continuous)
                                .fill(QMXTheme.spaceToday.opacity(0.14))
                        )
                } else {
                    Text(item.sub.isEmpty ? item.kind.label : item.sub)
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                        .lineLimit(1)
                }
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 9)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius + 1, style: .continuous)
                    .fill(
                        isSelected
                            ? QMXTheme.spaceVeins.opacity(0.12)
                            : QMXTheme.surfaceMuted.opacity(alreadyMounted ? 0.22 : 0.40)
                    )
            )
            .overlay(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius + 1, style: .continuous)
                    .strokeBorder(
                        isSelected ? QMXTheme.spaceVeins.opacity(0.55) : QMXTheme.hairline,
                        lineWidth: isSelected ? 1.1 : 0.75
                    )
            )
            .opacity(alreadyMounted ? 0.65 : 1.0)
            .contentShape(RoundedRectangle(cornerRadius: QMXTheme.controlRadius + 1, style: .continuous))
        }
        .buttonStyle(.plain)
        .disabled(alreadyMounted)
    }
}
