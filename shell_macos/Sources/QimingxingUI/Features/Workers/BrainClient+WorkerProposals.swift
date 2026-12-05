import Foundation

extension BrainClient {
    func fetchWorkerProposals(slug: String) async throws -> [WorkerProposal] {
        guard let encoded = slug.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(apiBase)/api/workers/\(encoded)/proposals")
        else { throw TraceAPIError.invalidURL }

        let (data, response) = try await urlSession.data(from: url)
        guard let http = response as? HTTPURLResponse else { throw TraceAPIError.invalidResponse }
        guard (200..<300).contains(http.statusCode) else {
            throw TraceAPIError.httpStatus(http.statusCode, Self.traceAPIErrorMessage(from: data))
        }
        return try await Task.detached(priority: .utility) {
            try JSONDecoder().decode(WorkerProposalListPayload.self, from: data).items
        }.value
    }

    func applyWorkerProposal(
        slug: String,
        proposalId: String
    ) async throws -> (proposal: WorkerProposal?, message: String) {
        try await mutateWorkerProposal(slug: slug, proposalId: proposalId, action: "apply")
    }

    func dismissWorkerProposal(
        slug: String,
        proposalId: String
    ) async throws -> (proposal: WorkerProposal?, message: String) {
        try await mutateWorkerProposal(slug: slug, proposalId: proposalId, action: "dismiss")
    }

    func revertWorkerProposal(
        slug: String,
        proposalId: String
    ) async throws -> (proposal: WorkerProposal?, message: String) {
        try await mutateWorkerProposal(slug: slug, proposalId: proposalId, action: "revert")
    }

    private func mutateWorkerProposal(
        slug: String,
        proposalId: String,
        action: String
    ) async throws -> (proposal: WorkerProposal?, message: String) {
        guard let encodedSlug = slug.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let encodedProposal = proposalId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed),
              let url = URL(string: "\(apiBase)/api/workers/\(encodedSlug)/proposals/\(encodedProposal)/\(action)")
        else { throw TraceAPIError.invalidURL }

        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = Data("{}".utf8)
        let (data, response) = try await urlSession.data(for: request)
        guard let http = response as? HTTPURLResponse else { throw TraceAPIError.invalidResponse }
        guard (200..<300).contains(http.statusCode) else {
            throw TraceAPIError.httpStatus(http.statusCode, Self.traceAPIErrorMessage(from: data))
        }
        let result = try await Task.detached(priority: .utility) {
            try JSONDecoder().decode(WorkerProposalMutationPayload.self, from: data)
        }.value
        return (result.proposal, result.message)
    }
}

private struct WorkerProposalListPayload: Decodable {
    let items: [WorkerProposal]

    private enum CodingKeys: String, CodingKey {
        case items
        case proposals
    }

    init(from decoder: any Decoder) throws {
        if let items = try? decoder.singleValueContainer().decode([WorkerProposal].self) {
            self.items = items
            return
        }
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.items = try container.decodeIfPresent([WorkerProposal].self, forKey: .items)
            ?? container.decodeIfPresent([WorkerProposal].self, forKey: .proposals)
            ?? []
    }
}

private struct WorkerProposalMutationPayload: Decodable {
    let proposal: WorkerProposal?
    let message: String

    private enum CodingKeys: String, CodingKey {
        case proposal
        case item
        case message
    }

    init(from decoder: any Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.proposal = try container.decodeIfPresent(WorkerProposal.self, forKey: .proposal)
            ?? container.decodeIfPresent(WorkerProposal.self, forKey: .item)
        self.message = try container.decodeIfPresent(String.self, forKey: .message) ?? ""
    }
}
