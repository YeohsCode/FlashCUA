#!/usr/bin/env bash
set -euo pipefail
umask 077
root="$(cd "$(dirname "$0")/../.." && pwd)"
bin="$(cd "$(dirname "${OMNI_SERVER:?Use the pinned local OpenBMB build}")" && pwd)"
src="$(cd "$bin/../.." && pwd)"
out="$root/live/.run/o5-pointer"
mkdir -p "$out"
c++ -O3 -std=c++17 -I"$src/tools/omni" -I"$src/ggml/include" \
    "$root/tools/o5_grounding/vpm.cpp" -L"$bin" -lomni -Wl,-rpath,"$bin" \
    -o "$out/vpm"

c++ -O3 -std=c++17 -I"$src/include" -I"$src/ggml/include" \
    "$root/tools/o5_grounding/queries.cpp" -L"$bin" -lllama -Wl,-rpath,"$bin" \
    -o "$out/queries"
