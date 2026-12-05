import SwiftUI

/// Top-three recurring pitfalls supplied directly by `/api/workers` stats.
struct WorkerHealthPitfallTags: View {
    let pitfalls: [WorkerPitfallStat]

    var body: some View {
        if !pitfalls.isEmpty {
            VStack(alignment: .leading, spacing: 5) {
                Text("高频踩坑 Top 3")
                    .font(.system(size: 10, weight: .medium))
                    .foregroundStyle(QMXTheme.textTertiary)
                HStack(spacing: 5) {
                    ForEach(pitfalls.prefix(3)) { pitfall in
                        HStack(spacing: 4) {
                            Image(systemName: pitfall.code.symbol)
                                .font(.system(size: 9, weight: .semibold))
                            Text(pitfall.code.label)
                                .font(.system(size: 10.5, weight: .medium))
                            Text("\(pitfall.count)")
                                .font(.system(size: 10, design: .monospaced))
                        }
                        .foregroundStyle(QMXTheme.warning)
                        .padding(.horizontal, 7)
                        .padding(.vertical, 3)
                        .background(Capsule().fill(QMXTheme.warningSoft))
                        .accessibilityLabel("\(pitfall.code.label)，\(pitfall.count) 次")
                    }
                }
            }
        }
    }
}
