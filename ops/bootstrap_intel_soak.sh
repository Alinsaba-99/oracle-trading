#!/bin/bash -p
# Disposable PostgreSQL for the oracle-intel soak.
#
# Rules this script exists to keep:
#   * never localhost:5432 -- that is the operator's cluster, not a fixture;
#   * never start a service -- schema and roles only, and only with --apply;
#   * never invent a secret -- the env templates are created empty, mode 0600.
set -euo pipefail
umask 077

PORT=5433
HOST=127.0.0.1
CONTAINER=oracle-intel-soak-pg
NATS_PORT=4222
QUESTDB_PORT=9000
REPO_ROOT=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)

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
if docker ps --format '{{.Ports}}' 2>/dev/null | grep -q "0.0.0.0:${NATS_PORT}"; then
    say "NATS      ${HOST}:${NATS_PORT}  up"
else
    say "NATS      ${HOST}:${NATS_PORT}  MISSING (docker run -d -p ${NATS_PORT}:${NATS_PORT} nats:2.11-alpine)"
fi
if docker ps --format '{{.Ports}}' 2>/dev/null | grep -q ":${QUESTDB_PORT}->"; then
    say "QuestDB   ${HOST}:${QUESTDB_PORT}  up"
else
    say "QuestDB   ${HOST}:${QUESTDB_PORT}  MISSING (start the existing questdb container)"
fi

# 3) A dedicated PostgreSQL, its own port and its own volume.
do_or_plan docker run --detach --name "$CONTAINER" \
    --publish "$HOST:$PORT:5432" \
    --env POSTGRES_PASSWORD=soak-only-not-a-secret \
    --env POSTGRES_DB=oracle \
    --volume "$CONTAINER-data:/var/lib/postgresql/data" \
    postgres:17-alpine

apply_sql() {
    local file=$1
    [[ -r $REPO_ROOT/$file ]] || {
        say "missing $file" >&2
        exit 1
    }
    if ((apply)); then
        say "+ psql < $file"
        docker exec --interactive "$CONTAINER" psql --username postgres --dbname oracle \
            --set ON_ERROR_STOP=1 <"$REPO_ROOT/$file"
    else
        plan "psql < $file"
    fi
}

say ""
say "-- schema, then migrations 002..004, nothing else --"
apply_sql db/schema.sql
apply_sql db/migrations/002_paper_execution_state.sql
apply_sql db/migrations/003_intel_shadow_state.sql
apply_sql db/migrations/004_promotion_rollback_state.sql

create_role() {
    local name=$1 password=$2
    local sql="CREATE ROLE ${name} LOGIN PASSWORD '${password}' NOSUPERUSER NOCREATEDB NOCREATEROLE;"
    if ((apply)); then
        say "+ psql: create role ${name}"
        docker exec "$CONTAINER" psql --username postgres --dbname oracle \
            --set ON_ERROR_STOP=1 --command "$sql" || say "role ${name} already present"
    else
        plan "psql: create role ${name} with its own password"
    fi
}

say ""
say "-- three roles, three separate reasons to exist --"
create_role oracle_paper_writer paper-writer-soak-only
create_role oracle_intel_shadow_writer shadow-writer-soak-only
create_role oracle_reader reader-soak-only

say ""
say "-- empty templates, mode 0600, no token invented here --"
for target in "$HOME/.config/oracle.intel-shadow.env" "$HOME/.config/oracle/intel-runner.env"; do
    if ((apply)); then
        install -d -m 0700 "$(dirname -- "$target")"
        [[ -e $target ]] || : >"$target"
        chmod 0600 "$target"
        say "template: $target $(stat -c '%a' "$target")"
    else
        plan "create 0600 template: $target"
    fi
done

say ""
say "services are NOT started: no systemctl, no runner, no NATS publish."
