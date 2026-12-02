# Copyright (c) 2026 Simeon Vutov
# SPDX-License-Identifier: LicenseRef-LunaScout-Personal-Use-1.0.0

"""Precomputed reference sites: they match the website, wait behind visitors, and are cleaned up."""

import json
import math
import re
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from test_science_regression import _compute_all, _hourly_plan, _reading

from lunascout.jobs.scheduler import RunQueue, RunYielded, WorkBatch
from lunascout.reference_sites import DEFAULT_OPTIONS, DEFAULT_SNAPSHOT_MINUTES, REFERENCE_RADIUS_M, REFERENCE_SITES
from lunascout.science_cli import _end_of_next_month

FRONTEND = Path(__file__).resolve().parents[2] / "frontend" / "src"
START = datetime(2026, 12, 1, tzinfo=UTC)


@pytest.mark.skipif(not FRONTEND.is_dir(), reason="Needs the website's source next to the backend.")
def test_the_reference_sites_and_defaults_match_the_website_exactly():
    listing = (FRONTEND / "features" / "sites" / "referenceSites.ts").read_text(encoding="utf-8")
    website_sites = [
        (name, float(latitude), float(longitude))
        for name, latitude, longitude in re.findall(r'site\("([^"]+)", (-?[\d.]+), (-?[\d.]+)\)', listing)
    ]
    assert website_sites == [(site.name, site.latitude_deg, site.longitude_deg) for site in REFERENCE_SITES]
    assert f"radius_m: {REFERENCE_RADIUS_M} }}" in listing

    science = (FRONTEND / "features" / "results" / "useScience.ts").read_text(encoding="utf-8")
    block = re.search(r"defaultOptions: ChosenOptions = \{(.*?)\};", science, re.S).group(1)
    website_options = {key: json.loads(value) for key, value in re.findall(r'(\w+): ("[^"]*"|[\d.]+|null)', block)}

    # The website leaves the grid spacing automatic. For the reference sites' radius, the rule must
    # give the spacing the precomputed runs used, or the website would not find them.
    assert website_options.pop("grid_spacing_m") is None
    rule = (FRONTEND / "features" / "settings" / "gridSpacing.ts").read_text(encoding="utf-8")
    finest, coarsest, step, cells = (
        float(re.search(rf"const {name} = ([\d.]+);", rule).group(1)) for name in ("FINEST_M", "COARSEST_M", "STEP_M", "CELLS_ACROSS_RADIUS")
    )
    automatic = min(coarsest, max(finest, step * math.floor(REFERENCE_RADIUS_M / (cells * step) + 0.5)))
    assert automatic == DEFAULT_OPTIONS["grid_spacing_m"]
    assert website_options == {key: value for key, value in DEFAULT_OPTIONS.items() if key != "grid_spacing_m"}

    time_module = (FRONTEND / "features" / "timeline" / "time.ts").read_text(encoding="utf-8")
    assert f"snapshot_minutes: {DEFAULT_SNAPSHOT_MINUTES}," in time_module


def test_background_work_waits_behind_visitors_and_steps_aside_mid_batch(tmp_path):
    queue = RunQueue(tmp_path)
    queue.initialize()
    background = _hourly_plan(START, 24)
    queue.submit(background, session="precompute", background=True)
    # Precomputing never fills the public server's limit on waiting visitors' runs.
    assert queue.unfinished_count() == 0
    assert queue.next_batch(4).run_id == background.identity()

    visitor = _hourly_plan(START, 3, solar_disk_samples=10)
    queue.submit(visitor, session="browser-one")
    assert queue.unfinished_count() == 1
    with pytest.raises(RunYielded):
        queue.record(WorkBatch(background.identity(), background, (5,)), 5, _reading(background.at(5), "clear", 1, 1000))
    assert queue.next_batch(4).run_id == visitor.identity()


def test_a_wider_precompute_takes_over_an_older_one_and_reports_its_coverage(tmp_path):
    queue = RunQueue(tmp_path)
    queue.initialize()
    one_day = _hourly_plan(START, 24)
    queue.submit(one_day, session="precompute", background=True)
    _compute_all(queue, one_day)
    queue.complete(one_day.identity(), _period())

    two_days = _hourly_plan(START, 48)
    status = queue.submit(two_days, session="precompute", background=True)
    # Everything carries over except the first run's closing sample, which is a published snapshot only in the wider run.
    assert status.completed_samples == one_day.interval_count
    assert queue.drop_superseded_background(two_days, "precompute") == 1
    assert queue.status(one_day.identity()) is None
    # The copied snapshot files survive the older run's deletion.
    assert queue.frame(two_days.identity(), 1) is not None and queue.frame(two_days.identity(), 1)[1].is_file()

    coverage = queue.coverage({two_days.physics_key(): (-89.7668, -171.87, 500)})
    assert [(item.start_utc, item.end_utc, item.complete) for item in coverage] == [(two_days.start_utc, two_days.end_utc, False)]


