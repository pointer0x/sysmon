"""Tests for the Docker monitoring section, with a mocked docker-socket-proxy."""
import httpx
import pytest
from fastapi.testclient import TestClient

from sysmon.api import create_app
from sysmon.collectors import Collector
from sysmon.docker_monitor import DockerCollector, parse_containers, proxy_url_from_env

from conftest import write_fake_proc

CONTAINERS_PAYLOAD = [
    {
        "Id": "a" * 64,
        "Names": ["/web"],
        "Image": "nginx:latest",
        "State": "running",
        "Status": "Up 2 hours",
        "Created": 1700000000,
        "StartedAt": "2000-01-01T00:00:00Z",
        "RestartCount": 2,
        "Labels": {"com.example": "yes"},
        "PortBindings": {"80/tcp": [{"HostIp": "0.0.0.0", "HostPort": "8080"}]},
        "Ports": [],
    },
    {
        "Id": "b" * 64,
        "Names": ["/worker"],
        "Image": "python:3.13-slim",
        "State": "exited",
        "Status": "Exited (0) 5 minutes ago",
        "Created": 1700000100,
        "StartedAt": "0001-01-01T00:00:00Z",
        "RestartCount": 0,
        "Labels": {},
        "PortBindings": {},
        "Ports": [
            {"Type": "tcp", "PrivatePort": 9000, "PublicPort": 9001, "IP": "127.0.0.1"}
        ],
    },
]


class FakeTransport(httpx.BaseTransport):
    """Serve a canned JSON body for /containers/json."""

    def __init__(self, payload, status_code: int = 200):
        self.payload = payload
        self.status_code = status_code

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/containers/json":
            assert request.url.params.get("all") == "1"
            return httpx.Response(self.status_code, json=self.payload)
        return httpx.Response(404, json={"message": "not found"})


@pytest.fixture
def proc_dir(tmp_path):
    write_fake_proc(tmp_path)
    return tmp_path


def make_client(payload=CONTAINERS_PAYLOAD, status_code: int = 200) -> DockerCollector:
    transport = FakeTransport(payload, status_code)
    http_client = httpx.Client(transport=transport, base_url="http://127.0.0.1:2375")
    return DockerCollector(base_url="http://127.0.0.1:2375", client=http_client)


@pytest.fixture
def offline_docker() -> DockerCollector:
    """A collector whose proxy refuses connections (default env points there too)."""

    class RefusedTransport(httpx.BaseTransport):
        def handle_request(self, request):
            raise httpx.ConnectError("connection refused")

    return DockerCollector(
        base_url="http://127.0.0.1:2375",
        client=httpx.Client(transport=RefusedTransport()),
    )


def test_parse_containers_running():
    containers = parse_containers([CONTAINERS_PAYLOAD[0]])
    c = containers[0]
    assert c.id == "a" * 64
    assert c.short_id == "a" * 12
    assert c.name == "web"
    assert c.image == "nginx:latest"
    assert c.state == "running"
    assert c.status == "Up 2 hours"
    assert c.restart_count == 2
    assert c.uptime_seconds is not None and c.uptime_seconds > 0


def test_uptime_falls_back_to_created_when_started_at_missing():
    """Docker 29 may return null StartedAt in /containers/json; use Created."""
    entry = dict(CONTAINERS_PAYLOAD[0])
    entry["StartedAt"] = None
    entry["Created"] = 1_000_000_000  # 2001-09-09 -> uptime is huge but valid
    c = parse_containers([entry])[0]
    assert c.uptime_seconds is not None and c.uptime_seconds > 0
    assert c.labels == {"com.example": "yes"}
    assert c.ports[0].container_port == "80/tcp"
    assert c.ports[0].host_port == "8080"


def test_parse_containers_exited_has_no_uptime():
    c = parse_containers([CONTAINERS_PAYLOAD[1]])[0]
    assert c.state == "exited"
    assert c.uptime_seconds is None
    # PortBindings is empty -> fallback to the Ports array
    assert c.ports[0].container_port == 9000
    assert c.ports[0].host_port == "9001"


def test_collector_success():
    result = make_client().containers()
    assert result.available is True
    assert result.error is None
    assert result.total == 2
    assert result.running_count == 1
    assert {c.name for c in result.containers} == {"web", "worker"}


def test_collector_proxy_error_is_not_fatal():
    """An HTTP error from the proxy -> available=false, no exception."""
    result = make_client(payload={"message": "container limit reached"}, status_code=500).containers()
    assert result.available is False
    assert "docker proxy" in result.error
    assert result.containers == []
    assert result.total == 0
    assert result.running_count == 0


def test_collector_connection_error_is_not_fatal(offline_docker):
    """A refused connection -> available=false, no exception."""
    result = offline_docker.containers()
    assert result.available is False
    assert "connection refused" in result.error


def test_proxy_url_from_env(monkeypatch):
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    assert proxy_url_from_env() == "http://127.0.0.1:2375"

    monkeypatch.setenv("DOCKER_HOST", "tcp://127.0.0.1:2375")
    assert proxy_url_from_env() == "tcp://127.0.0.1:2375"

    # unix sockets are intentionally not supported through this code path
    monkeypatch.setenv("DOCKER_HOST", "unix:///var/run/docker.sock")
    assert proxy_url_from_env() == "http://127.0.0.1:2375"


def test_api_docker_endpoint(proc_dir):
    app = create_app(proc_dir, docker_collector=make_client())
    client = TestClient(app)

    resp = client.get("/api/v1/docker")
    assert resp.status_code == 200
    body = resp.json()
    assert body["available"] is True
    assert body["total"] == 2
    assert body["running_count"] == 1
    assert body["containers"][0]["name"] in {"web", "worker"}

    root = client.get("/").json()
    assert "/api/v1/docker" in root["endpoints"]


def test_api_docker_endpoint_reports_proxy_down(proc_dir, offline_docker):
    """Even a dead proxy must not 503 the endpoint."""
    app = create_app(proc_dir, docker_collector=offline_docker)
    client = TestClient(app)
    resp = client.get("/api/v1/docker")
    assert resp.status_code == 200
    assert resp.json()["available"] is False


def test_overview_includes_docker(proc_dir):
    collector = Collector(proc_dir)
    collector.sample()
    app = create_app(proc_dir, collector=collector, docker_collector=make_client())
    client = TestClient(app)

    overview = client.get("/api/v1/overview").json()
    assert overview["docker"]["available"] is True
    assert overview["docker"]["total"] == 2
    assert overview["cpu"]["total"]["total"] == 10000