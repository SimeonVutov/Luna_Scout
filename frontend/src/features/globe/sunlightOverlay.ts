// Copyright (c) 2026 Simeon Vutov
// SPDX-License-Identifier: LicenseRef-LunaScout-Personal-Use-1.0.0

import { register } from "ol/proj/proj4";
import Static from "ol/source/ImageStatic";
import proj4 from "proj4";
import type { Site, SiteContext, SiteMap, SlopeGrid, SunlightGrid } from "../../api/types";
import { bestSpotPaint, contextPaint, earthPaint, gridCanvas, slopePaint, sunlightPaint } from "../results/gridCanvas";
import type { Paint } from "../results/gridCanvas";
import type { BestSpotLayer, ContextLayer } from "../results/mapLayers";

const MOON_RADIUS_M = 1_737_400;

export function sunlightOverlay(site: Site, grid: SunlightGrid) {
  return gridOverlay(site, grid.offsets_m, sunlightPaint(grid, 149, 126));
}

/** Earth line of sight from mast height, as map overlay. */
export function earthOverlay(site: Site, grid: SunlightGrid) {
  return gridOverlay(site, grid.offsets_m, earthPaint(grid, 149));
}

/** The best spots of a site over the whole run, as a map overlay. */
export function bestSpotOverlay(site: Site, map: SiteMap, layer: BestSpotLayer) {
  return gridOverlay(site, map.offsets_m, bestSpotPaint(map, layer, 190));
}

/** One of NASA's long-term maps as a map overlay. */
export function contextOverlay(site: Site, context: SiteContext, layer: ContextLayer) {
  return gridOverlay(site, context.offsets_m, contextPaint(context, layer, 165));
}

export function slopeOverlay(site: Site, grid: SlopeGrid) {
  return gridOverlay(site, grid.offsets_m, slopePaint(grid, 165));
}

/** Place a painted grid on the lunar map. */
function gridOverlay(site: Site, offsets: number[], paint: Paint) {
  const painted = gridCanvas(site, offsets, paint);
  if (!painted) return null;

  // The solver's east/north offsets are a spherical azimuthal equidistant grid.
  // OpenLayers reprojects it onto the lunar stereographic imagery as the map moves.
  const projection = `LUNA:AEQD:${site.latitude_deg}:${site.longitude_deg}`;
  if (!proj4.defs(projection)) {
    proj4.defs(projection, `+proj=aeqd +lat_0=${site.latitude_deg} +lon_0=${site.longitude_deg} +R=${MOON_RADIUS_M} +units=m`);
    register(proj4);
  }
  const { canvas, halfWidthM } = painted;
  return new Static({
    projection,
    imageExtent: [-halfWidthM, -halfWidthM, halfWidthM, halfWidthM],
    url: canvas.toDataURL(),
    interpolate: false,
  });
}
