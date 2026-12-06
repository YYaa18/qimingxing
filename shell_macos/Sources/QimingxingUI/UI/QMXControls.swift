import SwiftUI

/// Frosted glass capsule chrome aligned with Docs/Sheets browse toolbars.
extension View {
    func qmxGlassCapsule(height: CGFloat = 32) -> some View {
        self
            .frame(height: height)
            .background(
                Capsule(style: .continuous)
                    .fill(QMXTheme.driveGlassTrack)
            )
            .overlay(
                Capsule(style: .continuous)
                    .strokeBorder(QMXTheme.driveGlassBorder, lineWidth: 0.75)
            )
    }
}

/// Adaptive frosted-glass search field aligned with Docs/Sheets toolbars:
/// wide/medium show an inline capsule input; compact collapses into a popover button.
struct QMXAdaptiveSearchControl: View {
    @Binding var text: String
    let placeholder: String
    let widthClass: QMXWidthClass
    var wideWidth: CGFloat = 196
    var mediumWidth: CGFloat = 128
    @State private var showPopover = false

    var body: some View {
        if widthClass == .compact {
            Button {
                showPopover.toggle()
            } label: {
                ZStack(alignment: .topTrailing) {
                    Image(systemName: "magnifyingglass")
                        .font(QMXTypography.caption)
                        .foregroundStyle(text.isEmpty ? QMXTheme.textSecondary : QMXTheme.accent)
                        .frame(width: 32, height: 32)
                    if !text.isEmpty {
                        Circle()
                            .fill(QMXTheme.accent)
                            .frame(width: 5, height: 5)
                            .offset(x: -5, y: 6)
                    }
                }
                .contentShape(Circle())
            }
            .buttonStyle(.plain)
            .qmxGlassCapsule(height: 32)
            .help(placeholder)
            .accessibilityLabel(placeholder)
            .popover(isPresented: $showPopover, arrowEdge: .bottom) {
                HStack(spacing: QMXSpacing.sm) {
                    Image(systemName: "magnifyingglass")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                    TextField(placeholder, text: $text)
                        .textFieldStyle(.plain)
                        .font(QMXTypography.body)
                        .foregroundStyle(QMXTheme.textPrimary)
                    if !text.isEmpty {
                        Button {
                            text = ""
                        } label: {
                            Image(systemName: "xmark.circle.fill")
                                .foregroundStyle(QMXTheme.textTertiary)
                        }
                        .buttonStyle(.plain)
                    }
                }
                .padding(.horizontal, QMXSpacing.ms)
                .frame(width: 240, height: 36)
            }
        } else {
            let targetWidth = widthClass == .wide ? wideWidth : mediumWidth
            HStack(spacing: 7) {
                Image(systemName: "magnifyingglass")
                    .font(QMXTypography.caption)
                    .foregroundStyle(QMXTheme.textTertiary)
                TextField(placeholder, text: $text)
                    .textFieldStyle(.plain)
                    .font(QMXTypography.body)
                    .foregroundStyle(QMXTheme.textPrimary)
                if !text.isEmpty {
                    Button {
                        text = ""
                    } label: {
                        Image(systemName: "xmark.circle.fill")
                            .foregroundStyle(QMXTheme.textTertiary)
                            .frame(width: 16, height: 16)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("清空搜索")
                }
            }
            .padding(.horizontal, 12)
            .frame(width: targetWidth)
            .qmxGlassCapsule(height: 32)
        }
    }
}

/// Standard compact search field for workbench toolbars.
struct QMXSearchField: View {
    @Binding var text: String
    let placeholder: String
    var width: CGFloat = 210

    var body: some View {
        HStack(spacing: 7) {
            Image(systemName: "magnifyingglass")
                .font(QMXTypography.caption)
                .foregroundStyle(QMXTheme.textTertiary)
            TextField(placeholder, text: $text)
                .textFieldStyle(.plain)
                .font(QMXTypography.body)
                .foregroundStyle(QMXTheme.textPrimary)
            if !text.isEmpty {
                Button {
                    text = ""
                } label: {
                    Image(systemName: "xmark.circle.fill")
                        .foregroundStyle(QMXTheme.textTertiary)
                        .frame(width: 16, height: 16)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("清空搜索")
            }
        }
        .padding(.horizontal, 10)
        .frame(width: width, height: 30)
        .background(
            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                .fill(QMXTheme.driveGlassTrack)
        )
        .overlay(
            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
        )
    }
}

/// Standard compact segmented picker. Values remain the caller's domain type.
struct QMXSegmentedControl<Value: Hashable>: View {
    enum Style {
        case segmented
        case toolbar
    }

