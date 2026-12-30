#!/usr/bin/env bash
# Build an isolated copy. Never modify an existing upstream checkout.
set -euo pipefail
umask 077
here="$(cd "$(dirname "$0")" && pwd)"
pin="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["engine"])' "$here/omni/manifest.json")"
tree=af4a83f2760f708ad82bba9009f115fc9cdd6a0f
mkdir -p "$here/.run"
work="$(mktemp -d "$here/.run/omni-build-XXXXXXXX")"
src="$work/src"
mkdir "$src"
if [[ -n "${OMNI_SOURCE:-}" ]]; then
    # A local Git tree is useful for building completely offline.
    repo="$OMNI_SOURCE"
else
    repo="$work/upstream.git"
    git init --bare -q "$repo"
    git -C "$repo" fetch --depth 1 https://github.com/OpenBMB/llama.cpp-omni.git "$pin"
    test "$(git -C "$repo" rev-parse 'FETCH_HEAD^{tree}')" = "$tree"
fi
git -C "$repo" archive "$tree" | tar -xf - -C "$src"
(
    cd "$src"
    patch -s -p1 < "$here/omni/live-memory.patch"
    patch -s -p1 < "$here/omni/live-pointer.patch"
    patch -s -p1 < "$here/omni/live-query.patch"
    cmake -S . -B build -DCMAKE_BUILD_TYPE=Release \
        -DGGML_METAL=ON -DGGML_METAL_EMBED_LIBRARY=ON \
        -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF \
        -DLLAMA_BUILD_UI=OFF -DLLAMA_CURL=OFF
    cmake --build build --target llama-omni-server -j 6
)
printf 'export OMNI_SERVER=%q\n' "$src/build/bin/llama-omni-server"
