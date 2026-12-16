import AppKit
import SwiftUI

// Quiet Native v3.0.0 ("Herdr Graphite Dark + Crisp Paper Light", 90 / 8 / 2).
// Single source of truth: design-tokens.json.
// Neutral precision instrument chrome; high-contrast monochrome CTA;
// surgical semantic dots reserved for live status and focus states.
enum QMXTheme {
    // MARK: Neutral surfaces (light: Crisp Paper / dark: Herdr Graphite)

    private static func dynamic(light: NSColor, dark: NSColor) -> Color {
        Color(nsColor: NSColor(name: nil) { appearance in
            let isDark = appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
            return isDark ? dark : light
        })
    }

    private static func hex(_ rgb: UInt32, alpha: CGFloat = 1.0) -> NSColor {
        let r = CGFloat((rgb >> 16) & 0xFF) / 255.0
        let g = CGFloat((rgb >> 8) & 0xFF) / 255.0
        let b = CGFloat(rgb & 0xFF) / 255.0
        return NSColor(srgbRed: r, green: g, blue: b, alpha: alpha)
    }

    /// Clean window base canvas matching driveCanvasBed so floating sidebar has zero color seam
    static let window = dynamic(light: hex(0xF2F3F6), dark: hex(0x121216))
    /// Secondary strips & list column (#F8F9FA / #141417)
    static let listSurface = dynamic(light: hex(0xF8F9FA), dark: hex(0x141417))
    /// Inset main reading/editing canvas (#FFFFFF / #17171A)
    static let surface = dynamic(light: hex(0xFFFFFF), dark: hex(0x17171A))
    /// Subtle elevated containers, active pills & popovers (#ECEEF0 / #1F1F24)
    static let surfaceRaised = dynamic(light: hex(0xECEEF0), dark: hex(0x1F1F24))
    /// Hover / active / muted fill (#E4E6EA / #28282E)
    static let surfaceMuted = dynamic(light: hex(0xE4E6EA), dark: hex(0x28282E))
    /// Input fields (#FFFFFF / #17171A)
    static let field = dynamic(light: hex(0xFFFFFF), dark: hex(0x17171A))
    /// Clean canvas bed behind elevated cards (pure surface, no gray wash)
    static let driveCanvasBed = dynamic(light: hex(0xFFFFFF), dark: hex(0x17171A))
    /// Elevated card surface sitting above driveCanvasBed
    static let cardSurface = dynamic(light: hex(0xFFFFFF), dark: hex(0x1C1C22))
    /// Hovered card / list-row surface (visible tint in both Light and Dark mode)
    static let cardSurfaceHover = dynamic(light: hex(0xF3F5F8), dark: hex(0x23232B))
    static let cardBorder = dynamic(
        light: hex(0x111113, alpha: 0.08),
        dark: hex(0xFFFFFF, alpha: 0.08)
    )
    static let cardBorderHover = dynamic(
        light: hex(0x111113, alpha: 0.17),
        dark: hex(0xFFFFFF, alpha: 0.16)
    )
    static let cardShadow = dynamic(
        light: hex(0x111113, alpha: 0.06),
        dark: hex(0x000000, alpha: 0.36)
    )
    /// Top tab rail & seamless attached-tab tokens
    static let tabRail = dynamic(light: hex(0xEDF0F4), dark: hex(0x141418))
    static let tabRailTint = dynamic(
        light: hex(0x111113, alpha: 0.048),
        dark: hex(0x000000, alpha: 0.26)
    )
    static let tabHoverFill = dynamic(
        light: hex(0x111113, alpha: 0.075),
        dark: hex(0xFFFFFF, alpha: 0.085)
    )
    static let tabAttachedBorder = dynamic(
        light: hex(0x111113, alpha: 0.13),
        dark: hex(0xFFFFFF, alpha: 0.13)
    )
    static let activeTabFill = dynamic(light: hex(0xFFFFFF), dark: hex(0x272731))
    static let activeTabBorder = dynamic(
        light: hex(0x111113, alpha: 0.14),
        dark: hex(0xFFFFFF, alpha: 0.15)
    )
    /// Floating Gemini-style sidebar card surface & elevation
    static let floatingSidebarFill = dynamic(
        light: hex(0xFFFFFF, alpha: 0.96),
        dark: hex(0x1B1B21, alpha: 0.96)
    )
    static let floatingSidebarBorder = dynamic(
        light: hex(0x111113, alpha: 0.08),
        dark: hex(0xFFFFFF, alpha: 0.10)
    )
    static let floatingSidebarShadow = dynamic(
        light: hex(0x111113, alpha: 0.09),
        dark: hex(0x000000, alpha: 0.48)
    )
    static let sidebarActiveRow = dynamic(light: hex(0xE9ECF1), dark: hex(0x2B2B34))
    static let sidebarHoverRow = dynamic(
        light: hex(0x111113, alpha: 0.055),
        dark: hex(0xFFFFFF, alpha: 0.065)
    )

    /// Soft recessed toolbar capsule surfaces (borderless trough + shadow-lifted active pill)
    static let driveGlassTrack = dynamic(
        light: hex(0x111113, alpha: 0.048),
        dark: hex(0xFFFFFF, alpha: 0.065)
    )
    static let driveGlassBorder = dynamic(
        light: hex(0x111113, alpha: 0.06),
        dark: hex(0xFFFFFF, alpha: 0.09)
    )
    static let driveGlassControlActive = dynamic(
        light: hex(0xFFFFFF, alpha: 1.0),
        dark: hex(0xFFFFFF, alpha: 0.14)
    )
    static let driveGlassActiveShadow = dynamic(
        light: hex(0x111113, alpha: 0.09),
        dark: hex(0x000000, alpha: 0.30)
    )
    static let driveGlassDivider = dynamic(
        light: hex(0x111113, alpha: 0.09),
        dark: hex(0xFFFFFF, alpha: 0.10)
    )
    /// Translucent smoked-glass list container & row tokens (Option 4)
    static let driveListGlassSurface = dynamic(
        light: hex(0xFFFFFF, alpha: 0.72),
        dark: hex(0x0B0C10, alpha: 0.46)
    )
    static let driveListGlassBorder = dynamic(
        light: hex(0x111113, alpha: 0.09),
        dark: hex(0xFFFFFF, alpha: 0.085)
    )
    static let driveListRowHover = dynamic(
        light: hex(0x111113, alpha: 0.045),
        dark: hex(0xFFFFFF, alpha: 0.055)
    )
    static let driveListDivider = dynamic(
        light: hex(0x111113, alpha: 0.065),
        dark: hex(0xFFFFFF, alpha: 0.06)
    )

