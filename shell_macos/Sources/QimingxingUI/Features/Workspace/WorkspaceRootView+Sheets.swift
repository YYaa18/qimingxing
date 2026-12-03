import AppKit
import SwiftUI

extension WorkspaceRootView {
    // MARK: Smart Table List

    var filteredSheetSummaries: [SheetSummary] {
        let needle = search.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !needle.isEmpty else { return store.sheetSummaries }
        return store.sheetSummaries.filter { sheet in
            sheet.title.lowercased().contains(needle)
                || sheet.path.lowercased().contains(needle)
        }
    }

    var sheetListColumn: some View {
        VStack(spacing: 0) {
            HStack(spacing: 6) {
                if isSidebarCollapsed {
                    sidebarRestoreButton
                }
                quietSearchField("搜索表格")
                Button {
                    Task { await refreshSheets() }
                } label: {
                    Image(systemName: "arrow.clockwise")
                        .font(.system(size: 11.5, weight: .regular))
                }
                .buttonStyle(.qmxIcon)
                .help("刷新智能表列表")
                .accessibilityLabel("刷新智能表列表")

                Button {
                    isListCollapsed = true
                } label: {
                    Image(systemName: "sidebar.squares.left")
                        .font(.system(size: 12.5, weight: .regular))
                }
                .buttonStyle(.qmxIcon)
                .keyboardShortcut("\\", modifiers: .command)
                .help("专注模式：收起目录列表 (⌘\\)")
                .accessibilityLabel("收起目录列表")
            }
            .padding(.leading, isSidebarCollapsed ? 76 : 10)
            .padding(.trailing, 10)
            .frame(height: QMXTheme.topbarHeight)

            Divider().opacity(0.6)

            if store.sheetLoading && store.sheetSummaries.isEmpty {
                ProgressView()
                    .controlSize(.small)
                    .padding(.top, 18)
                Spacer(minLength: 0)
            } else if filteredSheetSummaries.isEmpty {
                Text(store.sheetError.isEmpty ? "暂无智能表" : store.sheetError)
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textTertiary)
                    .multilineTextAlignment(.center)
                    .padding(24)
                Spacer(minLength: 0)
            } else {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 3) {
                        ForEach(filteredSheetSummaries) { sheet in
                            sheetRow(sheet)
                        }
                    }
                    .padding(.horizontal, 8)
                    .padding(.vertical, 8)
                }
                .scrollIndicators(.hidden)
            }
        }
        .frame(width: QMXTheme.listColumnWidth)
        .background(QMXTheme.listSurface)
    }

    func sheetRow(_ sheet: SheetSummary) -> some View {
        let selected = selectedID == sheet.path
        return Button {
            selectedID = sheet.path
            Task { await store.loadSheet(path: sheet.path) }
        } label: {
            HStack(alignment: .top, spacing: 9) {
                Image(systemName: "tablecells")
                    .font(.system(size: 13, weight: .regular))
                    .foregroundStyle(selected ? QMXTheme.accent : QMXTheme.textSecondary)
                    .frame(width: 18)
                    .padding(.top, 1)

                VStack(alignment: .leading, spacing: 4) {
                    Text(sheet.title)
                        .font(.system(size: 13.5, weight: .medium))
                        .foregroundStyle(QMXTheme.textPrimary)
                        .lineLimit(1)
                    Text(sheet.path)
                        .font(.system(size: 12))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .lineLimit(1)
                    Text("\(sheet.rowCount) 行 · \(sheet.columnCount) 列")
                        .font(.system(size: 12))
                        .foregroundStyle(QMXTheme.textTertiary)
                        .monospacedDigit()
                }

                Spacer(minLength: 0)
            }
            .padding(.horizontal, 8)
            .padding(.vertical, 7)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill(selected ? QMXTheme.surfaceRaised : .clear)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    // MARK: Smart Table Detail

    @ViewBuilder
    var sheetDetailView: some View {
        ZStack(alignment: .topLeading) {
            if let payload = store.sheetPayload {
                WorkspaceSmartTablePane(
                    payload: payload,
                    bridge: brainClient.liveSheetBridge,
                    onFetchProposals: { path in
                        await brainClient.fetchSheetProposals(path: path)
                    },
                    onApplyProposal: { proposalId in
                        await brainClient.applySheetProposal(proposalId: proposalId)
                    },
                    onRejectProposal: { proposalId in
                        await brainClient.rejectSheetProposal(proposalId: proposalId)
                    },
                    onFetchScripts: { path in
                        await brainClient.fetchSheetScripts(path: path)
                    },
                    onRunScript: { path, revision, scriptId, recipeSlug, parameters in
                        await brainClient.runSheetScript(
                            path: path,
                            baseRevision: revision,
                            scriptId: scriptId,
                            recipeSlug: recipeSlug,
                            parameters: parameters
                        )
                    },
                    onPromoteScript: { path, scriptId, recipeSlug, expectedColumns in
                        await brainClient.promoteSheetScript(
                            path: path,
                            scriptId: scriptId,
                            recipeSlug: recipeSlug,
                            expectedColumns: expectedColumns
                        )
                    },
                    onProposalApplied: {
                        guard let path = store.sheetPayload?["sheet_path"] as? String else {
                            return
                        }
                        Task { await store.loadSheet(path: path) }
                    }
                )
            } else if store.sheetLoading {
                ProgressView("正在读取智能表…")
                    .controlSize(.small)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                VStack(alignment: .leading, spacing: 10) {
                    Text("表格工作台")
                        .font(.system(size: 20, weight: .semibold))
                        .foregroundStyle(QMXTheme.textPrimary)
                    Text(store.sheetError.isEmpty
                        ? "从左侧选择一张智能表，或让 QuickEntry 把结果沉淀为表格。"
                        : store.sheetError)
                        .font(.system(size: 13))
                        .foregroundStyle(QMXTheme.textSecondary)
                }
                .padding(32)
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            }

            if isListCollapsed {
                sheetListExpandButton
                    .padding(8)
            }
        }
        .padding(.leading, detailNeedsTrafficLightClearance ? 62 : 0)
    }

    var sheetListExpandButton: some View {
        HStack(spacing: 6) {
            if isSidebarCollapsed {
                sidebarRestoreButton
            }
            Button {
                isListCollapsed = false
            } label: {
                Image(systemName: "rectangle.lefthalf.inset.filled")
                    .font(.system(size: 12.5, weight: .regular))
                    .foregroundStyle(QMXTheme.accent)
                    .frame(width: 28, height: 28)
                    .background(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                            .fill(QMXTheme.accentSoft)
                    )
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .keyboardShortcut("\\", modifiers: .command)
            .help("展开目录列表 (⌘\\)")
            .accessibilityLabel("展开目录列表")
        }
    }

    func refreshSheets() async {
        await store.loadSheetIndex()
        if selectedID == nil
            || !store.sheetSummaries.contains(where: { $0.path == selectedID }) {
            selectedID = store.sheetSummaries.first?.path
        }
        if let path = selectedID {
            await store.loadSheet(path: path)
        } else {
            store.clearSheet()
        }
    }
}
