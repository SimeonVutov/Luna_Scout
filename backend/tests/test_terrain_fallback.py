# Copyright (c) 2026 Simeon Vutov
# SPDX-License-Identifier: LicenseRef-LunaScout-Personal-Use-1.0.0

"""Where a fine terrain grid has no data, the coarser grid under it answers instead.

A 5 m LOLA tile reprojected onto the south-polar grid leaves empty cells along its sides, where the
80 m grid still has real heights. A ray or horizon crossing those cells must not become unknown.
"""

import numpy as np
import pytest

from lunascout.science_cli import _has_unresolved_results
from lunascout.simulation.frames import MOON_RADIUS_M
from lunascout.terrain import mesh
from lunascout.terrain.horizon import build_horizons, horizon_files
from lunascout.terrain.model import Terrain, TerrainSource


def _level(name: str, spacing_m: float, half_width_m: float, height_at):
    """A gnomonic grid around the pole: its reciprocal depths, source record and geometry row."""
    offsets = np.arange(-half_width_m, half_width_m + spacing_m, spacing_m)
    east, north = np.meshgrid(offsets, offsets)
    heights = height_at(east, north)
    # Reciprocal gnomonic depth: D = √(1 + (E/R)² + (N/R)²)/(R + h), with NaN where there is no data.
    #   E, N - Projected node coordinates, in metres; R (MOON_RADIUS_M) - Datum radius;
    #   h (heights) - Radial height above the datum, in metres.
    depths = np.sqrt(1 + (east / MOON_RADIUS_M) ** 2 + (north / MOON_RADIUS_M) ** 2) / (MOON_RADIUS_M + heights)
    bounds = (offsets[0], offsets[0], offsets[-1], offsets[-1])
    source = TerrainSource(name, "0" * 64, spacing_m, bounds)
    return np.ascontiguousarray(depths), source, [offsets[0], offsets[0], spacing_m]


# The coarse grid reaches past the 7.5 km terrain envelope: a level ray leaves it after about 160 km.
_COARSE_SPACING_M = 2_000.0
_COARSE_HALF_WIDTH_M = 200_000.0


def _terrain_with_a_gap_in_the_fine_grid() -> Terrain:
    """A flat coarse grid with a flat 10 m grid over its middle that is empty for east > 200 m."""
    coarse = _level("coarse", _COARSE_SPACING_M, _COARSE_HALF_WIDTH_M, lambda east, north: np.zeros_like(east))
    fine = _level("fine", 10.0, 1_000.0, lambda east, north: np.where(east > 200, np.nan, 0.0))
    levels = [coarse, fine]  # ordered from the coarsest grid to the finest
    return Terrain(
        tuple(level[1] for level in levels), tuple(level[0] for level in levels), np.array([level[2] for level in levels])
    )


_POLE_OBSERVER = np.array([[0.0, 0.0, -(MOON_RADIUS_M + 2.0)]])


def test_a_ray_over_empty_fine_cells_is_judged_by_the_coarse_grid():
    toward_east = np.array([[[0.0, 1.0, 0.0]]])
    statuses, _ = _terrain_with_a_gap_in_the_fine_grid().trace_hits(_POLE_OBSERVER, toward_east)

    assert statuses[0, 0] == mesh.CLEAR


def test_a_horizon_over_empty_fine_cells_is_complete():
    horizon = build_horizons(_terrain_with_a_gap_in_the_fine_grid(), _POLE_OBSERVER)

    assert horizon.complete.all()


def test_a_ray_with_no_data_in_any_grid_stays_unknown():
    coarse = _level("coarse", _COARSE_SPACING_M, _COARSE_HALF_WIDTH_M, lambda east, north: np.where(east > 200, np.nan, 0.0))
    terrain = Terrain((coarse[1],), (coarse[0],), np.array([coarse[2]]))
    statuses, _ = terrain.trace_hits(_POLE_OBSERVER, np.array([[[0.0, 1.0, 0.0]]]))

    assert statuses[0, 0] == mesh.UNKNOWN


def test_the_ground_under_empty_fine_cells_comes_from_the_coarse_grid():
    terrain = _terrain_with_a_gap_in_the_fine_grid()

    def ground_at(east_m: float):
        # Unit direction of a projected south-polar gnomonic point: u ∝ (N/R, E/R, −1)
        direction = np.array([0.0, east_m / MOON_RADIUS_M, -1.0])
        return terrain.surface_at(direction / np.linalg.norm(direction))

    for east_m in (100.0, 500.0, 50_000.0):  # fine data, empty fine cells, beyond the fine grid
        ground = ground_at(east_m)
        assert ground is not None
        # Flat terrain: the datum, apart from the small sag of a 2 km triangle under the sphere.
        assert np.linalg.norm(ground.position_m) - MOON_RADIUS_M == pytest.approx(0.0, abs=1.0)


def test_a_terrain_knows_whether_any_of_its_grids_has_empty_cells():
    flat = _level("flat", _COARSE_SPACING_M, _COARSE_HALF_WIDTH_M, lambda east, north: np.zeros_like(east))

    assert not Terrain((flat[1],), (flat[0],), np.array([flat[2]])).has_gaps()
    assert _terrain_with_a_gap_in_the_fine_grid().has_gaps()


def test_a_run_is_out_of_date_only_when_a_saved_frame_leaves_a_point_uncertain(tmp_path):
    def save(run: str, upper_inside: float):
        folder = tmp_path / run / "snapshots"
        folder.mkdir(parents=True)
        lower = np.array([[np.nan, 0.0]])  # one point outside the site, one inside
        np.savez(folder / "0.npz", visible_sun_fraction_lower=lower, visible_sun_fraction_upper=np.array([[np.nan, upper_inside]]))

    save("resolved", 0.0)
    save("uncertain", 0.9)

    assert not _has_unresolved_results(tmp_path / "resolved")
    assert _has_unresolved_results(tmp_path / "uncertain")
    assert not _has_unresolved_results(tmp_path / "never-computed")


def test_a_run_is_out_of_date_when_a_point_inside_the_site_had_no_ground(tmp_path):
    folder = tmp_path / "no-ground" / "snapshots"
    folder.mkdir(parents=True)
    nothing = np.array([[np.nan, np.nan]])
    np.savez(folder / "0.npz", inside_site=np.array([[False, True]]), height_m=nothing,
             visible_sun_fraction_lower=nothing, visible_sun_fraction_upper=nothing)

    assert _has_unresolved_results(tmp_path / "no-ground")


def test_horizon_maps_are_found_by_site_and_the_unlabelled_ones_apart(tmp_path):
    np.savez(tmp_path / "labelled.npz", site_label=np.array("here"))
    np.savez(tmp_path / "old.npz", revision=np.array(2))

    assert [path.name for path in horizon_files(tmp_path, "here")] == ["labelled.npz"]
    assert [path.name for path in horizon_files(tmp_path, None)] == ["old.npz"]
    assert horizon_files(tmp_path, "elsewhere") == []
