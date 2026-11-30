import Foundation

enum QMXFlowDirection: String, Sendable, Equatable {
    case topDown
    case leftRight
}

enum QMXFlowNodeShape: String, Sendable, Equatable {
    case rect
    case rounded
    case pill
    case diamond
    case circle
}

struct QMXFlowNode: Sendable, Equatable, Identifiable {
    let id: String
    var label: String
    var shape: QMXFlowNodeShape
}

enum QMXFlowEdgeStyle: String, Sendable, Equatable {
    case solid
    case dashed
    case thick
}

struct QMXFlowEdge: Sendable, Equatable {
    let from: String
    let to: String
    let label: String
    let style: QMXFlowEdgeStyle
}

struct QMXFlowchartDiagram: Sendable, Equatable {
    let direction: QMXFlowDirection
    let nodes: [QMXFlowNode]
    let edges: [QMXFlowEdge]

    func layers() -> [[QMXFlowNode]] {
        guard !nodes.isEmpty else { return [] }
        let nodeByID = Dictionary(uniqueKeysWithValues: nodes.map { ($0.id, $0) })
        var incoming: [String: Int] = Dictionary(uniqueKeysWithValues: nodes.map { ($0.id, 0) })
        var outgoing: [String: [String]] = [:]

        for edge in edges where edge.from != edge.to {
            outgoing[edge.from, default: []].append(edge.to)
            incoming[edge.to, default: 0] += 1
        }

        var depth: [String: Int] = [:]
        var queue = nodes.filter { (incoming[$0.id] ?? 0) == 0 }.map(\.id)
        if queue.isEmpty, let first = nodes.first {
            queue = [first.id]
        }
        for id in queue {
            depth[id] = 0
        }

        var cursor = 0
        var visitCounts: [String: Int] = [:]
        while cursor < queue.count {
            let current = queue[cursor]
            cursor += 1
            let currentDepth = depth[current] ?? 0
            for next in outgoing[current] ?? [] {
                let candidate = currentDepth + 1
                // Guard against cycles with node count bound
                if candidate > (depth[next] ?? -1), (visitCounts[next] ?? 0) < nodes.count {
                    depth[next] = min(nodes.count - 1, candidate)
                    visitCounts[next, default: 0] += 1
                    queue.append(next)
                }
            }
        }

        for node in nodes where depth[node.id] == nil {
            depth[node.id] = 0
        }

        let maxLayer = depth.values.max() ?? 0
        var grouped: [[QMXFlowNode]] = Array(repeating: [], count: maxLayer + 1)
        for node in nodes {
            let layerIdx = min(maxLayer, max(0, depth[node.id] ?? 0))
            if let item = nodeByID[node.id] {
                grouped[layerIdx].append(item)
            }
        }
        return grouped.filter { !$0.isEmpty }
    }
}

struct QMXSeqParticipant: Sendable, Equatable, Identifiable {
    let id: String
    let label: String
}

struct QMXSeqMessage: Sendable, Equatable {
    let from: String
    let to: String
    let text: String
    let dashed: Bool
}

struct QMXSequenceDiagram: Sendable, Equatable {
    let participants: [QMXSeqParticipant]
    let messages: [QMXSeqMessage]
}

enum QMXMermaidDiagram: Sendable, Equatable {
    case flowchart(QMXFlowchartDiagram)
    case sequence(QMXSequenceDiagram)
}

enum QMXMermaidParser {
    static func parse(_ raw: String) -> QMXMermaidDiagram? {
        let lines = raw
            .replacingOccurrences(of: "\r\n", with: "\n")
            .components(separatedBy: "\n")
            .map { line -> String in
                if let commentRange = line.range(of: "%%") {
                    return String(line[..<commentRange.lowerBound]).trimmingCharacters(in: .whitespaces)
                }
                return line.trimmingCharacters(in: .whitespaces)
            }
            .filter { !$0.isEmpty }

        guard let header = lines.first?.lowercased() else { return nil }
        if header.hasPrefix("flowchart") || header.hasPrefix("graph") {
            return parseFlowchart(lines: lines, header: header).map { .flowchart($0) }
        }
        if header.hasPrefix("sequencediagram") {
            return parseSequence(lines: Array(lines.dropFirst())).map { .sequence($0) }
        }
        return nil
    }

