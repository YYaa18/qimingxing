import type { SheetProposal } from "./proposals";
import type { SheetScriptsPayload } from "./scripts";

export type SheetColumnType =
  | "text"
  | "long_text"
  | "select"
  | "multi_select"
  | "date"
  | "number"
  | "currency"
  | "checkbox"
  | "url"
  | "wikilink"
  | "ai"
  | "formula"
  | "relation"
  | "lookup"
  | "rollup"
  | "attachment";

export interface SheetAttachment {
  asset_id: string;
  name: string;
  size?: number;
  mime?: string;
}

export interface RelationTarget {
  row_id: string;
  display: string;
}

export interface SheetColumn {
  column_id: string;
  name: string;
  type: SheetColumnType | string;
  options?: string[];
  width?: number;
  ai?: Record<string, unknown>;
  formula?: string;
  relation?: Record<string, unknown>;
  lookup?: Record<string, unknown>;
  rollup?: Record<string, unknown>;
  attachment?: Record<string, unknown>;
}

export type SheetRenderMode = "table" | "kanban" | "gantt" | "dashboard" | "gallery";

export interface SheetView {
  view_id: string;
  name: string;
  type?: SheetRenderMode | string;
  filters?: SheetFilter[];
  row_ids?: string[];
  sort?: { column: string; direction: "asc" | "desc" };
  group_by?: string;
  title_column?: string;
  description_column?: string;
  start_column?: string;
  end_column?: string;
  measure_column?: string;
  card_fields?: string[];
}

export interface SheetFilter {
  column: string;
  op: string;
  value?: unknown;
}

export interface SheetSort {
  column: string;
  direction: "asc" | "desc";
}

export interface SheetRow {
  row_id: string;
  [key: string]: unknown;
}

export interface SheetSchema {
  columns: SheetColumn[];
}

export interface SheetPayload {
  sheet_path: string;
  title: string;
  revision: string;
  schema: SheetSchema;
  views?: SheetView[];
  rows: SheetRow[];
  active_view?: string;
  theme?: "light" | "dark";
  metadata?: Record<string, unknown>;
  read_only?: boolean;
  relation_targets?: Record<string, RelationTarget[]>;
}

export interface SheetSelection {
  row_ids: string[];
  column_ids: string[];
  cell_range: string;
  selected_text: string;
}

export interface SheetContextMessage {
  type: "sheet.context_changed";
  sheet_path: string;
  sheet_title: string;
  sheet_revision: string;
  active_view: string;
  dirty: boolean;
  sheet_schema: SheetSchema;
  sheet_selection: SheetSelection;
  sample_rows: SheetRow[];
  bound_scripts: Array<Record<string, unknown>>;
}

export type IncomingBridgeMessage =
  | ({ type: "sheet.load" } & SheetPayload)
  | { type: "sheet.set_theme"; theme: "light" | "dark" }
  | { type: "sheet.mark_saved"; revision: string }
  | { type: "sheet.focus_row"; row_id: string }
  | { type: "sheet.set_view"; view_id: string }
  | {
      type: "sheet.apply_filter";
      row_ids?: string[];
      filters?: SheetFilter[];
      search?: string;
      sort?: { column: string; direction?: "asc" | "desc" } | null;
      view_id?: string;
      render_mode?: SheetRenderMode;
      focus_row_id?: string;
      label?: string;
      clear?: boolean;
    }
  | { type: "sheet.clear_filter" }
  | { type: "sheet.toggle_ai_panel" }
  | { type: "sheet.set_render_mode"; render_mode: SheetRenderMode }
  | { type: "sheet.set_read_only"; read_only: boolean }
  | { type: "sheet.proposals"; proposals: SheetProposal[] }
  | {
      type: "sheet.proposal_result";
      proposal_id: string;
      ok: boolean;
      message: string;
    }
  | ({ type: "sheet.scripts" } & SheetScriptsPayload)
  | {
      type: "sheet.script_result";
      ok: boolean;
      message: string;
      metadata: Record<string, unknown>;
    }
  | {
      type: "sheet.ai_meta";
      request_id: string;
      facts_count: number;
      memories_count: number;
      wiki_count: number;
      tools_enabled: boolean;
    }
  | {
      type: "sheet.ai_status";
      request_id: string;
      status: string;
      tool: string;
      label: string;
    }
  | { type: "sheet.ai_chunk"; request_id: string; text: string }
  | {
      type: "sheet.ai_done";
      request_id: string;
      text: string;
      diff_staged: boolean;
      revision?: string;
      presentation?: SheetPresentationPayload;
    }
  | { type: "sheet.ai_error"; request_id: string; message: string }
  | {
      type: "sheet.save_result";
      ok: boolean;
      message: string;
      revision: string;
    }
  | {
      type: "sheet.ai_fill_result";
      ok: boolean;
      message: string;
      proposal_id: string;
      filled: number;
    }
  | {
      type: "sheet.attachment_picked";
      ok: boolean;
      message: string;
      row_id: string;
      column_id: string;
      asset: SheetAttachment | null;
    }
  | { type: "sheet.attachment_result"; ok: boolean; message: string }
  | {
      type: "sheet.row_task_result";
      action: "run" | "cancel";
      row_id: string;
      ok: boolean;
      message: string;
      bg_task_id?: string;
    }
  | {
      type: "sheet.sync_rows";
      sheet_path: string;
      revision: string;
      rows: SheetRow[];
    };

