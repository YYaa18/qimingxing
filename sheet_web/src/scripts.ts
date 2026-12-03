export interface SheetScriptInfo {
  script_id: string;
  recipe_slug: string;
  kind: "script" | "recipe" | string;
  name: string;
  description: string;
  expected_columns: string[];
  parameters: Record<string, unknown>;
  path: string;
  updated_at: number;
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
