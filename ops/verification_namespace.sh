#!/bin/bash -p
# Called by audit.verification after unshare; not a user-facing generic runner.
set -euo pipefail
ip link set lo up
for repo in . ../oracle-intel; do
    for fn in .env .env.local .env.test .env.test.local .env.production .env.production.local; do
        if [[ -f "$repo/$fn" ]]; then mount -n --bind /dev/null "$repo/$fn"; fi
    done
done
if [[ $(basename "$1") == pytest ]]; then
    mkdir -p "$HOME/test-experiments/scripts"
    git ls-files 'experiments/scripts/*' -z | while IFS= read -r -d '' file; do
        cp -- "$file" "$HOME/test-experiments/scripts/"
    done
    mount -n --bind "$HOME/test-experiments" experiments
fi
exec "$@"
