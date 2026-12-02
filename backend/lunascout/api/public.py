# Copyright (c) 2026 Simeon Vutov
# SPDX-License-Identifier: LicenseRef-LunaScout-Personal-Use-1.0.0

"""Protections for a server open to the internet, switched on with LUNASCOUT_PUBLIC_MODE=1.

Anyone who can reach the server can ask it to compute, so a public server limits how large a run
can be, how many can wait, and how fast one visitor can ask for the heavy routes. It also turns off
the routes that change data shared by every visitor: the server-side site catalogue, and deleting
saved results. Visitors keep their own site list in their browser.
"""

import ipaddress
import math
import os
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import timedelta

from fastapi import HTTPException, Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from .models import RunSpec

# Heavy routes and how many requests one visitor may make to each per minute.
_RATE_LIMITS_PER_MINUTE = {
    # A date change submits every saved site at once, and each submit is cheap.
    "POST /api/runs": 30,
    "POST /api/terrain/rays": 20,
    "POST /api/terrain/insight": 12,
    "POST /api/terrain/context": 30,
    "POST /api/terrain/ice": 60,
    "POST /api/runs/lookup": 120,
    # Moving around the 3D view asks for many tiles at once; a script asking for random ones is not.
    "GET /api/terrain/tiles": 600,
}
# Routes whose address carries their arguments, counted together under one name.
_ROUTE_PREFIXES = ("/api/terrain/tiles/",)


@dataclass(frozen=True)
class PublicMode:
    """Limits for a public server. With `enabled` False nothing is limited."""

    enabled: bool = False
    # A bit more than one lunar day (29.5 days), so a full day and night can be compared.
    max_range: timedelta = timedelta(days=35)
    min_grid_spacing_m: float = 5.0
    # Points in the site's grid, about π(r/s)² for radius r and spacing s. The reference sites'
    # 500 m radius at 20 m has 1,963; the same site at 10 m would have four times as many.
    max_grid_points: int = 2500
    max_solar_disk_samples: int = 61
    # The smallest steps the website offers: a sample every 5 minutes and a snapshot every hour.
    min_integration_minutes: int = 5
    min_snapshot_minutes: int = 60
    # Visitors' runs waiting or running at once, across the server. The single worker handles them
    # one after another; runs already covered by stored results are not counted.
    max_unfinished_runs: int = 20

    @classmethod
    def from_environment(cls) -> "PublicMode":
        return cls(enabled=os.environ.get("LUNASCOUT_PUBLIC_MODE") == "1")

    def require_private(self) -> None:
        """Refuse a route that changes data shared by every visitor."""
        if self.enabled:
            raise HTTPException(403, "This is turned off on the public server.")

    def check_run(self, spec: RunSpec, unfinished_runs: int | None) -> None:
        """Refuse a run that is too large. `unfinished_runs` is None when the run already exists."""
        if not self.enabled:
            return

        if spec.site is None:
            raise HTTPException(422, "The public server needs the site's position with the request.")
        if spec.end_utc - spec.start_utc > self.max_range:
            raise HTTPException(422, f"The public server allows at most {self.max_range.days} days per run.")
        if spec.integration_minutes is not None and spec.integration_minutes < self.min_integration_minutes:
            raise HTTPException(422, f"The public server samples at most every {self.min_integration_minutes} minutes.")
        if spec.snapshot_minutes < self.min_snapshot_minutes:
            raise HTTPException(422, f"The public server saves at most one snapshot every {self.min_snapshot_minutes} minutes.")
        self.check_grid(spec.site.radius_m, spec.grid_spacing_m, spec.solar_disk_samples)

        # A run that already exists is only reused, which costs nothing, so it is never refused.
        if unfinished_runs is not None:
            self.check_queue(unfinished_runs)

    def check_queue(self, unfinished_runs: int) -> None:
        """Refuse to add a run to the work when visitors' runs already fill the queue."""
        if self.enabled and unfinished_runs >= self.max_unfinished_runs:
            raise HTTPException(429, "The server is busy with other simulations. Try again in a few minutes.")


    def check_grid(self, radius_m: float, grid_spacing_m: float, solar_disk_samples: int | None = None) -> None:
        """Refuse a site grid too fine for a public server: for a run, or for terrain detail."""
        if not self.enabled:
            return

        if grid_spacing_m < self.min_grid_spacing_m:
            raise HTTPException(422, f"The public server needs a grid spacing of at least {self.min_grid_spacing_m:g} m.")
        # Grid points: n ≈ π (r/s)²
        #   r (radius_m) - Site radius in metres; s (grid_spacing_m) - Grid spacing in metres.
        points = math.pi * (radius_m / grid_spacing_m) ** 2
        if points > self.max_grid_points:
            raise HTTPException(422, f"The public server allows at most {self.max_grid_points:,} grid points per site. Increase the grid spacing.")
        if solar_disk_samples is not None and solar_disk_samples > self.max_solar_disk_samples:
            raise HTTPException(422, f"The public server allows at most {self.max_solar_disk_samples} Sun disk samples.")


class RequestLimiter:
    """Counts a visitor's recent requests to each heavy route, in memory."""

    def __init__(self, limits: dict[str, int], window_s: float = 60.0) -> None:
        self._limits = limits
        self._window_s = window_s
        self._recent: dict[tuple[str, str], deque[float]] = defaultdict(deque)
        self._next_sweep = 0.0

    def allow(self, visitor: str, route: str, now: float | None = None) -> bool:
        """Whether `visitor` may make another request to `route`; counts it when allowed."""
        limit = self._limits.get(route)
        if limit is None:
            return True

        moment = time.monotonic() if now is None else now
        if moment >= self._next_sweep:
            self._forget_idle(moment)
        times = self._recent[(visitor, route)]
        while times and moment - times[0] > self._window_s:
            times.popleft()

        if len(times) >= limit:
            return False
        times.append(moment)
        return True

    def _forget_idle(self, moment: float) -> None:
        """Drop visitors with no request in the window, so memory follows current traffic only."""
        idle = [key for key, times in self._recent.items() if not times or moment - times[-1] > self._window_s]
        for key in idle:
            del self._recent[key]
        self._next_sweep = moment + self._window_s


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Answers 429 to a visitor who asks for a heavy route too often."""

    def __init__(self, app, limiter: RequestLimiter) -> None:
        super().__init__(app)
        self._limiter = limiter

    async def dispatch(self, request: Request, call_next):
        visitor = visitor_key(request.client.host if request.client else "unknown")
        route = route_key(request.method, request.url.path)

        if not self._limiter.allow(visitor, route):
            return JSONResponse({"detail": "Too many requests. Wait a minute and try again."}, status_code=429)
        return await call_next(request)


def route_key(method: str, path: str) -> str:
    """The name a request is counted under: its method and path, with one name per prefixed route."""
    prefix = next((prefix for prefix in _ROUTE_PREFIXES if path.startswith(prefix)), None)
    return f"{method} {prefix.rstrip('/') if prefix else path}"


def visitor_key(address: str) -> str:
    """Who a request counts against: its IPv4 address, or the /64 network of an IPv6 address.

    One home or server connection usually gets a whole /64 of IPv6 addresses, so counting single
    addresses would let one visitor use millions of them to get round the limits.
    """
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return address
    if isinstance(parsed, ipaddress.IPv4Address):
        return str(parsed)
    if parsed.ipv4_mapped is not None:
        return str(parsed.ipv4_mapped)
    return str(ipaddress.ip_network(f"{parsed}/64", strict=False))


def default_limiter() -> RequestLimiter:
    return RequestLimiter(_RATE_LIMITS_PER_MINUTE)
