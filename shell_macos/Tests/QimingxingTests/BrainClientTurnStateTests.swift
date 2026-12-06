import Foundation
import XCTest
@testable import QimingxingUI

@MainActor
final class BrainClientTurnStateTests: XCTestCase {
    func testMirroredMacOSTurnEndClearsGeneratingState() throws {
        let client = BrainClient(
            httpBase: "http://127.0.0.1:18790",
            wsURLString: "ws://127.0.0.1:18790/ws",
            appVersion: "test",
            desktopActions: DesktopActions(),
            audioPlayer: AudioStreamPlayer()
        )
        let turnId = "turn_mirrored_macos"

        client.handleIncoming(try envelope(
            type: "output.turn_start",
            turnId: turnId,
            payload: [
                "profile": "routed_chat",
                "provider": "openai_compatible",
                "model": "step-router-v1",
                "origin_client_id": "client_other",
                "origin_client_type": "body_macos",
                "user_text": "解释一下 KV Cache 的原理"
            ]
        ))
        XCTAssertTrue(client.isGenerating)
        XCTAssertEqual(client.currentTurnId, turnId)

        client.handleIncoming(try envelope(
            type: "output.turn_end",
            turnId: turnId,
            payload: ["finish_reason": "completed", "elapsed_ms": 1000, "sources": [], "media": []]
        ))
        XCTAssertFalse(client.isGenerating, "A mirrored macOS turn must release the UI on turn_end")
        XCTAssertEqual(client.toolStatusText, "")
    }

    private func envelope(type: String, turnId: String, payload: [String: Any]) throws -> Data {
        try JSONSerialization.data(withJSONObject: [
            "v": "1.0",
            "id": "evt_\(UUID().uuidString)",
            "turn_id": turnId,
            "ts": 1,
            "source": "brain",
            "type": type,
            "payload": payload
        ])
    }
}
