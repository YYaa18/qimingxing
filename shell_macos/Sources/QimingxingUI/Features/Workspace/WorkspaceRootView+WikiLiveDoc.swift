import AppKit
import SwiftUI
import UniformTypeIdentifiers

extension WorkspaceRootView {
    func wikiDetail(_ page: WikiPageDetail) -> some View {
        GeometryReader { proxy in
            wikiDetailContent(page, compact: proxy.size.width < 380)
        }
    }

    func wikiDetailContent(_ page: WikiPageDetail, compact: Bool) -> some View {
        let fileURL = URL(string: page.fileURL)
        let hasNeighbors = !page.topics.isEmpty || !page.sources.isEmpty || !page.pitfalls.isEmpty

        return VStack(spacing: 0) {
            // Single quiet 44pt utility topbar (document title lives in the canvas)
            HStack(alignment: .center, spacing: 8) {
                if filter.usesDriveBrowser {
                    Button {
                        brainClient.liveDocBridge.flushSave()
                        if !store.wikiHistory.isEmpty {
                            Task { await store.wikiBack() }
                        } else {
                            showDriveBrowser = true
                        }
                    } label: {
                        HStack(spacing: 4) {
                            Image(systemName: "chevron.left")
                                .font(.system(size: 11, weight: .semibold))
                            if !compact {
                                Text(store.wikiHistory.isEmpty ? "文档" : "上一页")
                            }
                        }
                    }
                    .buttonStyle(.qmxSecondary)
                    .help(store.wikiHistory.isEmpty ? "返回文档列表 (⌘[)" : "返回上一页文档")
                } else {
                    focusModeToggleButton

                    if !store.wikiHistory.isEmpty {
                        Button {
                            brainClient.liveDocBridge.flushSave()
                            Task { await store.wikiBack() }
                        } label: {
                            Image(systemName: "chevron.left")
                                .font(.system(size: 12, weight: .semibold))
                        }
                        .buttonStyle(.qmxIcon)
                        .help("返回上一页")
                    }
                }

                wikiEditableTitleControl(page: page, compact: compact)
                    .layoutPriority(1)

                if !compact {
                    originBadge(page.originLabel, isAI: page.isAIOrigin)
                        .fixedSize()
                }

                if page.isPrivate {
                    Text("私密")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(QMXTheme.warning)
                        .padding(.horizontal, 7)
                        .frame(height: 22)
                        .background(Capsule().fill(QMXTheme.warningSoft))
                }

                wikiSaveBadge

                Spacer(minLength: 8)

                // Unified Top-Right Toolbar: 4 crisp QMX controls (</>  🔒  协作  ···)
                HStack(spacing: 6) {
                    Button {
                        wikiSourceMode.toggle()
                    } label: {
                        Image(systemName: wikiSourceMode ? "doc.richtext" : "chevron.left.forwardslash.chevron.right")
                            .font(.system(size: 12.5, weight: .medium))
                    }
                    .buttonStyle(QMXButtonStyle(variant: .icon, isActive: wikiSourceMode))
                    .help(wikiSourceMode ? "切回富文本编辑模式" : "切换源码模式")

                    Button {
                        Task { await store.setWikiPrivate(!page.isPrivate) }
                    } label: {
                        Image(systemName: page.isPrivate ? "lock.fill" : "lock.open")
                            .font(.system(size: 12.5, weight: .medium))
                            .foregroundStyle(page.isPrivate ? QMXTheme.warning : QMXTheme.textSecondary)
                    }
                    .buttonStyle(QMXButtonStyle(variant: .icon, isActive: page.isPrivate))
                    .help(page.isPrivate ? "恢复自动召回" : "本地隐私锁定（不参与自动召回）")

                    Button {
                        if wikiSourceMode {
                            wikiSourceMode = false
                        }
                        brainClient.liveDocBridge.openInlineAI()
                    } label: {
                        if compact {
                            MorningStarMark(size: 14, color: QMXTheme.surface)
                        } else {
                            HStack(spacing: 5) {
                                MorningStarMark(size: 12.5, color: QMXTheme.surface)
                                Text("协作")
                            }
                        }
                    }
                    .buttonStyle(.qmxProminent)
                    .keyboardShortcut("j", modifiers: .command)
                    .help("在文档光标处展开行内 AI 协同 (⌘J / 键入 /ai)")
                    .accessibilityLabel("文档内 AI 协作")

                    QMXDropdownButton(
                        variant: .icon,
                        options: wikiMoreMenuOptions(page: page, fileURL: fileURL),
                        minMenuWidth: 210,
                        showChevron: false
                    ) {
                        Image(systemName: "ellipsis")
                            .font(.system(size: 13, weight: .semibold))
                    }
                    .help("更多操作")
                }
            }
            .qmxTopBarLeadingClearance(base: 16)
            .padding(.trailing, 16)
            .frame(height: QMXTheme.topbarHeight)
            .background(QMXTheme.surface)
            .overlay(alignment: .bottom) {
                Rectangle().fill(QMXTheme.hairline).frame(height: 0.75)
            }
            .zIndex(2)

            LiveDocEditorView(
                page: page,
                sourceMode: wikiSourceMode,
                assetBaseURL: brainClient.wikiAssetBaseURL,
                bridge: brainClient.liveDocBridge,
                onSaveRequested: { docPath, markdown in
                    Task { await store.saveWikiPage(path: docPath, markdown: markdown) }
                },
                onDirtyChanged: { dirty in
                    store.setWikiDirty(dirty)
                },
                onTitleChanged: { liveTitle in
                    store.updateWikiTitleLocally(path: page.path, title: liveTitle)
                    syncActiveTab()
                },
                onOpenWikiLink: { target in
                    openLinkedWikiTarget(target)
                },
                onOpenSheet: { sheetPath, viewId in
                    brainClient.liveSheetBridge.pendingOpenRequest = SheetOpenRequest(
                        sheetPath: sheetPath,
                        viewId: viewId
                    )
                },
                onInlineAIRequest: { reqId, docPath, docTitle, markdown, selectedText, instruction, preset, history in
                    let bridge = brainClient.liveDocBridge
                    let client = brainClient
                    let task = Task { @MainActor in
                        await client.streamInlineAssist(
                            docPath: docPath,
                            docTitle: docTitle,
                            markdown: markdown,
                            selectedText: selectedText,
                            instruction: instruction,
                            preset: preset,
                            history: history,
                            onMeta: { facts, memories, wiki, tools in
                                bridge.sendInlineAIMeta(
                                    requestId: reqId,
                                    factsCount: facts,
                                    memoriesCount: memories,
                                    wikiCount: wiki,
                                    toolsEnabled: tools
                                )
                            },
                            onStatus: { status, tool, label in
                                bridge.sendInlineAIStatus(
                                    requestId: reqId,
                                    status: status,
                                    tool: tool,
                                    label: label
                                )
                            },
                            onChunk: { chunk in
                                bridge.sendInlineAIChunk(requestId: reqId, text: chunk)
                            },
                            onDone: { fullText, diffStaged in
                                bridge.sendInlineAIDone(
                                    requestId: reqId,
                                    text: fullText,
                                    diffStaged: diffStaged
                                )
                            },
                            onError: { message in
                                bridge.sendInlineAIError(requestId: reqId, message: message)
                            }
                        )
                    }
                    bridge.registerInlineAITask(requestId: reqId, task: task)
                },
                onPickMedia: { kind in
                    pickAndInsertLocalMedia(kind: kind)
                },
                onUploadAsset: { filename, dataBase64 in
                    let bridge = brainClient.liveDocBridge
                    let client = brainClient
                    Task { @MainActor in
                        if let uploaded = await client.uploadWikiAsset(
                            filename: filename,
                            dataBase64: dataBase64
                        ) {
                            bridge.insertMedia(
                                mediaType: uploaded.mediaType,
                                src: uploaded.path,
                                title: uploaded.filename
                            )
                        }
                    }
                },
                onOpenTable: { table in
                    store.openCardTable(
                        table,
                        media: nil,
                        contextTitle: page.title
                    )
                }
            )
            .frame(maxWidth: .infinity, maxHeight: .infinity)

            if hasNeighbors {
                Divider().opacity(0.55)
                VStack(spacing: 0) {
                    if showNeighborsDrawer {
                        ScrollView {
                            VStack(alignment: .leading, spacing: 10) {
                                wikiNeighborSection("关联主题", items: page.topics, icon: "books.vertical")
                                wikiNeighborSection("引用来源", items: page.sources, icon: "link")
                                wikiNeighborSection("关联避坑", items: page.pitfalls, icon: "exclamationmark.triangle")
                            }
                            .padding(.horizontal, 24)
                            .padding(.vertical, 12)
                            .frame(maxWidth: .infinity, alignment: .leading)
                        }
                        .frame(maxHeight: 160)
                        .scrollIndicators(.hidden)
                        .background(QMXTheme.listSurface)
                        Divider().opacity(0.4)
                    }

                    Button {
                        withAnimation(.easeOut(duration: 0.18)) {
                            showNeighborsDrawer.toggle()
                        }
                    } label: {
                        HStack(spacing: 8) {
                            Image(systemName: "point.3.connected.trianglepath.dotted")
                                .font(.system(size: 11.5))
                                .foregroundStyle(QMXTheme.textTertiary)
                            Text(wikiNeighborsSummary(page))
                                .font(.system(size: 12))
                                .foregroundStyle(QMXTheme.textSecondary)
                            Spacer()
                            Image(systemName: showNeighborsDrawer ? "chevron.down" : "chevron.up")
                                .font(.system(size: 10.5, weight: .semibold))
                                .foregroundStyle(QMXTheme.textTertiary)
                        }
                        .padding(.horizontal, 20)
                        .frame(height: QMXTheme.footerStripHeight)
                        .background(QMXTheme.window.opacity(0.7))
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                }
            }
        }
    }

    func wikiNeighborsSummary(_ page: WikiPageDetail) -> String {
        var parts: [String] = []
        if !page.topics.isEmpty { parts.append("\(page.topics.count) 主题") }
        if !page.sources.isEmpty { parts.append("\(page.sources.count) 来源") }
        if !page.pitfalls.isEmpty { parts.append("\(page.pitfalls.count) 避坑") }
        return "关联：" + parts.joined(separator: " · ")
    }

    @ViewBuilder
    var wikiSaveBadge: some View {
        switch store.wikiSaveState {
        case .idle, .saved:
            // Progressive disclosure: silent when saved (DESIGN.md v2.1.0)
            EmptyView()
        case .dirty:
            Circle()
                .fill(QMXTheme.unsavedDot)
                .frame(width: 6, height: 6)
                .help("有未保存更改，即将自动落盘 (⌘S 立即保存)")
        case .saving:
            Text("保存中…")
                .font(.system(size: 12))
                .foregroundStyle(QMXTheme.textTertiary)
        case .conflict:
            Button {
                Task { await store.reloadCurrentWikiPage() }
            } label: {
                Text("磁盘已更新 · 点此重载")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(QMXTheme.warning)
                    .padding(.horizontal, 8)
                    .frame(height: 22)
                    .background(Capsule().fill(QMXTheme.warningSoft))
            }
            .buttonStyle(.plain)
        case .failed(let message):
            Text("保存失败")
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(QMXTheme.danger)
                .padding(.horizontal, 8)
                .frame(height: 22)
                .background(Capsule().fill(QMXTheme.dangerSoft))
                .help(message)
        }
    }

    @ViewBuilder
    func wikiEditableTitleControl(page: WikiPageDetail, compact: Bool) -> some View {
        let shownTitle = page.title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            ? "未命名文档"
            : page.title
        if isEditingWikiTitle {
            TextField("输入文档标题", text: $wikiTitleDraft)
                .textFieldStyle(.plain)
                .font(.system(size: 13.5, weight: .semibold))
                .foregroundStyle(QMXTheme.textPrimary)
                .focused($isWikiTitleFocused)
                .padding(.horizontal, 8)
                .frame(minWidth: 120, maxWidth: compact ? 160 : 280, minHeight: 26, maxHeight: 26)
                .qmxField()
                .onSubmit {
                    commitWikiTitleEdit(page: page)
                }
                .onExitCommand {
                    isEditingWikiTitle = false
                }
                .onChange(of: isWikiTitleFocused) { focused in
                    if !focused && isEditingWikiTitle {
                        commitWikiTitleEdit(page: page)
                    }
                }
        } else {
            Button {
                wikiTitleDraft = shownTitle == "未命名文档" ? "" : shownTitle
                isEditingWikiTitle = true
                DispatchQueue.main.async {
                    isWikiTitleFocused = true
                }
            } label: {
                HStack(spacing: 5) {
                    Text(shownTitle)
                        .font(.system(size: 13.5, weight: .semibold))
                        .foregroundStyle(shownTitle == "未命名文档" ? QMXTheme.textSecondary : QMXTheme.textPrimary)
                        .lineLimit(1)
                        .truncationMode(.tail)
                    if !compact {
                        Image(systemName: "pencil")
                            .font(.system(size: 10, weight: .medium))
                            .foregroundStyle(QMXTheme.textTertiary.opacity(0.65))
                    }
                }
                .padding(.horizontal, 7)
                .frame(height: 26)
                .background(
                    RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                        .fill(QMXTheme.surfaceMuted.opacity(0.01))
                )
                .contentShape(RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous))
            }
            .buttonStyle(.plain)
            .help("点击重命名文档 · \(page.path)")
        }
    }

