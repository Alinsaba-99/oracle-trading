#!/bin/bash -p
# Exercise the canonical paper runtime without connecting to an existing DB.
set -euo pipefail
umask 077

if (( $# != 0 || EUID == 0 )); then
    printf 'Run without arguments as a non-root user.\n' >&2
    exit 2
fi
root=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
python="$root/.venv/bin/python"
if [[ ! -x "$python" ]]; then
    printf 'Set up the project .venv first (uv sync --frozen --all-extras --all-groups).\n' >&2
    exit 2
fi
prefix=
if command -v pg_config >/dev/null && bindir=$(pg_config --bindir) && [[ -x "$bindir/initdb" ]]; then
    prefix="$bindir/"
fi
for tool in initdb pg_ctl; do
    command -v "${prefix}${tool}" >/dev/null || { printf 'Missing PostgreSQL tool: %s\n' "$tool" >&2; exit 2; }
done

scratch=$(mktemp -d /tmp/oracle-paper-test.XXXXXXXX)
port=55434 # Unix socket suffix, not a TCP port.
isolated() {
    env -i PATH="$PATH" HOME="$scratch/home" TMPDIR="$scratch" LC_ALL=C \
        PGPASSFILE="$scratch/pgpass" PGCONNECT_TIMEOUT=5 "$@"
}
cleanup() {
    local status=$?
    trap - EXIT
    trap '' HUP INT TERM
    if [[ -f "$scratch/data/postmaster.pid" ]] &&
        ! isolated "${prefix}pg_ctl" -s -w -t 15 -D "$scratch/data" -m fast stop &&
        [[ -f "$scratch/data/postmaster.pid" ]] &&
        ! isolated "${prefix}pg_ctl" -s -w -t 15 -D "$scratch/data" -m immediate stop; then
        printf 'Could not stop disposable PostgreSQL; files left at %s.\n' "$scratch" >&2
        exit 1
    fi
    rm -rf -- "$scratch"
    exit "$status"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
mkdir -m 700 -- "$scratch/socket" "$scratch/home"
: > "$scratch/pgpass"
cd -- "$scratch"

# Trust ON THIS PRIVATE SOCKET ONLY so tests can switch to a SELECT-only role.
# The socket directory and socket are accessible only to the invoking local user.
isolated "${prefix}initdb" -D "$scratch/data" --auth-local=trust --auth-host=reject \
    --no-locale --encoding=UTF8 --no-instructions >/dev/null
isolated "${prefix}pg_ctl" -s -w -t 20 -D "$scratch/data" -l "$scratch/postgres.log" \
    -o "-h '' -k $scratch/socket -p $port -c unix_socket_permissions=0700" start
[[ -S "$scratch/socket/.s.PGSQL.$port" ]]

cd -- "$root"
isolated PYTHONPATH="$root" PYTHON_DOTENV_DISABLED=1 PGUSER="$(id -un)" \
    ORACLE_TEST_PAPER_DSN="postgresql:///postgres?host=$scratch/socket&port=$port" \
    "$python" -B -s -P -m pytest tests/integration/test_paper_execution_postgres.py -q --tb=short