    let options: [(value: Value, title: String)]
    @Binding var selection: Value
    var style: Style = .segmented

    init(options: [(value: Value, title: String)], selection: Binding<Value>, style: Style = .segmented) {
        self.options = options
        self._selection = selection
        self.style = style
    }

    var body: some View {
        switch style {
        case .segmented:
            segmentedBody
        case .toolbar:
            toolbarBody
        }
    }

    private var segmentedBody: some View {
        HStack(spacing: 2) {
            ForEach(Array(options.enumerated()), id: \.offset) { _, option in
                optionButton(option, activeStyle: .segmented)
            }
        }
        .padding(3)
        .background(
            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                .fill(QMXTheme.driveGlassTrack)
        )
        .overlay(
            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
        )
    }

    private var toolbarBody: some View {
        HStack(spacing: 2) {
            ForEach(Array(options.enumerated()), id: \.offset) { _, option in
                optionButton(option, activeStyle: .toolbar)
            }
        }
        .padding(3)
        .qmxGlassCapsule(height: 32)
    }

    private func optionButton(_ option: (value: Value, title: String), activeStyle: Style) -> some View {
        let active = selection == option.value
        return Button {
            withAnimation(.qmxSnap) {
                selection = option.value
            }
        } label: {
            Text(option.title)
                .font(QMXTypography.label)
                .foregroundStyle(active ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                .padding(.horizontal, active ? 11 : 10)
                .frame(height: 26)
                .background {
                    if active && activeStyle == .toolbar {
                        Capsule(style: .continuous)
                            .fill(QMXTheme.driveGlassControlActive)
                            .overlay(Capsule().fill(QMXTheme.accent.opacity(0.11)))
                            .overlay(
                                Capsule()
                                    .strokeBorder(QMXTheme.accent.opacity(0.52), lineWidth: 0.9)
                            )
                            .shadow(color: QMXTheme.accent.opacity(0.22), radius: 6, y: 1)
                    } else if active {
                        RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                            .fill(QMXTheme.driveGlassControlActive)
                    }
                }
                .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(active ? .isSelected : [])
    }
}

/// Labeled compact input used by native editing sheets.
struct QMXInputField: View {
    let label: String
    let placeholder: String
    @Binding var text: String
    var mono = false
    var disabled = false

    var body: some View {
        VStack(alignment: .leading, spacing: 5) {
            Text(label)
                .font(QMXTypography.label)
                .foregroundStyle(QMXTheme.textSecondary)
            TextField(placeholder, text: $text)
                .textFieldStyle(.plain)
                .font(mono ? QMXTypography.monoLabel : QMXTypography.body)
                .foregroundStyle(disabled ? QMXTheme.textTertiary : QMXTheme.textPrimary)
                .disabled(disabled)
                .padding(.horizontal, 10)
                .frame(height: 32)
                .qmxField()
        }
    }
}

/// Labeled bounded numeric stepper used by compact configuration forms.
struct QMXStepperRow: View {
    let label: String
    @Binding var value: Int
    let range: ClosedRange<Int>
    let step: Int

    var body: some View {
        let valueBinding = $value
        HStack(spacing: QMXSpacing.ms) {
            Text(label)
                .font(QMXTypography.body)
                .foregroundStyle(QMXTheme.textPrimary)
            Spacer()
            HStack(spacing: 0) {
                Button {
                    let next = max(range.lowerBound, valueBinding.wrappedValue - step)
                    valueBinding.wrappedValue = next
                } label: {
                    Text("−")
                        .font(QMXTypography.body)
                        .foregroundStyle(QMXTheme.textSecondary)
                        .frame(width: 28, height: 26)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("减小\(label)")

                Text("\(value)")
                    .font(QMXTypography.monoValue)
                    .monospacedDigit()
                    .foregroundStyle(QMXTheme.textPrimary)
                    .frame(minWidth: 36)
                    .frame(height: 26)
                    .overlay(alignment: .leading) { Rectangle().fill(QMXTheme.hairline).frame(width: 0.5) }
                    .overlay(alignment: .trailing) { Rectangle().fill(QMXTheme.hairline).frame(width: 0.5) }

                Button {
                    let next = min(range.upperBound, valueBinding.wrappedValue + step)
                    valueBinding.wrappedValue = next
                } label: {
                    Text("+")
                        .font(QMXTypography.body)
                        .foregroundStyle(QMXTheme.textSecondary)
                    .frame(width: 28, height: 26)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("增大\(label)")
            }
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill(QMXTheme.quickEntryKeycapFill)
            )
            .overlay(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .strokeBorder(QMXTheme.hairline, lineWidth: 0.75)
            )
        }
    }
}

/// Right-aligned user message surface for native co-builder conversations.
struct QMXUserMessageBubble: View {
    let modeIcon: String
    let modeLabel: String
    let text: String

    var body: some View {
        HStack {
            Spacer(minLength: 36)
            VStack(alignment: .trailing, spacing: QMXSpacing.xs) {
                HStack(spacing: QMXSpacing.xs) {
                    Image(systemName: modeIcon)
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                    Text(modeLabel)
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                Text(text)
                    .font(QMXTypography.body)
                    .foregroundStyle(QMXTheme.textPrimary)
                    .lineSpacing(3)
                    .padding(.horizontal, QMXSpacing.ms)
                    .padding(.vertical, 9)
                    .background(
                        RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                            .fill(QMXTheme.quickEntryPillFillActive)
                    )
                    .overlay(
                        RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                            .strokeBorder(QMXTheme.borderSubtle, lineWidth: 0.5)
                    )
            }
        }
    }
}

/// Shared card surface with optional interaction. Business views supply content, not chrome.
struct QMXCardContainer<Content: View>: View {
    let isHighlighted: Bool
    let isSelected: Bool
    let isUpdated: Bool
    let isDashed: Bool
    let isError: Bool
    let action: (() -> Void)?
    private let accessory: AnyView?
    private let content: Content
    @State private var isHovered = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    init(
        isHighlighted: Bool = false,
        isSelected: Bool = false,
        isUpdated: Bool = false,
        isDashed: Bool = false,
        isError: Bool = false,
        action: (() -> Void)? = nil,
        @ViewBuilder content: () -> Content
    ) {
        self.isHighlighted = isHighlighted
        self.isSelected = isSelected
        self.isUpdated = isUpdated
        self.isDashed = isDashed
        self.isError = isError
        self.action = action
        self.accessory = nil
        self.content = content()
    }

    /// Interactive card with an independent accessory, such as a toggle, outside the Button subtree.
    init(
        action: @escaping () -> Void,
        @ViewBuilder accessory: () -> AnyView,
        @ViewBuilder content: () -> Content
    ) {
        self.isHighlighted = false
        self.isSelected = false
        self.isUpdated = false
        self.isDashed = false
        self.isError = false
        self.action = action
        self.accessory = accessory()
        self.content = content()
    }

    var body: some View {
        if let action {
            Button(action: action) { card }
                .buttonStyle(.plain)
                .accessibilityAddTraits(isSelected ? .isSelected : [])
                .overlay(alignment: .topTrailing) {
                    if let accessory {
                        accessory.padding(QMXSpacing.ms)
                    }
                }
        } else {
            card
        }
    }

    private var card: some View {
        content
            .padding(QMXSpacing.md)
            .frame(maxWidth: .infinity, alignment: .topLeading)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                    .fill((isHovered || isHighlighted) ? QMXTheme.cardSurfaceHover : QMXTheme.cardSurface)
            )
            .overlay(
                RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous)
                    .strokeBorder(
                        isUpdated ? QMXTheme.success : (isError ? QMXTheme.danger : (isSelected || isHovered ? QMXTheme.cardBorderHover : QMXTheme.cardBorder)),
                        style: StrokeStyle(lineWidth: isUpdated ? 1.25 : 0.75, dash: isDashed ? [5, 4] : [])
                    )
            )
            .contentShape(RoundedRectangle(cornerRadius: QMXTheme.cardRadius, style: .continuous))
            .onHover { hovering in
                withAnimation(reduceMotion ? nil : .easeOut(duration: 0.14)) {
                    isHovered = hovering
                }
            }
    }
}