    private static func parseFlowchart(lines: [String], header: String) -> QMXFlowchartDiagram? {
        let direction: QMXFlowDirection = (header.contains(" lr") || header.hasSuffix("lr") || header.contains(" rl"))
            ? .leftRight
            : .topDown

        var orderedNodeIDs: [String] = []
        var nodeMap: [String: QMXFlowNode] = [:]
        var edges: [QMXFlowEdge] = []

        @discardableResult
        func upsertNode(_ token: String) -> String? {
            let trimmed = token.trimmingCharacters(in: .whitespaces)
            guard !trimmed.isEmpty else { return nil }
            let parsed = parseNodeToken(trimmed)
            guard !parsed.id.isEmpty else { return nil }
            if var existing = nodeMap[parsed.id] {
                if parsed.hasExplicitLabel {
                    existing.label = parsed.label
                    existing.shape = parsed.shape
                    nodeMap[parsed.id] = existing
                }
            } else {
                orderedNodeIDs.append(parsed.id)
                nodeMap[parsed.id] = QMXFlowNode(id: parsed.id, label: parsed.label, shape: parsed.shape)
            }
            return parsed.id
        }

        for rawLine in lines.dropFirst() {
            let lower = rawLine.lowercased()
            if lower == "end"
                || lower.hasPrefix("subgraph ")
                || lower.hasPrefix("style ")
                || lower.hasPrefix("classdef ")
                || lower.hasPrefix("class ")
                || lower.hasPrefix("linkstyle ")
                || lower.hasPrefix("direction ") {
                continue
            }
            for stmt in rawLine.split(separator: ";").map({ String($0).trimmingCharacters(in: .whitespaces) }) where !stmt.isEmpty {
                if let parsedEdges = parseEdgeChain(stmt) {
                    for (lhsToken, edgeStyle, edgeLabel, rhsToken) in parsedEdges {
                        guard let fromID = upsertNode(lhsToken),
                              let toID = upsertNode(rhsToken)
                        else { continue }
                        edges.append(QMXFlowEdge(from: fromID, to: toID, label: edgeLabel, style: edgeStyle))
                    }
                } else {
                    _ = upsertNode(stmt)
                }
            }
        }

        let nodes = orderedNodeIDs.compactMap { nodeMap[$0] }
        guard !nodes.isEmpty else { return nil }
        return QMXFlowchartDiagram(direction: direction, nodes: nodes, edges: edges)
    }

    private struct ParsedToken {
        let id: String
        let label: String
        let shape: QMXFlowNodeShape
        let hasExplicitLabel: Bool
    }

    private static func parseNodeToken(_ token: String) -> ParsedToken {
        let patterns: [(String, String, QMXFlowNodeShape)] = [
            ("([", "])", .pill),
            ("((", "))", .circle),
            ("[", "]", .rect),
            ("(", ")", .rounded),
            ("{", "}", .diamond),
        ]
        for (openDelim, closeDelim, shape) in patterns {
            if let openRange = token.range(of: openDelim),
               token.hasSuffix(closeDelim),
               openRange.upperBound <= token.index(token.endIndex, offsetBy: -closeDelim.count) {
                let id = String(token[..<openRange.lowerBound]).trimmingCharacters(in: .whitespaces)
                let labelStart = openRange.upperBound
                let labelEnd = token.index(token.endIndex, offsetBy: -closeDelim.count)
                var label = String(token[labelStart..<labelEnd]).trimmingCharacters(in: .whitespaces)
                label = label.trimmingCharacters(in: CharacterSet(charactersIn: "\"'"))
                let cleanID = id.isEmpty ? label : id
                return ParsedToken(
                    id: cleanID,
                    label: label.isEmpty ? cleanID : label,
                    shape: shape,
                    hasExplicitLabel: true
                )
            }
        }
        let bare = token.trimmingCharacters(in: CharacterSet(charactersIn: "\"' "))
        return ParsedToken(id: bare, label: bare, shape: .rounded, hasExplicitLabel: false)
    }

