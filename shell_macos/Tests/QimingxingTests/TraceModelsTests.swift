import XCTest
@testable import QimingxingUI

final class TraceModelsTests: XCTestCase {
    func testRESTTraceResponseDecodesFullSpanAndStableCursor() throws {
        let data = Data(traceJSON.utf8)
        let response = try JSONDecoder().decode(TraceResponse.self, from: data)

        XCTAssertEqual(response.spans.count, 2)
        XCTAssertEqual(response.nextCursor, "cursor:1700000000.0:spn_bbb")
        XCTAssertEqual(response.abandonedBranches, ["fork_from_spn_root"])
        XCTAssertEqual(response.summary.steps, 12)
        XCTAssertEqual(response.summary.elapsedMS, 18_400)
        XCTAssertEqual(response.summary.unresolvedPitfallCount, 1)

        let pitfall = try XCTUnwrap(response.spans.first)
        XCTAssertEqual(pitfall.spanID, "spn_aaa")
        XCTAssertEqual(pitfall.originTurnID, "turn_origin")
        XCTAssertEqual(pitfall.pitfallCode, .pathMandateViolation)
        XCTAssertFalse(pitfall.resolved)
        XCTAssertEqual(pitfall.recoverySpanID, "")
        XCTAssertFalse(pitfall.isAbandoned)
        XCTAssertEqual(pitfall.inputPreview, "path=/tmp/out")
        XCTAssertEqual(pitfall.injectedSkillIDs, ["path-guard"])

        let abandoned = try XCTUnwrap(response.spans.last)
        XCTAssertTrue(abandoned.isAbandoned)
        XCTAssertEqual(abandoned.branch, "fork_from_spn_root")
    }

    func testCompactWebSocketEventDecodesAndMergesWithoutErasingRESTMetadata() throws {
        let event = try JSONDecoder().decode(
            TraceSpanEvent.self,
            from: Data(compactEventJSON.utf8)
        )
        XCTAssertEqual(event.spanID, "spn_aaa")
        XCTAssertEqual(event.startedAt, 1_700_000_000.25)
        XCTAssertEqual(event.branch, "main")
        XCTAssertEqual(event.workerSlug, "research_analyst")
        XCTAssertEqual(event.pitfallCode, .toolSchemaError)

        var rest = try JSONDecoder().decode(
            TraceResponse.self,
            from: Data(traceJSON.utf8)
        ).spans[0]
        rest.resolved = true
        rest.recoverySpanID = "spn_recovery"
        rest.inputPreview = "must survive"

        let merged = rest.merging(event)
        XCTAssertEqual(merged.spanID, rest.spanID)
        XCTAssertEqual(merged.component, "tool:web_search")
        XCTAssertEqual(merged.durationMS, 240)
        XCTAssertTrue(merged.resolved)
        XCTAssertEqual(merged.recoverySpanID, "spn_recovery")
        XCTAssertEqual(merged.inputPreview, "must survive")
        XCTAssertEqual(merged.pitfallCode, .toolSchemaError)
    }

    func testAllNinePitfallCodesMatchPythonContract() {
        let expected = [
            "TOOL_SCHEMA_ERROR",
            "PATH_MANDATE_VIOLATION",
            "SAFETY_BLOCKED",
            "APPROVAL_DENIED",
            "LOOP_REPEAT",
            "VERIFIER_REJECT",
            "DETOUR_WASTE",
            "CONTEXT_OVERFLOW",
            "GIT_CONFLICT",
        ]
        XCTAssertEqual(PitfallCode.allCases.map(\.rawValue), expected)
        for raw in expected {
            XCTAssertNotNil(PitfallCode(rawValue: raw))
        }
    }

    func testProposalDecodesStatusYAMLDiffMetricsAndCommits() throws {
        let proposal = try JSONDecoder().decode(
            WorkerProposal.self,
            from: Data(proposalJSON.utf8)
        )
        XCTAssertEqual(proposal.id, "prop_123")
        XCTAssertEqual(proposal.workerSlug, "research_analyst")
        XCTAssertEqual(proposal.status, .applied)
        XCTAssertEqual(proposal.pitfallCode, .pathMandateViolation)
        XCTAssertTrue(proposal.beforeYAML.contains("allowed_paths"))
        XCTAssertTrue(proposal.afterYAML.contains("/tmp/research"))
        XCTAssertTrue(proposal.unifiedDiff.contains("+  - /tmp/research"))
        XCTAssertEqual(proposal.beforeMetrics.pitfallRate, 0.18)
        XCTAssertEqual(proposal.afterMetrics.pitfallRate, 0.04)
        XCTAssertEqual(proposal.baseGitCommit, "base123")
        XCTAssertEqual(proposal.appliedGitCommit, "applied456")
        XCTAssertEqual(proposal.revertedGitCommit, "")
    }

    func testWorkspaceTaskIDNormalizationOnlyStripsAPITaskPrefix() {
        XCTAssertEqual(TraceTaskID.normalize("task_bg_123"), "bg_123")
        XCTAssertEqual(TraceTaskID.normalize("bg_123"), "bg_123")
        XCTAssertEqual(TraceTaskID.normalize("task_phase_demo"), "task_phase_demo")
    }

