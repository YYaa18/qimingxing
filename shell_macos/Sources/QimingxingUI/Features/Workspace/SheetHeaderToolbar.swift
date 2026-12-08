import SwiftUI

struct SheetToolbarViewItem: Identifiable, Equatable {
    let id: String
    let name: String
}

struct SheetToolbarState: Equatable {
    var kind: String = "record"
    var activeViewId: String = "all"
    var activeViewName: String = "全部"
    var views: [SheetToolbarViewItem] = [SheetToolbarViewItem(id: "all", name: "全部")]
    var renderMode: String = "table"
    var renderModeLabel: String = "主表格"
    var columnCount: Int = 0
    var proposalCount: Int = 0
    var scriptCount: Int = 0
    var canUndo: Bool = false
    var canRedo: Bool = false
    var aiFilterActive: Bool = false
    var aiFilterLabel: String = ""
    var readOnly: Bool = false
    var dirty: Bool = false
    var mergeLabel: String = "合并单元格"
    var wbHighlightActive: Bool = false
    var wbHighlightLabel: String = ""
}

/// Unified native top-bar controls for embedded `sheet_web` Smart Tables.
/// Replaces the redundant second WebView toolbar row so all controls live on one clean 44pt header.
struct SheetHeaderToolbar: View {
    @ObservedObject var bridge: LiveSheetSurfaceBridge
    @State private var searchText: String = ""
    @State private var showCompactSearchPopover: Bool = false
    @State private var searchDebounceTask: Task<Void, Never>?

    private var state: SheetToolbarState { bridge.toolbarState }

    private static let renderModes: [(id: String, label: String, icon: String)] = [
        ("table", "主表格", "tablecells"),
        ("kanban", "看板泳道", "rectangle.split.3x1"),
        ("gantt", "甘特时间线", "chart.bar.xaxis"),
        ("dashboard", "汇总仪表盘", "chart.pie"),
        ("gallery", "画廊与血缘", "square.grid.2x2"),
    ]

    var body: some View {
        if state.kind == "workbook" {
            workbookToolbar
        } else if state.kind == "record" {
            ViewThatFits(in: .horizontal) {
                recordToolbarRow(compact: false)
                recordToolbarRow(compact: true)
            }
            .onChange(of: bridge.activeSheetPath) { _ in
                searchText = ""
                showCompactSearchPopover = false
            }
        }
    }

    private func recordToolbarRow(compact: Bool) -> some View {
        HStack(spacing: 6) {
            viewDropdown(compact: compact)
            renderModeDropdown

            if state.aiFilterActive {
                Button {
                    searchText = ""
                    bridge.sendToolbarAction("clear_ai_filter")
                } label: {
                    HStack(spacing: 4) {
                        Text(state.aiFilterLabel.isEmpty ? "AI 筛选中" : "AI 筛选：\(state.aiFilterLabel)")
                            .lineLimit(1)
                        Text("· 显示全部 ×")
                            .fontWeight(.semibold)
                    }
                    .font(.system(size: 11.5, weight: .medium))
                    .foregroundStyle(QMXTheme.accent)
                    .padding(.horizontal, 8)
                    .frame(height: 26)
                    .background(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                            .fill(QMXTheme.accentSoft)
                    )
                }
                .buttonStyle(.plain)
                .help("点击清除筛选并显示全部行")
            }

            Spacer(minLength: 6)

            if compact {
                compactSearchButton
            } else {
                searchField
            }

            if state.proposalCount > 0 {
                Button {
                    bridge.sendToolbarAction("open_proposals")
                } label: {
                    Text(compact ? "提案 \(state.proposalCount)" : "AI 提案 · \(state.proposalCount)")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(QMXTheme.accent)
                        .padding(.horizontal, 8)
                        .frame(height: 26)
                        .background(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                .fill(QMXTheme.accentSoft)
                        )
                        .overlay(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                .strokeBorder(QMXTheme.accent.opacity(0.35), lineWidth: 0.75)
                        )
                }
                .buttonStyle(.plain)
                .help("查看待审阅的 AI 修改提案")
            }

            toolsDropdown

            if !state.readOnly {
                Button {
                    bridge.sendToolbarAction("add_row")
                } label: {
                    Text(compact ? "+ 新建" : "+ 新建行")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(QMXTheme.primaryText)
                        .padding(.horizontal, compact ? 8 : 10)
                        .frame(height: 26)
                        .background(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                .fill(QMXTheme.primaryFill)
                        )
                }
                .buttonStyle(.plain)
                .help("新增一行记录")
            }
        }
    }

