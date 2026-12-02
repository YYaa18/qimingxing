import Foundation

/// Standard Protocol v1.0 error codes for `host.capability_result`.
public enum HostCapabilityErrorCode: String, Sendable, Equatable {
    case permissionDenied = "permission_denied"
    case notSupported = "not_supported"
    case timeout = "timeout"
    case hostDisconnected = "host_disconnected"
    case invalidArgs = "invalid_args"
    case executionFailed = "execution_failed"
}

/// Swift 6 Sendable JSON value used across Host Capability boundaries.
public enum HostCapabilityJSON: Sendable, Equatable {
    case null
    case bool(Bool)
    case int(Int)
    case double(Double)
    case string(String)
    case array([HostCapabilityJSON])
    case object([String: HostCapabilityJSON])

    public init(any value: Any) {
        if value is NSNull {
            self = .null
        } else if let n = value as? NSNumber {
            // Distinguish CFBoolean from numeric NSNumber.
            if CFGetTypeID(n) == CFBooleanGetTypeID() {
                self = .bool(n.boolValue)
            } else if floor(n.doubleValue) == n.doubleValue, n.doubleValue >= Double(Int.min), n.doubleValue <= Double(Int.max) {
                self = .int(n.intValue)
            } else {
                self = .double(n.doubleValue)
            }
        } else if let b = value as? Bool {
            self = .bool(b)
        } else if let i = value as? Int {
            self = .int(i)
        } else if let d = value as? Double {
            self = .double(d)
        } else if let s = value as? String {
            self = .string(s)
        } else if let arr = value as? [Any] {
            self = .array(arr.map(HostCapabilityJSON.init(any:)))
        } else if let dict = value as? [String: Any] {
            var out: [String: HostCapabilityJSON] = [:]
            for (k, v) in dict {
                out[k] = HostCapabilityJSON(any: v)
            }
            self = .object(out)
        } else {
            self = .string(String(describing: value))
        }
    }

    public var foundationObject: Any {
        switch self {
        case .null:
            return NSNull()
        case .bool(let b):
            return b
        case .int(let i):
            return i
        case .double(let d):
            return d
        case .string(let s):
            return s
        case .array(let arr):
            return arr.map(\.foundationObject)
        case .object(let dict):
            var out: [String: Any] = [:]
            for (k, v) in dict {
                out[k] = v.foundationObject
            }
            return out
        }
    }

    public var stringValue: String? {
        if case .string(let s) = self { return s }
        return nil
    }

    public var intValue: Int? {
        switch self {
        case .int(let i): return i
        case .double(let d): return Int(d)
        case .string(let s): return Int(s)
        default: return nil
        }
    }

    public static func fromDictionary(_ raw: [String: Any]) -> [String: HostCapabilityJSON] {
        var out: [String: HostCapabilityJSON] = [:]
        for (k, v) in raw {
            out[k] = HostCapabilityJSON(any: v)
        }
        return out
    }
}

/// Structured result produced by a `HostCapabilityProvider`.
public struct HostCapabilityOutcome: Sendable, Equatable {
    public let ok: Bool
    public let data: [String: HostCapabilityJSON]
    public let errorCode: HostCapabilityErrorCode?
    public let errorMessage: String

    public static func success(_ data: [String: HostCapabilityJSON]) -> HostCapabilityOutcome {
        HostCapabilityOutcome(ok: true, data: data, errorCode: nil, errorMessage: "")
    }

    public static func failure(
        code: HostCapabilityErrorCode,
        message: String,
        data: [String: HostCapabilityJSON] = [:]
    ) -> HostCapabilityOutcome {
        HostCapabilityOutcome(ok: false, data: data, errorCode: code, errorMessage: message)
    }

    public func toResultPayload(requestId: String, capability: String) -> [String: Any] {
        var rawData: [String: Any] = [:]
        for (k, v) in data {
            rawData[k] = v.foundationObject
        }
        return [
            "request_id": requestId,
            "capability": capability,
            "ok": ok,
            "data": rawData,
            "error_code": ok ? "" : (errorCode?.rawValue ?? HostCapabilityErrorCode.executionFailed.rawValue),
            "error_message": ok ? "" : errorMessage
        ]
    }
}

