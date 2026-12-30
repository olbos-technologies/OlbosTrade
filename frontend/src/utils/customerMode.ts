/**
 * What a customer's menu holds. Everybody except the operator gets research software: market data, a journal and their own results.
 *
 * This list only keeps dead ends out of the menu. The server decides what a customer may read (backend/app/api/access.py) and refuses
 * the rest whatever this file says. Like the server's list, a page is absent until somebody adds it.
 */
import type { NavGroup } from "./navLabels";
import type { DockLayout, PanelId } from "../workspace/layout";

export const CUSTOMER_HOME = "markets:chart";

export const CUSTOMER_PAGES: ReadonlySet<string> = new Set([
  "markets:chart", "markets:workspace", "markets:multi", "markets:watchlists", "markets:heatmaps", "markets:news", "markets:sector-rotation",
  "journal", "analytics",
  "account:profile", "account:password", "account:sessions",
]);

export function customerNav(model: NavGroup[]): NavGroup[] {
  const out: NavGroup[] = [];
  for (const group of model) {
    if (group.key && CUSTOMER_PAGES.has(group.key)) { out.push({ ...group, children: undefined }); continue; }
    const children = group.children?.filter((c) => CUSTOMER_PAGES.has(c.key)).map((c) => ({ ...c, sidebar: undefined }));
    if (children?.length) out.push({ ...group, key: undefined, sidebar: undefined, children });
  }
  return out;
}

export const CUSTOMER_PANELS: readonly PanelId[] = ["watchlist", "flow", "news"];

/** The saved layout with every panel a customer cannot use swapped for one they can. */
export function customerLayout(layout: DockLayout): DockLayout {
  const pick = (id: PanelId, instead: PanelId) => (CUSTOMER_PANELS.includes(id) ? id : instead);
  return { ...layout, sideTop: pick(layout.sideTop, "watchlist"), sideBottom: pick(layout.sideBottom, "flow"), bottom: pick(layout.bottom, "news") };
}