    func commitWikiTitleEdit(page: WikiPageDetail) {
        let trimmed = wikiTitleDraft.trimmingCharacters(in: .whitespacesAndNewlines)
        isEditingWikiTitle = false
        guard !trimmed.isEmpty, trimmed != page.title else { return }
        store.updateWikiTitleLocally(path: page.path, title: trimmed)
        syncActiveTab()
        brainClient.liveDocBridge.setTitle(trimmed)
    }

    func displayWikiPath(_ page: WikiPageDetail, compact: Bool) -> String {
        var path = page.path
        if path.hasSuffix(".md") {
            path.removeLast(3)
        }
        if compact {
            return (path as NSString).lastPathComponent
        }
        if path.hasPrefix("docs/") {
            return "文档 / " + path.dropFirst(5)
        } else if path.hasPrefix("topics/") {
            return "主题 / " + path.dropFirst(7)
        } else if path.hasPrefix("Journal/") {
            return "日记 / " + path.dropFirst(8)
        } else if path.hasPrefix("sources/") {
            return "来源 / " + path.dropFirst(8)
        }
        return path
    }


    func createNewWikiDocument() async {
        selectedWikiTag = ""
        selectedOriginFilter = ""
        search = ""
        wikiSourceMode = false
        let targetKind = filter.isDocumentBacked ? filter.wikiKind : "doc"
        if let created = await store.createWikiPage(
            title: "",
            kind: targetKind,
            origin: "user"
        ) {
            selectedID = created.path
        }
    }