    private var workbookToolbar: some View {
        ViewThatFits(in: .horizontal) {
            workbookToolbarRow(compact: false)
            workbookToolbarRow(compact: true)
        }
        .onChange(of: bridge.activeSheetPath) { _ in
            searchText = ""
            showCompactSearchPopover = false
        }
    }

    private func workbookToolbarRow(compact: Bool) -> some View {
        HStack(spacing: 6) {
            workbookFormatDropdown
            workbookSkinDropdown

            Button {
                bridge.sendToolbarAction("wb_merge")
            } label: {
                Text(compact ? (state.mergeLabel.contains("拆分") ? "拆分" : "合并") : state.mergeLabel)
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .padding(.horizontal, 9)
                    .frame(height: 26)
            }
            .buttonStyle(.qmxSecondary)
            .disabled(state.readOnly)
            .help("合并或拆分选中的单元格")

            if state.wbHighlightActive {
                Button {
                    bridge.sendToolbarAction("wb_clear_highlight")
                } label: {
                    HStack(spacing: 4) {
                        Text(state.wbHighlightLabel.isEmpty ? "已高亮区域" : state.wbHighlightLabel)
                            .lineLimit(1)
                        Text("清除 ×")
                            .fontWeight(.semibold)
                    }
                    .font(.system(size: 11.5, weight: .medium))
                    .foregroundStyle(QMXTheme.warning)
                    .padding(.horizontal, 8)
                    .frame(height: 26)
                    .background(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                            .fill(QMXTheme.warningSoft)
                    )
                }
                .buttonStyle(.plain)
                .help("清除当前 AI 高亮标记")
            }

            Spacer(minLength: 6)

            if compact {
                compactSearchButton
            } else {
                searchField
            }
            workbookToolsDropdown
        }
    }

    private var workbookFormatDropdown: some View {
        QMXDropdownButton(
            variant: .secondary,
            options: workbookFormatOptions,
            minMenuWidth: 220
        ) {
            Text("格式")
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(QMXTheme.textPrimary)
        }
        .disabled(state.readOnly)
        .opacity(state.readOnly ? 0.55 : 1.0)
        .help(state.readOnly ? "只读模式下不可修改格式" : "单元格格式、颜色、边框与冻结")
    }

