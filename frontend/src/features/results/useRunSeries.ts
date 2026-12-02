// Copyright (c) 2026 Simeon Vutov
// SPDX-License-Identifier: LicenseRef-LunaScout-Personal-Use-1.0.0

import { useEffect, useRef, useState } from "react";
import { runSeries } from "../../api/client";
import type { Reading, RunStatus } from "../../api/types";

/** While snapshots arrive, the whole series (megabytes for a long run) is fetched at most this often. */
const SERIES_REFRESH_MS = 10_000;

export function useRunSeries(run: RunStatus | null) {
  const [series, setSeries] = useState<{ id: string; values: Reading[] } | null>(null);
  const id = run?.run_id;
  const frameCount = run?.ready_indices.length ?? 0;
  const complete = run?.stage === "complete";
  const lastFetch = useRef<{ id: string; at: number; frames: number } | null>(null);
  const inFlight = useRef<AbortController | null>(null);

  // A download in progress is kept when new snapshots arrive, and dropped only for another run.
  useEffect(() => () => {
    inFlight.current?.abort();
    inFlight.current = null;
  }, [id]);

  useEffect(() => {
    if (!id || !frameCount) return;
    const last = lastFetch.current?.id === id ? lastFetch.current : null;
    if (last?.frames === frameCount) return;

    const wait = last && !complete ? Math.max(0, last.at + SERIES_REFRESH_MS - Date.now()) : 0;
    const timer = window.setTimeout(() => {
      inFlight.current?.abort();
      const controller = new AbortController();
      inFlight.current = controller;
      lastFetch.current = { id, at: Date.now(), frames: frameCount };
      void runSeries(id, controller.signal).then((values) => {
        if (!controller.signal.aborted) setSeries({ id, values });
      }).catch(() => {
        // The chart is optional while the selected frame still loads independently.
      }).finally(() => {
        if (inFlight.current === controller) inFlight.current = null;
      });
    }, wait);
    return () => window.clearTimeout(timer);
  }, [id, frameCount, complete]);

  return series?.id === id ? series?.values ?? [] : [];
}
