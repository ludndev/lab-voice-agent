/** Navigation of the admin shell (French labels) and its active-state logic. */

export interface NavItem {
  href: string;
  label: string;
}

export const NAV_ITEMS: readonly NavItem[] = [
  { href: "/admin/", label: "Tableau de bord" },
  { href: "/admin/calls/", label: "Appels" },
  { href: "/admin/agent/", label: "Agent" },
  { href: "/admin/providers/", label: "Providers" },
  { href: "/admin/channels/", label: "Canaux" },
  { href: "/admin/settings/", label: "Paramètres" },
];

function normalize(path: string): string {
  const withoutQuery = path.split(/[?#]/)[0] ?? "";
  return withoutQuery.endsWith("/") ? withoutQuery : `${withoutQuery}/`;
}

/**
 * True when `pathname` is the page of `href` or one of its sub-pages. The dashboard (`/admin/`)
 * only matches itself; `/admin/calls/detail/` belongs to "Appels".
 */
export function isActive(pathname: string | null, href: string): boolean {
  if (!pathname) return false;
  const current = normalize(pathname);
  const target = normalize(href);
  if (target === "/admin/") return current === target;
  return current.startsWith(target);
}

/** Value of `aria-current` for a link. */
export function ariaCurrent(pathname: string | null, href: string): "page" | undefined {
  return isActive(pathname, href) ? "page" : undefined;
}