    /// QuickEntry floating panel neutral graphite tokens (Herdr Graphite / Crisp Paper)
    static let quickEntryStripSurface = dynamic(light: hex(0xF6F7F9), dark: hex(0x121215))
    static let quickEntryKeycapFill = dynamic(
        light: hex(0x111113, alpha: 0.05),
        dark: hex(0xFFFFFF, alpha: 0.05)
    )
    static let quickEntryPillFill = dynamic(
        light: hex(0x111113, alpha: 0.065),
        dark: hex(0xFFFFFF, alpha: 0.07)
    )
    static let quickEntryPillFillActive = dynamic(
        light: hex(0x111113, alpha: 0.10),
        dark: hex(0xFFFFFF, alpha: 0.11)
    )
    static let quickEntryRowSelected = dynamic(
        light: hex(0x111113, alpha: 0.075),
        dark: hex(0xFFFFFF, alpha: 0.085)
    )
    static let quickEntryRowHover = dynamic(
        light: hex(0x111113, alpha: 0.045),
        dark: hex(0xFFFFFF, alpha: 0.05)
    )

    static let hairline = dynamic(
        light: hex(0x18181B, alpha: 0.07),
        dark: hex(0xFFFFFF, alpha: 0.065)
    )
    static let borderSubtle = dynamic(
        light: hex(0xE4E6EA),
        dark: hex(0xFFFFFF, alpha: 0.09)
    )
    static let canvasBorder = dynamic(
        light: hex(0x18181B, alpha: 0.07),
        dark: hex(0xFFFFFF, alpha: 0.075)
    )
    static let canvasTopHighlight = dynamic(
        light: hex(0xFFFFFF, alpha: 0.0),
        dark: hex(0xFFFFFF, alpha: 0.045)
    )
    static let textPrimary = dynamic(light: hex(0x111113), dark: hex(0xF5F5F7))
    static let textSecondary = dynamic(light: hex(0x3F3F46), dark: hex(0xB4B4BC))
    static let textTertiary = dynamic(light: hex(0x686873), dark: hex(0x8C8C96))

    // MARK: Primary action inversion

    static let primaryFill = dynamic(light: hex(0x18181B), dark: hex(0xEDEDEF))
    static let primaryText = dynamic(light: hex(0xFFFFFF), dark: hex(0x111113))

    // MARK: Focus accent + surgical semantic state

    static let accent = dynamic(light: hex(0x2F4F7F), dark: hex(0x60A5FA))
    static let accentSoft = dynamic(
        light: hex(0xEAEFF5),
        dark: hex(0x60A5FA, alpha: 0.14)
    )
    static let success = dynamic(light: hex(0x246340), dark: hex(0x30D158))
    static let successSoft = dynamic(
        light: hex(0xEAF2ED),
        dark: hex(0x30D158, alpha: 0.14)
    )
    static let warning = dynamic(light: hex(0xB87333), dark: hex(0xF5A524))
    static let warningSoft = dynamic(
        light: hex(0xB87333, alpha: 0.11),
        dark: hex(0xF5A524, alpha: 0.12)
    )
    static let unsavedDot = warning
    static let danger = dynamic(light: hex(0xDC2626), dark: hex(0xFF453A))
    static let dangerSoft = dynamic(
        light: hex(0xFEE2E2),
        dark: hex(0xFF453A, alpha: 0.14)
    )

    // MARK: Space Semantic Icon Colors (Crisp Paper Light / Herdr Graphite Dark)

    static let spaceToday = dynamic(light: hex(0xD97706), dark: hex(0xF5A524))
    static let spaceDocs = dynamic(light: hex(0x2563EB), dark: hex(0x60A5FA))
    static let spaceSheets = dynamic(light: hex(0x16A34A), dark: hex(0x34D399))
    static let spaceConversations = dynamic(light: hex(0x7C3AED), dark: hex(0xA78BFA))
    static let spaceArtifacts = dynamic(light: hex(0xEA580C), dark: hex(0xFB923C))
    static let spaceVeins = dynamic(light: hex(0x0284C7), dark: hex(0x38BDF8))

    // MARK: Radii & Layout constants (design-tokens.json v3.0.0)

    static let commandRadius: CGFloat = 12
    static let settingsRadius: CGFloat = 12
    static let approvalRadius: CGFloat = 12
    static let popoverRadius: CGFloat = 10
    static let cardRadius: CGFloat = 10
    static let controlRadius: CGFloat = 6
    static let keycapRadius: CGFloat = 4

    static let sidebarWidth: CGFloat = 252
    static let sidebarMinWidth: CGFloat = 220
    static let sidebarMaxWidth: CGFloat = 320
    static let listColumnWidth: CGFloat = 256
    static let topbarHeight: CGFloat = 44
    /// Leading clearance on top-edge bars when the left sidebar is collapsed,
    /// clearing the 3 traffic-light buttons plus the native toolbar sidebar toggle.
    static let collapsedSidebarLeadingClearance: CGFloat = 122
    /// Minimum leading clearance for the right-hand content bars after the sidebar is hidden;
    /// must clear both the traffic-light buttons and the native toolbar sidebar toggle.
    static let collapsedContentLeadingClearance: CGFloat = 122
    static let footerStripHeight: CGFloat = 36
    static let readingMaxWidth: CGFloat = 780
    static let readingMaxWidthCeiling: CGFloat = 800
    static let turnSpacing: CGFloat = 36

    static let isHeadlessDump: Bool = ProcessInfo.processInfo.arguments.contains("--dump-ui")
}

/// Shared SwiftUI type roles. Product-specific views should not invent new font sizes.
enum QMXTypography {
    static let documentTitle = Font.system(size: 24, weight: .bold)
    static let pageTitle = Font.system(size: 19, weight: .semibold)
    static let sectionTitle = Font.system(size: 16, weight: .semibold)
    static let rowTitle = Font.system(size: 14, weight: .semibold)
    static let cardTitle = Font.system(size: 13.5, weight: .semibold)
    static let readingBody = Font.system(size: 15)
    static let body = Font.system(size: 13)
    static let bodyMono = Font.system(size: 13, design: .monospaced)
    static let label = Font.system(size: 12, weight: .medium)
    static let caption = Font.system(size: 12)
    static let monoLabel = Font.system(size: 12, weight: .medium, design: .monospaced)
    static let monoValue = Font.system(size: 12, weight: .semibold, design: .monospaced)
    static let icon = Font.system(size: 16, weight: .semibold)
}

/// Shared spacing roles. Page gutters are product-derived layout values, not canonical tokens.
enum QMXSpacing {
    static let xs: CGFloat = 4
    static let sm: CGFloat = 8
    static let ms: CGFloat = 12
    static let md: CGFloat = 16
    static let lg: CGFloat = 24
    static let xl: CGFloat = 32
    static let pageInset: CGFloat = 28
}

enum QMXAppearanceMode: String, CaseIterable, Identifiable {
    case system
    case light
    case dark

    static let defaultsKey = "qmx.appearanceMode"

