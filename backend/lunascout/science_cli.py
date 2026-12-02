# Copyright (c) 2026 Simeon Vutov
# SPDX-License-Identifier: LicenseRef-LunaScout-Personal-Use-1.0.0

"""Download the science inputs, run one terrain and ephemeris snapshot, or check the ephemeris."""

import argparse
import json
import logging
import os
import shutil
import sys
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import URLError
from urllib.request import urlopen

import numpy as np

from .ephemeris.horizons_check import WARNING_THRESHOLD_M, compare_with_horizons
from .ephemeris.states import (
    KERNEL_NAMES,
    Ephemerides,
    EphemerisError,
    load_ephemerides_at,
)
from .simulation.engine import SimulationSettings, Snapshot, calculate_snapshot
from .simulation.frames import MOON_RADIUS_M, SiteFootprint
from .terrain.context_maps import CONTEXT_FILE_NAMES, ILLUMINATION_URL
from .terrain.diviner import COMPACT_NAME, PRP_URL, TABLE_NAME, build_compact_table
from .terrain.model import (
    LOCAL_DEM_NAMES,
    LOCAL_DEM_SITES,
    REGIONAL_DEM_NAMES,
    Terrain,
    TerrainError,
    prepare_terrain,
)

_DEFAULT_DATA_DIR = Path(__file__).resolve().parents[2] / "DATA"
_NAIF_KERNELS_URL = "https://naif.jpl.nasa.gov/pub/naif/generic_kernels"
_GODDARD_DATA_URL = "https://pgda.gsfc.nasa.gov/data"


def main() -> None:
    logging.basicConfig(level=logging.WARNING)
    parser = _argument_parser()
    arguments = parser.parse_args()
    try:
        if arguments.command == "fetch-data":
            _fetch_data(arguments.data_dir)
        elif arguments.command == "precompute":
            _precompute(arguments)
        elif arguments.command == "purge-terrain-gaps":
            _purge_terrain_gaps(arguments)
        elif arguments.command == "purge-custom-sites":
            _purge_custom_sites(arguments)
        elif arguments.command == "status":
            _print_status(arguments)
        elif arguments.command == "check-ephemeris":
            if not _check_ephemeris(arguments):
                sys.exit(1)
        elif arguments.command == "ephemeris":
            series = load_ephemerides_at(
                tuple(arguments.at), data_dir=arguments.data_dir, correction=arguments.correction
            )
            print(json.dumps(_ephemeris_report(series), indent=2, allow_nan=False))
        else:
            _run_snapshot(arguments)
    except (EphemerisError, TerrainError, ValueError, OSError) as exc:
        parser.exit(1, f"lunascout-science: {exc}\n")


