# Copyright (c) 2026 Simeon Vutov
# SPDX-License-Identifier: LicenseRef-LunaScout-Personal-Use-1.0.0

"""Run controls act on one browser's request, cancelling deletes nothing, and overlaps compute once."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException
from test_science_regression import _compute_all, _hourly_plan, _reading

from lunascout.api.public import PublicMode
from lunascout.api.science import science_router
from lunascout.jobs.metrics import integrate
from lunascout.jobs.scheduler import RunPaused, RunQueue, WorkBatch

START = datetime(2026, 12, 1, tzinfo=UTC)


def _queue(tmp_path) -> RunQueue:
    queue = RunQueue(tmp_path)
    queue.initialize()
    return queue


def test_one_browsers_pause_never_stops_a_run_another_browser_still_wants(tmp_path):
    queue = _queue(tmp_path)
    plan = _hourly_plan(START, 3)
    run_id = queue.submit(plan, session="browser-a").run_id
    queue.submit(plan, session="browser-b")

    assert queue.pause(run_id, "browser-a").stage == "queued"
    assert queue.next_batch(8).run_id == run_id

    # Once every requester has paused, the worker stops at its next sample.
    assert queue.pause(run_id, "browser-b").stage == "paused"
    assert queue.next_batch(8) is None
    with pytest.raises(RunPaused):
        queue.record(WorkBatch(run_id, plan, (0,)), 0, _reading(plan.at(0), "clear", 1, 1000))

    # A requester changing the timeline does not restart it; a new requester does.
    assert queue.submit(plan, session="browser-a").stage == "paused"
    assert queue.submit(plan, session="browser-c").stage == "queued"
    assert queue.pause(run_id, "browser-c").stage == "paused"
    assert queue.resume(run_id, "browser-a").stage == "queued"


def test_cancelling_keeps_every_computed_sample_for_later_and_overlapping_requests(tmp_path):
    queue = _queue(tmp_path)
    first_day = _hourly_plan(START, 24)
    queue.submit(first_day, session="browser-a")
    queue.submit(first_day, session="browser-b")
    _compute_all(queue, first_day)

    # Another browser still wants it, so one cancel changes nothing for them.
    assert queue.cancel(first_day.identity(), "browser-a").stage == "queued"
    assert [run.run_id for run in queue.list_runs()] == [first_day.identity()]

    # The last cancel hides the run and stops it, but deletes nothing.
    assert queue.cancel(first_day.identity(), "browser-b").stage == "paused"
    assert queue.list_runs() == [] and queue.next_batch(8) is None
    assert queue.status(first_day.identity()).completed_samples == first_day.interval_count + 1

    two_days = _hourly_plan(START, 48)
    assert queue.lookup(two_days).reusable_samples == first_day.interval_count + 1
    assert queue.lookup(first_day).run is None
    assert queue.lookup(first_day).reusable_samples == first_day.interval_count + 1
    # Asking for it again brings it back with everything it had.
    assert queue.submit(first_day, session="browser-c").completed_samples == first_day.interval_count + 1
    assert queue.list_runs()[0].run_id == first_day.identity()


def test_runs_nobody_wants_expire_but_what_others_copied_stays(tmp_path):
    queue = _queue(tmp_path)
    first_day = _hourly_plan(START, 24)
    queue.submit(first_day, session="browser-a")
    _compute_all(queue, first_day)
    two_days = _hourly_plan(START, 48)
    copied = queue.submit(two_days, session="browser-b").completed_samples

    queue.cancel(first_day.identity(), "browser-a")
    assert queue.prune_abandoned(timedelta(days=14)) == 0
    assert queue.prune_abandoned(timedelta(0)) == 1
    assert queue.status(first_day.identity()) is None
    assert queue.status(two_days.identity()).completed_samples == copied
    assert queue.frame(two_days.identity(), 1)[1].is_file()

    # A page still watching the deleted run is told it is gone.
    statuses, removed = queue.changes({first_day.identity(): 1, two_days.identity(): -1})
    assert removed == [first_day.identity()] and [status.run_id for status in statuses] == [two_days.identity()]


def test_overlapping_runs_compute_each_time_once_even_while_both_are_running(tmp_path):
    queue = _queue(tmp_path)
    days_one_and_two = _hourly_plan(START, 48)
    days_two_and_three = _hourly_plan(START + timedelta(days=1), 48)
    # Both are submitted before either has computed anything.
    queue.submit(days_one_and_two, session="browser-a")
    queue.submit(days_two_and_three, session="browser-b")

    _compute_all(queue, days_one_and_two)
    batch = queue.next_batch(400)

    # The second run took day two from the first and is left with only day three.
    assert batch.run_id == days_two_and_three.identity()
    shared = days_one_and_two.interval_count - 96
    assert queue.status(days_two_and_three.identity()).completed_samples == shared
    assert min(batch.indices) >= 96 and len(batch.indices) == days_two_and_three.interval_count + 1 - shared


def _endpoint(router, path: str, method: str):
    return next(route.endpoint for route in router.routes if route.path == path and method in route.methods)


def test_on_a_public_server_each_browser_controls_only_its_own_request(tmp_path):
    queue = _queue(tmp_path)
    plan = _hourly_plan(START, 3)
    run_id = queue.submit(plan, session="browser-one").run_id
    queue.submit(plan, session="browser-two")
    router = science_router(tmp_path, queue, PublicMode(enabled=True))
    pause = _endpoint(router, "/api/runs/{run_id}/pause", "POST")
    resume = _endpoint(router, "/api/runs/{run_id}/resume", "POST")
    cancel = _endpoint(router, "/api/runs/{run_id}", "DELETE")

    with pytest.raises(HTTPException) as anonymous:
        pause(run_id, session=None)
    assert anonymous.value.status_code == 422

    # Browser two's cancel withdraws only its own request; browser one's run carries on.
    assert cancel(run_id, session="browser-two").stage == "queued"
    assert pause(run_id, session="browser-one").stage == "paused"
    assert resume(run_id, session="browser-one").stage == "queued"


def test_processes_starting_together_upgrade_an_old_database_once(tmp_path):
    import sqlite3
    from concurrent.futures import ProcessPoolExecutor

    # A database from before the newer columns existed.
    (tmp_path / "runs").mkdir()
    with sqlite3.connect(tmp_path / "runs" / "queue.sqlite3") as db:
        db.execute("""
            CREATE TABLE runs (
                run_id TEXT PRIMARY KEY, plan TEXT NOT NULL, stage TEXT NOT NULL DEFAULT 'queued',
                priority_index INTEGER NOT NULL, submitted INTEGER NOT NULL,
                last_served INTEGER NOT NULL DEFAULT 0, revision INTEGER NOT NULL DEFAULT 1,
                completed_samples INTEGER NOT NULL DEFAULT 0, period TEXT, message TEXT)
        """)

    with ProcessPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_initialize, [tmp_path] * 8))
    assert results == ["ok"] * 8

    with sqlite3.connect(tmp_path / "runs" / "queue.sqlite3") as db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(runs)")}
    assert {"physics_key", "orphaned", "background", "owner", "progress", "abandoned"} <= columns


def _initialize(data_dir) -> str:
    RunQueue(data_dir).initialize()
    return "ok"


def test_lookup_says_how_long_the_missing_part_should_take(tmp_path):
    queue = _queue(tmp_path)
    first_day = _hourly_plan(START, 24)
    queue.submit(first_day, session="browser-a")
    _compute_all(queue, first_day)
    queue.complete(first_day.identity(), integrate(queue.readings(first_day.identity())))

    covered = queue.lookup(first_day)
    assert covered.run is not None and covered.estimated_seconds == 0.0

    # Two days asked for, one known: only the second day is left to compute.
    two_days = queue.lookup(_hourly_plan(START, 48))
    assert two_days.reusable_samples < two_days.total_samples and two_days.estimated_seconds > 0
    # Nothing known costs more than half known.
    nothing = queue.lookup(_hourly_plan(START, 48, solar_disk_samples=10))
    assert nothing.reusable_samples == 0 and nothing.estimated_seconds > two_days.estimated_seconds


def test_purging_the_runs_at_a_centre_covers_every_radius_and_the_servers_own_runs_but_nothing_elsewhere(tmp_path):
    from lunascout.simulation.frames import SiteFootprint

    queue = _queue(tmp_path)
    base = _hourly_plan(START, 3)
    here, there = (-85.0, 20.0), (-88.0, 100.0)
    runs = {
        "server's own, 500 m": (here, 500, True),
        "visitor's, 50 m": (here, 50, False),
        "elsewhere": (there, 500, False),
    }
    plans = {
        name: base.model_copy(update={"site": SiteFootprint(*centre, radius)})
        for name, (centre, radius, _) in runs.items()
    }
    for name, plan in plans.items():
        queue.submit(plan, session="server" if runs[name][2] else "browser", background=runs[name][2])
    _compute_all(queue, plans["visitor's, 50 m"])

    assert queue.centres() == [there, here]
    assert sorted(queue.runs_at(*here)) == sorted([plans["server's own, 500 m"].identity(), plans["visitor's, 50 m"].identity()])
    assert queue.purge_runs(queue.runs_at(*here)) == 2

    assert queue.status(plans["server's own, 500 m"].identity()) is None
    assert queue.status(plans["visitor's, 50 m"].identity()) is None
    assert not (tmp_path / plans["visitor's, 50 m"].identity()).exists()
    assert queue.status(plans["elsewhere"].identity()) is not None
    assert queue.centres() == [there]


def test_a_visitor_sees_only_the_runs_they_asked_for(tmp_path):
    queue = _queue(tmp_path)
    mine = queue.submit(_hourly_plan(START, 3), session="browser-a").run_id
    theirs = queue.submit(_hourly_plan(START, 4), session="browser-b").run_id
    shared = _hourly_plan(START, 5)
    queue.submit(shared, session="browser-b")
    queue.submit(shared, session="browser-a")
    reference = queue.submit(_hourly_plan(START, 6), background=True).run_id

    seen = {run.run_id for run in queue.list_runs(only_session="browser-a")}
    assert seen == {mine, shared.identity()}
    assert reference in {run.run_id for run in queue.list_runs()}
    assert theirs in {run.run_id for run in queue.list_runs()}


def test_the_operator_overview_names_runs_and_says_who_wants_them(tmp_path):
    from lunascout.jobs.overview import server_overview

    queue = _queue(tmp_path)
    visitors = _hourly_plan(START, 3)
    queue.submit(visitors, session="browser-a")
    queue.submit(visitors, session="browser-b")
    queue.pause(visitors.identity(), "browser-b")
    reference = _hourly_plan(START, 6)
    queue.submit(reference, session="precompute", background=True)
    queue.submit(reference, session="browser-c")
    finished = _hourly_plan(START, 4)
    queue.submit(finished, session="browser-a")
    _compute_all(queue, finished)
    queue.complete(finished.identity(), integrate([_reading(START, "clear", 1, 1000), _reading(START + timedelta(hours=4), "clear", 1, 1000)]))

    lines = server_overview(queue)
    text = "\n".join(lines)
    assert lines[0].startswith("Worker: NOT RUNNING")
    assert "Shackleton Rim" in text  # the test plans sit at the Shackleton Rim reference centre
    assert "2 visitors (1 paused)" in text
    assert "precompute + 1 visitor" in text
    assert finished.identity()[:8] not in text
    assert finished.identity()[:8] in "\n".join(server_overview(queue, include_finished=True))


def test_stopping_the_worker_with_sigterm_marks_it_stopped_at_once(tmp_path):
    import os
    import signal
    import subprocess
    import sys
    import time
    from pathlib import Path

    worker = Path(sys.executable).parent / "lunascout-worker"
    if not worker.is_file():
        pytest.skip("The lunascout-worker script is not installed.")

    queue = _queue(tmp_path)
    child = subprocess.Popen([str(worker)], env={**os.environ, "LUNASCOUT_DATA_DIR": str(tmp_path)},
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 30
        while not queue.worker_status().running and time.monotonic() < deadline:
            time.sleep(0.2)
        assert queue.worker_status().running

        # systemd stops a service with SIGTERM.
        child.send_signal(signal.SIGTERM)
        assert child.wait(timeout=20) == 0
        assert not queue.worker_status().running
    finally:
        if child.poll() is None:
            child.kill()
