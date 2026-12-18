import SwiftUI

private struct QMXTopLeadingClearanceKey: EnvironmentKey {
    static let defaultValue: CGFloat = 0
}

private struct QMXBackgroundInputLockedKey: EnvironmentKey {
    static let defaultValue: Bool = false
}

extension EnvironmentValues {
    /// Leading inset injected by the window shell for whichever top bar sits in
    /// the top-left corner while the left sidebar is collapsed.
    var qmxTopLeadingClearance: CGFloat {
        get { self[QMXTopLeadingClearanceKey.self] }
        set { self[QMXTopLeadingClearanceKey.self] = newValue }
    }

    /// True while a modal overlay (e.g. Workspace ⌘K command palette) is presented
    /// and background text composers must not accept focus, key equivalents, or paste.
    var qmxBackgroundInputLocked: Bool {
        get { self[QMXBackgroundInputLockedKey.self] }
        set { self[QMXBackgroundInputLockedKey.self] = newValue }
    }
}

private struct QMXTopBarLeadingClearanceModifier: ViewModifier {
    let base: CGFloat
    let enabled: Bool
    @Environment(\.qmxTopLeadingClearance) private var clearance

    func body(content: Content) -> some View {
        content.padding(.leading, enabled ? max(base, clearance) : base)
    }
}

extension View {
    /// Applies standard leading padding that automatically expands to clear the
    /// window traffic lights and native sidebar toggle when the sidebar is collapsed.
    func qmxTopBarLeadingClearance(base: CGFloat = 0, enabled: Bool = true) -> some View {
        modifier(QMXTopBarLeadingClearanceModifier(base: base, enabled: enabled))
    }
}

/// Canonical responsive width classes for workbench top bars and filter rows.
enum QMXWidthClass: Equatable {
    case wide     // >= 620pt usable width
    case medium   // 440..<620pt (typical 820pt minimum window with sidebar open)
    case compact  // < 440pt (narrow split pane or focus view)

    init(width: CGFloat) {
        if width >= 620 {
            self = .wide
        } else if width >= 440 {
            self = .medium
        } else {
            self = .compact
        }
    }
}

/// Fixed-height responsive bar container that measures usable width (after
/// collapsed-sidebar clearance) and provides a `QMXWidthClass` to its content.
struct QMXResponsiveBar<Content: View>: View {
    let height: CGFloat
    let leadingBase: CGFloat
    let trailingPadding: CGFloat
    let appliesClearance: Bool
    private let content: (QMXWidthClass) -> Content
    @Environment(\.qmxTopLeadingClearance) private var clearance

    init(
        height: CGFloat = QMXTheme.topbarHeight,
        leadingBase: CGFloat = 20,
        trailingPadding: CGFloat = 20,
        appliesClearance: Bool = true,
        @ViewBuilder content: @escaping (QMXWidthClass) -> Content
    ) {
        self.height = height
        self.leadingBase = leadingBase
        self.trailingPadding = trailingPadding
        self.appliesClearance = appliesClearance
        self.content = content
    }

    var body: some View {
        let leading = appliesClearance ? max(leadingBase, clearance) : leadingBase
        GeometryReader { proxy in
            let usable = max(0, proxy.size.width - leading - trailingPadding)
            content(QMXWidthClass(width: usable))
                .padding(.leading, leading)
                .padding(.trailing, trailingPadding)
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .leading)
        }
        .frame(height: height)
    }
}

/// Shared page shell for native workbench surfaces. The window shell owns traffic-light insets.
struct QMXPageScaffold<Header: View, Content: View>: View {
    private let header: Header
    private let content: Content

    init(@ViewBuilder header: () -> Header, @ViewBuilder content: () -> Content) {
        self.header = header()
        self.content = content()
    }

    var body: some View {
        ZStack {
            QMXTheme.surface
            VStack(spacing: 0) {
                header
                    .zIndex(2)
                content
                    .clipped()
            }
        }
        .clipped()
    }
}

/// Standard workbench page header: one title, optional status, optional inline
/// filter/search controls (which collapse cleanly into a sub-row on narrow widths),
/// and page-level actions.
struct QMXPageHeader<InlineControls: View, Trailing: View>: View {
    let title: String
    let statusText: String?
    let statusIsError: Bool
    private let hasInlineControls: Bool
    private let inlineControls: (QMXWidthClass) -> InlineControls
    private let trailing: Trailing
    @Environment(\.qmxTopLeadingClearance) private var clearance

    init(
        title: String,
        statusText: String? = nil,
        statusIsError: Bool = false,
        @ViewBuilder trailing: () -> Trailing
    ) where InlineControls == EmptyView {
        self.title = title
        self.statusText = statusText
        self.statusIsError = statusIsError
        self.hasInlineControls = false
        self.inlineControls = { _ in EmptyView() }
        self.trailing = trailing()
    }

    init(
        title: String,
        statusText: String? = nil,
        statusIsError: Bool = false,
        @ViewBuilder inlineControls: @escaping (QMXWidthClass) -> InlineControls,
        @ViewBuilder trailing: () -> Trailing
    ) {
        self.title = title
        self.statusText = statusText
        self.statusIsError = statusIsError
        self.hasInlineControls = true
        self.inlineControls = inlineControls
        self.trailing = trailing()
    }