def _argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path(os.environ.get("LUNASCOUT_DATA_DIR", _DEFAULT_DATA_DIR)),
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("fetch-data", help="Download the NASA LOLA grids and NAIF kernels.")

    ephemeris = commands.add_parser("ephemeris", help="Print Moon-fixed Sun and Earth positions.")
    ephemeris.add_argument(
        "--at", type=_timestamp, action="append", required=True, help="UTC epoch"
    )
    _correction_option(ephemeris)

    precompute = commands.add_parser(
        "precompute",
        help="Queue NASA's reference sites as background work, so visitors find them ready.",
    )
    precompute.add_argument(
        "--from", dest="first_day", type=date.fromisoformat, help="First UTC day (default: first of this month)"
    )
    precompute.add_argument(
        "--through", dest="last_day", type=date.fromisoformat, help="Last UTC day (default: end of next month)"
    )

    purge = commands.add_parser(
        "purge-terrain-gaps",
        help="Delete the results of site centres whose finest terrain grid has empty cells, so they are recomputed.",
    )
    purge.add_argument("--yes", action="store_true", help="Delete. Without it, only list what would be deleted.")

    status = commands.add_parser("status", help="Show the worker and the runs on this server.")
    status.add_argument("--all", action="store_true", help="Also list finished and failed runs.")

    custom = commands.add_parser(
        "purge-custom-sites",
        help="Delete the results and horizon maps of every site centre that is not a NASA reference site.",
    )
    custom.add_argument("--yes", action="store_true", help="Delete. Without it, only list what would be deleted.")

    check = commands.add_parser(
        "check-ephemeris",
        help="Compare SPICE with JPL Horizons at a few epochs and log the largest difference.",
    )
    check.add_argument("--epochs", type=int, default=12, help="How many epochs to compare")
    check.add_argument("--days", type=int, default=60, help="Spread the epochs over this many days from now")

    snapshot = commands.add_parser(
        "snapshot", help="Trace sunlight and Earth visibility at one UTC epoch."
    )
    snapshot.add_argument(
        "--at", type=_timestamp, required=True, help="ISO 8601 datetime with UTC offset"
    )
    snapshot.add_argument(
        "--latitude", type=float, required=True, help="spherical latitude in degrees"
    )
    snapshot.add_argument(
        "--longitude", type=float, required=True, help="east-positive longitude in degrees"
    )
    snapshot.add_argument(
        "--radius-m", type=float, required=True, help="site radius on the lunar sphere"
    )
    snapshot.add_argument("--grid-spacing-m", type=float, default=SimulationSettings.grid_spacing_m)
    snapshot.add_argument(
        "--solar-disk-samples", type=int, default=SimulationSettings.solar_disk_samples
    )
    snapshot.add_argument("--mast-height-m", type=float, default=SimulationSettings.mast_height_m)
    snapshot.add_argument(
        "--collector-height-m", type=float, default=SimulationSettings.collector_height_m
    )
    snapshot.add_argument(
        "--receiver",
        choices=("vertical_tracking", "terrain", "horizontal", "fixed"),
        help="receiving surface (default: vertical_tracking, or fixed with --collector-tilt-deg)",
    )
    snapshot.add_argument(
        "--collector-tilt-deg", type=float, help="tilt from local horizontal (fixed receiver)"
    )
    snapshot.add_argument(
        "--collector-azimuth-deg", type=float, default=0.0, help="clockwise from north"
    )
    snapshot.add_argument(
        "--local-dem", type=Path, action="append", help="replace the default local DEM set"
    )
    snapshot.add_argument(
        "--output", type=Path, required=True, help="new directory for the JSON and NPZ"
    )
    _correction_option(snapshot)
    return parser


def _correction_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--correction",
        choices=("LT+S", "NONE"),
        default="LT+S",
        help="apparent reception or geometric Horizons vectors (default: LT+S)",
    )


def _timestamp(value: str) -> datetime:
    try:
        time = datetime.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            "Use an ISO 8601 timestamp, such as 2026-11-14T12:00:00Z."
        ) from exc

    if time.utcoffset() is None:
        raise argparse.ArgumentTypeError("Timestamp must include a UTC offset or Z.")
    return time


def _fetch_data(data_dir: Path) -> None:
    kernel_dir = data_dir / "raw" / "spice"
    terrain_dir = data_dir / "raw" / "terrain"
    inputs = [
        (kernel_dir / name, f"{_NAIF_KERNELS_URL}/{folder}/{name}")
        for name, folder in zip(KERNEL_NAMES, ("lsk", "fk/satellites", "pck", "spk/planets"), strict=True)
    ]
    inputs.extend(
        (terrain_dir / name, f"{_GODDARD_DATA_URL}/LOLA_20mpp/{name}")
        for name in REGIONAL_DEM_NAMES
    )
    inputs.extend(
        (terrain_dir / name, f"{_GODDARD_DATA_URL}/LOLA_5mpp/{site}/{name}")
        for site, name in zip(LOCAL_DEM_SITES, LOCAL_DEM_NAMES, strict=True)
    )

    inputs.extend(
        (data_dir / "raw" / "context" / name, f"{ILLUMINATION_URL}/{name}")
        for name in CONTEXT_FILE_NAMES
    )

    for path, url in inputs:
        if not path.is_file():
            _download(url, path)

    _fetch_ice_table(data_dir)


def _fetch_ice_table(data_dir: Path) -> None:
    """Diviner's modelled temperatures and ice depths: a 605 MB table cut down to a small file."""
    context_dir = data_dir / "raw" / "context"
    compact_path = context_dir / COMPACT_NAME
    if compact_path.is_file():
        return

    table_path = context_dir / TABLE_NAME
    _download(PRP_URL, table_path)
    print(f"Reducing {TABLE_NAME}", file=sys.stderr, flush=True)
    build_compact_table(table_path, compact_path)
    # The text table is only an intermediate; the compact file holds what the server needs.
    table_path.unlink()


