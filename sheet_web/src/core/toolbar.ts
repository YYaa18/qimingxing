/**
 * Reusable single-row dropdown menu controller for the Smart Table toolbar.
 * Manages open/close state, ARIA attributes, outside-click dismissal, and Escape key.
 */
export class ToolbarDropdownController {
  private readonly root: HTMLElement;
  private openDropdown: HTMLElement | null = null;

  constructor(root: HTMLElement) {
    this.root = root;
    this.bindEvents();
  }

  closeAll(): void {
    if (!this.openDropdown) return;
    this.setDropdownOpen(this.openDropdown, false);
    this.openDropdown = null;
  }

  isOpen(): boolean {
    return this.openDropdown !== null;
  }

  toggle(dropdown: HTMLElement): void {
    const currentlyOpen = this.openDropdown === dropdown;
    this.closeAll();
    if (!currentlyOpen) {
      this.setDropdownOpen(dropdown, true);
      this.openDropdown = dropdown;
    }
  }

  private setDropdownOpen(dropdown: HTMLElement, open: boolean): void {
    dropdown.classList.toggle("is-open", open);
    const trigger = dropdown.querySelector<HTMLButtonElement>(".toolbar-dropdown-trigger");
    if (trigger) {
      trigger.setAttribute("aria-expanded", open ? "true" : "false");
    }
  }

  private bindEvents(): void {
    this.root.addEventListener("click", (event) => {
      const target = event.target as HTMLElement;
      const trigger = target.closest<HTMLElement>(".toolbar-dropdown-trigger");
      if (trigger) {
        const dropdown = trigger.closest<HTMLElement>(".toolbar-dropdown");
        if (dropdown) {
          event.stopPropagation();
          this.toggle(dropdown);
        }
        return;
      }
      // Close dropdown after clicking any enabled menu item inside it.
      const menuItem = target.closest<HTMLButtonElement>(".toolbar-menu-item");
      if (menuItem && !menuItem.disabled) {
        this.closeAll();
      }
    });

    document.addEventListener("click", (event) => {
      if (!this.openDropdown) return;
      const target = event.target as Node | null;
      if (target && this.openDropdown.contains(target)) return;
      this.closeAll();
    });

    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && this.openDropdown) {
        event.stopPropagation();
        this.closeAll();
      }
    });
  }
}
