import SwiftUI

/// Quiet precision recessed capsule chrome aligned across all workbench spaces (borderless soft trough).
extension View {
    func qmxGlassCapsule(height: CGFloat = 30) -> some View {
        self
            .frame(height: height)
            .background(
                Capsule(style: .continuous)
                    .fill(QMXTheme.driveGlassTrack)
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
                        .frame(width: 30, height: 30)
                    if !text.isEmpty {
                        Circle()
                            .fill(QMXTheme.accent)
                            .frame(width: 5, height: 5)
                            .offset(x: -5, y: 6)
                    }
                }
                .contentShape(Capsule(style: .continuous))
            }
            .buttonStyle(.plain)
            .qmxGlassCapsule(height: 30)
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
            .padding(.horizontal, 10)
            .frame(width: targetWidth)
            .qmxGlassCapsule(height: 30)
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
        .padding(.horizontal, 12)
        .frame(width: width, height: 30)
        .background(
            Capsule(style: .continuous)
                .fill(QMXTheme.driveGlassTrack)
        )
    }
}

/// Shared icon-only Grid/List toggle pill aligned between Docs/Sheets and Veins toolbars.
struct QMXViewModeToggle<Value: Hashable>: View {
    let options: [(value: Value, icon: String, help: String)]
    @Binding var selection: Value

    @State private var hoveredValue: Value? = nil
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        HStack(spacing: 2) {
            ForEach(Array(options.enumerated()), id: \.offset) { _, option in
                let active = selection == option.value
                let hovered = hoveredValue == option.value
                Button {
                    withAnimation(reduceMotion ? nil : .qmxSnap) {
                        selection = option.value
                    }
                } label: {
                    Image(systemName: option.icon)
                        .font(QMXTypography.label)
                        .foregroundStyle(
                            active
                                ? QMXTheme.textPrimary
                                : (hovered ? QMXTheme.textSecondary : QMXTheme.textTertiary)
                        )
                        .frame(width: 28, height: 24)
                        .background(
                            Capsule(style: .continuous)
                                .fill(
                                    active
                                        ? QMXTheme.driveGlassControlActive
                                        : (hovered ? QMXTheme.sidebarHoverRow : .clear)
                                )
                                .shadow(
                                    color: active ? QMXTheme.driveGlassActiveShadow : .clear,
                                    radius: 2,
                                    y: 0.75
                                )
                        )
                        .contentShape(Capsule(style: .continuous))
                }
                .buttonStyle(.plain)
                .help(option.help)
                .accessibilityLabel(option.help)
                .accessibilityAddTraits(active ? .isSelected : [])
                .onHover { inside in
                    hoveredValue = inside ? option.value : (hoveredValue == option.value ? nil : hoveredValue)
                }
            }
        }
        .padding(.horizontal, 3)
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

