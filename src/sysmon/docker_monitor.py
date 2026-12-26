"""Docker daemon monitoring over the Docker Engine HTTP API.

The socket is reached through a read-only ``docker-socket-proxy``
(CONTAINERS=1, POST=0) published on 127.0.0.1:2375 — sysmon never opens
/var/run/docker.sock directly. Everything is plain httpx calls; no Docker SDK.

Errors never propagate: an unreachable proxy or a malformed reply is
reported as ``available=false`` with an ``error`` message, so the rest of
the API keeps working.
"""
from __future__ import annotations

import os
import re
from datetime import datetime, timezone

import httpx

from .models import ContainerResponse, DockerOverviewResponse, PortResponse
from .utils import utcnow

DEFAULT_PROXY_URL = "http://127.0.0.1:2375"
_TIMEOUT = 5.0
_NANO_RE = re.compile(r"(\.\d{1,6})\d*")
_ZERO_TIME = "0001-01-01T00:00:00Z"


def _parse_docker_time(value: str | None) -> datetime | None:
    """Parse Docker's RFC3339 timestamps; trim sub-microsecond digits.

    Docker 29 may return ``null`` for StartedAt in ``/containers/json``;
    callers then fall back to the container's ``Created`` field.
    """
    if not value or value.startswith("0001-"):
        return None
    try:
        return datetime.fromisoformat(_NANO_RE.sub(r"\1", value).replace("Z", "+00:00"))
    except ValueError:
        return None


def proxy_url_from_env() -> str:
    """Endpoint of the docker-socket-proxy.

    DOCKER_HOST (e.g. ``tcp://127.0.0.1:2375``) wins over the default;
    ``unix://`` and ``fd://`` values are not supported — the whole point of
    the setup is going through the proxy over TCP.
    """
    host = os.environ.get("DOCKER_HOST", "").strip()
    if not host:
        return os.environ.get("SYSMON_DOCKER_PROXY_URL", DEFAULT_PROXY_URL)
    if host.startswith(("tcp://", "http://", "https://")):
        return host
    return DEFAULT_PROXY_URL


def _strip_slashes(name: str) -> str:
    return name.lstrip("/")


def _parse_ports(raw: list) -> list[PortResponse]:
    """Normalize ``HostConfig.PortBindings`` into the API response shape."""
    ports: list[PortResponse] = []
    for container_port, bindings in sorted(raw.items()):
        for binding in bindings or []:
            host_ip = binding.get("HostIp") or ""
            ports.append(
                PortResponse(
                    container_port=container_port,
                    host_ip=host_ip,
                    host_port=binding.get("HostPort") or "",
                )
            )
    return ports


def parse_containers(payload: list[dict]) -> list[ContainerResponse]:
    """Turn raw ``GET /containers/json`` entries into response models."""
    containers: list[ContainerResponse] = []
    for entry in payload:
        created = entry.get("Created") or 0
        status = entry.get("Status") or ""
        state = entry.get("State") or ""
        uptime: float | None = None
        if state == "running":
            # Prefer StartedAt; some daemon versions omit it, so fall back
            # to Created (for a running container, close enough).
            started_dt = _parse_docker_time(entry.get("StartedAt"))
            if started_dt is None and created:
                started_dt = datetime.fromtimestamp(created, tz=timezone.utc)
            if started_dt is not None:
                uptime = round((datetime.now(timezone.utc) - started_dt).total_seconds(), 1)
        names = entry.get("Names") or []
        name = _strip_slashes(names[0]) if names else ""
        image = entry.get("Image") or ""
        labels = entry.get("Labels") or {}
        ports = _parse_ports((entry.get("PortBindings") or {}))
        if not ports:
            # Fallback for containers whose ports are not in PortBindings.
            ports = [
                PortResponse(
                    container_port=p.get("PrivatePort"),
                    host_ip=p.get("IP") or "",
                    host_port=str(p.get("PublicPort", "")) if p.get("PublicPort") else "",
                    type=p.get("Type") or "",
                )
                for p in (entry.get("Ports") or [])
            ]
        containers.append(
            ContainerResponse(
                id=entry.get("Id") or "",
                short_id=(entry.get("Id") or "")[:12],
                name=name,
                image=image,
                status=status,
                state=state,
                created=created,
                uptime_seconds=uptime,
                restart_count=entry.get("RestartCount") or 0,
                ports=ports,
                labels={str(k): str(v) for k, v in labels.items()},
            )
        )
    return containers


class DockerCollector:
    """Reads the container list live from the docker-socket-proxy."""

    def __init__(self, base_url: str | None = None, client: httpx.Client | None = None):
        self.base_url = (base_url or proxy_url_from_env()).rstrip("/")
        self._client = client  # injectable for tests

    def containers(self) -> DockerOverviewResponse:
        try:
            with self._client or httpx.Client(base_url=self.base_url, timeout=_TIMEOUT) as client:
                resp = client.get("/containers/json", params={"all": 1})
                resp.raise_for_status()
                containers = parse_containers(resp.json())
        except Exception as e:
            return DockerOverviewResponse(
                timestamp=utcnow(),
                available=False,
                error=f"docker proxy at {self.base_url} unavailable: {e}",
            )
        return DockerOverviewResponse(
            timestamp=utcnow(),
            available=True,
            error=None,
            containers=containers,
            total=len(containers),
            running_count=sum(1 for c in containers if c.state == "running"),
        )