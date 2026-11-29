"""Safeguard: the bot must listen on no public interface.

`docker-compose.yml` uses network_mode: host, so a bind on 0.0.0.0 makes the
port reachable on the VPS's public IP. That was the case until 2026-09-18 for
port 8081, which then only served the health check; it now carries the board,
its salaries and its profile.

This test reads the source because it is the only way to keep the property
without deploying: the same pattern already guards the deployment workflow in
tests/test_deploy_workflow.py.
"""
from pathlib import Path

SOURCE = Path("src/main.py").read_text(encoding="utf-8")


def test_nothing_binds_all_interfaces():
    assert '"0.0.0.0"' not in SOURCE
    assert "'0.0.0.0'" not in SOURCE


def test_the_loopback_socket_exists_for_the_healthcheck():
    """The Dockerfile's HEALTHCHECK queries http://localhost:8081/health."""
    assert '"127.0.0.1"' in SOURCE


def test_the_bridge_socket_is_configurable():
    """The Docker gateway address is not the same everywhere, and a hard-coded
    address would force redeploying the image to fix it."""
    assert "API_BRIDGE_HOST" in SOURCE
