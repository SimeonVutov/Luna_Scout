# Copyright (c) 2026 Simeon Vutov
# SPDX-License-Identifier: LicenseRef-LunaScout-Personal-Use-1.0.0

"""A plain-text overview of the worker and every run on the server, for the operator."""

from datetime import timedelta

from ..reference_sites import PRECOMPUTE_OWNER, REFERENCE_SITES
from .scheduler import RunQueue, RunStatus

_ORDER = {"running": 0, "queued": 1, "paused": 2, "failed": 3, "complete": 4}
_RUNS_LISTED = 500


def server_overview(queue: RunQueue, *, include_finished: bool = False) -> list[str]:
    """Lines describing the worker and the runs, unfinished first; finished ones on request."""
    worker = queue.worker_status()
    state = f"running (pid {worker.pid})" if worker.running else "NOT RUNNING"
    lines = [f"Worker: {state}" + (f" · {worker.activity}" if worker.running and worker.activity else "")]

    runs = [run for run in queue.list_runs(_RUNS_LISTED) if include_finished or run.stage not in ("complete", "failed")]
    if not runs:
        lines.append("No runs." if include_finished else "No unfinished runs. Use --all to list finished ones too.")
        return lines

    visitors = queue.request_counts(excluding=PRECOMPUTE_OWNER)
    everyone = queue.request_counts()
    runs.sort(key=lambda run: _ORDER.get(run.stage, 9))
    lines.append(f"{'Run':8}  {'Site':32}  {'Radius':>7}  {'Dates':22}  {'Stage':8}  {'Samples':>15}  {'Left':>7}  For")
    for run in runs:
        precomputed = sum(everyone.get(run.run_id, (0, 0))) > sum(visitors.get(run.run_id, (0, 0)))
        lines.append(_run_line(run, worker.run_id, visitors.get(run.run_id, (0, 0)), precomputed))

    counts = {stage: sum(run.stage == stage for run in runs) for stage in _ORDER}
    summary = ", ".join(f"{count} {stage}" for stage, count in counts.items() if count)
    # One worker computes the runs in turn, so the work left is the sum of their own estimates.
    left = sum(run.progress.remaining_s for run in runs if run.progress and run.stage in ("running", "queued"))
    lines.append(summary + (f" · about {_hours(left)} of work left" if left else ""))
    return lines


def _run_line(run: RunStatus, current: str | None, requests: tuple[int, int], precomputed: bool) -> str:
    plan = run.plan
    # The end is exclusive (midnight after the last day), so the last day shown is the one before it.
    last_day = plan.end_utc - timedelta(microseconds=1)
    dates = f"{plan.start_utc:%Y-%m-%d}..{last_day:%Y-%m-%d}"
    share = run.completed_samples / run.total_samples if run.total_samples else 0
    samples = f"{run.completed_samples}/{run.total_samples} {share:4.0%}"
    left = _hours(run.progress.remaining_s) if run.progress and run.stage in ("running", "queued") else ""
    marker = "*" if run.run_id == current else ""
    return (
        f"{run.run_id[:8]}  {_site_name(run)[:32]:32}  {plan.site.radius_m:>5.0f} m  {dates:22}  "
        f"{run.stage + marker:8}  {samples:>15}  {left:>7}  {_wanted_by(requests, precomputed)}"
    )


def _site_name(run: RunStatus) -> str:
    """The reference site at the run's centre, or its coordinates: names of visitors' sites stay in their browsers."""
    site = run.plan.site
    for reference in REFERENCE_SITES:
        if abs(reference.latitude_deg - site.latitude_deg) < 1e-9 and abs(reference.longitude_deg - site.longitude_deg) < 1e-9:
            return reference.name
    return f"{site.latitude_deg:.4f}, {site.longitude_deg:.4f}"


def _wanted_by(requests: tuple[int, int], precomputed: bool) -> str:
    """Who keeps the run going: the precompute, visitors' browsers, or nobody."""
    active, paused = requests
    visitors = active + paused
    parts = ["precompute"] if precomputed else []
    if visitors > 0:
        parts.append(f"{visitors} visitor{'s' if visitors != 1 else ''}" + (f" ({paused} paused)" if paused else ""))
    return " + ".join(parts) or "nobody"


def _hours(seconds: float) -> str:
    return f"{seconds / 60:.0f} min" if seconds < 3600 else f"{seconds / 3600:.1f} h"