    @State private var hoveredIndex: Int? = nil
    @Namespace private var thumbNamespace
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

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
            ForEach(Array(options.enumerated()), id: \.offset) { idx, option in
                optionButton(option, index: idx)
            }
        }
        .padding(3)
        .background(
            Capsule(style: .continuous)
                .fill(QMXTheme.driveGlassTrack)
        )
    }

    private var toolbarBody: some View {
        HStack(spacing: 2) {
            ForEach(Array(options.enumerated()), id: \.offset) { idx, option in
                optionButton(option, index: idx)
            }
        }
        .padding(2)
        .qmxGlassCapsule(height: 30)
    }

    private func optionButton(_ option: (value: Value, title: String), index: Int) -> some View {
        let active = selection == option.value
        let hovered = hoveredIndex == index
        return Button {
            withAnimation(reduceMotion ? nil : .qmxSnap) {
                selection = option.value
            }
        } label: {
            Text(option.title)
                .font(QMXTypography.label)
                .fontWeight(active ? .semibold : .medium)
                .foregroundStyle(
                    active
                        ? QMXTheme.textPrimary
                        : (hovered ? QMXTheme.textPrimary.opacity(0.86) : QMXTheme.textSecondary)
                )
                .padding(.horizontal, 11)
                .frame(height: 26)
                .background {
                    if active {
                        Capsule(style: .continuous)
                            .fill(QMXTheme.driveGlassControlActive)
                            .shadow(color: QMXTheme.driveGlassActiveShadow, radius: 2, y: 0.75)
                            .matchedGeometryEffect(id: "qmxSegmentedThumb", in: thumbNamespace)
                    }
                }
                .contentShape(Capsule(style: .continuous))
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(active ? .isSelected : [])
        .onHover { inside in
            hoveredIndex = inside ? index : (hoveredIndex == index ? nil : hoveredIndex)
        }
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
    let actionAccessibilityLabel: String?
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
        actionAccessibilityLabel: String? = nil,
        @ViewBuilder content: () -> Content
    ) {
        self.isHighlighted = isHighlighted
        self.isSelected = isSelected
        self.isUpdated = isUpdated
        self.isDashed = isDashed
        self.isError = isError
        self.action = action
        self.actionAccessibilityLabel = actionAccessibilityLabel
        self.accessory = nil
        self.content = content()
    }

    /// Interactive card with an independent accessory, such as a toggle, outside the Button subtree.
    init(
        action: @escaping () -> Void,
        actionAccessibilityLabel: String? = nil,
        @ViewBuilder accessory: () -> AnyView,
        @ViewBuilder content: () -> Content
    ) {
        self.isHighlighted = false
        self.isSelected = false
        self.isUpdated = false
        self.isDashed = false
        self.isError = false
        self.action = action
        self.actionAccessibilityLabel = actionAccessibilityLabel
        self.accessory = accessory()
        self.content = content()
    }

    var body: some View {
        if let action {
            ZStack(alignment: .topTrailing) {
                Button(action: action) { card }
                    .buttonStyle(.plain)
                    .accessibilityAddTraits(isSelected ? .isSelected : [])
                    .modifier(OptionalAccessibilityLabelModifier(label: actionAccessibilityLabel))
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

private struct OptionalAccessibilityLabelModifier: ViewModifier {
    let label: String?

    func body(content: Content) -> some View {
        if let label, !label.isEmpty {
            content.accessibilityLabel(label)
        } else {
            content
        }
    }
}

// MARK: - Unified Custom Dropdown Button & Popover Panel

struct QMXDropdownOption: Identifiable {
    let id: String
    let title: String
    var subtitle: String? = nil
    var icon: String? = nil
    var iconColor: Color? = nil
    var shortcut: String? = nil
    var isSelected: Bool = false
    var isDestructive: Bool = false
    var isDisabled: Bool = false
    var isDividerBefore: Bool = false
    let action: () -> Void
}

/// Custom QMX-styled trigger button with a crisp bespoke dropdown popover,
/// avoiding macOS SwiftUI `Menu` falling back to unstyled system AppKit bezels.
struct QMXDropdownButton<Label: View>: View {
    let variant: QMXButtonVariant
    let options: [QMXDropdownOption]
    var arrowEdge: Edge = .bottom
    var minMenuWidth: CGFloat = 188
    var showChevron: Bool = true
    var customTint: Color? = nil
    var customFill: Color? = nil
    var showBorder: Bool = true
    var useCapsule: Bool = false
    var hoverFill: Color? = nil
    var onDismiss: (() -> Void)? = nil
    @ViewBuilder let label: () -> Label

    @State private var isPresented = false
    @State private var isHovering = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        Group {
            if let customTint, let customFill {
                let activeFill = hoverFill ?? QMXTheme.surfaceMuted.opacity(0.78)
                let fill = (isHovering || isPresented) ? activeFill : customFill
                let border = isPresented ? QMXTheme.cardBorderHover : QMXTheme.hairline
                Button {
                    isPresented.toggle()
                } label: {
                    HStack(spacing: 5) {
                        label()
                        if showChevron {
                            Image(systemName: "chevron.down")
                                .font(.system(size: 9.5, weight: .semibold))
                                .opacity(0.72)
                                .rotationEffect(.degrees(isPresented ? 180 : 0))
                        }
                    }
                    .foregroundStyle(customTint)
                    .padding(.horizontal, 9)
                    .frame(height: 28)
                    .background {
                        if useCapsule {
                            Capsule(style: .continuous).fill(fill)
                        } else {
                            RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous).fill(fill)
                        }
                    }
                    .overlay {
                        if showBorder {
                            if useCapsule {
                                Capsule(style: .continuous).strokeBorder(border, lineWidth: 0.75)
                            } else {
                                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                                    .strokeBorder(border, lineWidth: 0.75)
                            }
                        }
                    }
                    .contentShape(
                        useCapsule
                            ? AnyShape(Capsule(style: .continuous))
                            : AnyShape(RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous))
                    )
                }
                .buttonStyle(TactileButtonStyle(haptic: nil))
                .onHover { hovering in
                    withAnimation(reduceMotion ? nil : .easeOut(duration: 0.14)) {
                        isHovering = hovering
                    }
                }
            } else {
                Button {
                    isPresented.toggle()
                } label: {
                    HStack(spacing: 5) {
                        label()
                        if showChevron && variant != .icon {
                            Image(systemName: "chevron.down")
                                .font(.system(size: 9.5, weight: .semibold))
                                .opacity(variant == .prominent ? 0.75 : 0.65)
                                .rotationEffect(.degrees(isPresented ? 180 : 0))
                        }
                    }
                }
                .buttonStyle(QMXButtonStyle(variant: variant, isActive: isPresented && variant == .icon))
            }
        }
        .animation(reduceMotion ? nil : .easeOut(duration: 0.16), value: isPresented)
        .popover(isPresented: $isPresented, arrowEdge: arrowEdge) {
            QMXDropdownPanel(
                options: options,
                minWidth: minMenuWidth,
                onSelect: { option in
                    isPresented = false
                    option.action()
                }
            )
        }
        .onChange(of: isPresented) { presented in
            if !presented { onDismiss?() }
        }
    }
}

/// Full-width form select dropdown backed by the unified QMXDropdownPanel popover.
/// Replaces macOS native blue-chevron `Picker(.menu)` in settings and configuration forms.
struct QMXSelectField<Value: Hashable>: View {
    @Binding var selection: Value
    let options: [(value: Value, title: String)]
    var placeholder: String = "请选择"
    var arrowEdge: Edge = .bottom
    var minMenuWidth: CGFloat = 180
    var height: CGFloat = 30

    @State private var isPresented = false
    @State private var isHovering = false
    @Environment(\.isEnabled) private var isEnabled
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private var selectedTitle: String {
        options.first(where: { $0.value == selection })?.title ?? placeholder
    }

    private var isPlaceholder: Bool {
        options.first(where: { $0.value == selection }) == nil
    }

    var body: some View {
        Button {
            isPresented.toggle()
        } label: {
            HStack(spacing: 6) {
                Text(selectedTitle)
                    .font(QMXTypography.body)
                    .foregroundStyle(
                        !isEnabled
                            ? QMXTheme.textTertiary
                            : (isPlaceholder ? QMXTheme.textTertiary : QMXTheme.textPrimary)
                    )
                    .lineLimit(1)
                    .truncationMode(.middle)
                Spacer(minLength: 4)
                Image(systemName: "chevron.down")
                    .font(.system(size: 9.5, weight: .semibold))
                    .foregroundStyle(isEnabled ? QMXTheme.textSecondary : QMXTheme.textTertiary)
                    .rotationEffect(.degrees(isPresented ? 180 : 0))
            }
            .padding(.horizontal, 10)
            .frame(height: height)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill(isHovering && isEnabled ? QMXTheme.surfaceMuted.opacity(0.65) : QMXTheme.field)
            )
            .overlay(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .strokeBorder(
                        isPresented
                            ? QMXTheme.accent
                            : (isHovering && isEnabled ? QMXTheme.cardBorderHover : QMXTheme.borderSubtle),
                        lineWidth: isPresented ? 1 : 0.75
                    )
            )
            .contentShape(RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous))
        }
        .buttonStyle(.plain)
        .opacity(isEnabled ? 1 : 0.55)
        .onHover { hovering in
            withAnimation(reduceMotion ? nil : .easeOut(duration: 0.14)) {
                isHovering = hovering
            }
        }
        .animation(reduceMotion ? nil : .easeOut(duration: 0.16), value: isPresented)
        .popover(isPresented: $isPresented, arrowEdge: arrowEdge) {
            let mapped = options.enumerated().map { idx, item in
                QMXDropdownOption(
                    id: "opt-\(idx)",
                    title: item.title,
                    isSelected: item.value == selection,
                    action: { selection = item.value }
                )
            }
            QMXDropdownPanel(
                options: mapped,
                minWidth: minMenuWidth,
                onSelect: { option in
                    isPresented = false
                    option.action()
                }
            )
        }
    }
}

