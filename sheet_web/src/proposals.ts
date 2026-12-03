export interface SheetProposal {
  proposal_id: string;
  sheet_path: string;
  base_revision: string;
  summary: string;
  ops: Array<Record<string, unknown>>;
  created_at: number;
  expires_at: number;
  status: string;
}

function cellCount(value: unknown): number {
  return Array.isArray(value) ? value.length : 0;
}

export function formatProposalOp(op: Record<string, unknown>): string {
  const type = String(op.op || op.type || "").toLowerCase();
  switch (type) {
    case "add_column": {
      const column = op.column as Record<string, unknown> | undefined;
      const name = String(column?.name || column?.column_id || "").trim();
      return `新增列${name ? `「${name}」` : ""}`;
    }
    case "update_column": {
      const patch = op.patch as Record<string, unknown> | undefined;
      const name = String(patch?.name || op.column_id || "").trim();
      return `更新列${name ? `「${name}」` : ""}`;
    }
    case "delete_column":
      return `删除列「${String(op.column_id || "未命名")}」`;
    case "update_cells": {
      const count = cellCount(op.cells) || Object.keys((op.updates as Record<string, unknown>) || {}).length;
      return `更新 ${count || 1} 个单元格`;
    }
    case "insert_rows":
      return `插入 ${cellCount(op.rows) || 1} 行`;
    case "delete_rows":
      return `删除 ${cellCount(op.row_ids) || 1} 行`;
    case "set_view": {
      const view = op.view as Record<string, unknown> | undefined;
      const name = String(view?.name || view?.view_id || "").trim();
      return `设置视图${name ? `「${name}」` : ""}`;
    }
    case "annotate_cells":
      return `标注 ${cellCount(op.cells) || 1} 个单元格`;
    default:
      return type ? `操作：${type}` : "未知操作";
  }
}

export function proposalOpLines(proposal: SheetProposal): string[] {
  return proposal.ops.map((op) => formatProposalOp(op));
}

export function proposalHighlights(proposals: SheetProposal[]): {
  cells: Set<string>;
  rows: Set<string>;
} {
  const cells = new Set<string>();
  const rows = new Set<string>();
  for (const proposal of proposals) {
    for (const op of proposal.ops) {
      const type = String(op.op || op.type || "").toLowerCase();
      if (type === "update_cells" || type === "annotate_cells") {
        const list = Array.isArray(op.cells) ? op.cells : [];
        for (const cell of list) {
          if (!cell || typeof cell !== "object") continue;
          const rowId = String((cell as Record<string, unknown>).row_id || "");
          const columnId = String((cell as Record<string, unknown>).column_id || "");
          if (rowId && columnId) cells.add(`${rowId}!${columnId}`);
        }
        const rowId = String(op.row_id || "");
        const updates = op.updates;
        if (rowId && updates && typeof updates === "object") {
          for (const columnId of Object.keys(updates as Record<string, unknown>)) {
            cells.add(`${rowId}!${columnId}`);
          }
        }
      } else if (type === "delete_rows" && Array.isArray(op.row_ids)) {
        for (const rowId of op.row_ids) rows.add(String(rowId));
      }
    }
  }
  return { cells, rows };
}
