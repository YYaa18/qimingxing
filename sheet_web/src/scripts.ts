export interface SheetScriptInfo {
  script_id: string;
  recipe_slug: string;
  kind: "script" | "recipe" | string;
  name: string;
  description: string;
  code: string;
  expected_columns: string[];
  parameters: Record<string, unknown>;
  path: string;
  updated_at: number;
  content_hash: string;
  approved_hash: string;
  approved_at: number;
  needs_approval: boolean;
  last_run_at: number;
  last_status: string;
  last_duration_ms: number;
  last_summary: string;
  run_count: number;
  runs: Array<Record<string, unknown>>;
}

export interface SheetScriptsPayload {
  scripts: SheetScriptInfo[];
  recipes: SheetScriptInfo[];
}

export function scriptSignature(script: SheetScriptInfo): string {
  if (script.expected_columns.length > 0) {
    return `需要列：${script.expected_columns.join("、")}`;
  }
  return script.kind === "recipe" ? "跨表复用配方" : "表内脚本";
}

export function scriptStatusLine(script: SheetScriptInfo): string {
  if (script.needs_approval) {
    return "脚本内容已变化，需要重新审批";
  }
  if (!script.last_run_at) return "";
  const status =
    script.last_status === "ok" ? "成功" : script.last_status || "未知";
  const duration = script.last_duration_ms
    ? ` · ${script.last_duration_ms}ms`
    : "";
  return `上次运行：${status}${duration} · 共 ${script.run_count} 次`;
}