    private var workbookFormatOptions: [QMXDropdownOption] {
        func item(
            _ id: String,
            _ title: String,
            _ format: String,
            icon: String? = nil,
            shortcut: String? = nil,
            divider: Bool = false,
            disabled: Bool = false
        ) -> QMXDropdownOption {
            QMXDropdownOption(
                id: id,
                title: title,
                icon: icon,
                shortcut: shortcut,
                isDisabled: disabled,
                isDividerBefore: divider
            ) {
                bridge.sendToolbarAction("wb_format", data: ["format": format])
            }
        }

        return [
            item("wb_fmt_bold", "加粗", "bold", icon: "bold", shortcut: "⌘B"),
            item("wb_fmt_italic", "斜体", "italic", icon: "italic", shortcut: "⌘I"),
            item("wb_fmt_underline", "下划线", "underline", icon: "underline", shortcut: "⌘U"),
            item("wb_fmt_strike", "删除线", "strike", icon: "strikethrough"),
            item("wb_fmt_wrap", "自动换行", "wrap", icon: "text.word.spacing"),
            item("wb_fmt_align_left", "左对齐", "align-left", icon: "text.alignleft", divider: true),
            item("wb_fmt_align_center", "居中对齐", "align-center", icon: "text.aligncenter"),
            item("wb_fmt_align_right", "右对齐", "align-right", icon: "text.alignright"),
            item("wb_fmt_bg_clear", "无填充底色", "bg-clear", icon: "circle.slash", divider: true),
            QMXDropdownOption(id: "wb_fmt_bg_soft", title: "浅灰填充", icon: "circle.fill", iconColor: QMXTheme.textTertiary) {
                bridge.sendToolbarAction("wb_format", data: ["format": "bg-soft"])
            },
            QMXDropdownOption(id: "wb_fmt_bg_blue", title: "蓝色强调", icon: "circle.fill", iconColor: QMXTheme.accent) {
                bridge.sendToolbarAction("wb_format", data: ["format": "bg-blue"])
            },
            QMXDropdownOption(id: "wb_fmt_bg_green", title: "正向绿色", icon: "circle.fill", iconColor: QMXTheme.success) {
                bridge.sendToolbarAction("wb_format", data: ["format": "bg-green"])
            },
            QMXDropdownOption(id: "wb_fmt_bg_amber", title: "提示琥珀", icon: "circle.fill", iconColor: QMXTheme.warning) {
                bridge.sendToolbarAction("wb_format", data: ["format": "bg-amber"])
            },
            QMXDropdownOption(id: "wb_fmt_bg_red", title: "告警红色", icon: "circle.fill", iconColor: QMXTheme.danger) {
                bridge.sendToolbarAction("wb_format", data: ["format": "bg-red"])
            },
            item("wb_fmt_fg_clear", "默认文字颜色", "fg-clear", icon: "textformat", divider: true),
            QMXDropdownOption(id: "wb_fmt_fg_accent", title: "强调蓝文字", icon: "circle.fill", iconColor: QMXTheme.accent) {
                bridge.sendToolbarAction("wb_format", data: ["format": "fg-accent"])
            },
            QMXDropdownOption(id: "wb_fmt_fg_green", title: "正向绿文字", icon: "circle.fill", iconColor: QMXTheme.success) {
                bridge.sendToolbarAction("wb_format", data: ["format": "fg-green"])
            },
            QMXDropdownOption(id: "wb_fmt_fg_amber", title: "提示琥珀文字", icon: "circle.fill", iconColor: QMXTheme.warning) {
                bridge.sendToolbarAction("wb_format", data: ["format": "fg-amber"])
            },
            QMXDropdownOption(id: "wb_fmt_fg_red", title: "告警红文字", icon: "circle.fill", iconColor: QMXTheme.danger) {
                bridge.sendToolbarAction("wb_format", data: ["format": "fg-red"])
            },
            item("wb_fmt_fg_muted", "弱化灰文字", "fg-muted", icon: "circle.fill"),
            item("wb_fmt_border_all", "全边框", "border-all", icon: "rectangle", divider: true),
            item("wb_fmt_border_bottom", "底边框", "border-bottom", icon: "rectangle.bottom.thirdline"),
            item("wb_fmt_border_double", "财务双底线", "border-double", icon: "rectangle.double.bottom"),
            item("wb_fmt_border_clear", "清除边框", "border-clear", icon: "rectangle.dashed"),
            item("wb_fmt_num_currency", "货币格式 (¥#,##0)", "num-currency", icon: "yensign.circle", divider: true),
            item("wb_fmt_num_comma", "千分位 (#,##0.00)", "num-comma", icon: "number.circle"),
            item("wb_fmt_num_percent", "百分比 (0.0%)", "num-percent", icon: "percent"),
            item("wb_fmt_freeze_top", "冻结首行", "freeze-top", icon: "rectangle.arrowtop.rtl", divider: true),
            item("wb_fmt_freeze_clear", "取消冻结", "freeze-clear", icon: "rectangle.arrow.diagonal"),
            item("wb_fmt_clear", "清除格式", "clear-fmt", icon: "eraser"),
        ]
    }

    private var workbookSkinDropdown: some View {
        let options: [QMXDropdownOption] = [
            QMXDropdownOption(id: "wb_skin_finance", title: "财务审计风", subtitle: "表头浅底 · 斑马纹 · 合计双底线", icon: "chart.bar.doc.horizontal") {
                bridge.sendToolbarAction("wb_skin", data: ["skin": "finance"])
            },
            QMXDropdownOption(id: "wb_skin_minimal", title: "极简汇报风", subtitle: "留白透气 · 清晰底线", icon: "minus.rectangle") {
                bridge.sendToolbarAction("wb_skin", data: ["skin": "minimal"])
            },
            QMXDropdownOption(id: "wb_skin_executive", title: "高对比看板风", subtitle: "深色强调表头 · 全边框", icon: "rectangle.grid.3x2") {
                bridge.sendToolbarAction("wb_skin", data: ["skin": "executive"])
            },
            QMXDropdownOption(id: "wb_skin_clear", title: "恢复默认样式", icon: "arrow.counterclockwise", isDividerBefore: true) {
                bridge.sendToolbarAction("wb_skin", data: ["skin": "clear"])
            },
        ]
        return QMXDropdownButton(
            variant: .secondary,
            options: options,
            minMenuWidth: 240
        ) {
            Text("美颜")
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(QMXTheme.textPrimary)
        }
        .disabled(state.readOnly)
        .opacity(state.readOnly ? 0.55 : 1.0)
        .help(state.readOnly ? "只读模式下不可套用皮肤" : "一键套用专业报表皮肤")
    }

