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

## Choose the inference service

[LiveCPM](MiniCPM/README.md) connects this same client to the MiniCPM-o
5.5 realtime API. Run one service at a time. LiveMetal uses local weights.
LiveCPM transmits the bound application window to ModelBest during a task. Both
services leave the signed client alone. The rest of this page describes
LiveMetal.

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
event through llama.cpp and the matching multimodal projector. The panel
is the only place to submit a request. There are no command-line tasks.

Differences from the published GPU setup include quantized GGUF weights,
Metal, a minimum of 1,024 visual tokens as recommended by libmtmd, a
32,768-token context, full-event delivery and a repeat limit. There is no
speculative prefill or token-by-token typing. Qwen4 uses the upstream
low-effort format and pixel coordinates. The stock Qwen3.6 fallback uses
normalized coordinates, a shorter description of the same RIL commands
and an action label before the event with thinking off. Only the event
is sent to the client. Record the exact weights with each result.
Performance applies only to that configuration.

## Screen checks

Set `LIVE_OBSERVE_ONLY=1` on LiveMetal to limit the model to the answer and
failure events. This is useful for checking screen recognition from the
panel, independently of the ability to operate an application.

In control mode, the first event cannot claim success. For desktop inputs
and completion claims, the same local model checks a fresh screen again
with the task and recent event history in a cleared context. The check
may approve or reject a proposal. It cannot generate actions. A change
affecting over two percent of sampled pixels invalidates the proposal.
The next decision uses the current screen and recent text history. The
session stops on three successive rejections, an unsafe verdict or an
unavailable check. A wait receipt does not reset the time since input.

These checks can miss small focus changes and misclassify an application.
They add inference time. They have no access to a window identity or an
application's internal state. Keep the shared display free of concurrent
editing and stop the run if the active window is unexpected. A green mark
on the panel is not independent proof of completion.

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
clang++ -std=c++20 -mmacosx-version-min=15.2 -O3 -Wall -Wextra -isystem /opt/homebrew/include live/mac/Local/main.cpp live/mac/Local/LiveLink.cpp live/mac/Local/LivePeer.cpp live/net/target/release/liblivenet.a -L/opt/homebrew/lib -Wl,-rpath,/opt/homebrew/lib -lmtmd -lllama -lggml -lavcodec -lavutil -lswscale -ljson-c -lz -framework Security -framework CoreFoundation -framework SystemConfiguration -o live/mac/.build/LiveMetal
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
pointer coordinates, Command shortcuts, review verdicts, acknowledgments,
frame numbers and timing. It omits the request, typed content, model
prose, credentials and images. Verify results in the actual application.
