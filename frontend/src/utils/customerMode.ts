/**
 * Which pages a customer can open. The server says what their plan includes (backend/app/services/features.py) and refuses the rest
 * whatever this file does; this only maps each page to the feature it needs, so the menu holds no dead ends. A page is absent until
 * somebody adds it.
 */
import type { NavGroup } from "./navLabels";
import type { DockLayout, PanelId } from "../workspace/layout";

export type Features = Readonly<Record<string, string>>;

export const CUSTOMER_HOME = "markets:chart";

export const PAGE_FEATURE: Readonly<Record<string, string>> = {
  "markets:chart": "charts", "markets:workspace": "charts", "markets:multi": "charts",
  "markets:watchlists": "market_overview", "markets:heatmaps": "market_overview", "markets:sector-rotation": "market_overview",
  "markets:news": "news",
  journal: "journal",
  analytics: "performance",
  "account:profile": "account", "account:password": "account", "account:sessions": "account",
};

/** "open", the plan the page needs, or "later" when no plan has it. */
export function pageState(page: string, features: Features): string {
  if (!Object.prototype.hasOwnProperty.call(PAGE_FEATURE, page)) return "later";
  return features[PAGE_FEATURE[page]] ?? "later";
}

export const canOpen = (page: string, features: Features): boolean => pageState(page, features) === "open";

export function customerNav(model: NavGroup[], features: Features): NavGroup[] {
  const out: NavGroup[] = [];
  for (const group of model) {
    if (group.key && canOpen(group.key, features)) { out.push({ ...group, children: undefined }); continue; }
    const children = group.children?.filter((c) => canOpen(c.key, features)).map((c) => ({ ...c, sidebar: undefined }));
    if (children?.length) out.push({ ...group, key: undefined, sidebar: undefined, children });
  }
  return out;
}

const PANEL_FEATURE: Readonly<Partial<Record<PanelId, string>>> = { watchlist: "market_overview", flow: "unusual_options", news: "news" };

export function customerPanels(features: Features): PanelId[] {
  return (Object.keys(PANEL_FEATURE) as PanelId[]).filter((id) => features[PANEL_FEATURE[id]!] === "open");
}

/** The saved layout with every panel this customer cannot use swapped for one they can. */
export function customerLayout(layout: DockLayout, features: Features): DockLayout {
  const panels = customerPanels(features);
  const pick = (id: PanelId, instead: PanelId) => (panels.includes(id) ? id : panels.includes(instead) ? instead : "news");
  return { ...layout, sideTop: pick(layout.sideTop, "watchlist"), sideBottom: pick(layout.sideBottom, "flow"), bottom: pick(layout.bottom, "news") };
}
