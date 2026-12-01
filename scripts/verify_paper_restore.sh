#!/bin/bash -p
# -p ignores caller shell startup files; it does not elevate privileges.
set -euo pipefail
umask 077

fail() { printf '%s\n' "$*" >&2; exit 1; }

(( $# == 0 )) || fail "Usage: $0 (no arguments; disposable local cluster only)"
(( EUID != 0 )) || fail "Run the restore drill as a non-root user, without sudo."

repo_root=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
python="$repo_root/.venv/bin/python"
[[ -x "$python" ]] || fail "Set up the project's .venv before running the drill."

pg_prefix=
if command -v pg_config >/dev/null && bindir=$(pg_config --bindir) && [[ -x "$bindir/initdb" ]]; then
    pg_prefix="$bindir/"
fi
for tool in initdb pg_ctl psql pg_dump pg_restore; do
    command -v "${pg_prefix}${tool}" >/dev/null || fail "Missing PostgreSQL tool: $tool"
done

role=$(id -un)
port=55432 # A socket filename suffix only; no TCP listener is started.
source_db=paper_drill_source
restore_db=paper_drill_restored
scratch=$(mktemp -d /tmp/oracle-paper-restore.XXXXXXXX)
data_dir="$scratch/data"
socket_dir="$scratch/socket"
archive="$scratch/paper.dump"
server_log="$scratch/postgres.log"
stage=initialization

isolated() {
    env -i PATH="$PATH" HOME="$scratch/home" TMPDIR="$scratch" LC_ALL=C \
        PGPASSFILE="$scratch/pgpass" PGCONNECT_TIMEOUT=5 "$@"
}

pg() {
    local tool=$1
    shift
    isolated "${pg_prefix}${tool}" "$@"
}

pg_client() {
    local tool=$1
    shift
    pg "$tool" --host="$socket_dir" --port="$port" --username="$role" --no-password "$@"
}

paper_python() {
    local database=$1
    shift
    isolated PYTHONPATH="$repo_root" PYTHON_DOTENV_DISABLED=1 PGUSER="$role" \
        ORACLE_PAPER_POSTGRES_DSN="postgresql:///$database?host=$socket_dir&port=$port" \
        ORACLE_MODE=paper ORACLE_PAPER_API_KEY=synthetic-restore-drill \
        "$python" -B -s -P -u "$@"
}

cleanup() {
    local status=$?
    trap - EXIT
    trap '' HUP INT TERM
    if (( status != 0 )); then
        printf 'Restore drill failed during %s (exit %s).\n' "$stage" "$status" >&2
        if [[ "$stage" == startup && -s "$server_log" ]]; then
            tail -n 15 -- "$server_log" >&2 || true
        fi
    fi
    if [[ -f "$data_dir/postmaster.pid" ]]; then
        if ! pg pg_ctl -s -w -t 15 -D "$data_dir" -m fast stop &&
            [[ -f "$data_dir/postmaster.pid" ]] &&
            ! pg pg_ctl -s -w -t 15 -D "$data_dir" -m immediate stop; then
            printf 'Could not stop disposable PostgreSQL; left its files in %s.\n' "$scratch" >&2
            exit 1
        fi
    fi
    if ! rm -rf -- "$scratch"; then
        printf 'Could not remove disposable files in %s.\n' "$scratch" >&2
        exit 1
    fi
    if (( status == 0 )); then
        printf 'PASS: restored paper state and retry verified; disposable cluster and dump removed.\n'
    fi
    exit "$status"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

# Even relative configuration lookups run outside the checkout and the real HOME.
mkdir -m 700 -- "$socket_dir" "$scratch/home"
: > "$scratch/pgpass" # Empty; local peer authentication requires no password.
cd -- "$scratch"
printf 'Starting disposable PostgreSQL at %s (private Unix socket only).\n' "$scratch"
pg initdb -D "$data_dir" --username="$role" --auth-local=peer --auth-host=reject \
    --no-locale --encoding=UTF8 --no-instructions >/dev/null
stage=startup
pg pg_ctl -s -w -t 20 -D "$data_dir" -l "$server_log" \
    -o "-c listen_addresses='' -c unix_socket_directories=$socket_dir -c unix_socket_permissions=0700 -p $port" start

socket_file="$socket_dir/.s.PGSQL.$port"
[[ -S "$socket_file" && $(stat -c %a -- "$socket_dir") == 700 &&
    $(stat -c %a -- "$socket_file") == 700 ]] || fail "Private socket permission check failed."
server=$(pg_client psql -XqAt --set=ON_ERROR_STOP=1 --dbname=postgres \
    --command="SELECT current_setting('data_directory'), current_setting('listen_addresses') = '', inet_server_addr() IS NULL")
[[ "$server" == "$data_dir|t|t" ]] || fail "Server identity or socket-only check failed."

paper_order() {
    paper_python "$1" - "$2" <<'PY'
import asyncio
import json
import sys
from decimal import Decimal
from pathlib import Path

import asyncpg

from core.config.storage import PostgresDsn, find_dsn
from core.domain.broker import BrokerFill
from core.paper_execution_repository import (
    PaperAccountState,
    PaperExecutionRepository,
    create_paper_account,
)
from execution.application_service import ExecutionReceipt, PaperExecutionApplicationService
from execution.brokers.paper import PaperBroker
from execution.order_manager.types import OrderRequest

ACCOUNT = "00000000-0000-4000-8000-000000000001"
INITIAL_CASH = Decimal("100000")
QUANTITY = Decimal("2")
SYMBOL = "SPY"
EVIDENCE = Path("receipt.json")


def require(ok: bool, message: str) -> None:
    if not ok:
        raise RuntimeError(message)


def receipt_data(receipt: ExecutionReceipt) -> dict[str, object]:
    return {
        "order": receipt.order.model_dump(mode="json"),
        "fills": [fill.model_dump(mode="json") for fill in receipt.fills],
    }


async def verify_state(
    service: PaperExecutionApplicationService, fill: BrokerFill
) -> PaperAccountState:
    state = await service.paper_state()
    require(fill.quantity == QUANTITY, "Fill quantity mismatch")
    require(state.initial_cash == INITIAL_CASH, "Initial cash differs from seed")
    require(state.cash == INITIAL_CASH - fill.price * QUANTITY - fill.commission, "Cash mismatch")
    require(state.positions == {SYMBOL: QUANTITY}, "Position quantity mismatch")
    require(state.entry_prices == {SYMBOL: fill.price}, "Position entry price mismatch")
    return state


async def verify_counts(dsn: str) -> None:
    conn = await asyncpg.connect(dsn, timeout=5, command_timeout=5)
    try:
        counts = await conn.fetchrow("""SELECT
            (SELECT count(*) FROM accounts) AS accounts,
            (SELECT count(*) FROM orders) AS orders,
            (SELECT count(*) FROM fills) AS fills,
            (SELECT count(*) FROM positions) AS positions,
            (SELECT count(*) FROM paper_cash_entries) AS cash_entries,
            (SELECT count(*) FROM outbox) AS outbox""")
        require(
            counts is not None and tuple(counts) == (1, 1, 1, 1, 2, 1),
            f"Account/order/fill/position/cash journal/outbox counts differ: {counts}",
        )
    finally:
        await conn.close()


async def main(phase: str) -> None:
    dsn = find_dsn(PostgresDsn.PAPER_WRITER)
    if dsn is None:
        raise RuntimeError("Missing disposable PostgreSQL DSN")
    request = OrderRequest(
        request_id="paper-restore-drill-1",
        instrument_id=SYMBOL,
        side="buy",
        quantity=QUANTITY,
        source="cli",
    )
    if phase == "seed":
        await create_paper_account(dsn=dsn, account_id=ACCOUNT, initial_balance=INITIAL_CASH)
    repository = await PaperExecutionRepository.create(dsn=dsn, account_id=ACCOUNT)
    service = PaperExecutionApplicationService(PaperBroker(), repository=repository)
    try:
        await service.start()
        if phase == "seed":
            first = await service.submit(request, reference_prices={SYMBOL: Decimal("100")})
            require(
                first.order.status == "filled" and not first.replayed and len(first.fills) == 1,
                f"Synthetic order did not commit one new fill: {first.order.error}",
            )
            await verify_state(service, first.fills[0])
            await verify_counts(dsn)
            EVIDENCE.write_text(json.dumps(receipt_data(first)), encoding="utf-8")
            print("Seeded one synthetic paper order and fill.")
        elif phase == "verify":
            expected = json.loads(EVIDENCE.read_text(encoding="utf-8"))
            fill = BrokerFill.model_validate(expected["fills"][0])
            before = await verify_state(service, fill)
            await verify_counts(dsn)
            print(f"Recovered cash={before.cash}, position {SYMBOL}={QUANTITY} before retry.")
            retry = await service.submit(request, reference_prices={SYMBOL: Decimal("110")})
            require(
                retry.replayed and receipt_data(retry) == expected,
                "Same-key retry did not replay the original order and fill receipt",
            )
            require(await service.paper_state() == before, "Retry changed account state")
            await verify_counts(dsn)
            print(
                "Same-key retry replayed the original receipt: "
                "1 order, 1 fill, 2 cash entries, 1 outbox event."
            )
        else:
            raise ValueError(f"Unknown drill phase: {phase}")
    finally:
        await service.close()
        await repository.close()


asyncio.run(main(sys.argv[1]))
PY
}

stage=seed
pg_client psql -Xq --set=ON_ERROR_STOP=1 --dbname=postgres \
    --command="CREATE DATABASE $source_db TEMPLATE template0"
paper_python "$source_db" -m scripts.migrate_postgres
paper_order "$source_db" seed

stage=dump/restore
pg_client pg_dump -Fc --dbname="$source_db" --file="$archive"
pg_client psql -Xq --set=ON_ERROR_STOP=1 --dbname=postgres \
    --command="CREATE DATABASE $restore_db TEMPLATE template0"
pg_client pg_restore --exit-on-error --single-transaction --no-owner --no-privileges \
    --dbname="$restore_db" "$archive"
printf 'Restored custom-format dump into separate database %s.\n' "$restore_db"

stage=migration-check
paper_python "$restore_db" -m scripts.migrate_postgres --check
stage=recovery-and-retry
paper_order "$restore_db" verify
