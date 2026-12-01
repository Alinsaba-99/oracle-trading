#!/bin/bash -p
# Diagnostic only: byte-for-byte reproducibility, not approval of replay or trading.
set -euo pipefail
[[ $# -le 1 ]] || { printf 'Usage: %s [fresh-output-directory]\n' "$0" >&2; exit 2; }
if [[ $# == 1 ]]; then
    out=$(realpath -m -- "$1")
    mkdir -- "$out"
else
    out=$(mktemp -d /tmp/oracle-replay.XXXXXXXX)
fi
printf 'Replay output: %s\n' "$out"
cd -- "$(dirname -- "$0")/.."
sha256sum --check ops/replay-inputs.sha256
for seed in 1 9999; do
    printf '$ PYTHONHASHSEED=%s uv run --frozen python scripts/run_replay_qualification.py [frozen inputs]\n' "$seed"
    UV_NO_ENV_FILE=1 PYTHON_DOTENV_DISABLED=1 PYTHONHASHSEED="$seed" ORACLE_MODE=replay \
        uv run --frozen python scripts/run_replay_qualification.py \
        --data-source legacy --data data/pinned/ES_1d_m31.parquet \
        --data-provenance data/pinned/ES_1d_m31.provenance.json \
        --config config/qualification/m31.yaml --macro-events data/macro/m31-events.json \
        --prop-profile-evidence data/prop_firm/topstep_tc_50k.json \
        --windows-per-regime 1 \
        --json-output "$out/raw-$seed.json" --markdown-output "$out/raw-$seed.md"
    uv run --frozen python ops/replay_fingerprint.py "$out/raw-$seed.json" "$out/replay-$seed.json"
done
(
    cd "$out"
    sha256sum replay-{1,9999}.json | tee outputs.sha256
    read -r a _ < <(sha256sum replay-1.json)
    read -r b _ < <(sha256sum replay-9999.json)
    [[ $a == "$b" ]]
    cmp -- replay-1.json replay-9999.json
)
