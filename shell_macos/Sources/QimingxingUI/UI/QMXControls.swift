import SwiftUI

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
    let options: [(value: Value, title: String)]
    @Binding var selection: Value

    var body: some View {
        HStack(spacing: 2) {
            ForEach(Array(options.enumerated()), id: \.offset) { _, option in
                let active = selection == option.value
                Button {
                    withAnimation(.qmxSnap) {
                        selection = option.value
                    }
                } label: {
                    Text(option.title)
                        .font(QMXTypography.label)
                        .foregroundStyle(active ? QMXTheme.textPrimary : QMXTheme.textSecondary)
                        .padding(.horizontal, 11)
                        .frame(height: 26)
                        .background(
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                .fill(active ? QMXTheme.driveGlassControlActive : .clear)
                        )
                }
                .buttonStyle(.plain)
                .accessibilityAddTraits(active ? .isSelected : [])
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
    let modeLabel: String
    let text: String

    var body: some View {
        HStack {
            Spacer(minLength: 36)
            VStack(alignment: .trailing, spacing: QMXSpacing.xs) {
                Text(modeLabel)
                    .font(QMXTypography.monoLabel)
                    .foregroundStyle(QMXTheme.textTertiary)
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