    var id: String { rawValue }

    var label: String {
        switch self {
        case .system: return "跟随系统"
        case .light: return "浅色"
        case .dark: return "深色"
        }
    }

    var nsAppearance: NSAppearance? {
        switch self {
        case .system: return nil
        case .light: return NSAppearance(named: .aqua)
        case .dark: return NSAppearance(named: .darkAqua)
        }
    }

    static var current: QMXAppearanceMode {
        let raw = UserDefaults.standard.string(forKey: defaultsKey) ?? ""
        return QMXAppearanceMode(rawValue: raw) ?? .system
    }

    @MainActor
    static func apply(_ mode: QMXAppearanceMode) {
        UserDefaults.standard.set(mode.rawValue, forKey: defaultsKey)
        let targetAppearance = mode.nsAppearance
        if let app = NSApp {
            app.appearance = targetAppearance
            for window in app.windows {
                window.appearance = targetAppearance
                window.invalidateShadow()
            }
        }
        NotificationCenter.default.post(name: .qmxAppearanceModeChanged, object: mode.rawValue)
    }

    @MainActor
    static func applySaved() {
        apply(current)
    }
}

extension View {
    func qmxCard(
        radius: CGFloat = QMXTheme.cardRadius,
        fill: Color = QMXTheme.surfaceRaised
    ) -> some View {
        self
            .background(
                RoundedRectangle(cornerRadius: radius, style: .continuous)
                    .fill(fill)
            )
            .overlay(
                RoundedRectangle(cornerRadius: radius, style: .continuous)
                    .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
            )
    }

    func qmxField(radius: CGFloat = QMXTheme.controlRadius) -> some View {
        self
            .background(
                RoundedRectangle(cornerRadius: radius, style: .continuous)
                    .fill(QMXTheme.field)
            )
            .overlay(
                RoundedRectangle(cornerRadius: radius, style: .continuous)
                    .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
            )
    }
}

// MARK: - Window material

struct VisualEffectBlur: NSViewRepresentable {
    let material: NSVisualEffectView.Material
    let blendingMode: NSVisualEffectView.BlendingMode
    let state: NSVisualEffectView.State
    let cornerRadius: CGFloat

    init(
        material: NSVisualEffectView.Material = .popover,
        blendingMode: NSVisualEffectView.BlendingMode = .behindWindow,
        state: NSVisualEffectView.State = .active,
        cornerRadius: CGFloat = 0
    ) {
        self.material = material
        self.blendingMode = blendingMode
        self.state = state
        self.cornerRadius = cornerRadius
    }

    func makeNSView(context: Context) -> NSView {
        if QMXTheme.isHeadlessDump {
            let v = NSView()
            v.wantsLayer = true
            let isLight = ProcessInfo.processInfo.arguments.contains("--light")
            let color = isLight
                ? NSColor(calibratedWhite: 0.96, alpha: 1.0)
                : NSColor(red: 0.039, green: 0.047, blue: 0.063, alpha: 1.0)
            v.layer?.backgroundColor = color.cgColor
            applyCornerRadius(to: v)
            return v
        }
        let view = NSVisualEffectView()
        view.material = material
        view.blendingMode = blendingMode
        view.state = state
        view.isEmphasized = true
        applyCornerRadius(to: view)
        return view
    }

    func updateNSView(_ nsView: NSView, context: Context) {
        applyCornerRadius(to: nsView)
        guard let ve = nsView as? NSVisualEffectView else { return }
        ve.material = material
        ve.blendingMode = blendingMode
        ve.state = state
    }

    private func applyCornerRadius(to view: NSView) {
        guard cornerRadius > 0 else { return }
        view.wantsLayer = true
        view.layer?.cornerRadius = cornerRadius
        view.layer?.cornerCurve = .continuous
        view.layer?.masksToBounds = true
    }
}

// MARK: - Brand mark

/// Bespoke calligraphic MorningStar brand mark (unified native vector).
struct MorningStarShape: Shape {
    var insetFraction: CGFloat = 0.04

    func path(in rect: CGRect) -> Path {
        // Optical bounding box of the calligraphic paths:
        // x ∈ [110, 358] (center 234, width 248)
        // y ∈ [96, 406]  (center 251, height 310)
        let usable = min(rect.width, rect.height) * max(0.1, 1.0 - insetFraction * 2.0)
        let scale = usable / 316.0
        let cx = rect.midX
        let cy = rect.midY
        func pt(_ x: CGFloat, _ y: CGFloat) -> CGPoint {
            CGPoint(x: cx + (x - 234.0) * scale, y: cy + (y - 251.0) * scale)
        }

        var p = Path()

        // Path 1: Calligraphic unclosed morning star
        p.move(to: pt(114, 176))
        p.addCurve(to: pt(168, 104), control1: pt(140, 168), control2: pt(158, 144))
        p.addCurve(to: pt(178, 104), control1: pt(170, 96), control2: pt(176, 96))
        p.addCurve(to: pt(234, 166), control1: pt(186, 142), control2: pt(200, 162))
        p.addCurve(to: pt(234, 177), control1: pt(242, 167), control2: pt(242, 174))
        p.addCurve(to: pt(186, 244), control1: pt(198, 190), control2: pt(186, 208))
        p.addCurve(to: pt(174, 244), control1: pt(186, 252), control2: pt(178, 252))
        p.addCurve(to: pt(128, 198), control1: pt(162, 214), control2: pt(148, 202))
        p.addCurve(to: pt(130, 189), control1: pt(122, 197), control2: pt(122, 190))
        p.addCurve(to: pt(178, 220), control1: pt(150, 189), control2: pt(166, 198))
        p.addCurve(to: pt(214, 170), control1: pt(180, 194), control2: pt(192, 178))
        p.addCurve(to: pt(170, 124), control1: pt(188, 164), control2: pt(176, 146))
        p.addCurve(to: pt(118, 182), control1: pt(162, 152), control2: pt(144, 172))
        p.addCurve(to: pt(114, 176), control1: pt(110, 184), control2: pt(108, 178))
        p.closeSubpath()

        // Path 2: Expressive contemplative profile
        p.move(to: pt(248, 138))
        p.addCurve(to: pt(248, 147), control1: pt(242, 137), control2: pt(242, 145))
        p.addCurve(to: pt(316, 238), control1: pt(296, 156), control2: pt(318, 194))
        p.addLine(to: pt(336, 274))
        p.addCurve(to: pt(328, 291), control1: pt(340, 282), control2: pt(338, 288))
        p.addLine(to: pt(310, 295))
        p.addCurve(to: pt(305, 324), control1: pt(305, 306), control2: pt(310, 315))
        p.addCurve(to: pt(246, 342), control1: pt(299, 340), control2: pt(276, 348))
        p.addLine(to: pt(234, 396))
        p.addCurve(to: pt(246, 398), control1: pt(232, 404), control2: pt(242, 406))
        p.addLine(to: pt(256, 356))
        p.addCurve(to: pt(320, 332), control1: pt(288, 362), control2: pt(314, 352))
        p.addCurve(to: pt(326, 305), control1: pt(326, 322), control2: pt(320, 314))
        p.addLine(to: pt(344, 301))
        p.addCurve(to: pt(352, 270), control1: pt(358, 297), control2: pt(360, 284))
        p.addLine(to: pt(334, 234))
        p.addCurve(to: pt(248, 138), control1: pt(336, 184), control2: pt(308, 144))
        p.closeSubpath()

        return p
    }

