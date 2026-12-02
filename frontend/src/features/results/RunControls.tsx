// Copyright (c) 2026 Simeon Vutov
// SPDX-License-Identifier: LicenseRef-LunaScout-Personal-Use-1.0.0

import type { RunStatus } from "../../api/types";
import { runShare } from "../progress/progressModel";
import { wholePercent } from "./format";
import { isActive } from "./useScience";
import "./runControls.css";

type ControlProps = {
  run: RunStatus | null;
  /** This browser paused the run, but it keeps running because another browser still wants it. */
  pausedForYou: boolean;
  onPause: () => void;
  onResume: () => void;
  onCancel: () => void;
  /** Whether to offer Resume here. Single site view resumes with its main button instead. */
  showResume?: boolean;
  /** Opens the progress dialog; left out inside the dialog itself. */
  onShowProgress?: () => void;
  /** Whether to say "Paused at 34%" here; the dialog already says it above the bar. */
  showPausedNote?: boolean;
};

/**
 * Pause and cancel act on this browser's request only, so they never stop a simulation someone
 * else is waiting for. Nothing computed is deleted: cancelling stops showing the simulation here,
 * and its results are reused if anyone asks for these dates again.
 */
export function RunControls({ run, pausedForYou, onPause, onResume, onCancel, showResume = true, onShowProgress, showPausedNote = true }: ControlProps) {
  const paused = run?.stage === "paused";
  if (!run || !(isActive(run) || paused)) return null;

  const done = runShare(run);
  const cancel = <button className="button quiet" type="button" onClick={onCancel}>Cancel</button>;
  const progress = onShowProgress && <button className="button quiet" type="button" onClick={onShowProgress}>Progress</button>;

  if (pausedForYou && !paused) {
    return <div className="run-controls" role="group" aria-label="Simulation controls">
      <span>Paused for you. It keeps running for another visitor.</span>
      <button className="button quiet" type="button" onClick={onResume}>Resume</button>
      {cancel}
      {progress}
    </div>;
  }

  return <div className="run-controls" role="group" aria-label="Simulation controls">
    {paused && showPausedNote && <span>Paused at {wholePercent.format(done)}</span>}
    {paused && showResume && <button className="button quiet" type="button" onClick={onResume}>Resume</button>}
    {!paused && <button className="button quiet" type="button" onClick={onPause}>Pause</button>}
    {cancel}
    {progress}
  </div>;
}