    func testWorkerStatsParsesTopThreePitfalls() {
        let stats = WorkerStats7d.parse([
            "runs_7d": 14,
            "top_pitfalls": [
                ["pitfall_code": "PATH_MANDATE_VIOLATION", "count": 5, "rate": 0.35],
                ["pitfall_code": "TOOL_SCHEMA_ERROR", "count": 3],
                ["pitfall_code": "LOOP_REPEAT", "count": 2],
                ["pitfall_code": "GIT_CONFLICT", "count": 1],
            ],
        ])
        XCTAssertEqual(stats.topPitfalls.count, 3)
        XCTAssertEqual(stats.topPitfalls.first?.code, .pathMandateViolation)
        XCTAssertEqual(stats.topPitfalls.first?.rate, 0.35)
    }

    func testTraceCacheStoreNormalizesTaskIDs() async {
        let cache = TraceCacheStore()
        let response = TraceResponse(spans: [], nextCursor: "next")
        await cache.insert(response, taskId: "task_bg_cache")
        let cached = await cache.response(taskId: "bg_cache")
        XCTAssertEqual(cached?.nextCursor, "next")
        await cache.remove(taskId: "task_bg_cache")
        let removed = await cache.response(taskId: "bg_cache")
        XCTAssertNil(removed)
    }

    func testWrappedTraceResponseAndCursorArrayMatchPythonAPI() throws {
        let wrapped = """
        {
          "status": "ok",
          "trace_id": "trc_turn_1",
          "trace": {
            "trace_id": "trc_turn_1",
            "spans": [],
            "summary": null,
            "abandoned_branches": [],
            "next_cursor": [1700000000.25, "spn_bbb"]
          }
        }
        """
        let response = try JSONDecoder().decode(TraceResponse.self, from: Data(wrapped.utf8))
        XCTAssertEqual(response.traceID, "trc_turn_1")
        XCTAssertEqual(response.nextCursor, "1700000000.25:spn_bbb")
        XCTAssertEqual(response.summary.steps, nil)
    }

    func testProposalDecodesCurrentPythonStorageShape() throws {
        let storage = """
        {
          "proposal_id": "prp_storage",
          "worker_slug": "research_analyst",
          "pitfall_code": "LOOP_REPEAT",
          "title": "降低 LOOP_REPEAT 复发率",
          "rationale": "近 7 天出现 4 次。",
          "patch_json": {
            "before_yaml": "output: {}\\n",
            "after_yaml": "output:\\n  system_instructions: stop\\n",
            "unified_diff": "-output: {}\\n+output:\\n+  system_instructions: stop\\n"
          },
          "evidence_trace_ids_json": [],
          "status": "pending",
          "before_metrics_json": {
            "success_rate": 0.8,
            "average_steps": 12.5,
            "average_duration_ms": 1000,
            "trace_count": 10
          },
          "after_metrics_json": {},
          "base_git_commit": "base123",
          "applied_git_commit": "",
          "reverted_git_commit": "",
          "created_at": 1700000000.0,
          "applied_at": null,
          "reverted_at": null,
          "updated_at": 1700000000.0
        }
        """
        let proposal = try JSONDecoder().decode(WorkerProposal.self, from: Data(storage.utf8))
        XCTAssertEqual(proposal.status, .pending)
        XCTAssertTrue(proposal.afterYAML.contains("system_instructions"))
        XCTAssertTrue(proposal.unifiedDiff.contains("+  system_instructions"))
        XCTAssertEqual(proposal.beforeMetrics.averageSteps, 12.5)
        XCTAssertEqual(proposal.beforeMetrics.runs, 10)
    }

    @MainActor
    func testViewModelFiltersOtherTasksAndBatchesDuplicateWebSocketSpans() async throws {
        let client = BrainClient(
            httpBase: "http://127.0.0.1:18790",
            wsURLString: "ws://127.0.0.1:18790/ws",
            appVersion: "test",
            desktopActions: DesktopActions(),
            audioPlayer: AudioStreamPlayer()
        )
        let model = TaskTraceViewModel(
            taskId: "task_bg_trace_test",
            taskStatus: "running",
            brainClient: client,
            previewResponse: TraceResponse(spans: [])
        )
        client.traceEventSubject.send(TraceSpanEvent(
            spanID: "spn_other",
            traceID: "trc_other",
            ticketID: "task_bg_other",
            startedAt: 1
        ))
        client.traceEventSubject.send(TraceSpanEvent(
            spanID: "spn_mine",
            traceID: "trc_mine",
            ticketID: "task_bg_trace_test",
            startedAt: 2
        ))
        client.traceEventSubject.send(TraceSpanEvent(
            spanID: "spn_mine",
            traceID: "trc_mine",
            ticketID: "task_bg_trace_test",
            startedAt: 2
        ))
        try await Task.sleep(nanoseconds: 120_000_000)
        XCTAssertEqual(model.spans.map(\.spanID), ["spn_mine"])
    }

