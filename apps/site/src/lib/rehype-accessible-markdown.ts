import type { Element, ElementContent, Root, RootContent } from "hast";

/** Plain text of a hast subtree, whitespace collapsed. */
export function textContent(node: Root | RootContent | ElementContent): string {
  if (node.type === "text") return node.value;
  if ("children" in node) {
    return node.children
      .map((child) => textContent(child))
      .join("")
      .replace(/\s+/g, " ")
      .trim();
  }
  return "";
}

const MAX_LABEL = 120;

function shorten(text: string): string {
  if (text.length <= MAX_LABEL) return text;
  const cut = text.slice(0, MAX_LABEL - 1);
  const space = cut.lastIndexOf(" ");
  return `${space > MAX_LABEL / 2 ? cut.slice(0, space) : cut}…`;
}

function isElement(node: RootContent | ElementContent): node is Element {
  return node.type === "element";
}

function isTaskCheckbox(node: ElementContent): node is Element {
  return isElement(node) && node.tagName === "input" && node.properties.type === "checkbox";
}

/**
 * Name each GFM task-list checkbox after its item text (WCAG 4.1.2). The
 * checkboxes are read-only in rendered Markdown, so the name is the task.
 */
function labelTaskItem(item: Element): void {
  const checkbox =
    item.children.find(isTaskCheckbox) ??
    item.children
      .filter(isElement)
      .filter((child) => child.tagName === "p")
      .flatMap((paragraph) => paragraph.children)
      .find(isTaskCheckbox);
  if (!checkbox || checkbox.properties.ariaLabel) return;
  const label = shorten(
    textContent({
      ...item,
      children: item.children.filter(
        (child) => !(isElement(child) && /^(ul|ol)$/.test(child.tagName)),
      ),
    }),
  );
  checkbox.properties.ariaLabel = label || "Task";
}

/** A short label for a table: its header cells. */
function tableLabel(table: Element, index: number): string {
  const head = table.children.filter(isElement).find((child) => child.tagName === "thead");
  const row = head?.children.filter(isElement).find((child) => child.tagName === "tr");
  const headers = (row?.children.filter(isElement) ?? [])
    .map((cell) => textContent(cell))
    .filter(Boolean)
    .join(", ");
  return shorten(headers ? `Table ${index}: ${headers}` : `Table ${index}`);
}

/**
 * Rehype plugin: make rendered repository Markdown accessible.
 * - GFM task-list checkboxes get an accessible name.
 * - Tables sit in a keyboard-focusable, labelled scroll region, so a wide
 *   table scrolls inside the page instead of widening it (WCAG 1.4.10).
 */
export function rehypeAccessibleMarkdown() {
  return (tree: Root): void => {
    let tables = 0;
    const visit = (parent: Root | Element): void => {
      parent.children = parent.children.map((child) => {
        if (!isElement(child)) return child;
        if (child.tagName === "li") labelTaskItem(child);
        if (child.tagName === "table") {
          tables += 1;
          visit(child);
          return {
            type: "element",
            tagName: "div",
            properties: {
              className: ["table-scroll"],
              role: "region",
              tabIndex: 0,
              ariaLabel: tableLabel(child, tables),
            },
            children: [child],
          } satisfies Element;
        }
        visit(child);
        return child;
      }) as typeof parent.children;
    };
    visit(tree);
  };
}
