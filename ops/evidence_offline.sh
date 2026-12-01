#!/bin/bash -p
# Internal helper: no host network or operator env; writable fixture state only.
set -euo pipefail
[[ $# -ge 2 ]]
scratch=$(realpath -- "$1"); shift
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
[[ $scratch == /tmp/* && -d $scratch && -O $scratch ]]
umask 077
mkdir -p "$scratch"/{home,tmp,cache,experiments,checkpoints,data/lake,data/ohlcv}
# Do not let an ignored account DB, a live lake or a user OHLCV cache become
# a test input. Preserve only versioned regular files under these mount roots.
git -C "$root" ls-files -z -- experiments checkpoints data/lake data/ohlcv |
while IFS= read -r -d '' path; do
    [[ -f $root/$path && ! -L $root/$path ]]
    [[ $(realpath -- "$root/$path") == "$root/$path" ]]
    install -D -m 600 -- "$root/$path" "$scratch/$path"
done
mounts=()
for repo in "$root" "$(realpath "$root/../oracle-intel")"; do
    for name in .env .env.local .env.test .env.test.local .env.production .env.production.local; do
        if [[ -f $repo/$name ]]; then mounts+=(--ro-bind /dev/null "$repo/$name"); fi
    done
done
for path in experiments checkpoints data/lake data/ohlcv; do
    target="$root/$path"
    [[ $(realpath -m -- "$target") == "$target" ]]
    mkdir -p -- "$target"
    mounts+=(--bind "$scratch/$path" "$target")
done
cd "$root"
exec bwrap --unshare-net --ro-bind / / --dev /dev --proc /proc --tmpfs /tmp \
    --bind "$scratch" "$scratch" "${mounts[@]}" -- \
    env -i HOME="$scratch/home" PATH="$PATH" TMPDIR="$scratch/tmp" UV_CACHE_DIR="$scratch/cache" \
    LANG=C.UTF-8 TZ=UTC UV_NO_ENV_FILE=1 PYTHON_DOTENV_DISABLED=1 UV_OFFLINE=1 \
    PYTHONHASHSEED=1 PYTHONDONTWRITEBYTECODE=1 HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 \
    OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 POLARS_MAX_THREADS=4 \
    PYTEST_ADDOPTS="-o cache_dir=$scratch/pytest-cache" "$@"