    @MainActor
    func testViewModelAutoExpandsFailuresAndUnresolvedPitfalls() {
        let unresolved = TraceSpan(
            spanID: "spn_pitfall",
            phase: .execute,
            component: "tool:test",
            pitfallCode: .loopRepeat,
            resolved: false
        )
        let failed = TaskTraceViewModel(
            taskId: "bg_failed",
            taskStatus: "failed",
            brainClient: nil,
            previewResponse: TraceResponse(spans: [])
        )
        XCTAssertTrue(failed.isExpanded)

        let pitfall = TaskTraceViewModel(
            taskId: "bg_pitfall",
            taskStatus: "completed",
            brainClient: nil,
            previewResponse: TraceResponse(spans: [unresolved])
        )
        XCTAssertTrue(pitfall.isExpanded)
        XCTAssertEqual(pitfall.unresolvedPitfallCount, 1)
    }

    private var traceJSON: String {
        """
        {
          "spans": [
            {
              "span_id": "spn_aaa",
              "parent_span_id": "spn_root",
              "trace_id": "trc_turn_1",
              "ticket_id": "bg_123",
              "turn_id": "bg_123",
              "origin_turn_id": "turn_origin",
              "session_id": "session_1",
              "branch": "main",
              "run_mode": "prod",
              "phase": "execute",
              "component": "tool:shell",
              "worker_slug": "research_analyst",
              "outcome": "blocked",
              "pitfall_code": "PATH_MANDATE_VIOLATION",
              "started_at": 1700000000.0,
              "duration_ms": 120,
              "prompt_tokens": 100,
              "cached_tokens": 20,
              "completion_tokens": 30,
              "estimated_cost_cny": 0.01,
              "summary": "路径越界被拦截",
              "input_preview": "path=/tmp/out",
              "output_preview": "denied",
              "artifact_ref": "",
              "injected_skill_ids": ["path-guard"],
              "resolved": false,
              "recovery_span_id": "",
              "is_abandoned": false
            },
            {
              "span_id": "spn_bbb",
              "parent_span_id": "spn_root",
              "trace_id": "trc_turn_1",
              "ticket_id": "bg_123",
              "turn_id": "bg_123",
              "origin_turn_id": "turn_origin",
              "session_id": "session_1",
              "branch": "fork_from_spn_root",
              "run_mode": "prod",
              "phase": "verify",
              "component": "verifier",
              "worker_slug": "research_analyst",
              "outcome": "error",
              "pitfall_code": "VERIFIER_REJECT",
              "started_at": 1700000001.0,
              "duration_ms": 50,
              "prompt_tokens": 10,
              "cached_tokens": 0,
              "completion_tokens": 5,
              "estimated_cost_cny": 0.002,
              "summary": "旧分支验收失败",
              "input_preview": "",
              "output_preview": "missing source",
              "artifact_ref": "",
              "injected_skill_ids": [],
              "resolved": false,
              "recovery_span_id": "",
              "is_abandoned": true
            }
          ],
          "summary": {
            "total_spans": 12,
            "total_duration_ms": 18400,
            "total_tokens": 135,
            "estimated_cost_cny": 0.012,
            "pitfall_count": 2,
            "resolved_pitfall_count": 1,
            "unresolved_pitfall_count": 1,
            "abandoned_branch_count": 1
          },
          "abandoned_branches": ["fork_from_spn_root"],
          "next_cursor": "cursor:1700000000.0:spn_bbb"
        }
        """
    }

    private var compactEventJSON: String {
        """
        {
          "span_id": "spn_aaa",
          "parent_span_id": "spn_root",
          "trace_id": "trc_turn_1",
          "ticket_id": "bg_123",
          "phase": "execute",
          "component": "tool:web_search",
          "outcome": "error",
          "pitfall_code": "TOOL_SCHEMA_ERROR",
          "started_at": 1700000000.25,
          "duration_ms": 240,
          "summary": "参数解析失败",
          "branch": "main",
          "worker_slug": "research_analyst"
        }
        """
    }

    private var proposalJSON: String {
        """
        {
          "proposal_id": "prop_123",
          "worker_slug": "research_analyst",
          "pitfall_code": "PATH_MANDATE_VIOLATION",
          "title": "收窄调研输出目录",
          "rationale": "近 7 天路径越界 5 次。",
          "status": "applied",
          "before_yaml": "allowed_paths: []",
          "after_yaml": "allowed_paths:\\n+  - /tmp/research",
          "unified_diff": "-allowed_paths: []\\n+allowed_paths:\\n+  - /tmp/research",
          "before_metrics": {"success_rate": 0.78, "avg_steps": 14, "avg_cost_cny": 0.18, "pitfall_rate": 0.18, "runs": 18},
          "after_metrics": {"success_rate": 0.94, "avg_steps": 11, "avg_cost_cny": 0.12, "pitfall_rate": 0.04, "runs": 17},
          "base_git_commit": "base123",
          "applied_git_commit": "applied456",
          "reverted_git_commit": "",
          "evidence_trace_ids": ["trc_turn_1"],
          "created_at": 1700000000.0,
          "applied_at": 1700001000.0,
          "reverted_at": null,
          "updated_at": 1700001000.0
        }
        """
    }
}
