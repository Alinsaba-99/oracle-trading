#!/bin/bash -p
# Disposable PostgreSQL for the oracle-intel soak.
#
# Rules this script exists to keep:
#   * never localhost:5432 -- that is the operator's cluster, not a fixture;
#   * never start a service -- schema and roles only, and only with --apply;
#   * generate only disposable fixture credentials; env templates stay empty, mode 0600.
set -euo pipefail
umask 077

PORT=5433
HOST=127.0.0.1
CONTAINER=oracle-intel-soak-pg
NATS_PORT=4222
QUESTDB_PORT=9000
REPO_ROOT=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
FIXTURE_LABEL=oracle.fixture=intel-soak
docker_local() { docker --host unix:///var/run/docker.sock "$@"; }

apply=0
case "${1:---dry-run}" in
    --dry-run) apply=0 ;;
    --apply) apply=1 ;;
    -h | --help)
        printf 'Usage: bash -p ops/bootstrap_intel_soak.sh [--dry-run|--apply]\n'
        printf '  --dry-run  print every planned action, touch nothing (default)\n'
        printf '  --apply    create the disposable container, schema and roles\n'
        exit 0
        ;;
    *)
        printf 'Unknown option: %s\n' "$1" >&2
        exit 2
        ;;
esac
if [[ $# -gt 1 ]]; then
    printf 'Usage: bash -p ops/bootstrap_intel_soak.sh [--dry-run|--apply]\n' >&2
    exit 2
fi

say() { printf '%s\n' "$*"; }
plan() { printf 'would: %s\n' "$*"; }
do_or_plan() {
    if ((apply)); then
        printf '+ %s\n' "$*"
        "$@"
    else
        plan "$*"
    fi
}

say "== oracle-intel soak bootstrap (dry-run=$((1 - apply))) =="

# 1) The one irreversible mistake would be reconnecting the operator's cluster.
if ss -ltn 2>/dev/null | awk '{print $4}' | grep -qE '(:|\.)5432$'; then
    say "note: a listener is on 5432. That is the operator's PostgreSQL."
    say "      This script never reads, writes or connects to it; the soak uses only ${HOST}:${PORT}."
fi

# 2) The brokers the soak publishes into must already be up.
if docker_local ps --format '{{.Ports}}' 2>/dev/null | grep -q ":${NATS_PORT}->"; then
    say "NATS      ${HOST}:${NATS_PORT}  up"
else
    say "NATS      ${HOST}:${NATS_PORT}  MISSING (docker run -d -p ${NATS_PORT}:${NATS_PORT} nats:2.11-alpine)"
fi
if docker_local ps --format '{{.Ports}}' 2>/dev/null | grep -q ":${QUESTDB_PORT}->"; then
    say "QuestDB   ${HOST}:${QUESTDB_PORT}  up"
else
    say "QuestDB   ${HOST}:${QUESTDB_PORT}  MISSING (start the existing questdb container)"
fi

# Reuse only the labelled, running disposable fixture with the expected binding.
if ((apply)) && docker_local container inspect "$CONTAINER" >/dev/null 2>&1; then
    label=$(docker_local inspect --format '{{index .Config.Labels "oracle.fixture"}}' "$CONTAINER")
    state=$(docker_local inspect --format '{{.State.Running}}' "$CONTAINER")
    if [[ $label != intel-soak || $state != true ||
        $(docker_local port "$CONTAINER" 5432/tcp) != "$HOST:$PORT" ]]; then
        say "unexpected fixture identity, state or binding for $CONTAINER" >&2
        exit 1
    fi
    fixture_credential=$(docker_local inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$CONTAINER" |
        sed -n 's/^POSTGRES_PASSWORD=//p')
    if [[ -z $fixture_credential ]]; then
        say "refusing to reuse $CONTAINER: missing fixture credential" >&2
        exit 1
    fi
    say "reusing $CONTAINER at $HOST:$PORT"
elif ((apply)); then
    fixture_credential=$(openssl rand -hex 12)
    say "creating $CONTAINER at $HOST:$PORT"
    POSTGRES_PASSWORD="${fixture_credential}" docker_local run --detach --pull=never --name "$CONTAINER" \
        --label "$FIXTURE_LABEL" --publish "$HOST:$PORT:5432" \
        --env POSTGRES_PASSWORD --env POSTGRES_DB=oracle \
        --volume "$CONTAINER-data:/var/lib/postgresql/data" postgres:17-alpine
else
    plan "docker_local run --detach --pull=never --name $CONTAINER --label $FIXTURE_LABEL --publish $HOST:$PORT:5432 --env POSTGRES_PASSWORD=<per-run-fixture-secret> --env POSTGRES_DB=oracle --volume $CONTAINER-data:/var/lib/postgresql/data postgres:17-alpine"
fi

if ((apply)); then
    for _ in {1..60}; do
        if docker_local exec "$CONTAINER" pg_isready -qh 127.0.0.1 -U postgres -d oracle; then
            break
        fi
        sleep 1
    done
    docker_local exec "$CONTAINER" pg_isready -qh 127.0.0.1 -U postgres -d oracle
fi

say ""
say "-- schema and checksum-verified migrations --"
migrate() {
    if ((apply)); then
        (
            cd "$REPO_ROOT"
            UV_NO_ENV_FILE=1 PYTHON_DOTENV_DISABLED=1 \
                ORACLE_PAPER_POSTGRES_DSN="postgresql://postgres:${fixture_credential}@${HOST}:${PORT}/oracle" \
                uv run --frozen python scripts/migrate_postgres.py "$@"
        )
    else
        plan "UV_NO_ENV_FILE=1 uv run --frozen python scripts/migrate_postgres.py${*:+ $*} (DSN ${HOST}:${PORT}/oracle)"
    fi
}
migrate
migrate --check

say ""
say "-- three fixture roles, public schema revoked, minimum grants --"
create_role() {
    local name=$1 password=$2
    if ((apply)); then
        docker_local exec "$CONTAINER" psql -XU postgres -d oracle -v ON_ERROR_STOP=1 \
            -c "DO \$role\$ BEGIN
                    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '${name}') THEN
                        CREATE ROLE ${name} LOGIN PASSWORD '${password}' NOSUPERUSER NOCREATEDB NOCREATEROLE;
                    END IF;
                END \$role\$;"
    else
        plan "psql: ensure role ${name} with its own password"
    fi
}
create_role oracle_paper_writer paper-writer-soak-only
create_role oracle_intel_shadow_writer shadow-writer-soak-only
create_role oracle_reader reader-soak-only

do_or_plan docker_local exec "$CONTAINER" psql -XU postgres -d oracle -v ON_ERROR_STOP=1 \
    -c 'REVOKE ALL ON SCHEMA public FROM PUBLIC'
if ((apply)); then
    docker_local exec -i "$CONTAINER" psql -XU postgres -d oracle -v ON_ERROR_STOP=1 \
        --single-transaction <"$REPO_ROOT/ops/test_database_grants.sql"
else
    plan "psql < ops/test_database_grants.sql"
fi

say ""
say "-- empty templates, mode 0600, no token invented here --"
for target in "$HOME/.config/oracle/intel-shadow.env" "$HOME/.config/oracle/intel-runner.env"; do
    if ((apply)); then
        install -d -m 0700 "$(dirname -- "$target")"
        if [[ -e $target || -L $target ]]; then
            say "preserving existing template: $target"
        else
            (set -o noclobber; : >"$target")
            say "template: $target (0600)"
        fi
    else
        plan "create 0600 template: $target"
    fi
done

say ""
say "services are NOT started: no systemctl, no runner, no NATS publish."
