"""FastAPI application exposing /proc-based metrics over HTTP.

Environment variables:
    SYSMON_PROC_ROOT  path to the /proc to read (default: /proc)
    HOST              bind host for the console script (default: 0.0.0.0)
    PORT              bind port for the console script (default: 8000)
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException

from .version import __version__
from .collectors import Collector
from .docker_monitor import DockerCollector
from .models import (
    CpuResponse,
    DiskStatResponse,
    DockerOverviewResponse,
    MemoryResponse,
    NetInterfaceResponse,
    OverviewResponse,
    RootResponse,
    SystemResponse,
)

logger = logging.getLogger(__name__)

ENDPOINTS = [
    "/api/v1/overview",
    "/api/v1/cpu",
    "/api/v1/memory",
    "/api/v1/disks",
    "/api/v1/network",
    "/api/v1/system",
    "/api/v1/docker",
]


def create_app(
    proc_root: str | Path | None = None,
    collector: Collector | None = None,
    docker_collector: DockerCollector | None = None,
) -> FastAPI:
    root = Path(proc_root or os.environ.get("SYSMON_PROC_ROOT", "/proc"))
    collector = collector or Collector(root)
    docker_collector = docker_collector or DockerCollector()

    async def sample_loop() -> None:
        while True:
            await asyncio.sleep(1.0)
            try:
                collector.sample()
            except Exception:
                # An unreadable /proc must not stop the loop; keep the
                # last good snapshot and retry on the next tick.
                logger.exception("CPU/network sample failed")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # First measurement synchronously, so the app serves a snapshot from
        # the very first request. Failures here are not fatal: the loop below
        # keeps retrying.
        try:
            collector.sample()
        except Exception:
            logger.exception("initial CPU/network sample failed")
        task = asyncio.create_task(sample_loop())
        try:
            yield
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    app = FastAPI(
        title="sysmon",
        description=(
            "System resource monitor built purely on /proc parsing. "
            "CPU percentages and network rates are computed from the delta "
            "between the two most recent 1-second samples; the first "
            "measurement reports cumulative values only."
        ),
        version=__version__,
        lifespan=lifespan,
    )

    def fail(e: Exception) -> HTTPException:
        return HTTPException(status_code=503, detail=str(e))

    @app.get("/", response_model=RootResponse, tags=["meta"])
    def root_route() -> RootResponse:
        return RootResponse(
            service="sysmon",
            version=__version__,
            proc_root=str(root),
            docs="/docs",
            endpoints=ENDPOINTS,
        )

    @app.get("/health", tags=["meta"])
    def health() -> dict:
        try:
            # A real readiness probe: the whole app depends on /proc being readable.
            (root / "stat").read_text(encoding="utf-8")
        except OSError as e:
            raise HTTPException(status_code=503, detail=f"cannot read /proc at {root}: {e}")
        return {"status": "ok"}

    @app.get("/api/v1/cpu", response_model=CpuResponse, tags=["cpu"])
    def cpu() -> CpuResponse:
        try:
            return collector.cpu()
        except (OSError, RuntimeError, ValueError) as e:
            raise fail(e)

    @app.get("/api/v1/memory", response_model=MemoryResponse, tags=["memory"])
    def memory() -> MemoryResponse:
        try:
            return collector.memory()
        except (OSError, RuntimeError, ValueError) as e:
            raise fail(e)

    @app.get("/api/v1/disks", response_model=list[DiskStatResponse], tags=["disks"])
    def disks() -> list[DiskStatResponse]:
        try:
            return collector.disks()
        except (OSError, RuntimeError, ValueError) as e:
            raise fail(e)

    @app.get("/api/v1/network", response_model=list[NetInterfaceResponse], tags=["network"])
    def network() -> list[NetInterfaceResponse]:
        try:
            return collector.network()
        except (OSError, RuntimeError, ValueError) as e:
            raise fail(e)

    @app.get("/api/v1/system", response_model=SystemResponse, tags=["system"])
    def system() -> SystemResponse:
        try:
            return collector.system()
        except (OSError, RuntimeError, ValueError) as e:
            raise fail(e)

    @app.get("/api/v1/docker", response_model=DockerOverviewResponse, tags=["docker"])
    def docker() -> DockerOverviewResponse:
        # Never 503: an unreachable docker-socket-proxy surfaces as
        # available=false inside the payload instead of breaking the API.
        return docker_collector.containers()

    @app.get("/api/v1/overview", response_model=OverviewResponse, tags=["overview"])
    def overview() -> OverviewResponse:
        try:
            return collector.overview(docker=docker_collector.containers())
        except (OSError, RuntimeError, ValueError) as e:
            raise fail(e)

    return app


app = create_app()