    static func makeTemplateNSImage(size: CGFloat = 19, hasBadge: Bool = false) -> NSImage {
        let iconSize = max(size, 19)
        let image = NSImage(size: NSSize(width: iconSize, height: iconSize), flipped: true) { rect in
            guard let ctx = NSGraphicsContext.current?.cgContext else { return false }
            let cgPath = MorningStarShape(insetFraction: 0.03).path(in: rect).cgPath
            ctx.setFillColor(NSColor.black.cgColor)
            ctx.setStrokeColor(NSColor.black.cgColor)
            ctx.setLineWidth(max(1.15, iconSize * 0.068))
            ctx.setLineCap(.round)
            ctx.setLineJoin(.round)
            ctx.addPath(cgPath)
            ctx.drawPath(using: .fillStroke)

            if hasBadge {
                let badgeRect = CGRect(x: rect.maxX - 4.5, y: rect.minY + 0.5, width: 4, height: 4)
                ctx.fillEllipse(in: badgeRect)
            }
            return true
        }
        image.isTemplate = true
        return image
    }
}

struct MorningStarMark: View {
    var size: CGFloat = 20
    var color: Color = QMXTheme.textPrimary

    /// Optical weight compensation so fine calligraphic strokes stay bold and legible at small UI sizes.
    private var opticalStrokeWidth: CGFloat {
        if size <= 24 {
            return max(0.95, size * 0.058)
        } else if size <= 44 {
            return max(0.65, size * 0.032)
        }
        return 0
    }

    var body: some View {
        let shape = MorningStarShape(insetFraction: size <= 28 ? 0.02 : 0.04)
        ZStack {
            shape.fill(color)
            if opticalStrokeWidth > 0 {
                shape.stroke(
                    color,
                    style: StrokeStyle(lineWidth: opticalStrokeWidth, lineCap: .round, lineJoin: .round)
                )
            }
        }
        .frame(width: size, height: size)
        .accessibilityHidden(true)
    }
}

/// Classic macOS attached browser tab shape: rounded top corners, flat open bottom.
struct AttachedTabShape: Shape {
    var cornerRadius: CGFloat = 9

    func path(in rect: CGRect) -> Path {
        let r = min(cornerRadius, min(rect.width / 2, rect.height))
        var p = Path()
        p.move(to: CGPoint(x: rect.minX, y: rect.maxY))
        p.addLine(to: CGPoint(x: rect.minX, y: rect.minY + r))
        p.addArc(
            center: CGPoint(x: rect.minX + r, y: rect.minY + r),
            radius: r,
            startAngle: .degrees(180),
            endAngle: .degrees(270),
            clockwise: false
        )
        p.addLine(to: CGPoint(x: rect.maxX - r, y: rect.minY))
        p.addArc(
            center: CGPoint(x: rect.maxX - r, y: rect.minY + r),
            radius: r,
            startAngle: .degrees(270),
            endAngle: .degrees(0),
            clockwise: false
        )
        p.addLine(to: CGPoint(x: rect.maxX, y: rect.maxY))
        p.closeSubpath()
        return p
    }
}

/// Open-bottom 3-sided stroke for AttachedTabShape (left, top, right edges only).
struct AttachedTabBorderShape: Shape {
    var cornerRadius: CGFloat = 9

    func path(in rect: CGRect) -> Path {
        let inset: CGFloat = 0.5
        let b = rect.insetBy(dx: inset, dy: inset)
        let r = min(cornerRadius, min(b.width / 2, b.height))
        var p = Path()
        p.move(to: CGPoint(x: b.minX, y: rect.maxY))
        p.addLine(to: CGPoint(x: b.minX, y: b.minY + r))
        p.addArc(
            center: CGPoint(x: b.minX + r, y: b.minY + r),
            radius: r,
            startAngle: .degrees(180),
            endAngle: .degrees(270),
            clockwise: false
        )
        p.addLine(to: CGPoint(x: b.maxX - r, y: b.minY))
        p.addArc(
            center: CGPoint(x: b.maxX - r, y: b.minY + r),
            radius: r,
            startAngle: .degrees(270),
            endAngle: .degrees(0),
            clockwise: false
        )
        p.addLine(to: CGPoint(x: b.maxX, y: rect.maxY))
        return p
    }
}

// MARK: - Status

struct StatusDot: View {
    let color: Color
    var size: CGFloat = 6

    var body: some View {
        Circle()
            .fill(color)
            .frame(width: size, height: size)
            .accessibilityHidden(true)
    }
}

// MARK: - Ambient rim light

/// A slow pearl/ice rim that appears only while the assistant is thinking
/// or listening. Static hairline when idle; degrades to a static fade when
/// Reduce Motion is enabled.
struct AmbientRimLight: View {
    let isActive: Bool
    let cornerRadius: CGFloat
    @Environment(\.colorScheme) private var colorScheme
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var spinning = false

    private var gradient: AngularGradient {
        AngularGradient(
            gradient: Gradient(stops: [
                .init(color: .clear, location: 0.00),
                .init(color: QMXTheme.accent.opacity(0.72), location: 0.30),
                .init(color: (colorScheme == .dark ? Color.white : QMXTheme.accent).opacity(0.95), location: 0.50),
                .init(color: QMXTheme.accent.opacity(0.40), location: 0.70),
                .init(color: .clear, location: 1.00),
            ]),
            center: .center
        )
    }

    var body: some View {
        GeometryReader { geo in
            let side = hypot(geo.size.width, geo.size.height) + 8

            gradient
                .frame(width: side, height: side)
                .rotationEffect(.degrees(spinning ? 360 : 0))
                .frame(width: geo.size.width, height: geo.size.height)
                .mask(
                    RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
                        .strokeBorder(lineWidth: 1.8)
                )
                .opacity(isActive ? 1.0 : 0.0)
                .animation(.easeInOut(duration: 0.25), value: isActive)
        }
        .allowsHitTesting(false)
        .onAppear { startIfNeeded() }
        .onChange(of: isActive) { _ in startIfNeeded() }
        .onChange(of: reduceMotion) { _ in startIfNeeded() }
    }

