import type { IncomingBridgeMessage, SheetSelection } from "../types";

export type SheetDocumentKind = "record" | "workbook";

export interface ToolbarMenuItem {
  id: string;
  label: string;
  meta?: string;
  shortcut?: string;
  active?: boolean;
  disabled?: boolean;
  dataAttrs?: Record<string, string>;
}

export interface ToolbarDropdownSpec {
  id: string;
  prefix?: string;
  label: string;
  badge?: string;
  align?: "left" | "right";
  items: ToolbarMenuItem[];
}

export interface ToolbarDescriptor {
  leftDropdowns: ToolbarDropdownSpec[];
  contextChips: string[];
  rightDropdowns: ToolbarDropdownSpec[];
  primaryAction?: {
    id: string;
    label: string;
    disabled?: boolean;
  };
}

export interface EngineActionResult {
  ok: boolean;
  message?: string;
  data?: Record<string, unknown>;
}

export interface SheetEnvelope {
  kind?: SheetDocumentKind;
  sheet_path: string;
  title: string;
  revision: string;
  [key: string]: unknown;
}

export interface SurfaceContextSnapshot {
  sheet_path: string;
  sheet_title: string;
  sheet_revision: string;
  active_view: string;
  dirty: boolean;
  sheet_selection: SheetSelection;
}

/**
 * Unified plugin contract for Smart Table engines (`RecordEngine` & `WorkbookEngine`).
 * Toolbar, host bridge, drawers, and embed hosts talk strictly to this interface.
 */
export interface ISheetEngine {
  readonly kind: SheetDocumentKind;
  mount(container: HTMLElement): void;
  load(payload: SheetEnvelope): void;
  destroy(): void;
  getContextSnapshot(): SurfaceContextSnapshot | null;
  getToolbarDescriptor(): ToolbarDescriptor;
  handleMessage(message: IncomingBridgeMessage): boolean;
  undo(): void;
  redo(): void;
}
