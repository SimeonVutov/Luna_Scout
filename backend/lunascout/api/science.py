# Copyright (c) 2026 Simeon Vutov
# SPDX-License-Identifier: LicenseRef-LunaScout-Personal-Use-1.0.0

"""Run submission, streaming progress, and scientific display data."""

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Annotated

import numpy as np
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi import Path as PathParameter
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from ..jobs.metrics import Reading
from ..jobs.plan import MissingScienceInputs, create_plan
from ..jobs.plan import RunPlan
from ..jobs.scheduler import Provenance, RunList, RunLookup, RunQueue, RunStatus
from ..simulation.engine import SimulationSettings
from ..simulation.frames import SiteFootprint
from ..terrain.horizon import purge_horizons, site_label
from ..terrain.model import TerrainError
from . import site_store
from .insight import InsightService, SiteInsight
from .models import SESSION_PATTERN, RunPriority, RunSpec, SiteSpec
from .public import PublicMode

RunId = Annotated[str, PathParameter(pattern=r"^[a-f0-9]{64}$")]
Session = Annotated[str | None, Query(pattern=SESSION_PATTERN)]
logger = logging.getLogger(__name__)


class GridPayload(BaseModel):
    """Row-major arrays with north increasing by row and east by column."""

    offsets_m: list[float]
    inside_site: list[bool]
    visible_sun_fraction_lower: list[float | None]
    visible_sun_fraction_upper: list[float | None]
    irradiance_lower_w_m2: list[float | None]
    irradiance_upper_w_m2: list[float | None]
    # Fraction of Earth's disk in line of sight from mast height; absent from older snapshots.
    earth_visible_fraction_lower: list[float | None] | None = None
    earth_visible_fraction_upper: list[float | None] | None = None


class PurgeResult(BaseModel):
    runs_removed: int
    runs_kept: int
    horizon_maps_removed: int


class FramePayload(BaseModel):
    reading: Reading
    grid: GridPayload