    /// Core Animation rotates the gradient layer; no per-frame SwiftUI body
    /// rebuilds, which keeps the rim smooth and cheap.
    private func startIfNeeded() {
        if isActive && !reduceMotion {
            spinning = false
            withAnimation(.linear(duration: 2.8).repeatForever(autoreverses: false)) {
                spinning = true
            }
        } else {
            withAnimation(nil) {
                spinning = false
            }
        }
    }
}

// MARK: - Ring spinner (Herdr-style active task / tab loading indicator)

struct QMXRingSpinner: View {
    var size: CGFloat = 11.5
    var lineWidth: CGFloat = 1.75
    var color: Color = QMXTheme.accent
    @State private var rotating = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        ZStack {
            Circle()
                .stroke(color.opacity(0.22), lineWidth: lineWidth)
            Circle()
                .trim(from: 0.0, to: 0.30)
                .stroke(
                    color,
                    style: StrokeStyle(lineWidth: lineWidth, lineCap: .round)
                )
                .rotationEffect(.degrees(rotating ? 360 : 0))
        }
        .frame(width: size, height: size)
        .onAppear {
            guard !reduceMotion else { return }
            rotating = false
            withAnimation(.linear(duration: 0.85).repeatForever(autoreverses: false)) {
                rotating = true
            }
        }
        .accessibilityHidden(true)
    }
}

// MARK: - Globe spinner

/// A small dotted sphere that rotates like a loading globe. Used while the
/// assistant is thinking and for running background tasks.
struct GlobeSpinner: View {
    var size: CGFloat = 18
    var color: Color = QMXTheme.textSecondary
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 24.0, paused: reduceMotion)) { context in
            Canvas { graphics, canvasSize in
                let elapsed = context.date.timeIntervalSinceReferenceDate
                let angle = reduceMotion
                    ? 0.7
                    : elapsed.truncatingRemainder(dividingBy: 2.6) / 2.6 * .pi * 2
                draw(graphics, size: canvasSize, angle: angle)
            }
        }
        .frame(width: size, height: size)
        .accessibilityHidden(true)
    }

    private func draw(_ graphics: GraphicsContext, size: CGSize, angle: Double) {
        let radius = Double(min(size.width, size.height)) / 2 - 1
        guard radius > 1 else { return }
        let center = CGPoint(x: size.width / 2, y: size.height / 2)
        let tilt = 0.42
        let unit = Double(size.width) / 18

        for latitude in stride(from: -60.0, through: 60.0, by: 30.0) {
            let phi = latitude * .pi / 180
            let ring = cos(phi) * radius
            let y0 = sin(phi) * radius
            let count = max(5, Int(ring / radius * 10))
            guard count > 0 else { continue }

            for index in 0..<count {
                let theta = 2 * .pi * Double(index) / Double(count) + angle
                let x = cos(theta) * ring
                let z = sin(theta) * ring
                let y = y0 * cos(tilt) - z * sin(tilt)
                let depthZ = y0 * sin(tilt) + z * cos(tilt)
                let depth = (depthZ / radius + 1) / 2
                let alpha = 0.14 + 0.86 * depth
                let dot = (0.70 + 0.80 * depth) * unit
                let point = CGPoint(x: center.x + CGFloat(x), y: center.y + CGFloat(y))
                graphics.fill(
                    Path(ellipseIn: CGRect(
                        x: point.x - dot,
                        y: point.y - dot,
                        width: dot * 2,
                        height: dot * 2
                    )),
                    with: .color(color.opacity(alpha))
                )
            }
        }
    }
}

// MARK: - Fast tooltips

/// A lightweight tooltip that appears after a short hover delay, instead of
/// waiting for the system HelpTag (which can take seconds).
private struct QMXFastTooltip: ViewModifier {
    let text: String
    @State private var visible = false
    @State private var hoverTask: Task<Void, Never>?

    func body(content: Content) -> some View {
        content
            .overlay(alignment: .top) {
                if visible {
                    Text(text)
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(QMXTheme.textSecondary)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 4)
                        .background(
                            Capsule()
                                .fill(QMXTheme.surfaceRaised)
                        )
                        .overlay(
                            Capsule()
                                .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
                        )
                        .fixedSize()
                        .offset(y: -26)
                        .transition(.opacity)
                        .allowsHitTesting(false)
                }
            }
            .onHover { hovering in
                hoverTask?.cancel()
                if hovering {
                    hoverTask = Task { @MainActor in
                        try? await Task.sleep(nanoseconds: 160_000_000)
                        if Task.isCancelled { return }
                        withAnimation(.easeOut(duration: 0.10)) {
                            visible = true
                        }
                    }
                } else {
                    withAnimation(.easeOut(duration: 0.08)) {
                        visible = false
                    }
                }
            }
            .onDisappear {
                hoverTask?.cancel()
                visible = false
            }
    }
}

extension View {
    func qmxTooltip(_ text: String) -> some View {
        modifier(QMXFastTooltip(text: text))
    }
}

// MARK: - Emotion badge

/// Native expression indicator for the latest answer. The model's emotion
/// event is rendered here instead of leaking into the spoken text.
struct EmotionBadge: View {
    let emotion: String

    private var style: (symbol: String, label: String, color: Color) {
        switch emotion {
        case "happy":
            return ("face.smiling", "开心", QMXTheme.success)
        case "thinking":
            return ("brain.head.profile", "思考", QMXTheme.accent)
        case "surprised":
            return ("exclamationmark.bubble", "惊讶", QMXTheme.warning)
        case "confused":
            return ("questionmark.circle", "困惑", QMXTheme.warning)
        case "warning":
            return ("exclamationmark.triangle", "关切", QMXTheme.danger)
        default:
            return ("circle.dotted", "平静", QMXTheme.textTertiary)
        }
    }

    var body: some View {
        let style = style
        HStack(spacing: 4) {
            Image(systemName: style.symbol)
                .font(.system(size: 12, weight: .medium))
            Text(style.label)
                .font(.system(size: 12, weight: .medium))
        }
        .foregroundStyle(style.color)
        .padding(.horizontal, 8)
        .frame(height: 22)
        .background(
            Capsule()
                .fill(style.color.opacity(0.12))
        )
        .animation(.easeInOut(duration: 0.2), value: emotion)
        .help("启明星此刻的情绪")
        .accessibilityLabel("情绪：\(style.label)")
    }
}

// MARK: - Motion tokens (brisk desktop instrument calibration: 120–240ms)

