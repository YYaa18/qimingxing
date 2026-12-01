import Foundation
import SwiftUI

@MainActor
final class WorkerProfileSettingsStore: ObservableObject {
    @Published var profiles: [WorkerProfileSummary] = []
    @Published var invalidProfiles: [InvalidWorkerProfile] = []
    @Published var selectedId: String?
    @Published var detail: WorkerProfileDetail?
    @Published var options = WorkerProfileOptions.fallback
    @Published var config = WorkerProfileConfig()
    @Published var loading = false
    @Published var busy = false
    @Published var errorMessage = ""
    @Published var statusMessage = ""
    private let previewMode: Bool

    init(
        previewProfiles: [WorkerProfileSummary]? = nil,
        previewDetail: WorkerProfileDetail? = nil,
        previewConfig: WorkerProfileConfig? = nil,
        previewOptions: WorkerProfileOptions? = nil
    ) {
        previewMode = previewProfiles != nil
        profiles = previewProfiles ?? []
        detail = previewDetail
        selectedId = previewDetail?.profileId ?? previewProfiles?.first?.profileId
        config = previewConfig ?? WorkerProfileConfig()
        options = previewOptions ?? .fallback
    }

    var selectedProfile: WorkerProfileSummary? {
        profiles.first { $0.profileId == selectedId }
    }

    func load(brainClient: BrainClient) async {
        guard !previewMode else { return }
        loading = true
        defer { loading = false }
        errorMessage = ""
        async let listResult = brainClient.fetchWorkerProfiles()
        async let optionsResult = brainClient.fetchWorkerProfileOptions()
        let (response, error) = await listResult
        options = await optionsResult
        guard let response else {
            errorMessage = error.isEmpty ? "WorkerProfile 列表加载失败" : error
            return
        }
        profiles = response.items
        invalidProfiles = response.invalid
        config = WorkerProfileConfig(
            enabled: response.enabled,
            defaultProfileId: response.defaultProfileId,
            allowSharedImport: response.allowSharedImport,
            rootDir: response.rootDir
        )
        let candidate = selectedId
        if let candidate, profiles.contains(where: { $0.profileId == candidate }) {
            await select(candidate, brainClient: brainClient)
        } else if let next = profiles.first(where: { $0.isDefault }) ?? profiles.first {
            await select(next.profileId, brainClient: brainClient)
        } else {
            selectedId = nil
            detail = nil
        }
    }

    func select(_ profileId: String, brainClient: BrainClient) async {
        selectedId = profileId
        detail = nil
        guard !previewMode else { return }
        let (item, error) = await brainClient.fetchWorkerProfile(profileId: profileId)
        guard selectedId == profileId else { return }
        if let item {
            detail = item
        } else {
            errorMessage = error.isEmpty ? "WorkerProfile 详情加载失败" : error
        }
    }

    func save(
        profileId: String,
        name: String,
        description: String,
        components: [String: Any],
        isNew: Bool,
        brainClient: BrainClient
    ) async -> (Bool, String) {
        busy = true
        defer { busy = false }
        if isNew, profiles.contains(where: { $0.profileId == profileId }) {
            return (false, "同名 WorkerProfile 已存在，请换一个 id 或编辑现有配置")
        }
        let valid = await brainClient.validateWorkerProfile(components: components)
        guard valid.0 else { return (false, valid.1) }
        let result = await brainClient.saveWorkerProfile(
            profileId: profileId,
            name: name,
            description: description,
            components: components
        )
        guard let saved = result.0 else {
            return (false, result.1)
        }
        detail = saved
        selectedId = saved.profileId
        await reloadProfiles(brainClient: brainClient)
        statusMessage = isNew ? "已创建 \(saved.profileId)" : "已保存 \(saved.profileId)"
        return (true, "")
    }

    func delete(profileId: String, brainClient: BrainClient) async -> (Bool, String) {
        busy = true
        defer { busy = false }
        let result = await brainClient.deleteWorkerProfile(profileId: profileId)
        if result.0 {
            statusMessage = "已删除 \(profileId)"
            if selectedId == profileId { selectedId = nil; detail = nil }
            await reloadProfiles(brainClient: brainClient)
            if selectedId == nil,
               let next = profiles.first(where: { $0.isDefault }) ?? profiles.first {
                await select(next.profileId, brainClient: brainClient)
            }
        }
        return result
    }

    func export(
        profileId: String,
        brainClient: BrainClient
    ) async -> ([String: Any]?, String) {
        busy = true
        defer { busy = false }
        return await brainClient.exportWorkerProfile(profileId: profileId)
    }

    func importProfile(
        payload: [String: Any],
        brainClient: BrainClient
    ) async -> (Bool, String) {
        busy = true
        defer { busy = false }
        let result = await brainClient.importWorkerProfile(payload: payload)
        guard let imported = result.0 else { return (false, result.1) }
        statusMessage = "已导入 \(imported.profileId)"
        selectedId = imported.profileId
        detail = imported
        await reloadProfiles(brainClient: brainClient)
        return (true, "")
    }

    func setDefault(
        profileId: String,
        brainClient: BrainClient
    ) async -> (Bool, String) {
        let (ok, message) = await brainClient.saveSettings([
            "worker_profiles": ["default_profile_id": profileId]
        ])
        if ok {
            config.defaultProfileId = profileId
            profiles = profiles.map { item in
                WorkerProfileSummary(
                    profileId: item.profileId,
                    name: item.name,
                    description: item.description,
                    version: item.version,
                    source: item.source,
                    seed: item.seed,
                    isDefault: item.profileId == profileId,
                    domains: item.domains
                )
            }
            statusMessage = profileId.isEmpty
                ? "已关闭默认 WorkerProfile"
                : "默认 WorkerProfile 已设为 \(profileId)"
        }
        return (ok, message)
    }

    func setEnabled(
        _ enabled: Bool,
        brainClient: BrainClient
    ) async -> (Bool, String) {
        let result = await brainClient.saveSettings([
            "worker_profiles": ["enabled": enabled]
        ])
        if result.0 { config.enabled = enabled }
        return result
    }

    func setAllowSharedImport(
        _ allowed: Bool,
        brainClient: BrainClient
    ) async -> (Bool, String) {
        let result = await brainClient.saveSettings([
            "worker_profiles": ["allow_shared_import": allowed]
        ])
        if result.0 { config.allowSharedImport = allowed }
        return result
    }

    private func reloadProfiles(brainClient: BrainClient) async {
        let (response, error) = await brainClient.fetchWorkerProfiles()
        guard let response else {
            errorMessage = error
            return
        }
        profiles = response.items
        invalidProfiles = response.invalid
        config.defaultProfileId = response.defaultProfileId
        config.enabled = response.enabled
        config.allowSharedImport = response.allowSharedImport
        if let selectedId,
           let refreshed = response.items.first(where: { $0.profileId == selectedId }) {
            if let existing = detail {
                detail = WorkerProfileDetail(
                    profileId: refreshed.profileId,
                    name: refreshed.name,
                    description: refreshed.description,
                    version: refreshed.version,
                    source: refreshed.source,
                    seed: refreshed.seed,
                    isDefault: refreshed.isDefault,
                    domains: refreshed.domains,
                    componentsJSON: existing.componentsJSON
                )
            }
        }
    }
}