private struct QMXDropdownPanel: View {
    let options: [QMXDropdownOption]
    let minWidth: CGFloat
    let onSelect: (QMXDropdownOption) -> Void

    private var rowsContent: some View {
        VStack(alignment: .leading, spacing: 2) {
            ForEach(options) { option in
                if option.isDividerBefore {
                    Rectangle()
                        .fill(QMXTheme.hairline)
                        .frame(height: 0.75)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 4)
                }
                QMXDropdownRow(option: option) {
                    onSelect(option)
                }
            }
        }
        .padding(6)
    }

    var body: some View {
        Group {
            if options.count > 10 {
                ScrollView(.vertical, showsIndicators: true) {
                    rowsContent
                }
                .frame(height: min(CGFloat(options.count) * 32 + 12, 332))
            } else {
                rowsContent
            }
        }
        .frame(minWidth: minWidth)
        .background(QMXTheme.cardSurface)
    }
}

private struct QMXDropdownRow: View {
    let option: QMXDropdownOption
    let action: () -> Void
    @State private var isHovered = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        Button(action: action) {
            HStack(spacing: 9) {
                if let icon = option.icon {
                    Image(systemName: icon)
                        .font(.system(size: 13, weight: .regular))
                        .foregroundStyle(
                            option.isDisabled
                                ? QMXTheme.textTertiary
                                : (option.isDestructive
                                    ? QMXTheme.danger
                                    : (option.iconColor ?? (option.isSelected ? QMXTheme.accent : QMXTheme.textSecondary)))
                        )
                        .frame(width: 17, height: 17)
                }

                VStack(alignment: .leading, spacing: 1) {
                    Text(option.title)
                        .font(QMXTypography.body)
                        .fontWeight(option.isSelected ? .semibold : .medium)
                        .foregroundStyle(
                            option.isDisabled
                                ? QMXTheme.textTertiary
                                : (option.isDestructive ? QMXTheme.danger : QMXTheme.textPrimary)
                        )
                        .lineLimit(1)
                    if let subtitle = option.subtitle, !subtitle.isEmpty {
                        Text(subtitle)
                            .font(QMXTypography.caption)
                            .foregroundStyle(QMXTheme.textTertiary)
                            .lineLimit(1)
                    }
                }

                Spacer(minLength: 12)

                if option.isSelected {
                    Image(systemName: "checkmark")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(QMXTheme.accent)
                } else if let shortcut = option.shortcut, !shortcut.isEmpty {
                    Text(shortcut)
                        .font(QMXTypography.monoLabel)
                        .foregroundStyle(QMXTheme.textTertiary)
                }
            }
            .padding(.horizontal, 10)
            .padding(.vertical, option.subtitle == nil ? 7 : 6)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill(
                        !option.isDisabled && isHovered
                            ? (option.isDestructive ? QMXTheme.dangerSoft : QMXTheme.sidebarHoverRow)
                            : .clear
                    )
            )
            .contentShape(RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous))
        }
        .buttonStyle(.plain)
        .disabled(option.isDisabled)
        .onHover { hovering in
            withAnimation(reduceMotion ? nil : .easeOut(duration: 0.12)) {
                isHovered = hovering
            }
        }
    }
}

