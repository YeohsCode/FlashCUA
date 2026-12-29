# Live on Apple Silicon with a local visual model

This fork builds the FlashCUA panel on macOS 15.5 with the macOS 15.2 SDK
and Swift 6.0.3. Its upstream revision is
`ab2b1b1c75772b096aa3be47298cc58234c6056d`.

The older SDK uses a SwiftUI material for the panel and has no local
SpeechAnalyzer. The panel stays paused at launch. The user starts a task by
typing in **Control computer** and pressing Return. The local endpoint advertises
voice as unavailable. No screen or microphone permission is requested by
the endpoint. Only the Live client needs screen recording and accessibility.
On a shared desktop the client can switch the frontmost application. Pointer
restoration does not isolate keystrokes. Press Esc or use the stop button
to interrupt, then pause the panel to end capture.

## What is measured

The upstream Swift client still owns ScreenCaptureKit, frame encoding,
session timing, the RIL reader, the overlay and real keyboard and mouse
input. The Rust network library is linked statically. The model receives
pixels, pointer position, action timing, input errors and the user's task.
Its interface has no document API, application-specific commands, UI tree,
template, task file or action replay option.

LiveMetal is an optional C++ inference endpoint. It replaces the upstream
Python server loop and NVIDIA inference engine on this Mac. It reads
`live/prompt.txt`, the shared prompt constants and the NInfer RIL grammar
as text. The client sends the same continuous HEVC and tile stream over
Live's loopback transport. The endpoint decodes it in memory, chooses
the latest acknowledged frame for each decision and generates one complete
event through llama.cpp and the matching multimodal projector. It sends
the model's response back to the client over the Live wire protocol.

Differences from the published GPU setup include quantized GGUF weights,
Metal, a minimum of 1,024 visual tokens as recommended by libmtmd, a
32,768-token context, text history after the context fills, disabled
reasoning, full-event delivery and a repeat limit. There is no speculative
prefill or token-by-token typing. Qwen4 uses pixels, while the older Qwen
vision fallback uses normalized coordinates. Record the exact weights
with each result. Performance applies only to that configuration.

## Preserve the client's privacy permissions

Keep the signed `live/mac/Live.app` in place. For model, prompt or server
changes, build only LiveMetal. An ad hoc signature identifies a particular
build by its code hash. Rebuilding with the same app name and identifier
does not preserve that hash. On this fork the packaging step checks both
designated requirements before replacing any installed copy. If they
conflict it exits with an error and leaves the existing app untouched.
Use one explicit `LIVE_SIGN_IDENTITY` (the certificate fingerprint) across
future client builds when available. Migrating from ad hoc to a certificate
is a separate change which can require a new privacy grant.

## Build and start

Use the repository root for the following commands. The local build
uses the installed Homebrew headers and libraries for llama.cpp, libmtmd,
FFmpeg and json-c. The checked build used llama.cpp b1b770d90 and FFmpeg 8.0.1.

Build the client once on a fresh checkout.

```console
cargo build --release --locked --manifest-path live/net/Cargo.toml --target-dir live/net/target
swift build --package-path live/mac -c release
bash live/mac/bundle.sh
codesign --verify --strict live/mac/Live.app
```

For subsequent service changes, stop LiveMetal and build just the endpoint.

```console
clang++ -std=c++20 -mmacosx-version-min=15.2 -O3 -Wall -Wextra -isystem /opt/homebrew/include live/mac/Local/main.cpp live/mac/Local/LiveLink.cpp live/net/target/release/liblivenet.a -L/opt/homebrew/lib -Wl,-rpath,/opt/homebrew/lib -lmtmd -lllama -lggml -lavcodec -lavutil -lswscale -ljson-c -lz -framework Security -framework CoreFoundation -framework SystemConfiguration -o live/mac/.build/LiveMetal
```

Start the endpoint with the first GGUF shard and its matching visual
projector, then open `live/mac/Live.app` in Finder. The endpoint accepts
only the source root and model locations as arguments.

```console
live/mac/.build/LiveMetal live /path/to/model.gguf /path/to/mmproj.gguf
```

The listener binds to 127.0.0.1. It creates a per-run private
`~/live/endpoint.json` only if the path is unused, and removes its own
unaltered file on normal termination. Interrupt the endpoint with Ctrl-C
when finished. Stop the panel first. The log reports event names,
acknowledgments, frame numbers and timing. It omits user text, generated
text, credentials and images. A model's completion event is a claim.
Verify the result by reopening the actual file in the application.
