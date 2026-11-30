from __future__ import annotations

import os

import pytest

from tests.integration.disposable import (
    DisposableConfigurationError,
    PostgresTestEndpoints,
    nats_endpoint,
    postgres_endpoints,
)


@pytest.fixture(scope="session")
def disposable_postgres() -> PostgresTestEndpoints:
    try:
        return postgres_endpoints(dict(os.environ))
    except DisposableConfigurationError as exc:
        pytest.fail(f"{exc}; use bash -p ops/test_paper_postgres.sh", pytrace=False)


@pytest.fixture(scope="session")
def disposable_nats() -> str:
    try:
        return nats_endpoint(dict(os.environ))
    except DisposableConfigurationError as exc:
        pytest.fail(f"{exc}; use bash -p ops/test_paper_postgres.sh", pytrace=False)
