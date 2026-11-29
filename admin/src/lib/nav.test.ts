import { describe, expect, it } from "vitest";
import { NAV_ITEMS, ariaCurrent, isActive } from "@/lib/nav";

describe("navigation", () => {
  it("lists the six French entries", () => {
    expect(NAV_ITEMS.map((item) => item.label)).toEqual([
      "Tableau de bord",
      "Appels",
      "Agent",
      "Providers",
      "Canaux",
      "Paramètres",
    ]);
  });

  it("marks the dashboard only on /admin/", () => {
    expect(isActive("/admin/", "/admin/")).toBe(true);
    expect(isActive("/admin", "/admin/")).toBe(true);
    expect(isActive("/admin/calls/", "/admin/")).toBe(false);
  });

  it("keeps Appels active on the detail page", () => {
    expect(isActive("/admin/calls/detail/", "/admin/calls/")).toBe(true);
    expect(isActive("/admin/calls/detail/?id=3", "/admin/calls/")).toBe(true);
    expect(isActive("/admin/agent/", "/admin/calls/")).toBe(false);
  });

  it("does not confuse prefixes", () => {
    expect(isActive("/admin/callsign/", "/admin/calls/")).toBe(false);
    expect(isActive(null, "/admin/")).toBe(false);
  });

  it("returns aria-current only for the current page", () => {
    expect(ariaCurrent("/admin/agent/", "/admin/agent/")).toBe("page");
    expect(ariaCurrent("/admin/agent/", "/admin/settings/")).toBeUndefined();
  });
});