    private var workbookToolsDropdown: some View {
        let options: [QMXDropdownOption] = [
            QMXDropdownOption(
                id: "wb_tool_undo",
                title: "撤销 (⌘Z)",
                icon: "arrow.uturn.backward",
                isDisabled: state.readOnly || !state.canUndo
            ) {
                bridge.sendToolbarAction("wb_tool", data: ["tool": "undo"])
            },
            QMXDropdownOption(
                id: "wb_tool_redo",
                title: "重做 (⇧⌘Z)",
                icon: "arrow.uturn.forward",
                isDisabled: state.readOnly || !state.canRedo
            ) {
                bridge.sendToolbarAction("wb_tool", data: ["tool": "redo"])
            },
            QMXDropdownOption(
                id: "wb_tool_add_sheet",
                title: "+ 新建工作表",
                icon: "plus.rectangle",
                isDisabled: state.readOnly,
                isDividerBefore: true
            ) {
                bridge.sendToolbarAction("wb_tool", data: ["tool": "add-sheet"])
            },
            QMXDropdownOption(
                id: "wb_tool_convert",
                title: "提取为结构化智能表…",
                icon: "rectangle.and.text.magnifyingglass"
            ) {
                bridge.sendToolbarAction("wb_tool", data: ["tool": "convert-to-record"])
            },
        ]
        return QMXDropdownButton(
            variant: .secondary,
            options: options,
            minMenuWidth: 220
        ) {
            Text("工具")
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(QMXTheme.textPrimary)
        }
        .help("工作表、撤销/重做与模式转换")
    }

