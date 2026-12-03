import SwiftUI

struct WorkerProfileChip: View {
    let text: String
    var color: Color = QMXTheme.textSecondary
    var onRemove: (() -> Void)?

    var body: some View {
        HStack(spacing: 4) {
            Text(text)
                .font(.system(size: 12, design: .monospaced))
                .foregroundStyle(color)
                .lineLimit(1)
            if let onRemove {
                Button(action: onRemove) {
                    Image(systemName: "xmark")
                        .font(.system(size: 7, weight: .bold))
                        .foregroundStyle(QMXTheme.textTertiary)
                }
                .buttonStyle(.plain)
            }
        }
        .padding(.horizontal, 6)
        .frame(height: 20)
        .background(Capsule().fill(QMXTheme.surfaceMuted))
    }
}

struct WorkerProfileTokenEditor: View {
    let title: String
    @Binding var values: [String]
    var suggestions: [String] = []
    var placeholder: String = "暂无"
    @State private var input = ""

    private var availableSuggestions: [String] {
        suggestions.filter { !values.contains($0) }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 8) {
                Text(title)
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(QMXTheme.textSecondary)
                Spacer(minLength: 0)
                if !availableSuggestions.isEmpty {
                    Menu("选择") {
                        ForEach(availableSuggestions, id: \.self) { item in
                            Button(item) { add(item) }
                        }
                    }
                    .menuStyle(.borderlessButton)
                    .fixedSize()
                }
            }
            if values.isEmpty {
                Text(placeholder)
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textTertiary)
            } else {
                QMXFlowLayout(spacing: 5, lineSpacing: 5) {
                    ForEach(values, id: \.self) { value in
                        WorkerProfileChip(text: value) {
                            values.removeAll { $0 == value }
                        }
                    }
                }
            }
            HStack(spacing: 6) {
                TextField("手动输入", text: $input)
                    .textFieldStyle(.roundedBorder)
                    .font(.system(size: 12, design: .monospaced))
                    .onSubmit { add(input) }
                Button("添加") { add(input) }
                    .buttonStyle(.qmxSecondary)
                    .disabled(input.trimmingCharacters(in: .whitespaces).isEmpty)
            }
        }
    }

    private func add(_ raw: String) {
        let value = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !value.isEmpty, !values.contains(value) else { return }
        values.append(value)
        input = ""
    }
}

struct WorkerProfileModePicker: View {
    @Binding var mode: ProfileValueMode
    var options: [ProfileValueMode] = ProfileValueMode.allCases

    var body: some View {
        Picker("", selection: $mode) {
            ForEach(options) { item in
                Text(item.label).tag(item)
            }
        }
        .pickerStyle(.segmented)
        .labelsHidden()
        .frame(width: 150)
    }
}

struct WorkerProfileIntOverrideRow: View {
    let label: String
    @Binding var state: ProfileIntState

    var body: some View {
        HStack(spacing: 8) {
            Text(label)
                .font(.system(size: 12))
                .foregroundStyle(QMXTheme.textSecondary)
            Spacer(minLength: 8)
            WorkerProfileModePicker(mode: $state.mode)
            if state.mode == .value {
                TextField("", text: $state.text)
                    .textFieldStyle(.roundedBorder)
                    .font(.system(size: 12, design: .monospaced))
                    .frame(width: 72)
            }
        }
    }
}

struct WorkerProfileBoolOverrideRow: View {
    let label: String
    @Binding var state: ProfileBoolState

    var body: some View {
        HStack(spacing: 8) {
            Text(label)
                .font(.system(size: 12))
                .foregroundStyle(QMXTheme.textSecondary)
            Spacer(minLength: 8)
            WorkerProfileModePicker(mode: $state.mode)
            if state.mode == .value {
                Toggle("", isOn: $state.value)
                    .labelsHidden()
                    .toggleStyle(.switch)
                    .controlSize(.mini)
            }
        }
    }
}

struct WorkerProfileChoiceOverrideRow: View {
    let label: String
    @Binding var state: ProfileChoiceState
    let options: [String]

    var body: some View {
        HStack(spacing: 8) {
            Text(label)
                .font(.system(size: 12))
                .foregroundStyle(QMXTheme.textSecondary)
            Spacer(minLength: 8)
            WorkerProfileModePicker(mode: $state.mode)
            if state.mode == .value {
                Picker("", selection: $state.value) {
                    ForEach(options, id: \.self) { option in
                        Text(option).tag(option)
                    }
                }
                .labelsHidden()
                .frame(width: 100)
            }
        }
        .onChange(of: state.mode) { mode in
            if mode == .value, state.value.isEmpty {
                state.value = options.first ?? ""
            }
        }
    }
}

struct WorkerProfileListOverride: View {
    let label: String
    @Binding var state: ProfileListState
    var suggestions: [String] = []
    var placeholder: String = "空数组（显式清空）"

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text(label)
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textSecondary)
                Spacer()
                WorkerProfileModePicker(mode: $state.mode)
            }
            if state.mode == .value {
                WorkerProfileTokenEditor(
                    title: "条目",
                    values: $state.values,
                    suggestions: suggestions,
                    placeholder: placeholder
                )
            } else if state.mode == .reset {
                Text("显式重置为底座默认")
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textTertiary)
            } else {
                Text("继承任务派发时的底座值")
                    .font(.system(size: 12))
                    .foregroundStyle(QMXTheme.textTertiary)
            }
        }
    }
}

struct WorkerProfileDomainCard<Content: View>: View {
    let title: String
    let icon: String
    let content: Content

    init(
        title: String,
        icon: String,
        @ViewBuilder content: () -> Content
    ) {
        self.title = title
        self.icon = icon
        self.content = content()
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 6) {
                Image(systemName: icon)
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(QMXTheme.accent)
                Text(title)
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(QMXTheme.textPrimary)
            }
            content
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(14)
        .qmxCard(fill: QMXTheme.listSurface)
    }
}

struct WorkerProfileReadonlyLines: View {
    let lines: [String]
    var color: Color = QMXTheme.textSecondary

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            ForEach(lines, id: \.self) { line in
                Text(line)
                    .font(.system(size: 12, design: .monospaced))
                    .foregroundStyle(color)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }
}

struct WorkerProfileMultilineListEditor: View {
    let title: String
    @Binding var values: [String]

    private var text: Binding<String> {
        Binding(
            get: { values.joined(separator: "\n") },
            set: { raw in
                values = raw.components(separatedBy: "\n")
                    .map { $0.trimmingCharacters(in: .whitespaces) }
                    .filter { !$0.isEmpty }
            }
        )
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 5) {
            Text(title)
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(QMXTheme.textSecondary)
            TextEditor(text: text)
                .font(.system(size: 12, design: .monospaced))
                .frame(minHeight: 78)
                .padding(4)
                .background(
                    RoundedRectangle(cornerRadius: 7, style: .continuous)
                        .fill(QMXTheme.surfaceMuted)
                )
        }
    }
}
