// Copyright (c) 2026 Simeon Vutov
// SPDX-License-Identifier: LicenseRef-LunaScout-Personal-Use-1.0.0

import type { Site, SiteContext, SiteMap, SlopeGrid, SunlightGrid } from "../../api/types";
import { bestSpotClass, bestSpotColors } from "./bestSpotColors";
import { contextColour } from "./contextColors";
import type { BestSpotLayer, ContextLayer } from "./mapLayers";
import { slopeClass } from "./slopeColors";
import { earthClass, earthColors, sunlightClass, sunlightColors } from "./sunlightColors";

/** The colour of one grid point, with its opacity from 0 to 255, or null to leave it clear. */
export type Paint = (index: number) => readonly [number, number, number, number] | null;

/** A painted grid and the distance from the site centre to the picture's edge, in metres. */
type PaintedGrid = { canvas: HTMLCanvasElement; halfWidthM: number };

export function sunlightPaint(grid: SunlightGrid, alpha: number, shadowAlpha = alpha): Paint {
  return (index) => {
    const category = sunlightClass(grid, index);
    if (!category) return null;
    const [red, green, blue] = sunlightColors[category];
    return [red, green, blue, category === "shadow" ? shadowAlpha : alpha];
  };
}

export function earthPaint(grid: SunlightGrid, alpha: number): Paint {
  return (index) => {
    const category = earthClass(grid, index);
    if (!category) return null;
    const [red, green, blue] = earthColors[category];
    return [red, green, blue, alpha];
  };
}

export function bestSpotPaint(map: SiteMap, layer: BestSpotLayer, alpha: number): Paint {
  return (index) => {
    const spot = bestSpotClass(map, index, layer);
    if (!spot) return null;

    // The spots that fail the standard are drawn fainter, so the good ones stand out.
    return [...bestSpotColors[spot], spot === "neither" ? Math.round(alpha * 0.55) : alpha] as const;
  };
}

const contextValues: Record<ContextLayer, (context: SiteContext) => (number | null)[]> = {
  averageSunlight: (context) => context.average_sunlight,
  averageEarth: (context) => context.average_earth,
  permanentShadow: (context) => context.permanent_shadow,
  skyOpenness: (context) => context.sky_openness,
};

export function contextPaint(context: SiteContext, layer: ContextLayer, alpha: number): Paint {
  const values = contextValues[layer](context);
  return (index) => {
    const value = values[index];
    if (!context.inside_site[index] || value === null) return null;
    return [...contextColour(layer, value), alpha] as const;
  };
}

export function slopePaint(grid: SlopeGrid, alpha: number): Paint {
  return (index) => {
    const slope = grid.slope_deg[index];
    if (!grid.inside_site[index] || slope === null) return null;
    const [red, green, blue] = slopeClass(slope).color;
    return [red, green, blue, alpha];
  };
}

/** The simulation's sunlight grid as a picture, for drawing on the 3D terrain. */
export function sunlightCanvas(site: Site, grid: SunlightGrid) {
  return gridCanvas(site, grid.offsets_m, sunlightPaint(grid, 255));
}

/** Earth line of sight as a picture for the 3D terrain, like `sunlightCanvas`. */
export function earthCanvas(site: Site, grid: SunlightGrid) {
  return gridCanvas(site, grid.offsets_m, earthPaint(grid, 255));
}

/** The best spots of a site over the whole run, as a picture for the 3D terrain. */
export function bestSpotCanvas(site: Site, map: SiteMap, layer: BestSpotLayer) {
  return gridCanvas(site, map.offsets_m, bestSpotPaint(map, layer, 255));
}

/** One of NASA's long-term maps as a picture for the 3D terrain. */
export function contextCanvas(site: Site, context: SiteContext, layer: ContextLayer) {
  return gridCanvas(site, context.offsets_m, contextPaint(context, layer, 255));
}

/** Paint one image pixel per reporting point, clipped to the site circle, with north at the top. */
export function gridCanvas(site: Site, offsets: number[], paint: Paint): PaintedGrid | null {
  const size = offsets.length;
  const spacing = size > 1 ? offsets[1] - offsets[0] : 2 * site.radius_m;
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = size;
  const context = canvas.getContext("2d");
  if (!context) return null;

  const image = context.createImageData(size, size);
  for (let row = 0; row < size; row++) {
    for (let column = 0; column < size; column++) {
      const color = paint(row * size + column);
      if (!color) continue;
      image.data.set(color, ((size - 1 - row) * size + column) * 4);
    }
  }
  context.putImageData(image, 0, 0);
  context.globalCompositeOperation = "destination-in";
  context.beginPath();
  context.arc(size / 2, size / 2, site.radius_m / spacing, 0, 2 * Math.PI);
  context.fill();
  return { canvas, halfWidthM: offsets[size - 1] + spacing / 2 };
}