    private static func parseEdgeChain(_ line: String) -> [(String, QMXFlowEdgeStyle, String, String)]? {
        // Match labeled edges like: A -->|label| B, A -. label .-> B, A -- label --> B, A ==> B, A --> B
        let edgePattern = #"\s*(?:--\s*([^->|]+?)\s*-->|-\.\s*([^.|]+?)\s*\.->|==\s*([^=>|]+?)\s*==>|(-->|---|-.->|==>)(?:\|([^|]+)\|)?)\s*"#
        guard let regex = try? NSRegularExpression(pattern: edgePattern) else { return nil }
        let nsRange = NSRange(line.startIndex..<line.endIndex, in: line)
        let matches = regex.matches(in: line, range: nsRange)
        guard !matches.isEmpty else { return nil }

        var nodes: [String] = []
        var connectors: [(QMXFlowEdgeStyle, String)] = []
        var lastCursor = line.startIndex

        for match in matches {
            guard let fullRange = Range(match.range, in: line) else { continue }
            let nodeStr = String(line[lastCursor..<fullRange.lowerBound]).trimmingCharacters(in: .whitespaces)
            nodes.append(nodeStr)
            lastCursor = fullRange.upperBound

            let fullOp = String(line[fullRange])
            var style: QMXFlowEdgeStyle = .solid
            if fullOp.contains("-.") || fullOp.contains(".-") {
                style = .dashed
            } else if fullOp.contains("==") {
                style = .thick
            }

            var label = ""
            for groupIdx in [1, 2, 3, 5] {
                if let gr = Range(match.range(at: groupIdx), in: line) {
                    label = String(line[gr]).trimmingCharacters(in: .whitespaces)
                    break
                }
            }
            connectors.append((style, label))
        }
        let trailing = String(line[lastCursor...]).trimmingCharacters(in: .whitespaces)
        nodes.append(trailing)

        guard nodes.count == connectors.count + 1 else { return nil }
        var pairs: [(String, QMXFlowEdgeStyle, String, String)] = []
        for idx in connectors.indices {
            let lhs = nodes[idx]
            let rhs = nodes[idx + 1]
            guard !lhs.isEmpty, !rhs.isEmpty else { continue }
            pairs.append((lhs, connectors[idx].0, connectors[idx].1, rhs))
        }
        return pairs.isEmpty ? nil : pairs
    }

    private static func parseSequence(lines: [String]) -> QMXSequenceDiagram? {
        var participantIDs: [String] = []
        var participantLabels: [String: String] = [:]
        var messages: [QMXSeqMessage] = []

        func ensureParticipant(_ id: String, label: String? = nil) {
            let cleanID = id.trimmingCharacters(in: .whitespaces)
            guard !cleanID.isEmpty else { return }
            if participantLabels[cleanID] == nil {
                participantIDs.append(cleanID)
                participantLabels[cleanID] = label ?? cleanID
            } else if let label, !label.isEmpty {
                participantLabels[cleanID] = label
            }
        }

        let partRegex = try? NSRegularExpression(pattern: #"^(?:participant|actor)\s+([^\s]+)(?:\s+as\s+(.+))?$"#, options: [.caseInsensitive])
        let msgRegex = try? NSRegularExpression(pattern: #"^([^\s:]+?)\s*(-->>|->>|-->|->)\s*([^\s:]+?)\s*:\s*(.+)$"#)

        for line in lines {
            let lower = line.lowercased()
            if lower == "end" || lower.hasPrefix("alt ") || lower.hasPrefix("else") || lower.hasPrefix("loop ") || lower.hasPrefix("opt ") || lower.hasPrefix("note ") {
                continue
            }
            let range = NSRange(line.startIndex..<line.endIndex, in: line)
            if let partRegex, let pm = partRegex.firstMatch(in: line, range: range),
               let idRange = Range(pm.range(at: 1), in: line) {
                let pid = String(line[idRange])
                var alias: String?
                if let aliasRange = Range(pm.range(at: 2), in: line) {
                    alias = String(line[aliasRange]).trimmingCharacters(in: .whitespaces)
                }
                ensureParticipant(pid, label: alias)
                continue
            }
            if let msgRegex, let mm = msgRegex.firstMatch(in: line, range: range),
               let r1 = Range(mm.range(at: 1), in: line),
               let rOp = Range(mm.range(at: 2), in: line),
               let r2 = Range(mm.range(at: 3), in: line),
               let rMsg = Range(mm.range(at: 4), in: line) {
                let from = String(line[r1])
                let op = String(line[rOp])
                let to = String(line[r2])
                let msg = String(line[rMsg]).trimmingCharacters(in: .whitespaces)
                ensureParticipant(from)
                ensureParticipant(to)
                messages.append(QMXSeqMessage(from: from, to: to, text: msg, dashed: op.hasPrefix("--")))
            }
        }

        guard !participantIDs.isEmpty, !messages.isEmpty else { return nil }
        let participants = participantIDs.map { QMXSeqParticipant(id: $0, label: participantLabels[$0] ?? $0) }
        return QMXSequenceDiagram(participants: participants, messages: messages)
    }
}
