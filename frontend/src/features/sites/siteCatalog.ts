import { createSite, listSites, removeSite, updateSite } from "../../api/client";
import type { Site, SiteSpec } from "../../api/types";

const storageKey = "lunascout.sites.v1";

/**
 * Sites kept in memory when the browser refuses storage (a private window, blocked site data).
 * They last until the page is closed.
 */
let unsavedSites: Site[] | null = null;

function isSite(site: unknown): site is Site {
  const candidate = site as Partial<Site> | null;
  return !!candidate && typeof candidate.id === "string" && typeof candidate.name === "string" &&
    Number.isFinite(candidate.latitude_deg) && Math.abs(candidate.latitude_deg!) <= 90 &&
    Number.isFinite(candidate.longitude_deg) && Math.abs(candidate.longitude_deg!) <= 180 &&
    Number.isSafeInteger(candidate.radius_m) && candidate.radius_m! > 0;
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

export const usesApiCatalog = import.meta.env.VITE_SITE_STORAGE === "api";
export const siteCatalog = usesApiCatalog
  ? { list: listSites, create: createSite, update: updateSite, remove: removeSite }
  : browserCatalog;