def _download(url: str, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    print(f"Downloading {path.name}", file=sys.stderr, flush=True)
    try:
        with TemporaryDirectory(dir=path.parent, prefix=f".{path.name}-") as stage:
            staged_path = Path(stage) / path.name
            with urlopen(url, timeout=60) as response, staged_path.open("wb") as download:
                shutil.copyfileobj(response, download, length=1024 * 1024)
                expected_size = response.headers.get("Content-Length")
                if expected_size and download.tell() != int(expected_size):
                    raise OSError(f"{path.name} ended before the expected file size.")
            staged_path.replace(path)
    except (URLError, TimeoutError) as exc:
        raise OSError(f"Could not download {path.name} from NASA.") from exc


def _ephemeris_report(series: Ephemerides) -> dict[str, object]:
    return {
        "source": _ephemeris_source(series),
        "samples": [
            {
                "at_utc": sample.at_utc.isoformat(),
                "et_tdb_seconds": sample.et_tdb_seconds,
                "sun_m": sample.sun_m.tolist(),
                "earth_m": sample.earth_m.tolist(),
            }
            for sample in series.samples
        ],
    }


def _ephemeris_source(series: Ephemerides) -> dict[str, object]:
    return {
        "provider": "NASA NAIF SPICE",
        "ephemeris": series.source,
        "frame": series.frame,
        "correction": series.correction,
        "kernels_sha256": series.kernels_sha256,
    }


def _precompute(arguments: argparse.Namespace) -> None:
    """Queue the reference sites; the worker computes them whenever no visitor is waiting."""
    # Imported here: the API modules are only needed by this command.
    from .api.precompute import precompute_reference_sites
    from .jobs.scheduler import RunQueue

    today = datetime.now(UTC).date()
    # Starting on the first of the month means each weekly run covers the previous one, which is
    # then deleted; only one older run per site remains when a month ends.
    first_day = arguments.first_day or today.replace(day=1)
    last_day = arguments.last_day or _end_of_next_month(today)
    if last_day < first_day:
        raise ValueError("--through must not be before --from.")

    queue = RunQueue(arguments.data_dir)
    queue.initialize()
    print(f"Precomputing {first_day} to {last_day}:")
    for line in precompute_reference_sites(arguments.data_dir, queue, first_day, last_day):
        print(f"  {line}")


def _purge_terrain_gaps(arguments: argparse.Namespace) -> None:
    """Delete results computed before a coarser grid answered for empty cells of a finer one.

    A site centre is affected when the terrain around it has a grid with empty cells. Its runs, of
    every radius, and its horizon maps are deleted; everything else is kept. The reference sites
    are queued again by `precompute`, and visitors' sites compute again when asked.
    """
    from .jobs.scheduler import RunQueue
    from .simulation.frames import MAX_SITE_RADIUS_M
    from .terrain.horizon import horizon_files, purge_horizons, site_label

    queue = RunQueue(arguments.data_dir)
    queue.initialize()
    if arguments.yes and queue.worker_status().running:
        raise SystemExit("The worker is running. Stop it first (sudo systemctl stop lunascout-worker), then run this again.")

    found = False
    for latitude_deg, longitude_deg in queue.centres():
        try:
            terrain = prepare_terrain(arguments.data_dir, SiteFootprint(latitude_deg, longitude_deg, MAX_SITE_RADIUS_M))
        except TerrainError:
            continue  # No terrain here, so nothing was computed from a grid with gaps.
        if not terrain.has_gaps():
            continue

        # Only runs whose saved frames hold unresolved results are out of date. The horizon maps at the
        # centre are cleared too: they are cheap to build again, and one may have been built around a gap.
        found = True
        runs = queue.runs_at(latitude_deg, longitude_deg)
        stale = [run_id for run_id in runs if _has_unresolved_results(queue.directory / run_id)]
        where = f"{latitude_deg:.4f}, {longitude_deg:.4f}"
        cache, label = arguments.data_dir / "cache" / "horizons", site_label(latitude_deg, longitude_deg)
        if not arguments.yes:
            print(f"Would delete {len(stale)} of {len(runs)} runs and {len(horizon_files(cache, label))} horizon maps at {where}")
            continue

        maps = purge_horizons(cache, label)
        print(f"Deleted {queue.purge_runs(stale)} of {len(runs)} runs and {maps} horizon maps at {where}")

    if not found:
        print("No site centre has a terrain grid with empty cells. Nothing to delete.")
        return

    # A map with no site label cannot be matched to a centre, so any of them may be built around a gap.
    unlabelled = horizon_files(arguments.data_dir / "cache" / "horizons", None)
    if arguments.yes:
        for path in unlabelled:
            path.unlink(missing_ok=True)
        print(f"Deleted {len(unlabelled)} horizon maps with no site label")
    else:
        print(f"Would delete {len(unlabelled)} horizon maps with no site label")
        print("Nothing was deleted. Run again with --yes to delete.")


def _print_status(arguments: argparse.Namespace) -> None:
    from .jobs.overview import server_overview
    from .jobs.scheduler import RunQueue

    if not (arguments.data_dir / "runs" / "queue.sqlite3").is_file():
        print("No run queue yet in this data directory.")
        return
    for line in server_overview(RunQueue(arguments.data_dir), include_finished=arguments.all):
        print(line)


def _purge_custom_sites(arguments: argparse.Namespace) -> None:
    """Delete everything computed for site centres other than NASA's reference sites.

    Returns the server to its reference sites only. The reference sites keep all their runs, of
    every radius and date range, whoever asked for them. Visitors' own site lists live in their
    browsers and are not touched; a removed site computes again if someone runs it.
    """
    from .jobs.scheduler import RunQueue
    from .reference_sites import REFERENCE_SITES
    from .terrain.horizon import (
        horizon_files,
        horizon_labels,
        purge_horizons,
        site_label,
    )

    queue = RunQueue(arguments.data_dir)
    queue.initialize()
    if arguments.yes and queue.worker_status().running:
        raise SystemExit("The worker is running. Stop it first (sudo systemctl stop lunascout-worker), then run this again.")

    reference = {site_label(site.latitude_deg, site.longitude_deg) for site in REFERENCE_SITES}
    cache = arguments.data_dir / "cache" / "horizons"
    custom = [
        (latitude_deg, longitude_deg) for latitude_deg, longitude_deg in queue.centres()
        if site_label(latitude_deg, longitude_deg) not in reference
    ]
    # Maps of a custom site whose runs are already gone are found by their label.
    with_runs = {site_label(latitude_deg, longitude_deg) for latitude_deg, longitude_deg in custom}
    leftover_maps = sorted(horizon_labels(cache) - reference - with_runs)
    if not custom and not leftover_maps:
        print("Every saved result belongs to a reference site. Nothing to delete.")
        return

    for latitude_deg, longitude_deg in custom:
        runs = queue.runs_at(latitude_deg, longitude_deg)
        label = site_label(latitude_deg, longitude_deg)
        where = f"{latitude_deg:.4f}, {longitude_deg:.4f}"
        if arguments.yes:
            print(f"Deleted {queue.purge_runs(runs)} runs and {purge_horizons(cache, label)} horizon maps at {where}")
        else:
            print(f"Would delete {len(runs)} runs and {len(horizon_files(cache, label))} horizon maps at {where}")

    for label in leftover_maps:
        if arguments.yes:
            print(f"Deleted {purge_horizons(cache, label)} horizon maps left by a removed site at {label}")
        else:
            print(f"Would delete {len(horizon_files(cache, label))} horizon maps left by a removed site at {label}")

    if not arguments.yes:
        print("Nothing was deleted. Run again with --yes to delete.")


def _has_unresolved_results(run_directory: Path) -> bool:
    """Whether any saved frame of a run leaves a grid point's Sun or Earth visibility uncertain.

    An unresolved ray counts only towards the upper bound, so the two bounds differ exactly where
    one occurred. The bounds cover every grid point; the rays saved for the 3D view only a few.
    A point inside the site with no ground height was computed before the ground lookup used the
    coarser grids, and its bounds are both NaN, so it is checked separately.
    """
    for frame in sorted((run_directory / "snapshots").glob("*.npz")):
        with np.load(frame) as saved:
            if "height_m" in saved.files and np.isnan(saved["height_m"][saved["inside_site"]]).any():
                return True
            for quantity in ("visible_sun_fraction", "earth_visible_fraction"):
                lower, upper = f"{quantity}_lower", f"{quantity}_upper"
                # Points outside the site are NaN in both, and NaN > NaN is false.
                if lower in saved.files and (saved[upper] > saved[lower]).any():
                    return True
    return False


def _end_of_next_month(day: date) -> date:
    """The last day of the month after `day`'s month: the day before the first of the month after that."""
    return _first_of_following_month(_first_of_following_month(day)) - timedelta(days=1)


def _first_of_following_month(day: date) -> date:
    if day.month == 12:
        return date(day.year + 1, 1, 1)
    return date(day.year, day.month + 1, 1)


def _check_ephemeris(arguments: argparse.Namespace) -> bool:
    """Compare SPICE with Horizons and append the outcome to logs/ephemeris-check.log.

    Returns False when the difference is over the warning threshold or Horizons failed, so a
    scheduler can flag the run. Nothing is shown in the web application.
    """
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    count = max(2, arguments.epochs)
    # Spread over the coming days, with odd minute offsets so no two checks repeat the same times.
    times = tuple(
        now + timedelta(days=arguments.days * k / (count - 1), minutes=7 * k) for k in range(count)
    )
    log = arguments.data_dir / "logs" / "ephemeris-check.log"
    log.parent.mkdir(parents=True, exist_ok=True)

    contact = os.environ.get("LUNASCOUT_HORIZONS_CONTACT", "")
    try:
        result = compare_with_horizons(times, data_dir=arguments.data_dir, contact=contact)
    except EphemerisError as exc:
        line = f"{now.isoformat()} ERROR could not compare with Horizons: {exc}"
        ok = False
    else:
        ok = result.within_threshold
        status = "OK" if ok else f"WARNING over {WARNING_THRESHOLD_M:g} m"
        line = (
            f"{now.isoformat()} {status} | {result.epochs} epochs over {arguments.days} days | "
            f"largest difference: Sun {result.sun_max_m:.1f} m, Earth {result.earth_max_m:.1f} m | "
            f"Horizons {result.horizons_source}"
        )

    with log.open("a", encoding="utf-8") as file:
        file.write(line + "\n")
    print(line)
    if not ok:
        logging.getLogger(__name__).warning("Ephemeris check: %s", line)
    return ok


def _run_snapshot(arguments: argparse.Namespace) -> None:
    output = arguments.output
    if output.exists():
        raise ValueError(f"Output directory already exists: {output}")

    site = SiteFootprint(arguments.latitude, arguments.longitude, arguments.radius_m)
    receiver = arguments.receiver
    if receiver is None:
        receiver = "fixed" if arguments.collector_tilt_deg is not None else SimulationSettings.receiver
    # A single snapshot gains nothing from a horizon map, so every ray is traced directly.
    settings = SimulationSettings(
        grid_spacing_m=arguments.grid_spacing_m,
        solar_disk_samples=arguments.solar_disk_samples,
        mast_height_m=arguments.mast_height_m,
        collector_height_m=arguments.collector_height_m,
        receiver=receiver,
        collector_tilt_deg=arguments.collector_tilt_deg,
        collector_azimuth_deg=arguments.collector_azimuth_deg,
        ray_method="direct",
    )
    ephemerides = load_ephemerides_at(
        (arguments.at,), data_dir=arguments.data_dir, correction=arguments.correction
    )
    terrain = prepare_terrain(arguments.data_dir, site, local_dems=arguments.local_dem)
    snapshot = calculate_snapshot(site, ephemerides.samples[0], terrain, settings)
    _write_snapshot(output, site, settings, snapshot, terrain, ephemerides)
    print(output / "summary.json")
    print(output / "grid.npz")


def _write_snapshot(
    output: Path,
    site: SiteFootprint,
    settings: SimulationSettings,
    snapshot: Snapshot,
    terrain: Terrain,
    ephemerides: Ephemerides,
) -> None:
    report = {
        "schema_version": 1,
        "at_utc": snapshot.at_utc.isoformat(),
        "site": asdict(site),
        "settings": asdict(settings),
        "center_ground_height_m": snapshot.center_ground_height_m,
        "sun_at_collector": asdict(snapshot.sun_at_collector)
        if snapshot.sun_at_collector
        else None,
        "earth_at_mast": asdict(snapshot.earth_at_mast) if snapshot.earth_at_mast else None,
        "earth_center_visibility": snapshot.earth_center_visibility,
        "earth_disk_visible_fraction": asdict(snapshot.earth_disk_visible_fraction)
        if snapshot.earth_disk_visible_fraction
        else None,
        "summary": asdict(snapshot.summary),
        "ephemeris": _ephemeris_report(ephemerides),
        "terrain": {
            "datum_radius_m": MOON_RADIUS_M,
            "grid_projection": "south-polar gnomonic",
            "sources": [asdict(source) for source in terrain.sources],
        },
        "grid": "grid.npz",
    }

    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent, prefix=f".{output.name}-") as stage:
        stage_dir = Path(stage)
        (stage_dir / "summary.json").write_text(
            json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8"
        )
        np.savez_compressed(stage_dir / "grid.npz", **vars(snapshot.grid))
        stage_dir.rename(output)


if __name__ == "__main__":
    main()
