"""Shared fixtures for real-Docker integration tests.

If the Docker daemon is unavailable the tests are EXPLICITLY skipped with a
reason (never silently); the skip is recorded in docs/DEV_NOTES.md and the final
waiver list, and the suite is re-run once Docker Desktop is reachable.
"""
from __future__ import annotations

import docker
import pytest

DOCKER_SKIP_REASON = (
    "Docker daemon unavailable on this machine; real-Docker integration deferred "
    "until Docker Desktop is running (see docs/DEV_NOTES.md)"
)


def docker_available() -> bool:
    try:
        client = docker.from_env()
        client.ping()
        return True
    except Exception:
        return False


@pytest.fixture(scope="session")
def docker_client():
    if not docker_available():
        pytest.skip(DOCKER_SKIP_REASON)
    client = docker.from_env()
    from backend.config import settings

    image = settings.container_image
    try:
        client.images.get(image)
    except docker.errors.ImageNotFound:
        client.images.pull(image)
    return client
