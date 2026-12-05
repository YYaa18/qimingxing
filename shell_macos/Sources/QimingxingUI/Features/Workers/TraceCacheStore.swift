import Foundation

/// Trace REST pages live outside BrainClient and outside view state. The store
/// is bounded so inspecting many historical tasks cannot grow memory forever.
actor TraceCacheStore {
    static let shared = TraceCacheStore()

    private struct CacheKey: Hashable {
        let taskId: String
        let cursor: String?
    }

    private var pages: [CacheKey: TraceResponse] = [:]
    private let maximumPages = 200

    func response(taskId: String, cursor: String? = nil) -> TraceResponse? {
        pages[CacheKey(taskId: TraceTaskID.normalize(taskId), cursor: cursor)]
    }

    @discardableResult
    func insert(_ response: TraceResponse, taskId: String, cursor: String? = nil) -> TraceResponse {
        if pages.count >= maximumPages {
            if let first = pages.keys.first {
                pages.removeValue(forKey: first)
            }
        }
        let key = CacheKey(taskId: TraceTaskID.normalize(taskId), cursor: cursor)
        pages[key] = response
        return response
    }

    func remove(taskId: String) {
        let normalized = TraceTaskID.normalize(taskId)
        pages = pages.filter { $0.key.taskId != normalized }
    }
}
