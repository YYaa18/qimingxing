import XCTest
@testable import QimingxingUI

final class VeinsTests: XCTestCase {
    func testDecodeVeinMapWithNodesAndEdges() throws {
        let json = """
        {
          "id": "vein_abc123",
          "title": "Q4 业务收官与预算定盘",
          "desc": "统筹 Q4 报销与次年预算",
          "note": "12月15日前锁定",
          "accent": "cyan",
          "status": "active",
          "created_at": "2026-12-07T10:00:00Z",
          "updated_at": "2026-12-07T12:00:00Z",
          "nodes": [
            {
              "id": "node_b1",
              "map_id": "vein_abc123",
              "node_role": "branch",
              "parent_id": null,
              "kind": "custom",
              "title": "差旅核销",
              "sub": "",
              "tag": "财务",
              "accent": "amber",
              "content": "",
              "note": "先查票据",
              "collapsed": false,
              "sort_order": 0,
              "created_at": "2026-12-07T10:00:00Z",
              "updated_at": "2026-12-07T10:00:00Z"
            },
            {
              "id": "node_l1",
              "map_id": "vein_abc123",
              "node_role": "leaf",
              "parent_id": "node_b1",
              "kind": "folder",
              "resource_ref": {
                "type": "folder",
                "id": "folder:trip",
                "path": "工作区/文档/11月差旅票据"
              },
              "title": "11月差旅票据",
              "sub": "文档文件夹 · 8 项",
              "tag": "",
              "accent": "cyan",
              "content": "原始票据目录",
              "note": "含 2 笔改签费",
              "collapsed": false,
              "sort_order": 0,
              "created_at": "2026-12-07T10:00:00Z",
              "updated_at": "2026-12-07T10:00:00Z"
            },
            {
              "id": "node_f1",
              "map_id": "vein_abc123",
              "node_role": "float",
              "kind": "custom",
              "title": "自由提醒",
              "content": "",
              "note": "",
              "collapsed": false,
              "pos_x": 640.0,
              "pos_y": 210.0,
              "sort_order": 0,
              "created_at": "2026-12-07T10:00:00Z",
              "updated_at": "2026-12-07T10:00:00Z"
            }
          ],
          "edges": [
            {
              "id": "edge_1",
              "map_id": "vein_abc123",
              "edge_type": "float_link",
              "source_node_id": "node_l1",
              "target_node_id": "node_f1",
              "created_at": "2026-12-07T10:00:00Z"
            }
          ],
          "stats": {
            "branch_count": 1,
            "folder_count": 1,
            "resource_count": 0,
            "req_count": 0,
            "synth_count": 0,
            "float_count": 1,
            "node_count": 3,
            "edge_count": 1
          },
          "preview": {
            "branches": [
              {
                "id": "node_b1",
                "title": "差旅核销",
                "accent": "amber",
                "leaf_count": 1,
                "has_folder": true
              }
            ],
            "synth_count": 0,
            "float_count": 1
          }
        }
        """

        let map = try JSONDecoder().decode(VeinMap.self, from: Data(json.utf8))
        XCTAssertEqual(map.id, "vein_abc123")
        XCTAssertEqual(map.branches.count, 1)
        XCTAssertEqual(map.leaves(forBranch: "node_b1").count, 1)
        XCTAssertEqual(map.floats.count, 1)
        XCTAssertEqual(map.edges.count, 1)
        XCTAssertEqual(map.edges.first?.edgeType, .floatLink)
        XCTAssertTrue(map.leaves(forBranch: "node_b1").first?.hasNote == true)
    }

    func testCanvasLayoutComputesFramesAndRespectsCollapsedBranch() {
        let branch = VeinNode(
            id: "b1",
            mapId: "m1",
            nodeRole: .branch,
            title: "核心分支",
            accent: .cyan,
            collapsed: false
        )
        let leaf = VeinNode(
            id: "l1",
            mapId: "m1",
            nodeRole: .leaf,
            parentId: "b1",
            kind: .req,
            title: "需求节点",
            content: "详细正文",
            note: "待确认"
        )
        let flt = VeinNode(
            id: "f1",
            mapId: "m1",
            nodeRole: .float,
            title: "空白节点",
            posX: 820,
            posY: 160
        )
        let mapExpanded = VeinMap(id: "m1", title: "测试脉络", nodes: [branch, leaf, flt])
        let layoutExpanded = VeinCanvasLayout.compute(for: mapExpanded)
        XCTAssertNotNil(layoutExpanded.nodeFrames["b1"])
        XCTAssertNotNil(layoutExpanded.nodeFrames["l1"])
        XCTAssertEqual(layoutExpanded.nodeFrames["f1"]?.origin.x, 820)
        XCTAssertEqual(layoutExpanded.nodeFrames["f1"]?.origin.y, 160)
        // Adaptive height for leaf with content+note should exceed base 62pt
        XCTAssertGreaterThan(layoutExpanded.nodeFrames["l1"]?.height ?? 0, 70)

        // When branch is collapsed, child leaf should be omitted from layout frames
        var collapsedBranch = branch
        collapsedBranch.collapsed = true
        let mapCollapsed = VeinMap(id: "m1", title: "测试脉络", nodes: [collapsedBranch, leaf, flt])
        let layoutCollapsed = VeinCanvasLayout.compute(for: mapCollapsed)
        XCTAssertNotNil(layoutCollapsed.nodeFrames["b1"])
        XCTAssertNil(layoutCollapsed.nodeFrames["l1"])
    }

    func testQuickEntryContextRefSupportsVeinBadges() {
        let ref = QuickEntryContextRef(
            kind: "vein",
            ref: "vein_1",
            title: "Q4 收官",
            subtitle: "脉络",
            revision: nil,
            viewId: nil,
            mode: "explicit"
        )
        XCTAssertEqual(ref.badge, "脉络")
        XCTAssertEqual(ref.payload["kind"] as? String, "vein")
        XCTAssertEqual(ref.payload["ref"] as? String, "vein_1")
    }
}