// MARK: - Custom Styled Text Field & Multiline Text Area (Non-Native Linear/Notion Craft)

/// Polished single-line custom input with `.plain` textFieldStyle, subtle hover elevation,
/// optional leading icon, clear button, and soft custom focus ring (no ugly native macOS bezel/halo).
struct QMXStyledTextField: View {
    let placeholder: String
    @Binding var text: String
    var icon: String? = nil
    var font: Font = QMXTypography.body
    var height: CGFloat = 36
    var accentColor: Color = QMXTheme.accent
    var showClearButton: Bool = true

    @FocusState private var isFocused: Bool
    @State private var isHovered = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        let radius = QMXTheme.controlRadius + 2
        let shape = RoundedRectangle(cornerRadius: radius, style: .continuous)
        HStack(spacing: 8) {
            if let icon, !icon.isEmpty {
                Image(systemName: icon)
                    .font(QMXTypography.caption)
                    .foregroundStyle(isFocused ? accentColor : QMXTheme.textTertiary)
            }
            TextField(placeholder, text: $text)
                .textFieldStyle(.plain)
                .font(font)
                .foregroundStyle(QMXTheme.textPrimary)
                .focused($isFocused)
            if showClearButton && !text.isEmpty && (isFocused || isHovered) {
                Button {
                    text = ""
                } label: {
                    Image(systemName: "xmark.circle.fill")
                        .font(QMXTypography.caption)
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                .buttonStyle(.plain)
                .help("清空")
            }
        }
        .padding(.horizontal, 12)
        .frame(height: height)
        .background(
            shape.fill(isFocused ? QMXTheme.surface : (isHovered ? QMXTheme.surfaceMuted.opacity(0.62) : QMXTheme.field))
        )
        .overlay(
            shape.strokeBorder(
                isFocused
                    ? accentColor.opacity(0.75)
                    : (isHovered ? QMXTheme.cardBorderHover : QMXTheme.borderSubtle),
                lineWidth: isFocused ? 1.5 : 0.85
            )
        )
        .shadow(color: isFocused ? accentColor.opacity(0.14) : .clear, radius: 5, y: 0)
        .contentShape(shape)
        .onTapGesture { isFocused = true }
        .onHover { inside in
            withAnimation(reduceMotion ? nil : .easeOut(duration: 0.14)) {
                isHovered = inside
            }
        }
        .animation(reduceMotion ? nil : .easeOut(duration: 0.14), value: isFocused)
    }
}