extension Animation {
    /// 开关、选中滑块、勾选、小控件换位（干脆吸合）
    static var qmxSnap: Animation {
        if #available(macOS 14.0, *) {
            return .spring(duration: 0.20, bounce: 0.06)
        }
        return .spring(response: 0.20, dampingFraction: 0.92)
    }

    /// 面板、抽屉、气泡、展开收起（利落阻尼停稳，零过冲）
    static var qmxGlide: Animation {
        if #available(macOS 14.0, *) {
            return .spring(duration: 0.24, bounce: 0)
        }
        return .spring(response: 0.24, dampingFraction: 1.0)
    }

    /// 视图切换、标签页与目录跳转（轻快跟手，不拖泥带水）
    static var qmxFlow: Animation {
        if #available(macOS 14.0, *) {
            return .spring(duration: 0.20, bounce: 0)
        }
        return .spring(response: 0.20, dampingFraction: 1.0)
    }

    /// 小物件微弹（仅徽章、成功标记）
    static var qmxPop: Animation {
        if #available(macOS 14.0, *) {
            return .spring(duration: 0.24, bounce: 0.20)
        }
        return .spring(response: 0.24, dampingFraction: 0.78)
    }

    /// 离场曲线（快速平滑 ease-out）
    static let qmxExit = Animation.easeOut(duration: 0.12)

    /// 按下即刻缩放
    static let qmxPress = Animation.easeOut(duration: 0.08)
}

enum QMXMotion {
    static func animation(_ normal: Animation, reduceMotion: Bool) -> Animation {
        reduceMotion ? .linear(duration: 0.11) : normal
    }

    static func drawerTransition(edge: Edge, reduceMotion: Bool) -> AnyTransition {
        if reduceMotion {
            return .opacity
        }
        return .asymmetric(
            insertion: .move(edge: edge).combined(with: .opacity),
            removal: .opacity
        )
    }

    static func popoverTransition(anchor: UnitPoint = .top, reduceMotion: Bool) -> AnyTransition {
        if reduceMotion {
            return .opacity
        }
        return .asymmetric(
            insertion: .opacity.combined(with: .scale(scale: 0.96, anchor: anchor)),
            removal: .opacity
        )
    }
}

// MARK: - Tactile buttons

struct TactileButtonStyle: ButtonStyle {
    var haptic: NSHapticFeedbackManager.FeedbackPattern? = .alignment
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .scaleEffect(reduceMotion ? 1.0 : (configuration.isPressed ? 0.97 : 1.0))
            .opacity(configuration.isPressed ? 0.88 : 1.0)
            .animation(
                reduceMotion ? nil : (configuration.isPressed ? .qmxPress : .qmxSnap),
                value: configuration.isPressed
            )
            .onChange(of: configuration.isPressed) { pressed in
                if pressed, let pattern = haptic {
                    NSHapticFeedbackManager.defaultPerformer.perform(pattern, performanceTime: .now)
                }
            }
    }
}

enum QMXButtonVariant {
    case prominent
    case secondary
    case destructive
    case icon
}

struct QMXButtonStyle: ButtonStyle {
    let variant: QMXButtonVariant
    let isActive: Bool
    @State private var isHovering = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    init(variant: QMXButtonVariant = .secondary, isActive: Bool = false) {
        self.variant = variant
        self.isActive = isActive
    }

    func makeBody(configuration: Configuration) -> some View {
        let pressed = configuration.isPressed
        configuration.label
            .fixedSize(horizontal: true, vertical: false)
            .font(.system(size: 13, weight: variant == .prominent ? .semibold : .medium))
            .foregroundStyle(foregroundColor)
            .padding(.horizontal, horizontalPad)
            .padding(.vertical, verticalPad)
            .frame(
                width: variant == .icon ? 28 : nil,
                height: variant == .icon ? 28 : 30
            )
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill(backgroundColor(pressed: pressed))
            )
            .overlay(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .strokeBorder(borderColor, lineWidth: variant == .secondary ? 0.75 : 0.5)
            )
            .contentShape(RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous))
            .scaleEffect(reduceMotion ? 1.0 : (pressed ? 0.97 : 1.0))
            .animation(reduceMotion ? nil : .easeOut(duration: 0.14), value: isHovering)
            .animation(reduceMotion ? nil : (pressed ? .qmxPress : .qmxSnap), value: pressed)
            .onHover { isHovering = $0 }
            .onChange(of: pressed) { isPressed in
                if isPressed, variant == .prominent || variant == .destructive {
                    NSHapticFeedbackManager.defaultPerformer.perform(.alignment, performanceTime: .now)
                }
            }
    }

    private var horizontalPad: CGFloat {
        variant == .icon ? 0 : 12
    }

    private var verticalPad: CGFloat {
        variant == .icon ? 0 : 7
    }

    private var foregroundColor: Color {
        switch variant {
        case .prominent:
            return QMXTheme.primaryText
        case .destructive:
            return QMXTheme.danger
        case .secondary, .icon:
            return isActive ? QMXTheme.accent : QMXTheme.textPrimary
        }
    }

    private func backgroundColor(pressed: Bool) -> Color {
        switch variant {
        case .prominent:
            if pressed { return QMXTheme.primaryFill.opacity(0.80) }
            if isHovering { return QMXTheme.primaryFill.opacity(0.88) }
            return QMXTheme.primaryFill
        case .destructive:
            if pressed { return QMXTheme.danger.opacity(0.20) }
            if isHovering { return QMXTheme.danger.opacity(0.14) }
            return QMXTheme.danger.opacity(0.08)
        case .secondary, .icon:
            if isActive { return QMXTheme.accent.opacity(pressed ? 0.18 : 0.10) }
            if pressed { return QMXTheme.surfaceMuted }
            if isHovering { return QMXTheme.surfaceMuted.opacity(0.78) }
            return variant == .icon ? .clear : QMXTheme.surfaceRaised
        }
    }

    private var borderColor: Color {
        switch variant {
        case .prominent:
            return QMXTheme.hairline
        case .destructive:
            return QMXTheme.danger.opacity(0.24)
        case .secondary, .icon:
            return isActive
                ? QMXTheme.accent.opacity(0.32)
                : (variant == .icon ? .clear : (isHovering ? QMXTheme.cardBorderHover : QMXTheme.borderSubtle))
        }
    }
}

extension ButtonStyle where Self == QMXButtonStyle {
    static var qmxProminent: QMXButtonStyle { QMXButtonStyle(variant: .prominent) }
    static var qmxSecondary: QMXButtonStyle { QMXButtonStyle(variant: .secondary) }
    static var qmxDestructive: QMXButtonStyle { QMXButtonStyle(variant: .destructive) }
    static var qmxIcon: QMXButtonStyle { QMXButtonStyle(variant: .icon) }
    static func qmxSecondary(active: Bool) -> QMXButtonStyle {
        QMXButtonStyle(variant: .secondary, isActive: active)
    }
}