def plan_for_request(data_dir: Path, spec: RunSpec) -> RunPlan:
    """The run plan for a request, exactly as the website's requests become plans."""
    site = site_store.get_site(data_dir, spec.site_id) if spec.site_id is not None else spec.site
    if site is None:
        raise HTTPException(404, "Site not found")

    try:
        settings = SimulationSettings(
            grid_spacing_m=spec.grid_spacing_m,
            solar_disk_samples=spec.solar_disk_samples,
            mast_height_m=spec.mast_height_m,
            collector_height_m=spec.collector_height_m,
            receiver=spec.receiver,
            collector_tilt_deg=spec.collector_tilt_deg,
            collector_azimuth_deg=spec.collector_azimuth_deg,
            ray_method=spec.ray_method,
        )
        return create_plan(
            data_dir,
            site=SiteFootprint(site.latitude_deg, site.longitude_deg, site.radius_m),
            settings=settings,
            start_utc=spec.start_utc,
            end_utc=spec.end_utc,
            snapshot_minutes=spec.snapshot_minutes,
            integration_minutes=spec.integration_minutes,
        )
    except MissingScienceInputs as exc:
        raise HTTPException(503, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def science_router(data_dir: Path, queue: RunQueue, public: PublicMode = PublicMode()) -> APIRouter:
    router = APIRouter(prefix="/api")
    insights = InsightService(data_dir)

    def plan_for(spec: RunSpec) -> RunPlan:
        return plan_for_request(data_dir, spec)

    @router.post("/runs", status_code=202)
    def request_run(spec: RunSpec) -> RunStatus:
        plan = plan_for(spec)
        try:
            # A run that already exists, or whose every sample earlier runs computed, needs at most
            # seconds of work, so it never counts against the busy limit.
            known = queue.lookup(plan)
            # A paused or failed run starts again when asked for, so it takes a place in the queue.
            stopped = known.run is not None and known.run.stage in ("paused", "failed")
            covered = (known.run is not None and not stopped) or known.reusable_samples >= known.total_samples
            public.check_run(spec, None if covered else queue.unfinished_count())
            return queue.submit(plan, spec.priority_utc, session=spec.session)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.post("/runs/lookup")
    def look_up_run(spec: RunSpec) -> RunLookup:
        """What the server already has for this request: the run itself, or samples earlier runs
        of the same site and settings computed at these times. Starts nothing."""
        return queue.lookup(plan_for(spec))

    def session_of(session: str | None) -> str | None:
        """Controls act on the caller's own request, so a public server needs to know whose."""
        if public.enabled and session is None:
            raise HTTPException(422, "Pausing, resuming and cancelling need the browser's session.")
        return session

    def found(status: RunStatus | None) -> RunStatus:
        if status is None:
            raise HTTPException(404, "Run not found")
        return status

    @router.post("/runs/{run_id}/pause")
    def pause_run(run_id: RunId, session: Session = None) -> RunStatus:
        """Pause this browser's request, keeping everything computed so far. The run keeps going
        while another browser still wants it."""
        return found(queue.pause(run_id, session_of(session)))

    @router.post("/runs/{run_id}/resume")
    def resume_run(run_id: RunId, session: Session = None) -> RunStatus:
        """Want the run again, and continue it from where it stopped."""
        current = found(queue.status(run_id))
        # A stopped run that starts again takes a place in the queue, like a new one.
        if current.stage in ("paused", "failed") and not current.background:
            public.check_queue(queue.unfinished_count())
        return found(queue.resume(run_id, session_of(session)))

    @router.get("/runs")
    def list_runs(limit: Annotated[int, Query(ge=1, le=100)] = 30, session: Session = None) -> RunList:
        """Recent runs and the worker's state, so the dashboard can show what is happening.

        A public server lists only the runs the caller asked for, and names the run the worker
        is on only when it is one of those.
        """
        if not public.enabled:
            return RunList(worker=queue.worker_status(), runs=queue.list_runs(limit))

        runs = queue.list_runs(limit, only_session=session or "")
        worker = queue.worker_status()
        if worker.run_id is not None and worker.run_id not in {run.run_id for run in runs}:
            current = queue.status(worker.run_id)
            doing = "Computing the NASA reference sites in advance" if current and current.background else "Working on another visitor's simulation"
            worker = worker.model_copy(update={"run_id": None, "pid": None, "activity": doing})
        return RunList(worker=worker, runs=runs)

    @router.delete("/runs/site")
    def purge_site_data(
        latitude_deg: float, longitude_deg: float, radius_m: float, keep: bool = False
    ) -> PurgeResult:
        """Free the space a deleted site used.

        With `keep`, the results and horizon maps are retained so the site can be restored when
        it comes back, and a restore later discards whatever falls outside its timeline. Without
        it, everything of the site is removed. Horizon maps are shared by every radius at one
        centre, so another site at the same centre rebuilds its map when it next runs.
        """
        public.require_private()
        if keep:
            return PurgeResult(
                runs_removed=0, runs_kept=queue.keep_site(latitude_deg, longitude_deg, radius_m), horizon_maps_removed=0
            )

        runs = queue.purge_site(latitude_deg, longitude_deg, radius_m)
        maps = purge_horizons(data_dir / "cache" / "horizons", site_label(latitude_deg, longitude_deg))
        return PurgeResult(runs_removed=runs, runs_kept=0, horizon_maps_removed=maps)

    # Declared after DELETE /runs/site, so that path is not read as a run ID.
    @router.delete("/runs/{run_id}")
    def cancel_run(run_id: RunId, session: Session = None) -> RunStatus:
        """Withdraw this browser's request. Nothing computed is deleted: when nobody else wants the
        run it stops and is hidden, and its samples stay for any later or overlapping request."""
        return found(queue.cancel(run_id, session_of(session)))

    @router.put("/runs/priority", status_code=204)
    def prioritize(spec: RunPriority) -> None:
        try:
            queue.set_priority(spec.run_ids, spec.at_utc)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.get("/runs/events")
    async def events(
        request: Request, run_id: Annotated[list[str], Query(min_length=1, max_length=50)]
    ) -> StreamingResponse:
        async def updates() -> AsyncIterator[str]:
            versions = dict.fromkeys(run_id, -1)
            loops = 0
            while not await request.is_disconnected():
                statuses, removed = await asyncio.to_thread(queue.changes, versions)
                for status in statuses:
                    versions[status.run_id] = status.revision
                    yield f"data: {status.model_dump_json()}\n\n"
                # A run deleted on the server is reported once, so the page stops waiting for it.
                for gone in removed:
                    versions.pop(gone, None)
                    yield f"data: {json.dumps({'run_id': gone, 'removed': True})}\n\n"
                if not versions:
                    return
                if loops % 15 == 0:
                    yield ": keep-alive\n\n"
                loops += 1
                await asyncio.sleep(1)

        return StreamingResponse(
            updates(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.get("/runs/{run_id}")
    def run_status(run_id: RunId) -> RunStatus:
        status = queue.status(run_id)
        if status is None:
            raise HTTPException(404, "Run not found")
        return status

    @router.get("/runs/{run_id}/series")
    def run_series(run_id: RunId) -> list[Reading]:
        if queue.status(run_id) is None:
            raise HTTPException(404, "Run not found")
        return queue.readings(run_id, frames_only=True)

    @router.get("/runs/{run_id}/provenance")
    def run_provenance(run_id: RunId) -> Provenance:
        provenance = queue.provenance(run_id)
        if provenance is None:
            raise HTTPException(404, "Run not found")
        return provenance

    @router.get("/runs/{run_id}/snapshots/{index}")
    def snapshot(run_id: RunId, index: Annotated[int, PathParameter(ge=0)]) -> FramePayload:
        entry = queue.frame(run_id, index)
        if entry is None:
            raise HTTPException(404, "This snapshot is not ready.")
        reading, path = entry
        try:
            with np.load(path, allow_pickle=False) as grid:
                payload = GridPayload(
                    offsets_m=grid["offsets_m"].tolist(),
                    inside_site=grid["inside_site"].ravel().tolist(),
                    visible_sun_fraction_lower=_nullable(grid["visible_sun_fraction_lower"]),
                    visible_sun_fraction_upper=_nullable(grid["visible_sun_fraction_upper"]),
                    irradiance_lower_w_m2=_nullable(grid["irradiance_lower_w_m2"]),
                    irradiance_upper_w_m2=_nullable(grid["irradiance_upper_w_m2"]),
                    earth_visible_fraction_lower=_optional(grid, "earth_visible_fraction_lower"),
                    earth_visible_fraction_upper=_optional(grid, "earth_visible_fraction_upper"),
                )
        except (OSError, ValueError, KeyError) as exc:
            logger.exception("Could not read a published snapshot of run %s", run_id)
            raise HTTPException(500, "The saved snapshot could not be read.") from exc
        return FramePayload(reading=reading, grid=payload)

    @router.post("/terrain/insight")
    def terrain_insight(
        spec: SiteSpec,
        grid_spacing_m: Annotated[float, Query(gt=0)] = 20,
        collector_height_m: Annotated[float, Query(ge=0)] = 2,
        mast_height_m: Annotated[float, Query(ge=0)] = 2,
    ) -> SiteInsight:
        """Terrain detail, slope and skyline for a site. Independent of time."""
        public.check_grid(spec.radius_m, grid_spacing_m)
        try:
            site = SiteFootprint(spec.latitude_deg, spec.longitude_deg, spec.radius_m)
            settings = SimulationSettings(
                grid_spacing_m=grid_spacing_m,
                collector_height_m=collector_height_m,
                mast_height_m=mast_height_m,
            )
            return insights.insight(site, settings)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except TerrainError as exc:
            logger.warning("Terrain insight unavailable: %s", exc)
            if str(exc).startswith("Missing regional LOLA"):
                raise HTTPException(
                    503, "Download the terrain with lunascout-science fetch-data."
                ) from exc
            raise HTTPException(422, str(exc)) from exc

    return router


def _optional(grid, name: str) -> list[float | None] | None:
    return _nullable(grid[name]) if name in grid.files else None


def _nullable(array: np.ndarray) -> list[float | None]:
    values = array.astype(object)
    values[~np.isfinite(array)] = None
    return values.ravel().tolist()
