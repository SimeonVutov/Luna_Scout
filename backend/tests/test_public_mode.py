# Copyright (c) 2026 Simeon Vutov
# SPDX-License-Identifier: LicenseRef-LunaScout-Personal-Use-1.0.0

"""The public server's limits: run size, busy queue, and how fast one visitor may ask."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from lunascout.api.models import RunSpec, SiteSpec
from lunascout.api.public import PublicMode, RequestLimiter, route_key, visitor_key


def _spec(**changes) -> RunSpec:
    start = datetime(2026, 11, 15, tzinfo=UTC)
    values = dict(
        site=SiteSpec(name="t", latitude_deg=-89.5, longitude_deg=10, radius_m=500),
        start_utc=start, end_utc=start + timedelta(days=1),
    )
    return RunSpec(**{**values, **changes})


def test_a_public_server_refuses_oversized_runs_and_a_busy_queue_but_reuses_existing_runs():
    public = PublicMode(enabled=True)
    start = datetime(2026, 11, 15, tzinfo=UTC)

    public.check_run(_spec(), unfinished_runs=0)
    for oversized in (
        _spec(end_utc=start + timedelta(days=60)),
        _spec(grid_spacing_m=5),
    ):
        with pytest.raises(HTTPException) as refused:
            public.check_run(oversized, unfinished_runs=0)
        assert refused.value.status_code == 422

    with pytest.raises(HTTPException) as busy:
        public.check_run(_spec(), unfinished_runs=public.max_unfinished_runs)
    assert busy.value.status_code == 429

    # A run that already exists is only reused, so a full queue does not block it.
    public.check_run(_spec(), unfinished_runs=None)
    # Nothing is limited, and nothing is turned off, on a private server.
    PublicMode().check_run(_spec(end_utc=start + timedelta(days=400)), unfinished_runs=99)
    PublicMode().require_private()
    with pytest.raises(HTTPException):
        public.require_private()


def test_a_public_server_allows_fine_grids_only_for_small_sites():
    public = PublicMode(enabled=True)
    small = SiteSpec(name="t", latitude_deg=-89.5, longitude_deg=10, radius_m=50)
    big = SiteSpec(name="t", latitude_deg=-89.5, longitude_deg=10, radius_m=500)

    # The reference sites' grid (500 m at 20 m, 1,963 points) and a small site at 5 m (314) are fine.
    public.check_run(_spec(site=big, grid_spacing_m=20), unfinished_runs=0)
    public.check_run(_spec(site=small, grid_spacing_m=5), unfinished_runs=0)

    # The same fine grid on a big site is four to sixteen times the work, and below 5 m is never allowed.
    for refused in (_spec(site=big, grid_spacing_m=10), _spec(site=big, grid_spacing_m=5), _spec(site=small, grid_spacing_m=2)):
        with pytest.raises(HTTPException) as error:
            public.check_run(refused, unfinished_runs=0)
        assert error.value.status_code == 422



def test_a_public_server_refuses_time_steps_finer_than_the_website_offers():
    public = PublicMode(enabled=True)
    public.check_run(_spec(integration_minutes=5, snapshot_minutes=60), unfinished_runs=0)

    for refused in (_spec(integration_minutes=1), _spec(snapshot_minutes=1, integration_minutes=1), _spec(snapshot_minutes=30)):
        with pytest.raises(HTTPException) as error:
            public.check_run(refused, unfinished_runs=0)
        assert error.value.status_code == 422


def test_terrain_detail_requests_have_the_same_grid_limits_as_runs(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from lunascout.api.main import create_app

    monkeypatch.setenv("LUNASCOUT_PUBLIC_MODE", "1")
    site = {"name": "t", "latitude_deg": -89.5, "longitude_deg": 10, "radius_m": 500}
    with TestClient(create_app(tmp_path)) as client:
        for route in ("/api/terrain/insight", "/api/terrain/context"):
            assert client.post(f"{route}?grid_spacing_m=1", json=site).status_code == 422
            assert client.post(f"{route}?grid_spacing_m=5", json=site).status_code == 422
        rays = {"site": site, "start_utc": "2026-12-01T00:00:00Z", "end_utc": "2026-12-02T00:00:00Z",
                "integration_minutes": 60, "index": 0, "grid_spacing_m": 1}
        assert client.post("/api/terrain/rays", json=rays).status_code == 422

def test_the_limiter_counts_each_visitor_and_route_separately_and_forgets_after_a_minute():
    limiter = RequestLimiter({"POST /api/runs": 2}, window_s=60)

    assert limiter.allow("a", "POST /api/runs", now=0)
    assert limiter.allow("a", "POST /api/runs", now=1)
    assert not limiter.allow("a", "POST /api/runs", now=2)
    assert limiter.allow("b", "POST /api/runs", now=2)
    assert limiter.allow("a", "GET /api/runs", now=2)
    assert limiter.allow("a", "POST /api/runs", now=62)



def test_the_limiter_forgets_visitors_who_stopped_asking():
    limiter = RequestLimiter({"POST /api/runs": 2}, window_s=60)
    for visitor in range(1000):
        limiter.allow(f"visitor-{visitor}", "POST /api/runs", now=0)
    assert len(limiter._recent) == 1000

    limiter.allow("someone-new", "POST /api/runs", now=200)
    assert len(limiter._recent) == 1


def test_an_ipv6_network_counts_as_one_visitor_and_tiles_as_one_route():
    assert visitor_key("2001:db8:1:2:aaaa::1") == visitor_key("2001:db8:1:2:bbbb::9") == "2001:db8:1:2::/64"
    assert visitor_key("2001:db8:1:3::1") != visitor_key("2001:db8:1:2::1")
    assert visitor_key("203.0.113.7") == "203.0.113.7"
    assert visitor_key("::ffff:203.0.113.7") == "203.0.113.7"
    assert visitor_key("testclient") == "testclient"

    assert route_key("GET", "/api/terrain/tiles/3/2/1") == route_key("GET", "/api/terrain/tiles/13/9/9") == "GET /api/terrain/tiles"
    assert route_key("POST", "/api/runs") == "POST /api/runs"

def test_every_server_refuses_a_site_larger_than_the_maximum_radius():
    SiteSpec(name="t", latitude_deg=-89.5, longitude_deg=10, radius_m=500)
    with pytest.raises(ValidationError):
        SiteSpec(name="t", latitude_deg=-89.5, longitude_deg=10, radius_m=501)


def test_resuming_a_paused_run_cannot_push_the_queue_past_its_limit(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from lunascout.api.main import create_app

    raw = Path(__file__).resolve().parents[2] / "DATA" / "raw"
    if not (raw / "terrain").is_dir():
        pytest.skip("The NASA inputs in DATA/raw are required.")
    (tmp_path / "raw").symlink_to(raw)

    monkeypatch.setenv("LUNASCOUT_PUBLIC_MODE", "1")
    site = {"name": "t", "latitude_deg": -85.9948, "longitude_deg": -0.2358, "radius_m": 100}

    def request(client, day: int, session: str):
        return client.post("/api/runs", json={
            "site": site, "start_utc": f"2026-12-{day:02d}T00:00:00Z", "end_utc": f"2026-12-{day + 1:02d}T00:00:00Z",
            "session": session,
        })

    with TestClient(create_app(tmp_path)) as client:
        limit = PublicMode(enabled=True).max_unfinished_runs
        first = request(client, 1, "visitor-0001").json()["run_id"]
        for day in range(2, limit + 1):
            assert request(client, day, f"visitor-{day:04d}").status_code == 202

        # A pause frees a place, which a new run takes.
        client.post(f"/api/runs/{first}/pause?session=visitor-0001")
        assert request(client, 25, "visitor-0025").status_code == 202

        # Starting the paused run again, by anyone and either way, now waits for a free place.
        assert client.post(f"/api/runs/{first}/resume?session=visitor-0001").status_code == 429
        assert client.post(f"/api/runs/{first}/resume?session=stranger-123").status_code == 429
        assert request(client, 1, "stranger-456").status_code == 429