def _period():
    from lunascout.jobs.metrics import integrate
    return integrate([_reading(START, "clear", 1, 1000), _reading(datetime(2026, 12, 2, tzinfo=UTC), "clear", 1, 1000)])


def test_the_default_precompute_reaches_the_end_of_next_month():
    assert _end_of_next_month(date(2026, 11, 16)) == date(2026, 12, 31)
    assert _end_of_next_month(date(2026, 12, 5)) == date(2027, 1, 31)
    assert _end_of_next_month(date(2027, 1, 31)) == date(2027, 2, 28)


def test_deleting_a_saved_site_never_touches_the_precomputed_runs_at_its_centre(tmp_path):
    queue = RunQueue(tmp_path)
    queue.initialize()
    background = _hourly_plan(START, 24)
    queue.submit(background, session="precompute", background=True)
    visitor = _hourly_plan(START, 3, solar_disk_samples=10)
    queue.submit(visitor, session="browser-one")

    site = background.site
    # Keeping the results of a deleted reference site hides the visitor's run only.
    assert queue.keep_site(site.latitude_deg, site.longitude_deg, site.radius_m) == 1
    assert queue.status(background.identity()).stage == "queued"
    assert background.identity() in [run.run_id for run in queue.list_runs()]
    assert queue.status(visitor.identity()).stage == "failed"

    # Removing the site's results outright leaves the precompute alone too.
    assert queue.purge_site(site.latitude_deg, site.longitude_deg, site.radius_m) == 1
    assert queue.status(background.identity()) is not None


def test_precomputed_runs_are_kept_six_months_and_runs_visitors_asked_for_stay(tmp_path):
    from lunascout.api.precompute import KEEP_MONTHS, _months_before

    queue = RunQueue(tmp_path)
    queue.initialize()
    months = {start: _hourly_plan(datetime(start.year, start.month, 1, tzinfo=UTC), 24) for start in (
        date(2026, 4, 1), date(2026, 5, 1), date(2026, 6, 1), date(2026, 7, 1), date(2026, 11, 1))}
    for plan in months.values():
        queue.submit(plan, session="precompute", background=True)
    # A visitor also asked for April, so it stays whatever its age.
    queue.submit(months[date(2026, 4, 1)], session="visitor-123")

    december = _hourly_plan(START, 24)
    queue.submit(december, session="precompute", background=True)
    kept_from = _months_before(START.date(), KEEP_MONTHS)
    assert kept_from == date(2026, 6, 1)
    ended_before = datetime(kept_from.year, kept_from.month, kept_from.day, tzinfo=UTC)

    assert queue.drop_superseded_background(december, "precompute", ended_before=ended_before) == 1
    remaining = {start for start, plan in months.items() if queue.status(plan.identity()) is not None}
    assert remaining == {date(2026, 4, 1), date(2026, 6, 1), date(2026, 7, 1), date(2026, 11, 1)}
    assert _months_before(date(2027, 3, 15), 6) == date(2026, 9, 1)


def test_purging_custom_sites_keeps_only_the_reference_sites(tmp_path, capsys):
    import argparse

    import numpy as np

    from lunascout.jobs.plan import RunPlan
    from lunascout.science_cli import _purge_custom_sites
    from lunascout.simulation.frames import SiteFootprint
    from lunascout.terrain.horizon import site_label

    queue = RunQueue(tmp_path / "DATA")
    queue.initialize()
    reference = REFERENCE_SITES[0]
    at_reference = _hourly_plan(START, 24)
    at_reference = RunPlan.model_validate({**at_reference.model_dump(), "site": SiteFootprint(reference.latitude_deg, reference.longitude_deg, 100)})
    custom = RunPlan.model_validate({**at_reference.model_dump(), "site": SiteFootprint(-89.7734, -158.1669, 100)})
    queue.submit(at_reference, session="visitor-123")
    queue.submit(custom, session="visitor-123")

    cache = tmp_path / "DATA" / "cache" / "horizons"
    cache.mkdir(parents=True)
    for name, label in (("reference", site_label(reference.latitude_deg, reference.longitude_deg)),
                        ("custom", site_label(-89.7734, -158.1669)), ("gone", site_label(-88.0, 10.0))):
        np.savez(cache / f"{name}.npz", site_label=np.array(label), origins_m=np.zeros((1, 3)))

    arguments = argparse.Namespace(data_dir=tmp_path / "DATA", yes=False)
    _purge_custom_sites(arguments)
    assert "Nothing was deleted" in capsys.readouterr().out
    assert queue.status(custom.identity()) is not None

    _purge_custom_sites(argparse.Namespace(data_dir=tmp_path / "DATA", yes=True))
    assert queue.status(custom.identity()) is None
    assert queue.status(at_reference.identity()) is not None
    assert sorted(path.stem for path in cache.glob("*.npz")) == ["reference"]
