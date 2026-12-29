# FlashCUA Live with MiniCPM-o 5.5

LiveCPM is an alternative inference service for the Mac panel. It requires
an API key for [ModelBest's realtime service](https://platform.modelbest.cn/console/docs/api/o5_5).
It does not load any local model. The upstream Mac application still owns
screen capture, mouse and keyboard, RIL parsing, its stop key and its overlay.

## Privacy and control

Use only with permission to send the selected window's live video and the
task to ModelBest. The target process can have several windows, including
private content. Standard API charges can apply. The launcher asks macOS
to start the target in the background if needed and opens Live with
`app --window PID -overlay NO`. Only Live delivers inputs to that process.
There is no whole-display fallback. A target app may activate itself,
ignore background events or present a different window. Watch the result
and press Esc to stop. The service samples activation and pointer changes
locally. These samples cannot prove that the desktop was undisturbed.
There is no microphone stream, screen recording, UI tree or clipboard input.

The panel connects to a loopback server. The remote connection starts only
after a typed request. Each request uses one full-duplex WebSocket. A
stop, disconnect or new instruction invalidates old tool proposals. A
clarification restarts the stream with the combined request. Input events
already sent to the client may have taken effect. Check the visible result.

## Build

Use the same Rust link as LiveMetal. This Mac has Boost 1.90, OpenSSL 4,
TurboJPEG, FFmpeg and json-c under /opt/homebrew. From the repo root, after
building the client once, compile the endpoint separately.

```console
mkdir -p live/mac/.build
clang++ -std=c++20 -mmacosx-version-min=15.2 -O2 -Wall -Wextra -Werror -Wconversion -Wshadow -Wpedantic -isystem /opt/homebrew/include  -c live/mac/Local/MiniCPM/Stream.cpp -o live/mac/.build/Stream.o
clang++ -std=c++20 -mmacosx-version-min=15.2 -O2 -Wall -Wextra -Werror -Wconversion -Wshadow -Wpedantic -isystem /opt/homebrew/include -fobjc-arc -c live/mac/Local/MiniCPM/WindowTarget.mm -o live/mac/.build/WindowTarget.o
clang++ -std=c++20 -mmacosx-version-min=15.2 -O2 -Wall -Wextra -Werror -Wconversion -Wshadow -Wpedantic -isystem /opt/homebrew/include live/mac/.build/Stream.o live/mac/Local/MiniCPM/Protocol.cpp live/mac/Local/MiniCPM/Check.cpp live/mac/Local/MiniCPM/Actions.cpp live/mac/Local/MiniCPM/Turns.cpp live/mac/Local/MiniCPM/main.cpp live/mac/.build/WindowTarget.o -framework AppKit live/mac/Local/LivePeer.cpp live/net/target/release/liblivenet.a -L/opt/homebrew/lib -lboost_json -lssl -lcrypto -lturbojpeg -lavcodec -lavutil -lswscale -ljson-c -lz -framework Security -framework CoreFoundation -framework SystemConfiguration -o live/mac/.build/LiveCPM
```

Run the local protocol and input validation tests without a client or
network connection.

```console
clang++ -std=c++20 -mmacosx-version-min=15.2 -O2 -Wall -Wextra -Werror -Wconversion -Wshadow -Wpedantic -isystem /opt/homebrew/include live/mac/.build/Stream.o live/mac/Local/MiniCPM/Protocol.cpp live/mac/Local/MiniCPM/Actions.cpp live/mac/Local/MiniCPM/Turns.cpp live/mac/Local/MiniCPM/Tests.cpp live/mac/Local/LivePeer.cpp live/net/target/release/liblivenet.a -L/opt/homebrew/lib -lboost_json -lssl -lcrypto -lturbojpeg -lavcodec -lavutil -lswscale -ljson-c -lz -framework Security -framework CoreFoundation -framework SystemConfiguration -o live/mac/.build/CPMChecks && live/mac/.build/CPMChecks
```

Provide a private, owner-only file with one literal `MODELBEST_API_KEY`
assignment. No quoting or shell evaluation. An existing per-connection
route may supply both `MODELBEST_INTERFACE` and `MODELBEST_IPV4`. The
service validates the hostname and TLS certificate of api.modelbest.cn
and never follows a redirect.

A diagnostic connects to the actual API using a synthetic solid color
and silence. It has no route to desktop capture or keyboard input.
It requires a correct function call, commit and result receipt.

```console
live/mac/.build/LiveCPM --check /path/to/private-file
```

Start one supervised task with an installed application's bundle ID.
Quit any older Live panel first. Type into **Control computer**.
Use a client built from this branch for the visible-window selection fix.
Previously signed copies stay untouched and can still select a hidden window.

```console
live/mac/.build/LiveCPM --window com.microsoft.Powerpoint live/mac/Live.app /path/to/private-file
```

Quit the panel and interrupt the endpoint after the test. Never start a
second endpoint or replace `~/live/endpoint.json` while one is already running.

## Interpretation

See [GUI test results](RESULTS.md) for limitations and observed timings.

The panel continuously sends its encoded video to the local endpoint.
The endpoint samples it on a one-second clock, independent of decisions.
It sends one JPEG and 16,000 zero-valued float32 samples per unit,
requests `mode=omni`, `fc_duplex=true`, up to four slices and no generated
audio. The service can omit the slice count and FC flag from the returned
configuration. Verify tool support by observing committed calls.

Each tool maps to a single native RIL event. A call can span several units.
A second action must wait for its predecessor's result and an updated
frame. Stale images, invalid arguments, overlapping calls and repeated
inputs are guarded. These checks cannot establish which text field has
focus or prove completion. No speech or uncommitted text can directly
actuate. There are no app-specific action sequences or document APIs.

Compare startup, task acknowledgement, first visible progress, completion
and final results separately. The 1 ms panel indicator measures the local
transport only. This is a custom backend for the FlashCUA fork and is not a
measurement of the upstream GPU server.
