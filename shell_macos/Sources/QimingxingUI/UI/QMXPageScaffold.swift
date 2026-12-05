import SwiftUI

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
            DriveBlueprintBackdrop(accentColor: QMXTheme.accent)
            VStack(spacing: 0) {
                header
                content
            }
        }
        .clipped()
    }
}

/// Standard workbench page header: one title, optional status, and page-level actions.
struct QMXPageHeader<Trailing: View>: View {
    let title: String
    let subtitle: String?
    let statusText: String?
    let statusIsError: Bool
    private let trailing: Trailing

    init(
        title: String,
        subtitle: String? = nil,
        statusText: String? = nil,
        statusIsError: Bool = false,
        @ViewBuilder trailing: () -> Trailing
    ) {
        self.title = title
        self.subtitle = subtitle
        self.statusText = statusText
        self.statusIsError = statusIsError
        self.trailing = trailing()
    }

    var body: some View {
        HStack(alignment: .center, spacing: QMXSpacing.ms) {
            VStack(alignment: .leading, spacing: QMXSpacing.xs) {
                HStack(spacing: QMXSpacing.sm) {
                    Text(title)
                        .font(QMXTypography.pageTitle)
                        .foregroundStyle(QMXTheme.textPrimary)
                    if let statusText {
                        HStack(spacing: QMXSpacing.xs) {
                            Circle()
                                .fill(statusIsError ? QMXTheme.danger : QMXTheme.success)
                                .frame(width: 6, height: 6)
                            Text(statusText)
                                .font(QMXTypography.monoLabel)
                                .foregroundStyle(statusIsError ? QMXTheme.danger : QMXTheme.success)
                        }
                        .padding(.horizontal, QMXSpacing.sm)
                        .padding(.vertical, 3)
                        .background(
                            Capsule().fill(statusIsError ? QMXTheme.dangerSoft : QMXTheme.successSoft)
                        )
                    }
                }
                if let subtitle {
                    Text(subtitle)
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textSecondary)
                }
            }

            Spacer(minLength: QMXSpacing.ms)
            trailing
        }
        .padding(.horizontal, QMXSpacing.pageInset)
        .padding(.top, 22)
        .padding(.bottom, QMXSpacing.md)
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