struct QMXChipButtonStyle: ButtonStyle {
    @State private var isHovering = false

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: 13, weight: .medium))
            .foregroundStyle(isHovering ? QMXTheme.textPrimary : QMXTheme.textSecondary)
            .padding(.horizontal, 12)
            .padding(.vertical, 9)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .fill(configuration.isPressed ? QMXTheme.surfaceMuted : QMXTheme.surfaceRaised)
            )
            .overlay(
                RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous)
                    .strokeBorder(isHovering ? QMXTheme.accent.opacity(0.22) : QMXTheme.hairline, lineWidth: 0.5)
            )
            .contentShape(RoundedRectangle(cornerRadius: QMXTheme.controlRadius, style: .continuous))
            .animation(.easeOut(duration: 0.12), value: isHovering)
            .onHover { isHovering = $0 }
    }
}

// MARK: - Small details

struct KeyCapBadge: View {
    let keys: String
    let onAccent: Bool

    init(_ keys: String, onAccent: Bool = false) {
        self.keys = keys
        self.onAccent = onAccent
    }

    var body: some View {
        Text(keys)
            .font(.system(size: 12, weight: .medium, design: .monospaced))
            .foregroundStyle(onAccent ? QMXTheme.primaryText.opacity(0.7) : QMXTheme.textTertiary)
            .padding(.horizontal, 6)
            .padding(.vertical, 2)
            .background(
                RoundedRectangle(cornerRadius: QMXTheme.keycapRadius, style: .continuous)
                    .fill(onAccent ? QMXTheme.primaryText.opacity(0.10) : QMXTheme.surfaceMuted)
            )
            .overlay(
                RoundedRectangle(cornerRadius: QMXTheme.keycapRadius, style: .continuous)
                    .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
            )
    }
}

struct HairlineBorderOverlay: View {
    let cornerRadius: CGFloat

    init(cornerRadius: CGFloat = QMXTheme.commandRadius) {
        self.cornerRadius = cornerRadius
    }

    var body: some View {
        RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
            .strokeBorder(QMXTheme.hairline, lineWidth: 0.5)
    }
}

// MARK: - Markdown

@discardableResult
func qmxOpenSafeURL(_ url: URL) -> OpenURLAction.Result {
    guard let scheme = url.scheme?.lowercased(), scheme == "http" || scheme == "https" else {
        return .discarded
    }
    NSWorkspace.shared.open(url)
    return .handled
}

/// Inline markdown parsing is pure and hot: the streaming answer re-renders
/// several blocks per frame. Cache by text so completed blocks are free and
/// only the currently growing block pays a parse.
@MainActor
private enum QMXInlineMarkdownCache {
    final class Box: NSObject {
        let value: AttributedString
        init(_ value: AttributedString) { self.value = value }
    }

    static let cache: NSCache<NSString, Box> = {
        let cache = NSCache<NSString, Box>()
        cache.countLimit = 48
        return cache
    }()

    static func attributed(for text: String) -> AttributedString? {
        let key = text as NSString
        if let hit = cache.object(forKey: key) {
            return hit.value
        }
        guard var parsed = try? AttributedString(
            markdown: text,
            options: AttributedString.MarkdownParsingOptions(
                interpretedSyntax: .inlineOnlyPreservingWhitespace
            )
        ) else {
            return nil
        }
        for run in parsed.runs {
            if run.inlinePresentationIntent?.contains(.code) == true {
                parsed[run.range].backgroundColor = QMXTheme.quickEntryKeycapFill
            }
        }
        cache.setObject(Box(parsed), forKey: key)
        return parsed
    }
}

struct QMXTextSelectable: ViewModifier {
    let enabled: Bool

    @ViewBuilder
    func body(content: Content) -> some View {
        if enabled {
            content.textSelection(.enabled)
        } else {
            content
        }
    }
}

/// Plain button style without AppKit/SwiftUI's aggressive disabled opacity wash,
/// so callers control WCAG-compliant disabled foreground colors explicitly.
struct QMXReadablePlainButtonStyle: ButtonStyle {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .scaleEffect(reduceMotion ? 1.0 : (configuration.isPressed ? 0.97 : 1.0))
            .opacity(configuration.isPressed ? 0.84 : 1.0)
            .animation(
                reduceMotion ? nil : (configuration.isPressed ? .qmxPress : .qmxSnap),
                value: configuration.isPressed
            )
    }
}

struct InlineMarkdownText: View {
    let text: String
    var fontSize: CGFloat = 15
    var lineSpacing: CGFloat = 6
    var weight: Font.Weight = .regular
    var selectable: Bool = true

    var body: some View {
        Group {
            if let attr = QMXInlineMarkdownCache.attributed(for: text) {
                Text(attr)
            } else {
                Text(text)
            }
        }
        .font(.system(size: fontSize, weight: weight))
        .lineSpacing(lineSpacing)
        .modifier(QMXTextSelectable(enabled: selectable))
        .environment(\.openURL, OpenURLAction { qmxOpenSafeURL($0) })
    }
}