    var body: some View {
        if hasInlineControls {
            let leading = max(20, clearance)
            ViewThatFits(in: .horizontal) {
                HStack(alignment: .center, spacing: QMXSpacing.ms) {
                    titleBlock(showStatus: true)
                    inlineControls(.wide)
                    trailing
                }
                .padding(.leading, leading)
                .padding(.trailing, 20)
                .frame(minWidth: 820 + leading + 20, maxWidth: .infinity, minHeight: QMXTheme.topbarHeight, maxHeight: QMXTheme.topbarHeight, alignment: .leading)
                .background(QMXTheme.surface)
                .overlay(alignment: .bottom) {
                    Rectangle().fill(QMXTheme.hairline).frame(height: 0.75)
                }

                HStack(alignment: .center, spacing: QMXSpacing.ms) {
                    titleBlock(showStatus: false)
                    inlineControls(.wide)
                    trailing
                }
                .padding(.leading, leading)
                .padding(.trailing, 20)
                .frame(minWidth: 680 + leading + 20, maxWidth: .infinity, minHeight: QMXTheme.topbarHeight, maxHeight: QMXTheme.topbarHeight, alignment: .leading)
                .background(QMXTheme.surface)
                .overlay(alignment: .bottom) {
                    Rectangle().fill(QMXTheme.hairline).frame(height: 0.75)
                }

                VStack(spacing: 0) {
                    QMXResponsiveBar(height: QMXTheme.topbarHeight, leadingBase: 20, trailingPadding: 20) { widthClass in
                        HStack(alignment: .center, spacing: QMXSpacing.ms) {
                            titleBlock(showStatus: widthClass != .compact)
                            Spacer(minLength: QMXSpacing.sm)
                            trailing
                        }
                    }
                    Rectangle().fill(QMXTheme.hairline).frame(height: 0.5)
                    QMXResponsiveBar(height: 42, leadingBase: 20, trailingPadding: 20, appliesClearance: false) { widthClass in
                        inlineControls(widthClass)
                    }
                }
                .background(QMXTheme.surface)
                .overlay(alignment: .bottom) {
                    Rectangle().fill(QMXTheme.hairline).frame(height: 0.75)
                }
            }
        } else {
            QMXResponsiveBar(height: QMXTheme.topbarHeight, leadingBase: 20, trailingPadding: 20) { widthClass in
                HStack(alignment: .center, spacing: QMXSpacing.ms) {
                    titleBlock(showStatus: widthClass != .compact)
                    Spacer(minLength: QMXSpacing.sm)
                    trailing
                }
            }
            .background(QMXTheme.surface)
            .overlay(alignment: .bottom) {
                Rectangle().fill(QMXTheme.hairline).frame(height: 0.75)
            }
        }
    }

    @ViewBuilder
    private func titleBlock(showStatus: Bool) -> some View {
        HStack(spacing: QMXSpacing.sm) {
            Text(title)
                .font(QMXTypography.pageTitle)
                .foregroundStyle(QMXTheme.textPrimary)
                .lineLimit(1)
                .fixedSize(horizontal: true, vertical: false)
            if let statusText, showStatus {
                HStack(spacing: QMXSpacing.xs) {
                    Circle()
                        .fill(statusIsError ? QMXTheme.danger : QMXTheme.success)
                        .frame(width: 5, height: 5)
                    Text(statusText)
                        .font(QMXTypography.caption)
                        .foregroundStyle(statusIsError ? QMXTheme.danger : QMXTheme.textSecondary)
                        .lineLimit(1)
                }
            }
        }
    }
}

/// Standard header for panes inside a split workbench surface.
struct QMXPaneHeader<Leading: View, Trailing: View>: View {
    private let leading: Leading
    private let trailing: Trailing

    init(@ViewBuilder leading: () -> Leading, @ViewBuilder trailing: () -> Trailing) {
        self.leading = leading()
        self.trailing = trailing()
    }

    var body: some View {
        HStack(spacing: QMXSpacing.sm) {
            leading
            Spacer(minLength: QMXSpacing.sm)
            trailing
        }
        .padding(.horizontal, QMXSpacing.md)
        .frame(height: 52)
        .background(QMXTheme.listSurface)
        .overlay(alignment: .bottom) {
            Rectangle().fill(QMXTheme.driveListDivider).frame(height: 0.75)
        }
    }
}

/// Standard native editing sheet with a stable header, scrolling body, and explicit actions.
struct QMXSheetScaffold<Actions: View, Content: View>: View {
    let title: String
    let subtitle: String
    let indexLabel: String
    private let actions: Actions
    private let content: Content

    init(
        title: String,
        subtitle: String,
        indexLabel: String,
        @ViewBuilder actions: () -> Actions,
        @ViewBuilder content: () -> Content
    ) {
        self.title = title
        self.subtitle = subtitle
        self.indexLabel = indexLabel
        self.actions = actions()
        self.content = content()
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: QMXSpacing.sm) {
                Text(indexLabel)
                    .font(QMXTypography.monoLabel)
                    .foregroundStyle(QMXTheme.accent)
                    .padding(.horizontal, 7)
                    .padding(.vertical, 3)
                    .background(RoundedRectangle(cornerRadius: QMXTheme.keycapRadius).fill(QMXTheme.accentSoft))
                VStack(alignment: .leading, spacing: 1) {
                    Text(title)
                        .font(QMXTypography.cardTitle)
                        .foregroundStyle(QMXTheme.textPrimary)
                    Text(subtitle)
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                Spacer()
                actions
            }
            .padding(.horizontal, 20)
            .frame(height: 56)
            .background(QMXTheme.listSurface)

            Divider().opacity(0.6)

            ScrollView {
                content
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(20)
            }
            .background(QMXTheme.surface)
        }
        .frame(width: 520, height: 420)
    }
}
