from __future__ import annotations

import pytest

from tests.integration.disposable import (
    DisposableConfigurationError,
    nats_endpoint,
    postgres_endpoints,
)

_RUN = "a" * 24
_ENV = {
    "ORACLE_TEST_RUN_ID": _RUN,
    **{
        f"ORACLE_TEST_{kind}_DSN": f"postgresql://oracle_{role}:fixture-{_RUN}@127.0.0.1:54444/oracle_test_{_RUN}"
        for kind, role in [
            ("PAPER", "paper_writer"),
            ("MIGRATION", "migrator"),
            ("READER", "reader"),
            ("INTEL", "intel_shadow_writer"),
        ]
    },
}


@pytest.mark.parametrize(
    "tail",
    ["5432/oracle_test_", "54444/postgres#", "0/oracle_test_", "54444/postgres?host=elsewhere#"],
)
def test_unsafe_postgres_is_rejected_without_echoing_dsn(tail: str) -> None:
    key = "ORACLE_TEST_PAPER_DSN"
    value = _ENV[key].split("54444", 1)[0] + tail + _RUN
    with pytest.raises(DisposableConfigurationError) as error:
        postgres_endpoints({**_ENV, key: value})
    assert value not in str(error.value)


def test_required_configuration_has_no_ambient_fallback() -> None:
    assert _ENV["ORACLE_TEST_PAPER_DSN"] == postgres_endpoints(_ENV).paper_dsn
    assert _ENV["ORACLE_TEST_PAPER_DSN"] not in repr(postgres_endpoints(_ENV))
    with pytest.raises(DisposableConfigurationError, match="Missing disposable environment"):
        postgres_endpoints({"PGHOST": "localhost", "ORACLE_PAPER_POSTGRES_DSN": "user-storage"})
    with pytest.raises(DisposableConfigurationError):
        nats_endpoint({"ORACLE_TEST_RUN_ID": _RUN, "ORACLE_TEST_NATS_URL": "nats://127.0.0.1:4222"})
