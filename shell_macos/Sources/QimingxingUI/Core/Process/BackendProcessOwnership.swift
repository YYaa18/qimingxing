import Foundation
import Darwin

enum BackendService: String, Codable, CaseIterable, Sendable {
    case brain
    case senses

    var moduleName: String {
        switch self {
        case .brain: return "brain.main"
        case .senses: return "senses.main"
        }
    }
}

struct BackendProcessRecord: Codable, Equatable, Sendable {
    let service: BackendService
    let pid: Int32
    let pgid: Int32
    let nonce: UUID
    let startedAt: Date
}

struct BackendProcessSnapshot: Codable, Sendable {
    var brain: BackendProcessRecord?
    var senses: BackendProcessRecord?

    init(brain: BackendProcessRecord? = nil, senses: BackendProcessRecord? = nil) {
        self.brain = brain
        self.senses = senses
    }

    subscript(service: BackendService) -> BackendProcessRecord? {
        get {
            switch service {
            case .brain: return brain
            case .senses: return senses
            }
        }
        set {
            switch service {
            case .brain: brain = newValue
            case .senses: senses = newValue
            }
        }
    }
}

final class BackendProcessOwnershipStore: @unchecked Sendable {
    private let fileURL: URL
    private let queue = DispatchQueue(label: "com.qimingxing.backend-process-ownership")

    init(fileURL: URL) {
        self.fileURL = fileURL
    }

    func load() -> BackendProcessSnapshot {
        queue.sync {
            guard let data = try? Data(contentsOf: fileURL) else { return BackendProcessSnapshot() }
            return (try? JSONDecoder().decode(BackendProcessSnapshot.self, from: data))
                ?? BackendProcessSnapshot()
        }
    }

    func update(_ record: BackendProcessRecord) {
        queue.sync {
            var snapshot = loadLocked()
            snapshot[record.service] = record
            saveLocked(snapshot)
        }
    }

    func remove(service: BackendService) {
        queue.sync {
            var snapshot = loadLocked()
            snapshot[service] = nil
            saveLocked(snapshot)
        }
    }

    func remove(_ record: BackendProcessRecord) {
        queue.sync {
            var snapshot = loadLocked()
            guard snapshot[record.service] == record else { return }
            snapshot[record.service] = nil
            saveLocked(snapshot)
        }
    }

    private func loadLocked() -> BackendProcessSnapshot {
        guard let data = try? Data(contentsOf: fileURL) else { return BackendProcessSnapshot() }
        return (try? JSONDecoder().decode(BackendProcessSnapshot.self, from: data))
            ?? BackendProcessSnapshot()
    }

    private func saveLocked(_ snapshot: BackendProcessSnapshot) {
        guard let data = try? JSONEncoder().encode(snapshot) else { return }
        try? FileManager.default.createDirectory(
            at: fileURL.deletingLastPathComponent(),
            withIntermediateDirectories: true
        )
        try? data.write(to: fileURL, options: .atomic)
        try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: fileURL.path)
    }
}

struct BackendProcessInspector: Sendable {
    var command: @Sendable (Int32) -> String?
    var environment: @Sendable (Int32) -> String?
    var groupID: @Sendable (Int32) -> Int32?

    static let live = BackendProcessInspector(
        command: { pid in runPS(["-p", String(pid), "-o", "command="]) },
        environment: { pid in runPS(["eww", "-p", String(pid), "-o", "command="]) },
        groupID: { pid in
            let value = Darwin.getpgid(pid)
            return value >= 0 ? value : nil
        }
    )

    func owns(_ record: BackendProcessRecord) -> Bool {
        guard record.pid > 0, record.pgid > 0 else { return false }
        guard groupID(record.pid) == record.pgid else { return false }
        guard let command = command(record.pid), command.contains(record.service.moduleName) else { return false }
        guard let environment = environment(record.pid) else { return false }
        return environment.contains("QIMINGXING_PROCESS_NONCE=\(record.nonce.uuidString)")
    }

    private static func runPS(_ arguments: [String]) -> String? {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/bin/ps")
        process.arguments = arguments
        let pipe = Pipe()
        process.standardOutput = pipe
        process.standardError = Pipe()
        do {
            try process.run()
        } catch {
            return nil
        }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        guard process.terminationStatus == 0 else { return nil }
        return String(data: data, encoding: .utf8)
    }
}

struct BackendProcessTerminator: Sendable {
    var signalGroup: @Sendable (Int32, Int32) -> Bool
    var groupExists: @Sendable (Int32) -> Bool
    var sleep: @Sendable (TimeInterval) -> Void

    static let live = BackendProcessTerminator(
        signalGroup: { pgid, signal in Darwin.kill(-pgid, signal) == 0 },
        groupExists: { pgid in Darwin.kill(-pgid, 0) == 0 },
        sleep: { Thread.sleep(forTimeInterval: $0) }
    )

    func terminate(_ record: BackendProcessRecord, gracePeriod: TimeInterval = 1.5) {
        guard record.pgid > 0 else { return }
        _ = signalGroup(record.pgid, SIGTERM)
        let deadline = Date().addingTimeInterval(max(0, gracePeriod))
        while groupExists(record.pgid) && Date() < deadline {
            sleep(0.05)
        }
        if groupExists(record.pgid) {
            _ = signalGroup(record.pgid, SIGKILL)
        }
    }
}