func qmxTableTitleDuplicatesPreceding(_ title: String, precedingText: String?) -> Bool {
    let cleanTitle = title.trimmingCharacters(in: .whitespacesAndNewlines)
    guard !cleanTitle.isEmpty, let precedingText else { return false }
    guard let lastLine = precedingText
        .components(separatedBy: .newlines)
        .map({ $0.trimmingCharacters(in: .whitespacesAndNewlines) })
        .last(where: { !$0.isEmpty })
    else { return false }
    let stripped = lastLine
        .replacingOccurrences(of: #"^[#>\-\s]+"#, with: "", options: .regularExpression)
        .replacingOccurrences(of: "**", with: "")
        .replacingOccurrences(of: "__", with: "")
        .trimmingCharacters(in: .whitespacesAndNewlines)
    return stripped == cleanTitle
}

struct MarkdownMessageView: View {
    let text: String
    var inlineMaxColumns: Int = 4
    var inlineMaxRows: Int = 6
    var fontSize: CGFloat = 15
    /// When provided, table notices become tappable and open the full viewer.
    var onOpenTable: ((QMXMarkdownTable) -> Void)? = nil

    var body: some View {
        let blocks = Self.parseBlocks(qmxSanitizeDisplayMarkdown(QMXCardMarkers.strip(text)))
        VStack(alignment: .leading, spacing: 12) {
            ForEach(Array(blocks.enumerated()), id: \.offset) { idx, block in
                switch block {
                case .code(let lang, let code):
                    QMXRichCodeFenceView(
                        language: lang,
                        code: code,
                        codeFontSize: max(12, fontSize - 2),
                        isClosed: true,
                        selectable: true
                    )
                case .prose(let proseText):
                    ProseMarkdownText(proseText, fontSize: fontSize)
                case .table(let table):
                    let prevProse: String? = {
                        guard idx > 0, case .prose(let prev) = blocks[idx - 1] else { return nil }
                        return prev
                    }()
                    let effectiveTitle = qmxTableTitleDuplicatesPreceding(table.title, precedingText: prevProse)
                        ? ""
                        : table.title
                    if table.columns.count <= inlineMaxColumns {
                        InlineMarkdownTableView(
                            title: effectiveTitle,
                            headers: table.columns,
                            rows: Array(table.rows.prefix(inlineMaxRows)),
                            totalRowCount: table.totalRows,
                            isStreaming: false,
                            isTruncated: table.totalRows > inlineMaxRows,
                            fontSize: fontSize,
                            selectable: true,
                            onOpen: onOpenTable.map { handler in { handler(table) } }
                        )
                    } else {
                        QMXTableNotice(
                            table: table,
                            onOpen: onOpenTable.map { handler in { handler(table) } }
                        )
                    }
                }
            }
        }
    }

    private enum Block {
        case prose(String)
        case code(language: String, content: String)
        case table(QMXMarkdownTable)
    }

    private static func parseBlocks(_ raw: String) -> [Block] {
        let normalized = raw.replacingOccurrences(of: "\r\n", with: "\n")
        let lines = normalized.components(separatedBy: "\n")
        let tables = QMXMarkdownTables.scan(normalized)
        var tableByStart: [Int: QMXMarkdownTable] = [:]
        for table in tables {
            tableByStart[table.startLine] = table
        }
        var result: [Block] = []
        var proseLines: [String] = []
        var codeLines: [String] = []
        var inCode = false
        var codeLang = ""

        func flushProse() {
            let joined = proseLines.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
            if !joined.isEmpty {
                result.append(.prose(joined))
            }
            proseLines.removeAll()
        }

        var index = 0
        while index < lines.count {
            if let table = tableByStart[index] {
                flushProse()
                result.append(.table(table))
                index = table.endLine + 1
                continue
            }
            let line = lines[index]
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            if trimmed.hasPrefix("```") || trimmed.hasPrefix("~~~") {
                if !inCode {
                    flushProse()
                    inCode = true
                    codeLang = String(trimmed.dropFirst(3)).trimmingCharacters(in: .whitespaces)
                } else {
                    result.append(.code(language: codeLang, content: codeLines.joined(separator: "\n")))
                    codeLines.removeAll()
                    codeLang = ""
                    inCode = false
                }
                index += 1
                continue
            }
            if inCode {
                codeLines.append(line)
            } else {
                proseLines.append(line)
            }
            index += 1
        }

        if inCode {
            result.append(.code(language: codeLang, content: codeLines.joined(separator: "\n")))
        } else {
            flushProse()
        }

        if result.isEmpty && !raw.isEmpty {
            result.append(.prose(raw))
        }
        return result
    }
}

private struct ProseMarkdownText: View {
    let text: String
    var fontSize: CGFloat = 15

    init(_ text: String, fontSize: CGFloat = 15) {
        self.text = text
        self.fontSize = fontSize
    }

    private enum LineKind {
        case heading(level: Int, text: String)
        case listItem(prefix: String, text: String)
        case blockquote(String)
        case paragraph(String)
    }

    private var items: [LineKind] {
        let lines = text.replacingOccurrences(of: "\r\n", with: "\n").components(separatedBy: "\n")
        var result: [LineKind] = []
        var para: [String] = []

        func flushPara() {
            let joined = para.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
            if !joined.isEmpty {
                result.append(.paragraph(joined))
            }
            para.removeAll()
        }

        for line in lines {
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            if trimmed.isEmpty {
                flushPara()
                continue
            }
            if trimmed.hasPrefix("#") {
                var level = 0
                for ch in trimmed {
                    guard ch == "#" else { break }
                    level += 1
                }
                let rest = String(trimmed.dropFirst(level)).trimmingCharacters(in: .whitespaces)
                if level >= 1, level <= 6, !rest.isEmpty {
                    flushPara()
                    result.append(.heading(level: level, text: rest))
                    continue
                }
            }
            if trimmed.hasPrefix("- ") || trimmed.hasPrefix("* ") || trimmed.hasPrefix("• ") {
                flushPara()
                let body = String(trimmed.dropFirst(2)).trimmingCharacters(in: .whitespaces)
                result.append(.listItem(prefix: "•", text: body))
                continue
            }
            if let dotIdx = trimmed.firstIndex(of: "."),
               dotIdx > trimmed.startIndex,
               trimmed[trimmed.startIndex..<dotIdx].allSatisfy(\.isNumber) {
                let afterDot = trimmed.index(after: dotIdx)
                if afterDot < trimmed.endIndex, trimmed[afterDot] == " " {
                    flushPara()
                    let numPrefix = String(trimmed[trimmed.startIndex...dotIdx])
                    let body = String(trimmed[trimmed.index(after: afterDot)...]).trimmingCharacters(in: .whitespaces)
                    result.append(.listItem(prefix: numPrefix, text: body))
                    continue
                }
            }
            if trimmed.hasPrefix("> ") {
                flushPara()
                let quote = String(trimmed.dropFirst(2)).trimmingCharacters(in: .whitespaces)
                result.append(.blockquote(quote))
                continue
            }
            para.append(line)
        }
        flushPara()
        return result
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 9) {
            ForEach(Array(items.enumerated()), id: \.offset) { idx, item in
                switch item {
                case .heading(let level, let title):
                    let size: CGFloat = level <= 1
                        ? max(22, fontSize + 7)
                        : (level == 2 ? max(18.5, fontSize + 3.5) : max(16.5, fontSize + 1.5))
                    let topPad: CGFloat = idx == 0 ? 0 : (level <= 1 ? 18 : (level == 2 ? 14 : 10))
                    let weight: Font.Weight = level <= 1 ? .bold : .semibold
                    InlineMarkdownText(text: title, fontSize: size, lineSpacing: 5, weight: weight)
                        .foregroundStyle(QMXTheme.textPrimary)
                        .fixedSize(horizontal: false, vertical: true)
                        .padding(.top, topPad)
                case .listItem(let prefix, let bodyText):
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Text(prefix)
                            .font(.system(size: fontSize, weight: .regular))
                            .foregroundStyle(QMXTheme.textSecondary)
                        InlineMarkdownText(text: bodyText, fontSize: fontSize, lineSpacing: 5.5, weight: .regular)
                            .foregroundStyle(QMXTheme.textPrimary)
                            .fixedSize(horizontal: false, vertical: true)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                case .blockquote(let quote):
                    HStack(alignment: .top, spacing: 10) {
                        RoundedRectangle(cornerRadius: 1.5)
                            .fill(QMXTheme.accent.opacity(0.45))
                            .frame(width: 3)
                        InlineMarkdownText(text: quote, fontSize: fontSize, lineSpacing: 5.5, weight: .regular)
                            .foregroundStyle(QMXTheme.textSecondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .padding(.vertical, 2)
                case .paragraph(let bodyText):
                    InlineMarkdownText(text: bodyText, fontSize: fontSize, lineSpacing: 6, weight: .regular)
                        .foregroundStyle(QMXTheme.textPrimary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}