    private func viewDropdown(compact: Bool) -> some View {
        var options: [QMXDropdownOption] = state.views.map { view in
            QMXDropdownOption(
                id: "view_\(view.id)",
                title: view.name,
                isSelected: view.id == state.activeViewId
            ) {
                bridge.sendToolbarAction("set_view", data: ["view_id": view.id])
            }
        }
        options.append(
            QMXDropdownOption(
                id: "view_add",
                title: "新建视图",
                icon: "plus",
                isDisabled: state.readOnly,
                isDividerBefore: true
            ) {
                bridge.sendToolbarAction("add_view")
            }
        )
        options.append(
            QMXDropdownOption(
                id: "view_manage",
                title: "管理视图…",
                icon: "slider.horizontal.3",
                isDisabled: state.readOnly
            ) {
                bridge.sendToolbarAction("manage_views")
            }
        )
        return QMXDropdownButton(
            variant: .secondary,
            options: options,
            minMenuWidth: 168
        ) {
            HStack(spacing: 4) {
                if !compact {
                    Text("视图")
                        .font(.system(size: 11.5))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                Text(state.activeViewName)
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(QMXTheme.textPrimary)
                    .lineLimit(1)
            }
        }
        .help("切换或管理筛选视图")
    }

    private var renderModeDropdown: some View {
        let options: [QMXDropdownOption] = Self.renderModes.map { mode in
            QMXDropdownOption(
                id: "mode_\(mode.id)",
                title: mode.label,
                icon: mode.icon,
                isSelected: mode.id == state.renderMode
            ) {
                bridge.sendToolbarAction("set_render_mode", data: ["render_mode": mode.id])
            }
        }
        return QMXDropdownButton(
            variant: .secondary,
            options: options,
            minMenuWidth: 164
        ) {
            Text(state.renderModeLabel)
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(QMXTheme.textPrimary)
                .lineLimit(1)
        }
        .help("切换表格呈现模式")
    }

    private var toolsDropdown: some View {
        let colMeta = state.columnCount > 0 ? " (\(state.columnCount) 列)" : ""
        let propMeta = state.proposalCount > 0 ? " (\(state.proposalCount))" : ""
        let scriptMeta = state.scriptCount > 0 ? " (\(state.scriptCount))" : ""
        let options: [QMXDropdownOption] = [
            QMXDropdownOption(
                id: "tool_fields",
                title: "字段管理\(colMeta)",
                icon: "list.bullet.rectangle"
            ) {
                bridge.sendToolbarAction("open_fields")
            },
            QMXDropdownOption(
                id: "tool_proposals",
                title: "AI 提案\(propMeta)",
                icon: "wand.and.stars"
            ) {
                bridge.sendToolbarAction("open_proposals")
            },
            QMXDropdownOption(
                id: "tool_scripts",
                title: "脚本配方\(scriptMeta)",
                icon: "terminal"
            ) {
                bridge.sendToolbarAction("open_scripts")
            },
            QMXDropdownOption(
                id: "tool_undo",
                title: "撤销 (⌘Z)",
                icon: "arrow.uturn.backward",
                isDisabled: state.readOnly || !state.canUndo,
                isDividerBefore: true
            ) {
                bridge.sendToolbarAction("undo")
            },
            QMXDropdownOption(
                id: "tool_redo",
                title: "重做 (⇧⌘Z)",
                icon: "arrow.uturn.forward",
                isDisabled: state.readOnly || !state.canRedo
            ) {
                bridge.sendToolbarAction("redo")
            },
        ]
        return QMXDropdownButton(
            variant: .secondary,
            options: options,
            minMenuWidth: 184
        ) {
            HStack(spacing: 4) {
                Text("工具")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(QMXTheme.textPrimary)
                if state.scriptCount > 0 {
                    Text("\(state.scriptCount)")
                        .font(.system(size: 10, weight: .semibold, design: .monospaced))
                        .foregroundStyle(QMXTheme.accent)
                        .padding(.horizontal, 4)
                        .frame(height: 15)
                        .background(
                            Capsule(style: .continuous)
                                .fill(QMXTheme.accentSoft)
                        )
                }
            }
        }
        .help("字段、提案、脚本与撤销/重做")
    }

    private var compactSearchButton: some View {
        Button {
            showCompactSearchPopover.toggle()
        } label: {
            ZStack(alignment: .topTrailing) {
                Image(systemName: "magnifyingglass")
                    .font(.system(size: 11.5, weight: .medium))
                    .foregroundStyle(searchText.isEmpty ? QMXTheme.textSecondary : QMXTheme.accent)
                    .frame(width: 26, height: 26)
                    .background(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                            .fill(searchText.isEmpty ? QMXTheme.surfaceMuted.opacity(0.5) : QMXTheme.accentSoft)
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                            .strokeBorder(searchText.isEmpty ? QMXTheme.hairline : QMXTheme.accent.opacity(0.35), lineWidth: 0.75)
                    )
                if !searchText.isEmpty {
                    Circle()
                        .fill(QMXTheme.accent)
                        .frame(width: 6, height: 6)
                        .offset(x: -3, y: 3)
                }
            }
        }
        .buttonStyle(.plain)
        .popover(isPresented: $showCompactSearchPopover, arrowEdge: .bottom) {
            VStack(spacing: 8) {
                searchField
                    .frame(width: 220)
            }
            .padding(10)
            .background(QMXTheme.surface)
        }
        .help(searchText.isEmpty ? "搜索表格内容" : "搜索中：\(searchText)")
    }

    private var searchField: some View {
        HStack(spacing: 5) {
            Image(systemName: "magnifyingglass")
                .font(.system(size: 11, weight: .regular))
                .foregroundStyle(QMXTheme.textTertiary)
            TextField("搜索表格…", text: $searchText)
                .textFieldStyle(.plain)
                .font(.system(size: 12))
                .foregroundStyle(QMXTheme.textPrimary)
                .onChange(of: searchText) { next in
                    searchDebounceTask?.cancel()
                    searchDebounceTask = Task { @MainActor in
                        try? await Task.sleep(nanoseconds: 140_000_000)
                        if !Task.isCancelled {
                            bridge.sendToolbarAction("search", data: ["query": next])
                        }
                    }
                }
            if !searchText.isEmpty {
                Button {
                    searchText = ""
                    bridge.sendToolbarAction("search", data: ["query": ""])
                } label: {
                    Image(systemName: "xmark.circle.fill")
                        .font(.system(size: 11))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                .buttonStyle(.plain)
            }
        }
        .padding(.horizontal, 8)
        .frame(width: 156, height: 26)
        .background(
            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                .fill(QMXTheme.surfaceMuted.opacity(0.5))
        )
        .overlay(
            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                .strokeBorder(QMXTheme.hairline, lineWidth: 0.75)
        )
    }
}