/// A module that implements one or more canonical Host Capabilities.
public protocol HostCapabilityProvider: Sendable {
    var supportedCapabilities: [String] { get }
    func invoke(capability: String, args: [String: HostCapabilityJSON]) async -> HostCapabilityOutcome
}

/// Thread-safe one-shot gate ensuring a raced timeout returns immediately even
/// if an underlying ObjC completion callback ignores structured cancellation.
private final class OnceResumeGate<T: Sendable>: @unchecked Sendable {
    private let lock = NSLock()
    private var continuation: CheckedContinuation<T, Never>?
    private var pendingTaskToCancel: Task<Void, Never>?

    init(_ continuation: CheckedContinuation<T, Never>) {
        self.continuation = continuation
    }

    func setCompanionTask(_ task: Task<Void, Never>) {
        lock.lock()
        let alreadyDone = (continuation == nil)
        if !alreadyDone {
            pendingTaskToCancel = task
        }
        lock.unlock()
        if alreadyDone {
            task.cancel()
        }
    }

    func finish(_ value: T) {
        lock.lock()
        guard let cont = continuation else {
            lock.unlock()
            return
        }
        continuation = nil
        let companion = pendingTaskToCancel
        pendingTaskToCancel = nil
        lock.unlock()
        companion?.cancel()
        cont.resume(returning: value)
    }
}

/// Central Host-side router matching incoming `host.capability_invoke` envelopes
/// to registered native providers and enforcing non-blocking per-call timeouts.
public final class HostCapabilityDispatcher: Sendable {
    private let providersByCapability: [String: any HostCapabilityProvider]
    public let declaredCapabilities: [String]

    public init(providers: [any HostCapabilityProvider]) {
        var map: [String: any HostCapabilityProvider] = [:]
        var ordered: [String] = []
        for provider in providers {
            for cap in provider.supportedCapabilities {
                let trimmed = cap.trimmingCharacters(in: .whitespacesAndNewlines)
                guard !trimmed.isEmpty, map[trimmed] == nil else { continue }
                map[trimmed] = provider
                ordered.append(trimmed)
            }
        }
        self.providersByCapability = map
        self.declaredCapabilities = ordered
    }

    public func dispatch(
        capability: String,
        args: [String: HostCapabilityJSON],
        timeoutMs: Int = 8000
    ) async -> HostCapabilityOutcome {
        guard let provider = providersByCapability[capability] else {
            return .failure(
                code: .notSupported,
                message: "当前 macOS 宿主未注册能力 `\(capability)`。"
            )
        }
        let clampedMs = max(100, min(120_000, timeoutMs))
        let timeoutNs = UInt64(clampedMs) * 1_000_000

        return await withCheckedContinuation { (cont: CheckedContinuation<HostCapabilityOutcome, Never>) in
            let gate = OnceResumeGate(cont)
            let workTask = Task.detached(priority: .userInitiated) {
                let outcome = await provider.invoke(capability: capability, args: args)
                gate.finish(outcome)
            }
            let timerTask = Task.detached(priority: .utility) {
                do {
                    try await Task.sleep(nanoseconds: timeoutNs)
                } catch {
                    return
                }
                workTask.cancel()
                gate.finish(
                    .failure(
                        code: .timeout,
                        message: "macOS 宿主执行 `\(capability)` 超时（>\(clampedMs)ms）。"
                    )
                )
            }
            gate.setCompanionTask(timerTask)
        }
    }

    public func dispatchToPayload(
        requestId: String,
        capability: String,
        rawArgs: [String: Any],
        timeoutMs: Int = 8000
    ) async -> [String: Any] {
        let parsedArgs = HostCapabilityJSON.fromDictionary(rawArgs)
        let outcome = await dispatch(capability: capability, args: parsedArgs, timeoutMs: timeoutMs)
        return outcome.toResultPayload(requestId: requestId, capability: capability)
    }
}
