import AppKit
import SwiftUI
import UniformTypeIdentifiers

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
                quietSearchField("搜索表格")
                Button {
                    Task { @MainActor in await createSheetDirectly() }
                } label: {
                    Image(systemName: "plus")
                        .font(.system(size: 12, weight: .medium))
                }
                .buttonStyle(.qmxIcon)
                .help("新建空白智能表")
                .accessibilityLabel("新建空白智能表")

                Button {
                    Task { await refreshSheets() }
                } label: {
                    Image(systemName: "arrow.clockwise")
                        .font(.system(size: 11.5, weight: .regular))
                }
                .buttonStyle(.qmxIcon)
                .help("刷新智能表列表")
                .accessibilityLabel("刷新智能表列表")

                QMXDropdownButton(
                    variant: .icon,
                    options: sheetFileActionOptions,
                    minMenuWidth: 196,
                    showChevron: false
                ) {
                    Image(systemName: "ellipsis")
                        .font(.system(size: 13, weight: .semibold))
                }
                .help("导入或导出智能表")
                .accessibilityLabel("导入或导出智能表")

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
            .padding(.leading, 10)
            .padding(.trailing, 10)
            .frame(height: QMXTheme.topbarHeight)

            Divider().opacity(0.6)

            if !sheetTransferMessage.isEmpty {
                HStack(spacing: 6) {
                    Image(
                        systemName: sheetTransferIsError
                            ? "exclamationmark.triangle"
                            : "checkmark.circle"
                    )
                    .font(.system(size: 11))
                    Text(sheetTransferMessage)
                        .font(.system(size: 11.5))
                        .lineLimit(2)
                    Spacer(minLength: 0)
                    Button {
                        sheetTransferMessage = ""
                    } label: {
                        Image(systemName: "xmark")
                            .font(.system(size: 9, weight: .semibold))
                    }
                    .buttonStyle(.plain)
                }
                .foregroundStyle(sheetTransferIsError ? QMXTheme.warning : QMXTheme.success)
                .padding(.horizontal, 10)
                .padding(.vertical, 6)
                .background(
                    (sheetTransferIsError ? QMXTheme.warning : QMXTheme.success)
                        .opacity(0.08)
                )
            }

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
        .fileImporter(
            isPresented: $isImportingSheet,
            allowedContentTypes: sheetImportContentTypes,
            allowsMultipleSelection: false
        ) { result in
            switch result {
            case .success(let urls):
                guard let url = urls.first else { return }
                Task { @MainActor in
                    await importSheet(url)
                }
            case .failure(let error):
                showSheetTransfer(error.localizedDescription, isError: true)
            }
        }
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
        let currentTitle = (store.sheetPayload?["title"] as? String) ?? ""
        let currentPath = (store.sheetPayload?["sheet_path"] as? String) ?? ""
        let currentRev = (store.sheetPayload?["revision"] as? String) ?? ""
        let rowCount = (store.sheetPayload?["rows"] as? [[String: Any]])?.count ?? 0
        let colCount = ((store.sheetPayload?["schema"] as? [String: Any])?["columns"] as? [[String: Any]])?.count ?? 0
        VStack(spacing: 0) {
            if filter.usesDriveBrowser || isListCollapsed || detailNeedsTrafficLightClearance {
                HStack(spacing: 8) {
                    if filter.usesDriveBrowser {
                        Button {
                            showDriveBrowser = true
                        } label: {
                            HStack(spacing: 4) {
                                Image(systemName: "chevron.left")
                                    .font(.system(size: 11, weight: .semibold))
                                Text("表格")
                            }
                        }
                        .buttonStyle(.qmxSecondary)
                        .help("返回表格列表 (⌘[)")
                    } else if isListCollapsed {
                        sheetListExpandButton
                    }

                    sheetEditableTitleControl(
                        title: currentTitle,
                        path: currentPath,
                        revision: currentRev
                    )

                    if store.sheetPayload != nil {
                        Text("\(rowCount) 行 · \(colCount) 列")
                            .font(.system(size: 11.5, design: .monospaced))
                            .foregroundStyle(QMXTheme.textTertiary)
                            .monospacedDigit()
                            .padding(.horizontal, 7)
                            .frame(height: 22)
                            .background(
                                Capsule(style: .continuous)
                                    .fill(QMXTheme.surfaceMuted.opacity(0.6))
                            )
                    }

                    Spacer(minLength: 8)

                    QMXDropdownButton(
                        variant: .icon,
                        options: sheetFileActionOptions,
                        minMenuWidth: 196,
                        showChevron: false
                    ) {
                        Image(systemName: "ellipsis")
                            .font(.system(size: 13, weight: .semibold))
                    }
                    .help("导入、导出或管理当前表格")
                }
                .qmxTopBarLeadingClearance(base: 16, enabled: detailNeedsTrafficLightClearance)
                .padding(.trailing, 16)
                .frame(height: QMXTheme.topbarHeight)
                .background(QMXTheme.surface)
                .overlay(alignment: .bottom) {
                    Rectangle().fill(QMXTheme.hairline).frame(height: 0.75)
                }
                .zIndex(2)
            }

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
                    onAskAI: { requestId, path, revision, prompt, selection, activeView, history in
                        let bridge = brainClient.liveSheetBridge
                        await brainClient.streamSheetAssist(
                            sheetPath: path,
                            baseRevision: revision,
                            prompt: prompt,
                            selection: selection,
                            activeView: activeView,
                            history: history,
                            onMeta: { facts, memories, wiki, tools in
                                bridge.sendAIMeta(
                                    requestId: requestId,
                                    factsCount: facts,
                                    memoriesCount: memories,
                                    wikiCount: wiki,
                                    toolsEnabled: tools
                                )
                            },
                            onStatus: { status, tool, label in
                                bridge.sendAIStatus(
                                    requestId: requestId,
                                    status: status,
                                    tool: tool,
                                    label: label
                                )
                            },
                            onChunk: { chunk in
                                bridge.sendAIChunk(requestId: requestId, text: chunk)
                            },
                            onDone: { text, diffStaged in
                                bridge.sendAIDone(
                                    requestId: requestId,
                                    text: text,
                                    diffStaged: diffStaged
                                )
                            },
                            onError: { message in
                                bridge.sendAIError(requestId: requestId, message: message)
                            }
                        )
                    },
                    onSaveOps: { path, revision, ops in
                        let result = await brainClient.writeSheet(
                            path: path,
                            baseRevision: revision,
                            ops: ops
                        )
                        if result.ok {
                            await store.loadSheet(path: path)
                            await store.loadSheetIndex()
                        } else if !result.revision.isEmpty {
                            await store.loadSheet(path: path)
                        }
                        return (result.ok, result.message, result.revision)
                    },
                    onAIFill: { path, revision, columnId, rowIds, limit in
                        let result = await brainClient.fillAIColumn(
                            path: path,
                            baseRevision: revision,
                            columnId: columnId,
                            rowIds: rowIds,
                            limit: limit
                        )
                        return (
                            result.ok,
                            result.message,
                            result.proposalId,
                            result.filled
                        )
                    },
                    onApproveScript: { path, scriptId, recipeSlug in
                        await brainClient.approveSheetScript(
                            path: path,
                            scriptId: scriptId,
                            recipeSlug: recipeSlug
                        )
                    },
                    onSaveScript: { path, scriptId, name, code, description, expectedColumns in
                        await brainClient.saveSheetScript(
                            path: path,
                            scriptId: scriptId,
                            name: name,
                            code: code,
                            description: description,
                            expectedColumns: expectedColumns
                        )
                    },
                    onDeleteScript: { path, scriptId, recipeSlug in
                        await brainClient.deleteSheetScript(
                            path: path,
                            scriptId: scriptId,
                            recipeSlug: recipeSlug
                        )
                    },
                    onUploadAttachment: { fileURL, path in
                        await brainClient.uploadSheetAsset(
                            fileURL: fileURL,
                            sheetPath: path
                        )
                    },
                    onDownloadAttachment: { assetId in
                        await brainClient.downloadSheetAsset(assetId: assetId)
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
        }
    }

    var sheetListExpandButton: some View {
        HStack(spacing: 6) {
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

    @ViewBuilder
    func sheetEditableTitleControl(title: String, path: String, revision: String) -> some View {
        let shownTitle = title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            ? "未命名表格"
            : title
        if isEditingSheetTitle {
            TextField("输入表格名称", text: $sheetTitleDraft)
                .textFieldStyle(.plain)
                .font(.system(size: 13.5, weight: .semibold))
                .foregroundStyle(QMXTheme.textPrimary)
                .focused($isSheetTitleFocused)
                .padding(.horizontal, 8)
                .frame(minWidth: 120, maxWidth: 280, minHeight: 26, maxHeight: 26)
                .qmxField()
                .onSubmit {
                    commitSheetTitleEdit(currentTitle: title, path: path, revision: revision)
                }
                .onExitCommand {
                    isEditingSheetTitle = false
                }
                .onChange(of: isSheetTitleFocused) { focused in
                    if !focused && isEditingSheetTitle {
                        commitSheetTitleEdit(currentTitle: title, path: path, revision: revision)
                    }
                }
        } else {
            Button {
                guard !path.isEmpty else { return }
                sheetTitleDraft = shownTitle == "未命名表格" ? "" : shownTitle
                isEditingSheetTitle = true
                DispatchQueue.main.async {
                    isSheetTitleFocused = true
                }
            } label: {
                HStack(spacing: 5) {
                    Text(shownTitle)
                        .font(.system(size: 13.5, weight: .semibold))
                        .foregroundStyle(shownTitle == "未命名表格" ? QMXTheme.textSecondary : QMXTheme.textPrimary)
                        .lineLimit(1)
                        .truncationMode(.tail)
                    Image(systemName: "pencil")
                        .font(.system(size: 10, weight: .medium))
                        .foregroundStyle(QMXTheme.textTertiary.opacity(0.65))
                }
                .padding(.horizontal, 7)
                .frame(height: 26)
                .contentShape(RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous))
            }
            .buttonStyle(.plain)
            .help(path.isEmpty ? "智能表格" : "点击重命名表格 · \(path)")
        }
    }

    func commitSheetTitleEdit(currentTitle: String, path: String, revision: String) {
        let trimmed = sheetTitleDraft.trimmingCharacters(in: .whitespacesAndNewlines)
        isEditingSheetTitle = false
        guard !path.isEmpty, !trimmed.isEmpty, trimmed != currentTitle else { return }
        store.updateSheetTitleLocally(path: path, title: trimmed)
        syncActiveTab()
        Task { @MainActor in
            let result = await brainClient.writeSheet(
                path: path,
                baseRevision: revision,
                ops: [["op": "set_title", "title": trimmed]]
            )
            if result.ok {
                await store.loadSheet(path: path)
                await store.loadSheetIndex()
                syncActiveTab()
            } else {
                await store.loadSheet(path: path)
                showSheetTransfer(result.message.isEmpty ? "重命名失败" : result.message, isError: true)
            }
        }
    }

    private var sheetFileActionOptions: [QMXDropdownOption] {
        let hasExportable = sheetListExportPath != nil
        return [
            QMXDropdownOption(
                id: "new_sheet",
                title: "新建空白表",
                icon: "tablecells",
                iconColor: QMXTheme.spaceSheets
            ) {
                Task { @MainActor in await createSheetDirectly() }
            },
            QMXDropdownOption(
                id: "import_sheet",
                title: "导入 CSV / XLSX…",
                icon: "square.and.arrow.down"
            ) {
                isImportingSheet = true
            },
            QMXDropdownOption(
                id: "export_csv",
                title: "导出为 CSV…",
                icon: "arrow.up.doc",
                isDisabled: !hasExportable,
                isDividerBefore: true
            ) {
                Task { @MainActor in await exportSheet(format: "csv") }
            },
            QMXDropdownOption(
                id: "export_xlsx",
                title: "导出为 XLSX…",
                icon: "tablecells.badge.ellipsis",
                isDisabled: !hasExportable
            ) {
                Task { @MainActor in await exportSheet(format: "xlsx") }
            },
            QMXDropdownOption(
                id: "delete_sheet",
                title: "删除当前表…",
                icon: "trash",
                isDestructive: true,
                isDisabled: !hasExportable,
                isDividerBefore: true
            ) {
                Task { @MainActor in await deleteCurrentSheet() }
            },
        ]
    }

    private var sheetListExportPath: String? {
        if let selectedID,
           store.sheetSummaries.contains(where: { $0.path == selectedID }) {
            return selectedID
        }
        return store.sheetSummaries.first?.path
    }

    private var sheetImportContentTypes: [UTType] {
        var types: [UTType] = [.commaSeparatedText, .plainText]
        for ext in ["xlsx", "xlsm"] {
            if let type = UTType(filenameExtension: ext), !types.contains(type) {
                types.append(type)
            }
        }
        return types
    }

    @MainActor
    func createSheetDirectly(title rawTitle: String = "未命名表格") async {
        let cleanTitle = rawTitle.trimmingCharacters(in: .whitespacesAndNewlines)
        let title = cleanTitle.isEmpty ? "未命名表格" : cleanTitle
        let result = await brainClient.createSheet(title: title)
        guard result.ok else {
            showSheetTransfer(result.message, isError: true)
            return
        }
        await store.loadSheetIndex()
        selectedID = result.path
        await store.loadSheet(path: result.path)
        showSheetTransfer("已创建「\(title)」", isError: false)
    }

    @MainActor
    private func deleteCurrentSheet() async {
        guard let path = sheetListExportPath else {
            showSheetTransfer("先选择一张智能表再删除", isError: true)
            return
        }
        let title =
            store.sheetSummaries.first(where: { $0.path == path })?.title ?? path
        let alert = NSAlert()
        alert.messageText = "删除智能表「\(title)」？"
        alert.informativeText = "文件会移入 sheets/.trash，仍可在磁盘上手动恢复。"
        alert.addButton(withTitle: "删除")
        alert.addButton(withTitle: "取消")
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        let result = await brainClient.deleteSheet(path: path)
        guard result.ok else {
            showSheetTransfer(result.message, isError: true)
            return
        }
        await store.loadSheetIndex()
        if selectedID == path {
            selectedID = store.sheetSummaries.first?.path
        }
        if (store.sheetPayload?["sheet_path"] as? String) == path {
            store.clearSheet()
        }
        if let next = selectedID {
            await store.loadSheet(path: next)
        }
        showSheetTransfer("已删除「\(title)」", isError: false)
    }

    @MainActor
    private func importSheet(_ url: URL) async {
        showSheetTransfer("正在导入 \(url.lastPathComponent)…", isError: false)
        let result = await brainClient.importSheet(fileURL: url)
        guard result.ok else {
            showSheetTransfer(result.message, isError: true)
            return
        }
        await store.loadSheetIndex()
        if !result.path.isEmpty {
            selectedID = result.path
            await store.loadSheet(path: result.path)
        }
        showSheetTransfer("已导入「\(result.title)」", isError: false)
    }

    @MainActor
    private func exportSheet(format: String) async {
        guard let path = sheetListExportPath else {
            showSheetTransfer("先选择一张智能表再导出", isError: true)
            return
        }
        let result = await brainClient.exportSheet(path: path, format: format)
        guard result.ok else {
            showSheetTransfer(result.message, isError: true)
            return
        }
        let panel = NSSavePanel()
        panel.title = "导出智能表"
        panel.canCreateDirectories = true
        panel.nameFieldStringValue = result.filename
        if format == "xlsx", let type = UTType(filenameExtension: "xlsx") {
            panel.allowedContentTypes = [type]
        } else {
            panel.allowedContentTypes = [.commaSeparatedText]
        }
        guard panel.runModal() == .OK, let destination = panel.url else { return }
        do {
            try result.data.write(to: destination, options: .atomic)
            showSheetTransfer("已导出 \(destination.lastPathComponent)", isError: false)
        } catch {
            showSheetTransfer("写入导出文件失败：\(error.localizedDescription)", isError: true)
        }
    }

    @MainActor
    private func showSheetTransfer(_ message: String, isError: Bool) {
        sheetTransferMessage = message
        sheetTransferIsError = isError
        guard !message.isEmpty else { return }
        let expected = message
        DispatchQueue.main.asyncAfter(deadline: .now() + 5) {
            if sheetTransferMessage == expected {
                sheetTransferMessage = ""
            }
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