export interface SheetDataScope {
  filters: SheetFilter[];
  search: string;
  sort: SheetSort | null;
  row_ids: string[] | null;
  filtered_row_count: number;
  has_unsaved_edits: boolean;
}

export interface SheetFact {
  id: string;
  metric: string;
  label?: string;
  row_ids?: string[];
  denominator_row_ids?: string[];
  numerator?: number | null;
  denominator?: number | null;
  value?: number | null;
  ratio?: number | null;
  percent?: string | null;
  zero_denominator?: boolean;
  unit?: string;
  missing_count?: number;
}

export interface SheetPresentationBlock {
  kind:
    | "sentence"
    | "callout"
    | "metric_strip"
    | "table"
    | "bar_chart"
    | "list"
    | "timeline"
    | "draft"
    | "source"
    | "actions";
  title?: string;
  text?: string;
  label?: string;
  fact_ref?: string;
  fact?: SheetFact;
  row_ids?: string[];
  headers?: string[];
  rows?: unknown[][];
  items?: Array<{
    label?: string;
    text?: string;
    value?: string | number | null;
    display_value?: string | number | null;
    sublabel?: string;
    percent?: string | null;
    date?: string;
    badge?: string;
    prompt?: string;
    row_ids?: string[];
  }>;
}

export interface SheetPresentationPayload {
  schema_version: number;
  request_id: string;
  revision: string;
  scope_ref: string;
  scope_label?: string;
  facts?: SheetFact[];
  blocks: SheetPresentationBlock[];
}

export type OutgoingBridgeMessage =
  | { type: "sheet.ready" }
  | SheetContextMessage
  | {
      type: "sheet.ask_ai";
      request_id: string;
      sheet_path: string;
      base_revision: string;
      prompt: string;
      selection: SheetSelection;
      data_scope?: SheetDataScope;
      sample_rows: SheetRow[];
      active_view: string;
      history: Array<{ role: "user" | "assistant"; content: string }>;
    }
  | { type: "sheet.cancel_ai"; request_id: string }
  | { type: "sheet.refresh_proposals"; sheet_path: string }
  | { type: "sheet.apply_proposal"; proposal_id: string }
  | { type: "sheet.reject_proposal"; proposal_id: string }
  | { type: "sheet.refresh_scripts"; sheet_path: string }
  | {
      type: "sheet.save_ops";
      sheet_path: string;
      base_revision: string;
      ops: Array<Record<string, unknown>>;
    }
  | {
      type: "sheet.ai_fill";
      sheet_path: string;
      base_revision: string;
      column_id: string;
      row_ids: string[];
      limit: number;
    }
  | {
      type: "sheet.run_script";
      sheet_path: string;
      base_revision: string;
      script_id?: string;
      recipe_slug?: string;
      timeout_sec?: number;
      parameters?: Record<string, unknown>;
    }
  | {
      type: "sheet.promote_script";
      sheet_path: string;
      script_id: string;
      recipe_slug: string;
      expected_columns: string[];
    }
  | {
      type: "sheet.approve_script";
      sheet_path: string;
      script_id?: string;
      recipe_slug?: string;
    }
  | {
      type: "sheet.save_script";
      sheet_path: string;
      script_id: string;
      name: string;
      code: string;
      description: string;
      expected_columns: string[];
    }
  | {
      type: "sheet.delete_script";
      sheet_path: string;
      script_id?: string;
      recipe_slug?: string;
    }
  | {
      type: "sheet.pick_attachment";
      sheet_path: string;
      row_id: string;
      column_id: string;
    }
  | {
      type: "sheet.open_ai_drawer";
      prompt: string;
      toggle: boolean;
      handled_locally?: boolean;
    }
  | {
      type: "sheet.open_attachment";
      asset_id: string;
      name: string;
    };