    func openLinkedWikiTarget(_ rawTarget: String) {
        let trimmed = rawTarget.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        if trimmed.hasPrefix("skill:") {
            NotificationCenter.default.post(name: .qmxFocusSkill, object: trimmed)
            NotificationCenter.default.post(name: .qmxOpenSettings, object: "skills")
            return
        }
        var normalized = trimmed
        if !normalized.hasSuffix(".md") && !normalized.contains("/") {
            normalized = "topics/\(normalized).md"
        } else if !normalized.hasSuffix(".md") {
            normalized += ".md"
        }
        let targetFilter: WorkspaceFilter
        if normalized.hasPrefix("docs/") {
            targetFilter = .docs
        } else if normalized.hasPrefix("Journal/") {
            targetFilter = .journal
        } else if normalized.hasPrefix("sources/") {
            targetFilter = .sources
        } else {
            targetFilter = .topics
        }
        navigate(to: targetFilter, selecting: normalized)
        Task { await store.openWikiPage(normalized) }
    }

    func copyToPasteboard(_ value: String) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(value, forType: .string)
    }

    func pickAndInsertLocalMedia(kind: String) {
        let panel = NSOpenPanel()
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = true
        switch kind {
        case "audio":
            panel.prompt = "插入音频"
            panel.allowedContentTypes = [.audio, .mp3, .wav, .mpeg4Audio]
        case "video":
            panel.prompt = "插入视频"
            panel.allowedContentTypes = [.movie, .mpeg4Movie, .quickTimeMovie, .video]
        default:
            panel.prompt = "插入图片"
            panel.allowedContentTypes = [.image, .png, .jpeg, .gif, .webP, .svg, .heic]
        }
        guard panel.runModal() == .OK else { return }
        let urls = panel.urls
        guard !urls.isEmpty else { return }
        if wikiSourceMode {
            wikiSourceMode = false
        }
        let bridge = brainClient.liveDocBridge
        let client = brainClient
        Task { @MainActor in
            for url in urls {
                if let uploaded = await client.uploadWikiAsset(fileURL: url) {
                    bridge.insertMedia(
                        mediaType: uploaded.mediaType,
                        src: uploaded.path,
                        title: uploaded.filename
                    )
                }
            }
        }
    }

    @ViewBuilder
    func wikiNeighborSection(
        _ title: String,
        items: [WikiNeighborItem],
        icon: String
    ) -> some View {
        if !items.isEmpty {
            let expanded = expandedNeighborSections.contains(title)
            let visible = expanded ? items : Array(items.prefix(8))
            let hiddenCount = max(0, items.count - visible.count)

            VStack(alignment: .leading, spacing: 7) {
                HStack(spacing: 5) {
                    Image(systemName: icon)
                        .font(.system(size: 10, weight: .medium))
                    Text(title)
                        .font(.system(size: 10.5, weight: .medium))
                    Text("\(items.count)")
                        .font(.system(size: 9.5, design: .monospaced))
                        .foregroundStyle(QMXTheme.textTertiary.opacity(0.8))
                }
                .foregroundStyle(QMXTheme.textTertiary)

                QMXFlowLayout(spacing: 6, lineSpacing: 6) {
                    ForEach(visible) { item in
                        wikiNeighborChip(item, section: title)
                    }
                    if hiddenCount > 0 {
                        Button {
                            expandedNeighborSections.insert(title)
                        } label: {
                            Text("+\(hiddenCount)")
                                .font(.system(size: 10.5, weight: .medium))
                                .foregroundStyle(QMXTheme.textSecondary)
                                .padding(.horizontal, 8)
                                .frame(height: 24)
                                .background(Capsule().fill(QMXTheme.surfaceMuted))
                                .contentShape(Capsule())
                        }
                        .buttonStyle(.plain)
                    }
                }
            }
        }
    }

    func wikiNeighborChip(
        _ item: WikiNeighborItem,
        section: String
    ) -> some View {
        let isPitfall = section == "关联避坑" || item.isSkill
        return Button {
            if isPitfall {
                pitfallItem = item
            } else {
                selectedID = item.path
                Task { await store.openWikiPage(item.path) }
            }
        } label: {
            HStack(spacing: 5) {
                if isPitfall {
                    Image(systemName: "exclamationmark.triangle.fill")
                        .font(.system(size: 12))
                        .foregroundStyle(QMXTheme.warning)
                }
                Text(item.displayLabel)
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textSecondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
                if !item.isSkill {
                    Image(systemName: "arrow.up.right")
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
            }
            .padding(.horizontal, 9)
            .frame(height: 26)
            .background(Capsule().fill(QMXTheme.surfaceRaised))
            .overlay(Capsule().strokeBorder(QMXTheme.hairline, lineWidth: 0.5))
            .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .help(item.path)
        .popover(
            isPresented: Binding(
                get: { pitfallItem?.id == item.id },
                set: { if !$0 { pitfallItem = nil } }
            ),
            arrowEdge: .bottom
        ) {
            pitfallPopover(item)
        }
    }

    func pitfallPopover(_ item: WikiNeighborItem) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .top, spacing: 7) {
                Image(systemName: "exclamationmark.triangle.fill")
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.warning)
                    .padding(.top, 2)
                VStack(alignment: .leading, spacing: 2) {
                    Text(item.displayLabel)
                        .font(.system(size: 13, weight: .semibold))
                        .foregroundStyle(QMXTheme.textPrimary)
                    Text("关联避坑经验")
                        .font(.system(size: 12))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
            }

            if !item.summary.isEmpty {
                VStack(alignment: .leading, spacing: 3) {
                    Text("触发场景")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(QMXTheme.textTertiary)
                    Text(item.summary)
                        .font(.system(size: 12))
                        .foregroundStyle(QMXTheme.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }

            if !item.antiPatterns.isEmpty {
                VStack(alignment: .leading, spacing: 4) {
                    Text("避坑要点")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(QMXTheme.textTertiary)
                    ForEach(Array(item.antiPatterns.prefix(5).enumerated()), id: \.offset) { _, line in
                        HStack(alignment: .top, spacing: 5) {
                            Text("·")
                                .foregroundStyle(QMXTheme.warning)
                            Text(line)
                                .font(.system(size: 12))
                                .foregroundStyle(QMXTheme.textSecondary)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                }
            }

            if !item.packTags.isEmpty {
                Text(item.packTags.joined(separator: " · "))
                    .font(.system(size: 12, design: .monospaced))
                    .foregroundStyle(QMXTheme.textTertiary)
            }

            if item.path.hasPrefix("skill:") {
                Divider().opacity(0.35)
                HStack {
                    Spacer()
                    Button("前往技能管理 →") {
                        pitfallItem = nil
                        // SettingsWindowController stores this before the
                        // window is shown; the pane consumes it after loading.
                        NotificationCenter.default.post(
                            name: .qmxFocusSkill,
                            object: item.path
                        )
                        NotificationCenter.default.post(
                            name: .qmxOpenSettings,
                            object: "skills"
                        )
                    }
                    .buttonStyle(.plain)
                    .font(.system(size: 10.5, weight: .medium))
                    .foregroundStyle(QMXTheme.accent)
                }
            }
        }
        .padding(14)
        .frame(width: 300, alignment: .leading)
    }

    private func wikiMoreMenuOptions(page: WikiPageDetail, fileURL: URL?) -> [QMXDropdownOption] {
        var opts: [QMXDropdownOption] = [
            QMXDropdownOption(id: "ins_img", title: "插入本地图片…", icon: "photo") {
                pickAndInsertLocalMedia(kind: "image")
            },
            QMXDropdownOption(id: "ins_audio", title: "插入本地音频…", icon: "waveform") {
                pickAndInsertLocalMedia(kind: "audio")
            },
            QMXDropdownOption(id: "ins_video", title: "插入本地视频…", icon: "film") {
                pickAndInsertLocalMedia(kind: "video")
            },
            QMXDropdownOption(id: "ins_media_link", title: "插入网络媒体链接…", icon: "link") {
                if wikiSourceMode { wikiSourceMode = false }
                brainClient.liveDocBridge.openMediaPopover(kind: "image")
            },
        ]

        if page.kind != "doc" {
            opts.append(QMXDropdownOption(
                id: "copy_to_docs",
                title: "复制到用户工作区（文档）",
                icon: "doc.on.doc",
                isDividerBefore: true
            ) {
                Task {
                    if let copied = await store.createWikiPage(
                        title: page.title,
                        kind: "doc",
                        markdown: page.markdown,
                        origin: page.origin
                    ) {
                        navigate(to: .docs, selecting: copied.path)
                    }
                }
            })
        }

        if let fileURL {
            opts.append(QMXDropdownOption(
                id: "reveal_finder",
                title: "在 Finder 显示",
                icon: "folder",
                isDividerBefore: true
            ) {
                NSWorkspace.shared.activateFileViewerSelecting([fileURL])
            })
            opts.append(QMXDropdownOption(
                id: "open_external",
                title: "在外部编辑器打开",
                icon: "arrow.up.forward.app"
            ) {
                NSWorkspace.shared.open(fileURL)
            })
        }

        opts.append(QMXDropdownOption(
            id: "copy_path",
            title: "复制文件路径",
            icon: "link.badge.plus",
            isDividerBefore: fileURL == nil
        ) {
            copyToPasteboard(page.path)
        })
        opts.append(QMXDropdownOption(
            id: "copy_md",
            title: "复制 Markdown 原文",
            icon: "doc.plaintext"
        ) {
            copyToPasteboard(page.markdown)
        })
        opts.append(QMXDropdownOption(
            id: "delete_doc",
            title: "删除文档…",
            icon: "trash",
            isDestructive: true,
            isDividerBefore: true
        ) {
            pendingDeleteDoc = PendingDeleteDoc(path: page.path, title: page.title)
        })

        return opts
    }

}