/// Polished multiline custom text area with pixel-aligned placeholder, custom surface tint,
/// and smooth focus border glow (supports neutral and warm amber note variants).
struct QMXStyledTextArea: View {
    let placeholder: String
    @Binding var text: String
    var minHeight: CGFloat = 108
    var maxHeight: CGFloat = 168
    var accentColor: Color = QMXTheme.accent
    var fillColor: Color = QMXTheme.field
    var focusedFillColor: Color = QMXTheme.surface
    var borderColor: Color = QMXTheme.borderSubtle

    @FocusState private var isFocused: Bool
    @State private var isHovered = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        let radius = QMXTheme.controlRadius + 2
        let shape = RoundedRectangle(cornerRadius: radius, style: .continuous)
        ZStack(alignment: .topLeading) {
            if text.isEmpty {
                Text(placeholder)
                    .font(QMXTypography.body)
                    .foregroundStyle(QMXTheme.textTertiary)
                    .padding(.horizontal, 15)
                    .padding(.vertical, 10)
                    .allowsHitTesting(false)
            }
            TextEditor(text: $text)
                .font(QMXTypography.body)
                .foregroundStyle(QMXTheme.textPrimary)
                .scrollContentBackground(.hidden)
                .focused($isFocused)
                .padding(.horizontal, 10)
                .padding(.vertical, 8)
                .frame(minHeight: minHeight, maxHeight: maxHeight)
        }
        .background(
            shape.fill(isFocused ? focusedFillColor : fillColor)
        )
        .overlay(
            shape.strokeBorder(
                isFocused
                    ? accentColor.opacity(0.75)
                    : (isHovered ? accentColor.opacity(0.35) : borderColor),
                lineWidth: isFocused ? 1.5 : 0.9
            )
        )
        .shadow(color: isFocused ? accentColor.opacity(0.13) : .clear, radius: 5, y: 0)
        .contentShape(shape)
        .onTapGesture { isFocused = true }
        .onHover { inside in
            withAnimation(reduceMotion ? nil : .easeOut(duration: 0.14)) {
                isHovered = inside
            }
        }
        .animation(reduceMotion ? nil : .easeOut(duration: 0.14), value: isFocused)
    }
}
