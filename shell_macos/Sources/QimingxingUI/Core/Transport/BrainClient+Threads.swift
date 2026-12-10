import Foundation

// MARK: - BrainClient Loopback REST API (/api/threads)

extension BrainClient {
    func fetchThreads(limit: Int = 50, includeArchived: Bool = false) async -> [ThreadSummaryDTO] {
        var components = URLComponents(string: "\(apiBase)/api/threads")
        components?.queryItems = [
            URLQueryItem(name: "limit", value: String(limit)),
            URLQueryItem(name: "include_archived", value: includeArchived ? "true" : "false"),
        ]
        guard let url = components?.url else { return [] }
        do {
            let (data, response) = try await urlSession.data(from: url)
            guard (response as? HTTPURLResponse)?.statusCode == 200,
                  let obj = try JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let rawThreads = obj["threads"] as? [[String: Any]]
            else {
                return []
            }
            return rawThreads.compactMap(ThreadSummaryDTO.init(dict:))
        } catch {
            return []
        }
    }

    func fetchThreadHistory(threadId: String, limit: Int = 200) async -> ThreadDetailDTO? {
        guard let encoded = threadId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) else {
            return nil
        }
        var components = URLComponents(string: "\(apiBase)/api/threads/\(encoded)")
        components?.queryItems = [URLQueryItem(name: "limit", value: String(limit))]
        guard let url = components?.url else { return nil }
        do {
            let (data, response) = try await urlSession.data(from: url)
            guard (response as? HTTPURLResponse)?.statusCode == 200,
                  let obj = try JSONSerialization.jsonObject(with: data) as? [String: Any]
            else {
                return nil
            }
            return ThreadDetailDTO(dict: obj)
        } catch {
            return nil
        }
    }

    func createRemoteThread(threadId: String? = nil, title: String = "") async -> ThreadSummaryDTO? {
        guard let url = URL(string: "\(apiBase)/api/threads") else { return nil }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        var body: [String: Any] = ["title": title]
        if let threadId, !threadId.isEmpty {
            body["thread_id"] = threadId
        }
        req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        do {
            let (data, response) = try await urlSession.data(for: req)
            guard (response as? HTTPURLResponse)?.statusCode == 200,
                  let obj = try JSONSerialization.jsonObject(with: data) as? [String: Any]
            else {
                return nil
            }
            return ThreadSummaryDTO(dict: obj)
        } catch {
            return nil
        }
    }

    @discardableResult
    func renameThread(threadId: String, title: String) async -> Bool {
        await patchThread(threadId: threadId, body: ["title": title])
    }

    @discardableResult
    func archiveThread(threadId: String, archived: Bool) async -> Bool {
        await patchThread(threadId: threadId, body: ["archived": archived])
    }

    private func patchThread(threadId: String, body: [String: Any]) async -> Bool {
        guard let encoded = threadId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(apiBase)/api/threads/\(encoded)")
        else { return false }
        var req = URLRequest(url: url)
        req.httpMethod = "PATCH"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        do {
            let (_, response) = try await urlSession.data(for: req)
            return (response as? HTTPURLResponse)?.statusCode == 200
        } catch {
            return false
        }
    }
}
