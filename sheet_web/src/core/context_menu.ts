export type ContextMenuItem =
  | {
      type: "item";
      label: string;
      shortcut?: string;
      danger?: boolean;
      disabled?: boolean;
      onSelect: () => void;
    }
  | {
      type: "divider";
    };

export class SheetContextMenu {
  private el: HTMLDivElement | null = null;

  show(x: number, y: number, items: ContextMenuItem[]): void {
    this.close();
    if (items.length === 0) return;

    const menu = document.createElement("div");
    menu.className = "qmx-context-menu";
    menu.setAttribute("role", "menu");

    for (const item of items) {
      if (item.type === "divider") {
        const div = document.createElement("div");
        div.className = "qmx-context-divider";
        div.setAttribute("role", "separator");
        menu.appendChild(div);
        continue;
      }
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "qmx-context-item";
      if (item.danger) btn.classList.add("is-danger");
      if (item.disabled) btn.disabled = true;
      btn.setAttribute("role", "menuitem");

      const labelSpan = document.createElement("span");
      labelSpan.className = "qmx-context-label";
      labelSpan.textContent = item.label;
      btn.appendChild(labelSpan);

      if (item.shortcut) {
        const sc = document.createElement("span");
        sc.className = "qmx-context-shortcut";
        sc.textContent = item.shortcut;
        btn.appendChild(sc);
      }

      btn.addEventListener("click", (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        this.close();
        if (!item.disabled) item.onSelect();
      });
      menu.appendChild(btn);
    }

    document.body.appendChild(menu);
    this.el = menu;

    // Position inside viewport bounds.
    const rect = menu.getBoundingClientRect();
    const pad = 8;
    const left = Math.min(Math.max(pad, x), Math.max(pad, window.innerWidth - rect.width - pad));
    const top = Math.min(Math.max(pad, y), Math.max(pad, window.innerHeight - rect.height - pad));
    menu.style.left = `${left}px`;
    menu.style.top = `${top}px`;

    window.addEventListener("pointerdown", this.handleOutsidePointer, true);
    window.addEventListener("keydown", this.handleKeyDown, true);
    window.addEventListener("blur", this.handleBlur);
    window.addEventListener("scroll", this.handleBlur, true);
  }

  close(): void {
    if (!this.el) return;
    this.el.remove();
    this.el = null;
    window.removeEventListener("pointerdown", this.handleOutsidePointer, true);
    window.removeEventListener("keydown", this.handleKeyDown, true);
    window.removeEventListener("blur", this.handleBlur);
    window.removeEventListener("scroll", this.handleBlur, true);
  }

  private handleOutsidePointer = (ev: PointerEvent): void => {
    if (this.el && ev.target instanceof Node && this.el.contains(ev.target)) return;
    this.close();
  };

  private handleKeyDown = (ev: KeyboardEvent): void => {
    if (ev.key === "Escape") {
      ev.preventDefault();
      this.close();
    }
  };

  private handleBlur = (): void => {
    this.close();
  };
}

export const sharedContextMenu = new SheetContextMenu();

export function toMarkdownTable(rows: string[][], explicitHeaders?: string[]): string {
  const cleanCell = (v: string) =>
    String(v ?? "")
      .replace(/\r?\n/g, " ")
      .replace(/\|/g, "\\|")
      .trim();

  if (explicitHeaders && explicitHeaders.length > 0) {
    const cols = explicitHeaders.length;
    const head = `| ${explicitHeaders.map(cleanCell).join(" | ")} |`;
    const sep = `| ${Array(cols).fill("---").join(" | ")} |`;
    const body = rows.map((r) => {
      const padded = Array.from({ length: cols }, (_, i) => cleanCell(r[i] ?? ""));
      return `| ${padded.join(" | ")} |`;
    });
    return [head, sep, ...body].join("\n");
  }

  if (rows.length === 0) return "";
  const cols = Math.max(...rows.map((r) => r.length), 1);
  const first = Array.from({ length: cols }, (_, i) => cleanCell(rows[0][i] ?? ""));
  const sep = Array(cols).fill("---");
  const lines = [`| ${first.join(" | ")} |`, `| ${sep.join(" | ")} |`];
  for (let i = 1; i < rows.length; i += 1) {
    const padded = Array.from({ length: cols }, (_, c) => cleanCell(rows[i][c] ?? ""));
    lines.push(`| ${padded.join(" | ")} |`);
  }
  return lines.join("\n");
}
