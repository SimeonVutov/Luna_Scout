// Copyright (c) 2026 Simeon Vutov
// SPDX-License-Identifier: LicenseRef-LunaScout-Personal-Use-1.0.0

import { useCallback, useState } from "react";
import type { RunStatus } from "../../api/types";

const storageKey = "lunascout.clearedRuns.v1";

/** Run ID and the revision it had when cleared. A run that changes afterwards shows again. */
type Cleared = Record<string, number>;

function readCleared(): Cleared {
  try {
    const parsed: unknown = JSON.parse(localStorage.getItem(storageKey) ?? "{}");
    if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) return {};
    return Object.fromEntries(Object.entries(parsed).filter(([, revision]) => typeof revision === "number"));
  } catch {
    return {};
  }
}

function saveCleared(cleared: Cleared) {
  try {
    localStorage.setItem(storageKey, JSON.stringify(cleared));
  } catch {
    // Without storage the list is cleared until the page is reloaded.
  }
}

export function isFinished(run: RunStatus) {
  return run.stage === "complete" || run.stage === "failed";
}

/**
 * Finished runs the visitor cleared from the Activity list. Only this browser's list changes:
 * the results stay on the server, and a cleared run shows again if it is run again.
 */
export function useClearedRuns() {
  const [cleared, setCleared] = useState(readCleared);

  const shown = useCallback(
    (runs: RunStatus[]) => runs.filter((run) => cleared[run.run_id] !== run.revision),
    [cleared],
  );

  const clearFinished = useCallback((runs: RunStatus[]) => {
    // Runs no longer listed are forgotten, so the stored list stays as short as the visible one.
    const listed = new Set(runs.map((run) => run.run_id));
    const kept = Object.entries(cleared).filter(([id]) => listed.has(id));
    const finished = runs.filter(isFinished).map((run) => [run.run_id, run.revision] as const);
    const next = Object.fromEntries([...kept, ...finished]);
    saveCleared(next);
    setCleared(next);
  }, [cleared]);

  return { shown, clearFinished };
}
