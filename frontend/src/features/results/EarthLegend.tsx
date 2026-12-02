// Copyright (c) 2026 Simeon Vutov
// SPDX-License-Identifier: LicenseRef-LunaScout-Personal-Use-1.0.0

import { earthColor } from "./sunlightColors";

export function EarthLegend() {
  return <div className="sunlight-legend" aria-label="Earth line of sight legend">
    <span><i style={{ background: earthColor("full") }} />Whole Earth in view</span>
    <span><i style={{ background: earthColor("partial") }} />Part of Earth in view</span>
    <span><i style={{ background: earthColor("blocked") }} />Earth hidden</span>
    <span><i style={{ background: earthColor("unknown") }} />Unresolved</span>
  </div>;
}
