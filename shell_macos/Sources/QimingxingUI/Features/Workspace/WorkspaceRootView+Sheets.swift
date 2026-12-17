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
        let workbookSheets = store.sheetPayload?["sheets"] as? [[String: Any]] ?? []
        let activeSheetID = store.sheetPayload?["active_sheet"] as? String
        let activeWorkbookSheet = workbookSheets.first(where: { $0["sheet_id"] as? String == activeSheetID })
            ?? workbookSheets.first
        let isWorkbook = (store.sheetPayload?["kind"] as? String) == "workbook"
            || currentPath.hasSuffix(".qsheet.json")
        let rowCount = isWorkbook
            ? (activeWorkbookSheet?["row_count"] as? Int ?? 0)
            : ((store.sheetPayload?["rows"] as? [[String: Any]])?.count ?? 0)
        let colCount = isWorkbook
            ? (activeWorkbookSheet?["col_count"] as? Int ?? 0)
            : (((store.sheetPayload?["schema"] as? [String: Any])?["columns"] as? [[String: Any]])?.count ?? 0)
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

                        SheetHeaderToolbar(bridge: brainClient.liveSheetBridge)
                    } else {
                        Spacer(minLength: 8)
                    }

                    Button {
                        if store.sheetPayload != nil {
                            if isSheetAIDrawerOpen {
                                isSheetAIDrawerOpen = false
                            }
                            brainClient.liveSheetBridge.toggleAIPanel()
                        } else {
                            withAnimation(.easeOut(duration: 0.18)) {
                                isSheetAIDrawerOpen.toggle()
                                if isSheetAIDrawerOpen {
                                    sheetPreviewDocPath = nil
                                }
                            }
                        }
                    } label: {
                        HStack(spacing: 5) {
                            Image(systemName: "sparkles")
                                .font(.system(size: 11.5, weight: .medium))
                            Text("AI 协同")
                                .font(.system(size: 12, weight: .medium))
                        }
                        .foregroundStyle(isSheetAIDrawerOpen ? QMXTheme.spaceSheets : QMXTheme.textPrimary)
                        .padding(.horizontal, 10)
                        .frame(height: 26)
                        .background(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                .fill(isSheetAIDrawerOpen ? QMXTheme.spaceSheets.opacity(0.15) : QMXTheme.surfaceMuted.opacity(0.55))
                        )
                        .overlay(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                .strokeBorder(isSheetAIDrawerOpen ? QMXTheme.spaceSheets.opacity(0.48) : QMXTheme.hairline, lineWidth: 0.75)
                        )
                    }
                    .buttonStyle(.plain)
                    .keyboardShortcut("j", modifiers: .command)
                    .help("打开 / 收起智能表 AI 协同栏 (⌘J)")
                    .accessibilityIdentifier("qmx.sheetAI.toggle")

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
                GeometryReader { proxy in
                    let maxDrawerWidth = min(640.0, max(320.0, Double(proxy.size.width) * 0.62))
                    let effectiveDrawerWidth = CGFloat(
                        QMXChatComposerMetrics.clampedDrawerWidth(
                            CGFloat(sheetAIDrawerWidth),
                            minWidth: 320,
                            maxWidth: CGFloat(maxDrawerWidth)
                        )
                    )
                    HStack(spacing: 0) {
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
                        onAskAI: { requestId, path, revision, prompt, selection, dataScope, activeView, history in
                            let bridge = brainClient.liveSheetBridge
                            await brainClient.streamSheetAssist(
                                sheetPath: path,
                                baseRevision: revision,
                                prompt: prompt,
                                selection: selection,
                                dataScope: dataScope,
                                requestId: requestId,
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
                                onDone: { text, diffStaged, presentation, doneRevision in
                                    bridge.sendAIDone(
                                        requestId: requestId,
                                        text: text,
                                        diffStaged: diffStaged,
                                        presentation: presentation,
                                        revision: doneRevision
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
                            Task {
                                await store.loadSheet(path: path)
                                await store.loadSheetIndex()
                                await refreshSheetDrawerProposals(path: path)
                            }
                        },
                        onSaveTable: { path, revision, table in
                            let result = await brainClient.writeSheet(
                                path: path,
                                baseRevision: revision,
                                table: table
                            )
                            if result.ok {
                                store.applySavedSheetPayload(
                                    path: path,
                                    table: table,
                                    revision: result.revision
                                )
                                await store.loadSheetIndex()
                            } else if !result.revision.isEmpty {
                                await store.loadSheet(path: path)
                            }
                            return (result.ok, result.message, result.revision)
                        },
                        onOpenAIDrawer: { prefill, toggle in
                            withAnimation(.easeOut(duration: 0.18)) {
                                if toggle && prefill == nil {
                                    isSheetAIDrawerOpen.toggle()
                                } else {
                                    isSheetAIDrawerOpen = true
                                }
                                if isSheetAIDrawerOpen {
                                    sheetPreviewDocPath = nil
                                }
                            }
                            if let prefill, !prefill.isEmpty {
                                sheetAIChatText = prefill
                            }
                            if isSheetAIDrawerOpen && !currentPath.isEmpty {
                                Task { await refreshSheetDrawerProposals(path: currentPath) }
                            }
                        },
                        onOpenDoc: { docPath, _ in
                            withAnimation(.easeOut(duration: 0.18)) {
                                isSheetAIDrawerOpen = false
                                sheetPreviewDocPath = docPath
                            }
                        },
                        onConvertMode: { direction, sourcePath, sheet, range in
                            Task { @MainActor in
                                await convertCurrentSheetMode(
                                    direction: direction,
                                    sourcePath: sourcePath,
                                    sheet: sheet,
                                    range: range
                                )
                            }
                        },
                        onRunRowTask: { sheetPath, rowId in
                            Task { @MainActor in
                                await runSheetRowTaskFromWeb(sheetPath: sheetPath, rowId: rowId)
                            }
                        },
                        onCancelRowTask: { sheetPath, rowId in
                            Task { @MainActor in
                                await cancelSheetRowTaskFromWeb(sheetPath: sheetPath, rowId: rowId)
                            }
                        }
                    )
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .task(id: currentPath) {
                        guard isAutonomousTaskSheetPayload(payload) else { return }
                        while !Task.isCancelled {
                            try? await Task.sleep(nanoseconds: 5_000_000_000)
                            guard !Task.isCancelled,
                                  store.sheetPayload?["sheet_path"] as? String == currentPath,
                                  !brainClient.liveSheetBridge.toolbarState.dirty else { continue }
                            _ = await syncSheetInPlace(path: currentPath)
                        }
                    }

                        if let previewPath = sheetPreviewDocPath {
                            SheetDocPreviewDrawer(
                                docPath: previewPath,
                                brainClient: brainClient,
                                onOpenInDocs: { targetPath in
                                    sheetPreviewDocPath = nil
                                    openLinkedWikiTarget(targetPath)
                                },
                                onClose: {
                                    withAnimation(.easeOut(duration: 0.18)) {
                                        sheetPreviewDocPath = nil
                                    }
                                }
                            )
                            .frame(width: min(440, max(320, proxy.size.width * 0.42)))
                            .transition(.move(edge: .trailing).combined(with: .opacity))
                        } else if isSheetAIDrawerOpen {
                            QMXDrawerResizeHandle(
                                width: $sheetAIDrawerWidth,
                                defaultWidth: 380,
                                minWidth: 320,
                                maxWidth: maxDrawerWidth
                            )
                            sheetAIChatDrawer(
                                sheetTitle: currentTitle,
                                sheetPath: currentPath,
                                sheetRevision: currentRev,
                                isEmptyTable: rowCount == 0
                            )
                            .frame(width: effectiveDrawerWidth)
                            .transition(.move(edge: .trailing).combined(with: .opacity))
                        }
                    }
                }
                .onChange(of: currentPath) { nextPath in
                    if sheetAIDrawerBoundPath != nextPath {
                        sheetAIDrawerBoundPath = nextPath
                        sheetPreviewDocPath = nil
                        sheetTaskPollTask?.cancel()
                        sheetTaskPollTask = nil
                        sheetAITurnIDs.removeAll()
                        sheetAIPendingProposals.removeAll()
                        sheetAIContextRefs.removeAll()
                        sheetAISelectedSkillIDs = []
                        if isSheetAIDrawerOpen && !nextPath.isEmpty {
                            Task { await refreshSheetDrawerProposals(path: nextPath) }
                        }
                    }
                }
                .onDisappear {
                    sheetTaskPollTask?.cancel()
                    sheetTaskPollTask = nil
                }
                .onChange(of: brainClient.isGenerating) { generating in
                    if !generating, let pending = sheetAIPendingRefreshTurnID {
                        sheetAIPendingRefreshTurnID = nil
                        if sheetAITurnIDs.contains(pending), !currentPath.isEmpty {
                            Task {
                                await store.loadSheet(path: currentPath)
                                await store.loadSheetIndex()
                                await refreshSheetDrawerProposals(path: currentPath)
                            }
                        }
                    }
                }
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

    // MARK: Unified Native Smart Table AI Co-Builder Drawer

    private var sheetDrawerMessages: [ChatEntry] {
        let turnSet = Set(sheetAITurnIDs)
        guard !turnSet.isEmpty else { return [] }
        return brainClient.messages.filter { turnSet.contains($0.turnId) }
    }

    private func sheetAIChatDrawer(
        sheetTitle: String,
        sheetPath: String,
        sheetRevision: String,
        isEmptyTable: Bool
    ) -> some View {
        VStack(spacing: 0) {
            // Drawer Header
            HStack(spacing: 8) {
                Image(systemName: "sparkles")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.spaceSheets)
                Text("AI 协同")
                    .font(QMXTypography.cardTitle)
                    .foregroundStyle(QMXTheme.textPrimary)
                Text(sheetTitle)
                    .font(QMXTypography.monoLabel)
                    .foregroundStyle(QMXTheme.textTertiary)
                    .lineLimit(1)
                Spacer(minLength: 4)
                if !sheetAITurnIDs.isEmpty {
                    Button("清空") {
                        sheetAITurnIDs.removeAll()
                    }
                    .buttonStyle(.qmxSecondary)
                }
                Button {
                    withAnimation(.easeOut(duration: 0.18)) {
                        isSheetAIDrawerOpen = false
                    }
                } label: {
                    Image(systemName: "xmark")
                        .font(QMXTypography.caption)
                }
                .buttonStyle(.qmxIcon)
                .help("收起 AI 协同栏 (⌘J)")
            }
            .padding(.horizontal, 14)
            .frame(height: 44)

            Divider().opacity(0.45)

            // Message Stream (Unified QMXUserMessageBubble + StreamingAnswerContentView)
            ScrollViewReader { proxy in
                ScrollView {
                    VStack(alignment: .leading, spacing: 14) {
                        if sheetDrawerMessages.isEmpty {
                            sheetAIDrawerQuickPrompts(
                                sheetPath: sheetPath,
                                sheetRevision: sheetRevision,
                                isEmptyTable: isEmptyTable
                            )
                        } else {
                            ForEach(sheetDrawerMessages) { msg in
                                let isStreaming = !msg.isUser
                                    && brainClient.isGenerating
                                    && msg.turnId == brainClient.currentTurnId
                                QMXStandardChatMessageRow(
                                    entry: msg,
                                    isStreaming: isStreaming,
                                    modeIcon: "tablecells",
                                    modeLabel: "我",
                                    accentColor: QMXTheme.spaceSheets,
                                    busyStatusText: brainClient.toolStatusText.isEmpty
                                        ? "启明星正在读取表格并生成修改提案…"
                                        : brainClient.toolStatusText
                                )
                                .id(msg.id)
                            }
                        }
                    }
                    .padding(14)
                }
                .onChange(of: sheetDrawerMessages.last?.text) { _ in
                    if let last = sheetDrawerMessages.last {
                        proxy.scrollTo(last.id, anchor: .bottom)
                    }
                }
            }

            // Native Pending Proposals Action Strip (1-click apply/reject right inside drawer)
            if !sheetAIPendingProposals.isEmpty {
                Divider().opacity(0.45)
                sheetDrawerProposalsBanner(sheetPath: sheetPath)
            }

            Divider().opacity(0.45)

            // Standard Global QMXChatComposer
            QMXChatComposer(
                brainClient: brainClient,
                text: $sheetAIChatText,
                attachments: $sheetAIAttachments,
                contextRefs: $sheetAIContextRefs,
                selectedSkillIDs: $sheetAISelectedSkillIDs,
                placeholder: "描述想对表格做的修改；@ 引用资料，/ 使用技能…",
                isBusy: brainClient.isGenerating,
                busyStatusText: brainClient.toolStatusText.isEmpty
                    ? "启明星正在处理智能表请求…"
                    : brainClient.toolStatusText,
                accessibilityIDPrefix: "qmx.sheetAI",
                onSubmit: {
                    submitSheetAIChat(sheetPath: sheetPath, sheetRevision: sheetRevision)
                },
                onCancel: {
                    brainClient.cancelActiveTurn(reason: "user_cancelled")
                }
            )
            .padding(12)
        }
        .background(QMXTheme.surface)
    }

    private func sheetAIDrawerQuickPrompts(
        sheetPath: String,
        sheetRevision: String,
        isEmptyTable: Bool
    ) -> some View {
        let prompts: [String] = isEmptyTable
            ? [
                "帮我为这张表格设计合理的字段列并生成 5 条示例数据",
                "创建一个项目进度跟踪表结构（含负责人、优先级、状态、截止日期）",
                "设计一份团队差旅报销台账模板并填入 4 条样例",
            ]
            : [
                "总结当前表格的核心数据指标与异常项",
                "新增「状态」和「优先级」两列并为现有行补全分类",
                "按类别汇总统计数值并给出优化建议",
            ]

        return VStack(alignment: .leading, spacing: 10) {
            Text("基于当前表格直接对话：支持设计字段结构、批量填充、生成变更提案与引用脉络/文档资料。")
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.textSecondary)

            ForEach(prompts, id: \.self) { prompt in
                Button {
                    sheetAIChatText = prompt
                    submitSheetAIChat(sheetPath: sheetPath, sheetRevision: sheetRevision)
                } label: {
                    HStack(spacing: 8) {
                        Image(systemName: "arrow.up.right.circle")
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.spaceSheets)
                        Text(prompt)
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textPrimary)
                            .multilineTextAlignment(.leading)
                        Spacer(minLength: 4)
                    }
                    .padding(.horizontal, 10)
                    .padding(.vertical, 8)
                    .background(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius + 1, style: .continuous)
                            .fill(QMXTheme.surfaceMuted.opacity(0.45))
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius + 1, style: .continuous)
                            .strokeBorder(QMXTheme.hairline, lineWidth: 0.75)
                    )
                }
                .buttonStyle(.plain)
            }
        }
    }

    private func sheetDrawerProposalsBanner(sheetPath: String) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 6) {
                Image(systemName: "wand.and.stars")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.spaceSheets)
                Text("待审核修改提案 (\(sheetAIPendingProposals.count))")
                    .font(QMXTypography.caption)
                    .fontWeight(.semibold)
                    .foregroundStyle(QMXTheme.textPrimary)
                Spacer()
            }
            ForEach(Array(sheetAIPendingProposals.prefix(3).enumerated()), id: \.offset) { _, proposal in
                let proposalId = (proposal["proposal_id"] as? String) ?? ""
                let summary = ((proposal["summary"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines)).flatMap { $0.isEmpty ? nil : $0 }
                    ?? "表格结构与数据变更提案"
                HStack(spacing: 8) {
                    Text(summary)
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textSecondary)
                        .lineLimit(2)
                    Spacer(minLength: 4)
                    Button("拒绝") {
                        guard !proposalId.isEmpty else { return }
                        Task {
                            _ = await brainClient.rejectSheetProposal(proposalId: proposalId)
                            await refreshSheetDrawerProposals(path: sheetPath)
                        }
                    }
                    .buttonStyle(.qmxSecondary)
                    Button("应用") {
                        guard !proposalId.isEmpty else { return }
                        Task {
                            let res = await brainClient.applySheetProposal(proposalId: proposalId)
                            if res.0 {
                                await store.loadSheet(path: sheetPath)
                                await store.loadSheetIndex()
                                showSheetTransfer("已应用 AI 表格提案", isError: false)
                            } else {
                                showSheetTransfer(res.1, isError: true)
                            }
                            await refreshSheetDrawerProposals(path: sheetPath)
                        }
                    }
                    .buttonStyle(.qmxProminent)
                }
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 10)
        .background(QMXTheme.spaceSheets.opacity(0.07))
    }

    private func submitSheetAIChat(sheetPath: String, sheetRevision: String) {
        let trimmed = sheetAIChatText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty || !sheetAIAttachments.isEmpty || !sheetAISelectedSkillIDs.isEmpty else { return }

        var refsPayload = sheetAIContextRefs.map(\.payload)
        let hasSheetRef = sheetAIContextRefs.contains {
            ($0.kind == "live_sheet" || $0.kind == "sheet") && $0.ref == sheetPath
        }
        if !hasSheetRef && !sheetPath.isEmpty {
            var sheetRef: [String: Any] = [
                "kind": "live_sheet",
                "ref": sheetPath,
                "mode": "explicit",
            ]
            if !sheetRevision.isEmpty {
                sheetRef["revision"] = sheetRevision
            }
            refsPayload.insert(sheetRef, at: 0)
        }

        let stagedAttachments = sheetAIAttachments
        let stagedSkills = sheetAISelectedSkillIDs
        sheetAIChatText = ""
        sheetAIAttachments.removeAll()
        sheetAISelectedSkillIDs = []

        let sheetThreadId = ConversationThreadID.surfaceThreadID(
            surface: "sheet",
            scopeID: sheetPath.isEmpty ? "default" : sheetPath
        )
        if let turnId = brainClient.sendText(
            trimmed,
            attachments: stagedAttachments,
            contextRefs: refsPayload,
            skillIDs: stagedSkills,
            threadId: sheetThreadId
        ) {
            sheetAITurnIDs.append(turnId)
            sheetAIPendingRefreshTurnID = turnId
        }
    }

    @MainActor
    private func refreshSheetDrawerProposals(path: String) async {
        guard !path.isEmpty else {
            sheetAIPendingProposals = []
            return
        }
        let all = await brainClient.fetchSheetProposals(path: path)
        brainClient.liveSheetBridge.sendProposals(all)
        sheetAIPendingProposals = all.filter {
            (($0["status"] as? String) ?? "pending") == "pending"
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
                id: "new_autonomous_task_sheet",
                title: "新建 AI 自主任务表",
                icon: "sparkles",
                iconColor: QMXTheme.accent
            ) {
                Task { @MainActor in await createAutonomousTaskSheetDirectly() }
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
                id: "convert_mode",
                title: (sheetListExportPath?.hasSuffix(".qsheet.json") == true)
                    ? "提取为结构化智能表"
                    : "转为自由电子表格",
                icon: "arrow.left.arrow.right",
                isDisabled: !hasExportable,
                isDividerBefore: true
            ) {
                guard let src = sheetListExportPath else { return }
                let dir = src.hasSuffix(".qsheet.json") ? "workbook_to_record" : "record_to_workbook"
                Task { @MainActor in
                    await convertCurrentSheetMode(direction: dir, sourcePath: src)
                }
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
        if let current = store.sheetPayload?["sheet_path"] as? String,
           !current.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return current
        }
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
        showDriveBrowser = false
        await store.loadSheet(path: result.path)
        syncActiveTab()
        showSheetTransfer("已创建「\(title)」", isError: false)
    }

    @MainActor
    func createAutonomousTaskSheetDirectly(title rawTitle: String = "AI 自主任务总控表") async {
        let result = await brainClient.createAutonomousTaskSheet(title: rawTitle)
        guard result.ok, !result.path.isEmpty else {
            showSheetTransfer(result.message.isEmpty ? "创建自主任务表失败" : result.message, isError: true)
            return
        }
        await store.loadSheetIndex()
        selectedID = result.path
        showDriveBrowser = false
        await store.loadSheet(path: result.path)
        syncActiveTab()
        showSheetTransfer("已创建自主任务表「\(result.title)」", isError: false)
    }

    private func isAutonomousTaskSheetPayload(_ payload: [String: Any]) -> Bool {
        if let meta = payload["metadata"] as? [String: Any],
           (meta["preset"] as? String) == "autonomous_tasks" {
            return true
        }
        let columns = (payload["schema"] as? [String: Any])?["columns"] as? [[String: Any]] ?? []
        let hasPrompt = columns.contains { column in
            (column["column_id"] as? String) == "prompt" || (column["name"] as? String) == "执行指令"
        }
        let hasStatus = columns.contains { column in
            (column["column_id"] as? String) == "status" || (column["name"] as? String) == "状态"
        }
        return hasPrompt && hasStatus
    }

    @MainActor
    @discardableResult
    func syncSheetInPlace(path: String) async -> [String: Any]? {
        guard let fresh = await brainClient.fetchSheetPayload(path: path) else { return nil }
        guard (store.sheetPayload?["sheet_path"] as? String) == path else { return nil }
        let currentRev = (store.sheetPayload?["revision"] as? String) ?? ""
        let freshRev = (fresh["revision"] as? String) ?? ""
        if !freshRev.isEmpty, freshRev != currentRev,
           let rows = fresh["rows"] as? [[String: Any]] {
            brainClient.liveSheetBridge.syncRows(
                sheetPath: path,
                revision: freshRev,
                rows: rows
            )
            store.applySavedSheetPayload(path: path, table: fresh, revision: freshRev)
        }
        return fresh
    }

    @MainActor
    func runSheetRowTaskFromWeb(sheetPath: String, rowId: String) async {
        let result = await brainClient.runSheetRowTask(sheetPath: sheetPath, rowId: rowId)
        brainClient.liveSheetBridge.sendRowTaskResult(
            action: "run",
            rowId: rowId,
            ok: result.ok,
            message: result.message,
            bgTaskId: result.bgTaskId
        )
        showSheetTransfer(result.message, isError: !result.ok)
        _ = await syncSheetInPlace(path: sheetPath)
        guard result.ok else { return }
        sheetTaskPollTask?.cancel()
        let bgTaskId = result.bgTaskId
        sheetTaskPollTask = Task { @MainActor in
            // Follow the authoritative background task with a single cancellable
            // incremental sync loop so editing, selection, and scroll stay intact.
            for _ in 0..<1_800 {
                try? await Task.sleep(nanoseconds: 1_500_000_000)
                if Task.isCancelled { break }
                guard (store.sheetPayload?["sheet_path"] as? String) == sheetPath else { break }
                if brainClient.liveSheetBridge.toolbarState.dirty { continue }
                let fresh = await syncSheetInPlace(path: sheetPath)
                let rows = (fresh?["rows"] as? [[String: Any]])
                    ?? (store.sheetPayload?["rows"] as? [[String: Any]])
                    ?? []
                let hasAnyActiveRow = rows.contains { row in
                    let st = (row["status"] as? String) ?? ""
                    return st == "排队中" || st == "执行中"
                }
                if !hasAnyActiveRow {
                    if let task = brainClient.backgroundTasks.first(where: { $0.taskId == bgTaskId }),
                       task.isActive {
                        continue
                    }
                    break
                }
            }
        }
    }

    @MainActor
    func cancelSheetRowTaskFromWeb(sheetPath: String, rowId: String) async {
        let result = await brainClient.cancelSheetRowTask(sheetPath: sheetPath, rowId: rowId)
        brainClient.liveSheetBridge.sendRowTaskResult(
            action: "cancel",
            rowId: rowId,
            ok: result.ok,
            message: result.message
        )
        showSheetTransfer(result.message, isError: !result.ok)
        let fresh = await syncSheetInPlace(path: sheetPath)
        let rows = (fresh?["rows"] as? [[String: Any]]) ?? []
        let stillActive = rows.contains { row in
            let st = (row["status"] as? String) ?? ""
            return st == "排队中" || st == "执行中"
        }
        if !stillActive {
            sheetTaskPollTask?.cancel()
            sheetTaskPollTask = nil
        }
    }

    @MainActor
    func convertCurrentSheetMode(
        direction: String,
        sourcePath: String,
        sheet: String = "",
        range: String = ""
    ) async {
        var effectiveRange = range
        var effectiveGridHeaderRow: Int? = nil
        var excludeSummaryRows = true

        if direction == "workbook_to_record" && range.isEmpty {
            var currentPreview = await brainClient.previewWorkbookToRecord(
                sourcePath: sourcePath,
                sheet: sheet
            )
            if currentPreview.ok && !currentPreview.warnings.isEmpty {
                while true {
                    let decision = confirmWorkbookExtractPreview(
                        currentPreview,
                        excludeSummaryDefault: excludeSummaryRows
                    )
                    switch decision {
                    case .cancel:
                        return
                    case .refresh(let nextRange, let nextGridHeader, let nextExclude):
                        excludeSummaryRows = nextExclude
                        let refreshed = await brainClient.previewWorkbookToRecord(
                            sourcePath: sourcePath,
                            sheet: sheet,
                            range: nextRange,
                            gridHeaderRow: nextGridHeader,
                            excludeSummaryRows: nextExclude
                        )
                        if refreshed.ok {
                            currentPreview = refreshed
                            effectiveRange = refreshed.detectedRange
                            effectiveGridHeaderRow = refreshed.gridHeaderRow
                            continue
                        } else {
                            showSheetTransfer(
                                refreshed.message.isEmpty ? "预览刷新失败" : refreshed.message,
                                isError: true
                            )
                            return
                        }
                    case .confirm(let nextRange, let nextGridHeader, let nextExclude, let rangeChanged):
                        excludeSummaryRows = nextExclude
                        if rangeChanged {
                            // Re-preview after range edits so header detection and preview stay 100% aligned.
                            let refreshed = await brainClient.previewWorkbookToRecord(
                                sourcePath: sourcePath,
                                sheet: sheet,
                                range: nextRange,
                                gridHeaderRow: nextGridHeader,
                                excludeSummaryRows: nextExclude
                            )
                            if !refreshed.ok {
                                showSheetTransfer(
                                    refreshed.message.isEmpty ? "提取范围无效" : refreshed.message,
                                    isError: true
                                )
                                return
                            }
                            let previewChanged =
                                refreshed.gridHeaderRow != currentPreview.gridHeaderRow
                                || refreshed.rowCount != currentPreview.rowCount
                                || refreshed.columns.map(\.name) != currentPreview.columns.map(\.name)
                                || (nextGridHeader != nil && refreshed.gridHeaderRow != nextGridHeader)
                            if previewChanged {
                                currentPreview = refreshed
                                effectiveRange = refreshed.detectedRange
                                effectiveGridHeaderRow = refreshed.gridHeaderRow
                                continue
                            }
                            effectiveRange = refreshed.detectedRange
                            effectiveGridHeaderRow = refreshed.gridHeaderRow
                        } else {
                            effectiveRange = nextRange
                            effectiveGridHeaderRow = nextGridHeader
                        }
                        break
                    }
                    break
                }
            }
        }

        showSheetTransfer(
            direction == "workbook_to_record" ? "正在提取为结构化智能表…" : "正在转为自由电子表格…",
            isError: false
        )
        let result = await brainClient.convertSheetMode(
            direction: direction,
            sourcePath: sourcePath,
            sheet: sheet,
            range: effectiveRange,
            gridHeaderRow: effectiveGridHeaderRow,
            excludeSummaryRows: excludeSummaryRows
        )
        guard result.ok, !result.path.isEmpty else {
            showSheetTransfer(result.message.isEmpty ? "转换失败" : result.message, isError: true)
            return
        }
        await store.loadSheetIndex()
        selectedID = result.path
        showDriveBrowser = false
        await store.loadSheet(path: result.path)
        syncActiveTab()
        showSheetTransfer("已生成「\(result.title.isEmpty ? result.path : result.title)」", isError: false)
    }

    private enum WorkbookExtractDecision {
        case confirm(range: String, gridHeaderRow: Int?, excludeSummaryRows: Bool, rangeChanged: Bool)
        case refresh(range: String, gridHeaderRow: Int?, excludeSummaryRows: Bool)
        case cancel
    }

    private static func localizedColumnType(_ rawType: String) -> String {
        switch rawType.lowercased() {
        case "text", "long_text": return "文本"
        case "number": return "数字"
        case "currency": return "货币"
        case "date": return "日期"
        case "checkbox": return "复选框"
        case "wikilink": return "文档链接"
        case "select": return "单选"
        case "multi_select": return "多选"
        default: return rawType
        }
    }

    @MainActor
    private func confirmWorkbookExtractPreview(
        _ preview: SheetConvertPreview,
        excludeSummaryDefault: Bool = true
    ) -> WorkbookExtractDecision {
        let alert = NSAlert()
        alert.messageText = "确认提取为结构化智能表"
        let colSummary = preview.columns
            .prefix(6)
            .map { "\($0.name)（\(Self.localizedColumnType($0.type))）" }
            .joined(separator: "、")
        var lines = [
            "检测到 \(preview.rowCount) 条明细（表头为工作表第 \(preview.gridHeaderRow) 行），字段：\(colSummary.isEmpty ? "自动识别" : colSummary)。",
            "原自由报表文件会保留，本次操作将新建一张结构化智能表。"
        ]
        if !preview.warnings.isEmpty {
            lines.append("")
            lines.append(contentsOf: preview.warnings.map { "• \($0)" })
        }
        alert.informativeText = lines.joined(separator: "\n")

        let accessory = NSStackView()
        accessory.orientation = .vertical
        accessory.alignment = .leading
        accessory.spacing = 8
        accessory.frame = NSRect(x: 0, y: 0, width: 356, height: 84)

        let rangeRow = NSStackView()
        rangeRow.orientation = .horizontal
        rangeRow.spacing = 8
        let rangeLabel = NSTextField(labelWithString: "提取范围：")
        let rangeField = NSTextField(string: preview.detectedRange)
        rangeField.placeholderString = "例如 A2:B5（留空则自动）"
        rangeField.frame = NSRect(x: 0, y: 0, width: 224, height: 22)
        rangeRow.addArrangedSubview(rangeLabel)
        rangeRow.addArrangedSubview(rangeField)

        let headerRow = NSStackView()
        headerRow.orientation = .horizontal
        headerRow.spacing = 8
        let headerLabel = NSTextField(labelWithString: "表头所在行：")
        let headerField = NSTextField(string: String(preview.gridHeaderRow))
        headerField.placeholderString = "工作表行号（如 2，留空自动识别）"
        headerField.frame = NSRect(x: 0, y: 0, width: 224, height: 22)
        headerRow.addArrangedSubview(headerLabel)
        headerRow.addArrangedSubview(headerField)

        let excludeToggle = NSButton(
            checkboxWithTitle: "自动排除检测到的汇总/合计行",
            target: nil,
            action: nil
        )
        excludeToggle.state = excludeSummaryDefault ? .on : .off

        accessory.addArrangedSubview(rangeRow)
        accessory.addArrangedSubview(headerRow)
        accessory.addArrangedSubview(excludeToggle)
        alert.accessoryView = accessory
        alert.addButton(withTitle: "确认提取")
        alert.addButton(withTitle: "取消")
        alert.addButton(withTitle: "刷新预览")

        let response = alert.runModal()
        guard response == .alertFirstButtonReturn || response == .alertThirdButtonReturn else {
            return .cancel
        }

        let editedRange = rangeField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        let rangeChanged = !editedRange.isEmpty && editedRange.caseInsensitiveCompare(preview.detectedRange) != .orderedSame
        let effectiveRange = editedRange.isEmpty ? "" : editedRange
        let editedHeaderText = headerField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        let parsedGridHeader = editedHeaderText.isEmpty ? nil : Int(editedHeaderText)
        let exclude = excludeToggle.state == .on

        if response == .alertThirdButtonReturn {
            return .refresh(
                range: effectiveRange,
                gridHeaderRow: parsedGridHeader,
                excludeSummaryRows: exclude
            )
        }
        return .confirm(
            range: effectiveRange,
            gridHeaderRow: parsedGridHeader,
            excludeSummaryRows: exclude,
            rangeChanged: rangeChanged
        )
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
        openTabs.removeAll { $0.selectionID == path }
        if (store.sheetPayload?["sheet_path"] as? String) == path {
            store.clearSheet()
        }
        if selectedID == path {
            if let fallback = openTabs.last(where: { $0.filter.primarySpace == .sheets }) {
                selectedID = fallback.selectionID
                showDriveBrowser = false
                await store.loadSheet(path: fallback.selectionID)
            } else {
                selectedID = nil
                showDriveBrowser = true
                isSheetAIDrawerOpen = false
            }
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
            showDriveBrowser = false
            await store.loadSheet(path: result.path)
            syncActiveTab()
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
