#!/bin/bash -p
# Fresh fixtures only. Never reads a DSN, real .env, or Docker context from the caller.
set -euo pipefail
umask 077
case "${1:-marked}" in
    marked) selection=(-m integration -rs);;
    full) selection=(tests/integration/ -v -rs);;
    *) printf 'Usage: bash -p ops/test_paper_postgres.sh [marked|full]\n' >&2; exit 2;;
esac
[[ $# -le 1 ]]
root=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
cd "$root"
[[ -x .venv/bin/python ]] || { printf 'First run uv sync --frozen --all-extras --all-groups\n' >&2; exit 2; }
scratch=$(mktemp -d /tmp/oracle-integration.XXXXXXXX)
pg= js=
mkdir -m 700 "$scratch/home"
isolated() {
    env -i PATH="$PATH" HOME="$scratch/home" LANG=C.UTF-8 TZ=UTC TMPDIR="$scratch" \
        UV_NO_ENV_FILE=1 PYTHON_DOTENV_DISABLED=1 UV_OFFLINE=1 \
        UV_CACHE_DIR="${UV_CACHE_DIR:-${HOME}/.cache/uv}" PYTHONHASHSEED=1 \
        HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
        POLARS_MAX_THREADS=4 "$@"
}
docker_local() { isolated docker --host unix:///var/run/docker.sock "$@"; }
cleanup() {
    local status=$?
    trap - EXIT
    if [[ -n $js ]]; then docker_local rm -fv "$js" >/dev/null || status=1; fi
    if [[ -n $pg ]]; then docker_local rm -fv "$pg" >/dev/null || status=1; fi
    rm -rf -- "$scratch"
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# No --network host, no bind mounts from the repo, no fixed host port.
run_id=$(isolated .venv/bin/python -c 'import secrets; print(secrets.token_hex(12))')
password="fixture-$run_id"
db="oracle_test_$run_id"
pg=$(docker_local run -d --pull=never --label oracle.test=lean-v2 \
    --tmpfs /var/lib/postgresql/data -p 127.0.0.1::5432 \
    -e POSTGRES_USER=bootstrap -e "POSTGRES_PASSWORD=$password" \
    -e POSTGRES_HOST_AUTH_METHOD=scram-sha-256 postgres:17-alpine)
js=$(docker_local run -d --pull=never --label oracle.test=lean-v2 \
    --tmpfs /data -p 127.0.0.1::4222 nats:2.11-alpine -js -sd /data --auth "$password")
for _ in {1..60}; do
    if docker_local exec "$pg" pg_isready -qh 127.0.0.1 -U bootstrap -d postgres; then break; fi
    sleep 1
done
docker_local exec "$pg" pg_isready -qh 127.0.0.1 -U bootstrap -d postgres
printf '%s\n' 'PG_READY_INSIDE_DISPOSABLE_CONTAINER'
pg_binding=$(docker_local port "$pg" 5432/tcp)
js_binding=$(docker_local port "$js" 4222/tcp)
[[ $pg_binding =~ ^127\.0\.0\.1:([0-9]+)$ ]]; pg_port=${BASH_REMATCH[1]}
[[ $js_binding =~ ^127\.0\.0\.1:([0-9]+)$ ]]; js_port=${BASH_REMATCH[1]}
(( pg_port > 1024 && pg_port != 5432 && js_port > 1024 && js_port != 4222 ))
dsn() { printf 'postgresql://%s:%s@127.0.0.1:%s/%s' "$1" "$password" "$pg_port" "$db"; }
docker_local exec -i "$pg" psql -XqU bootstrap -d postgres \
    -v "password=$password" -v "dbname=$db" < ops/test_database_roles.sql
docker_local exec "$pg" postgres --version
docker_local exec "$js" nats-server --version
migration_dsn=$(dsn oracle_migrator)
printf '%s\n' '$ uv run --frozen python -m scripts.migrate_postgres [disposable migration identity]'
isolated ORACLE_PAPER_POSTGRES_DSN="$migration_dsn" uv run --frozen python -m scripts.migrate_postgres
isolated ORACLE_PAPER_POSTGRES_DSN="$migration_dsn" uv run --frozen python -m scripts.migrate_postgres --check
docker_local exec -i "$pg" env "PGPASSWORD=$password" \
    psql -Xh 127.0.0.1 -U oracle_migrator -d "$db" < ops/test_database_grants.sql

printf '$ ORACLE_TEST_PAPER_DSN=<disposable> uv run --frozen pytest '; printf '%q ' "${selection[@]}"; printf '%s\n' '-o junit_family=xunit1 --junitxml <disposable>'
status=0
isolated ORACLE_TEST_RUN_ID="$run_id" ORACLE_TEST_PAPER_DSN="$(dsn oracle_paper_writer)" \
    ORACLE_TEST_MIGRATION_DSN="$migration_dsn" ORACLE_TEST_READER_DSN="$(dsn oracle_reader)" \
    ORACLE_TEST_INTEL_DSN="$(dsn oracle_intel_shadow_writer)" \
    ORACLE_TEST_NATS_URL="nats://$password@127.0.0.1:$js_port" \
    uv run --frozen pytest "${selection[@]}" -o junit_family=xunit1 --junitxml "$scratch/results.xml" || status=$?
if [[ -n ${ORACLE_TEST_JUNIT:-} && -f $scratch/results.xml ]]; then
    cp -- "$scratch/results.xml" "$ORACLE_TEST_JUNIT"
fi
isolated .venv/bin/python ops/check_integration_results.py "$scratch/results.xml"
exit "$status"
