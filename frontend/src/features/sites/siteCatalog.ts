// Copyright (c) 2026 Simeon Vutov
// SPDX-License-Identifier: LicenseRef-LunaScout-Personal-Use-1.0.0

import { createSite, listSites, removeSite, updateSite } from "../../api/client";
import type { Site, SiteSpec } from "../../api/types";

const storageKey = "lunascout.sites.v1";

/**
 * Sites kept in memory when the browser refuses storage (a private window, blocked site data).
 * They last until the page is closed.
 */
let unsavedSites: Site[] | null = null;

function isSite(site: unknown): site is Site {
  if (typeof site !== "object" || site === null) return false;

  const { id, name, latitude_deg, longitude_deg, radius_m } = site as Record<string, unknown>;
  return typeof id === "string" && typeof name === "string" &&
    typeof latitude_deg === "number" && Number.isFinite(latitude_deg) && Math.abs(latitude_deg) <= 90 &&
    typeof longitude_deg === "number" && Number.isFinite(longitude_deg) && Math.abs(longitude_deg) <= 180 &&
    Number.isSafeInteger(radius_m) && Number(radius_m) > 0;
}

/** The saved sites. Unreadable entries are skipped, so one damaged site never hides the rest. */
function readSavedSites(): Site[] {
  if (unsavedSites) return unsavedSites;

  let content: string | null;
  try {
    content = localStorage.getItem(storageKey);
  } catch {
    unsavedSites = [];
    return unsavedSites;
  }
  if (!content) return [];

  try {
    const parsed: unknown = JSON.parse(content);
    return Array.isArray(parsed) ? parsed.filter(isSite) : [];
  } catch {
    return [];
  }
}

function writeSavedSites(sites: Site[]) {
  if (unsavedSites) {
    unsavedSites = sites;
    return;
  }
  try {
    localStorage.setItem(storageKey, JSON.stringify(sites));
  } catch {
    unsavedSites = sites;
  }
}

const browserCatalog = {
  async list() {
    return readSavedSites();
  },
  async create(spec: SiteSpec) {
    const id = Array.from(crypto.getRandomValues(new Uint32Array(4)), (part) =>
      part.toString(16).padStart(8, "0"),
    ).join("");
    const site = { ...spec, id };
    writeSavedSites([...readSavedSites(), site]);
    return site;
  },
  async update(id: string, spec: SiteSpec) {
    const sites = readSavedSites();
    if (!sites.some((site) => site.id === id)) throw new Error("This site was already removed.");
    const updated = { ...spec, id };
    writeSavedSites(sites.map((site) => site.id === id ? updated : site));
    return updated;
  },
  async remove(id: string) {
    writeSavedSites(readSavedSites().filter((site) => site.id !== id));
  },
};

const usesApiCatalog = import.meta.env.VITE_SITE_STORAGE === "api";
export const siteCatalog = usesApiCatalog
  ? { list: listSites, create: createSite, update: updateSite, remove: removeSite }
  : browserCatalog;
