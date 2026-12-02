// Copyright (c) 2026 Simeon Vutov
// SPDX-License-Identifier: LicenseRef-LunaScout-Personal-Use-1.0.0

import { slopeClasses, slopeColor } from "./slopeColors";

export function SlopeLegend() {
  return <div className="sunlight-legend" aria-label="Ground slope legend">
    {slopeClasses.map((entry, index) => <span key={entry.label}><i style={{ background: slopeColor(index) }} />{entry.label}</span>)}
  </div>;
}
