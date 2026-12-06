import Foundation

extension BrainClient {
    enum TraceAPIError: LocalizedError {
        case invalidURL
        case invalidResponse
        case httpStatus(Int, String)

        var errorDescription: String? {
            switch self {
            case .invalidURL:
                return "Trace 接口地址无效"
            case .invalidResponse:
                return "Trace 接口响应无效"
            case .httpStatus(let status, let detail):
                return detail.isEmpty ? "Trace 请求失败（HTTP \(status)）" : detail
            }
        }
    }

    func fetchTraceByTask(
        taskId: String,
        includeAbandoned: Bool = true,
        limit: Int = 100,
        cursor: String? = nil
    ) async throws -> TraceResponse {
        let normalized = TraceTaskID.normalize(taskId)
        guard let encoded = normalized.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) else {
            throw TraceAPIError.invalidURL
        }
        return try await fetchTrace(
            path: "/api/traces/by-task/\(encoded)",
            includeAbandoned: includeAbandoned,
            limit: limit,
            cursor: cursor
        )
    }

    func fetchTrace(
        traceId: String,
        includeAbandoned: Bool = true,
        limit: Int = 100,
        cursor: String? = nil
    ) async throws -> TraceResponse {
        guard let encoded = traceId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) else {
            throw TraceAPIError.invalidURL
        }
        return try await fetchTrace(
            path: "/api/traces/\(encoded)",
            includeAbandoned: includeAbandoned,
            limit: limit,
            cursor: cursor
        )
    }

    private func fetchTrace(
        path: String,
        includeAbandoned: Bool,
        limit: Int,
        cursor: String?
    ) async throws -> TraceResponse {
        var components = URLComponents(string: "\(apiBase)\(path)")
        var queryItems = [
            URLQueryItem(name: "include_abandoned", value: includeAbandoned ? "true" : "false"),
            URLQueryItem(name: "limit", value: String(max(50, min(100, limit))))
        ]
        if let cursor, !cursor.isEmpty {
            queryItems.append(URLQueryItem(name: "cursor", value: cursor))
        }
        components?.queryItems = queryItems
        guard let url = components?.url else { throw TraceAPIError.invalidURL }

        let (data, response) = try await urlSession.data(from: url)
        guard let http = response as? HTTPURLResponse else { throw TraceAPIError.invalidResponse }
        guard (200..<300).contains(http.statusCode) else {
            let message = Self.traceAPIErrorMessage(from: data)
            throw TraceAPIError.httpStatus(http.statusCode, message)
        }

        // JSONDecoder is intentionally detached: REST/JSON work must never run
        // on the main actor, even for a 100-span page.
        return try await Task.detached(priority: .utility) {
            try JSONDecoder().decode(TraceResponse.self, from: data)
        }.value
    }

    func exportTraceEval(
        traceId: String,
        writeFile: Bool = true
    ) async throws -> TraceEvalExportResult {
        guard let encoded = traceId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(apiBase)/api/traces/\(encoded)/export-eval")
        else { throw TraceAPIError.invalidURL }

        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONSerialization.data(withJSONObject: ["write_file": writeFile])
        let (data, response) = try await urlSession.data(for: request)
        guard let http = response as? HTTPURLResponse else { throw TraceAPIError.invalidResponse }
        guard (200..<300).contains(http.statusCode) else {
            throw TraceAPIError.httpStatus(http.statusCode, Self.traceAPIErrorMessage(from: data))
        }
        return try await Task.detached(priority: .utility) {
            try JSONDecoder().decode(TraceEvalExportResult.self, from: data)
        }.value
    }

    nonisolated static func traceAPIErrorMessage(from data: Data) -> String {
        guard let object = JSONHelper.dict(from: data) else { return "" }
        if let detail = object["detail"] as? String { return detail }
        if let message = object["message"] as? String { return message }
        return ""
    }
}
