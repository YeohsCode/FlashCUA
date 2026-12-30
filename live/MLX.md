# Live with local Qwen4 vision on Apple Silicon

This fork adds `LIVE_ENGINE=mlx` to [Live](README.md). It runs a local MLX model in the existing Python server. The Mac client streams one application's window or the primary display over Rust QUIC on loopback. For a desktop comparison use `live/mlx.sh serve --desktop` with the client's `--desktop` flag in place of `--window <target>`. This changes foreground focus and can move the real pointer. See the [shared local client safeguards](MINICPM-O-5.5.md). Live's [session](session.py), [Qwen chat format](models/qwen.py), [system prompt](prompt.txt), [RIL parser](mac/Sources/Live/Ril.swift) and native event handling run the task. The model chooses each action from the instruction and video. This mode accepts typed input and leaves the microphone off. Navigation uses the pointer. The [pointer profile](backends/pointer.py) removes keyboard commands, held buttons and modifiers from the model's prompt and constrained action grammar. Live still delivers literal text to the selected field, including paragraph breaks as text input. It does not paste from the system clipboard.

## Build

The development machine uses an M4 Pro with 64 GiB of unified memory, macOS 15.5, 15.2 SDK, native arm64 CPython 3.12, Rust, Swift and uv. Use a native arm64 terminal. The Python environment includes PyTorch for processor and grammar dependencies. Model computation runs on MLX Metal.

Run these commands from the repository root.

```sh
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python --only-binary :all: -r tools/requirements-mlx.txt
cargo build --manifest-path live/net/Cargo.toml --target-dir live/net/target --locked --release
(cd live/mac && swift build -c release && bash bundle.sh --preview)
```

Use the [LM Studio MLX 4-bit vision conversion](https://huggingface.co/lmstudio-community/Qwen4-35B-A3B-MLX-4bit/tree/6a3a6ed7b4200b658fb10b690d869272e93cb598). Its seven weight shards occupy about 30 GiB. Reserve additional unified memory for the vision encoder, the working set, the KV cache and other apps. Keep the complete snapshot outside the repository. For an existing installation, set `MLX_MODEL` to the directory containing `config.json`, the processor and all shards. The following command downloads the pinned snapshot once.

```sh
export MLX_MODEL="$HOME/Models/Qwen4-35B-A3B-MLX-4bit"
.venv/bin/hf download lmstudio-community/Qwen4-35B-A3B-MLX-4bit \
  --revision 6a3a6ed7b4200b658fb10b690d869272e93cb598 --local-dir "$MLX_MODEL"
```

## Run

1. With `MLX_MODEL` set, run `live/mlx.sh serve`. The server requires local files, sets offline loading and binds both transports to 127.0.0.1. It prints the endpoint path after a private warm-up turn. You can change `LIVE_PORT` (default 9000) or `LIVE_RUN` (default `live/.run`). Each run gets a new session key. Keep the endpoint file private.
2. In another terminal, from the repository root, check access and start the window-bound client. Substitute the target's bundle identifier, or the PID of a running GUI app.

```sh
client="$PWD/live/mac/.build/LivePreview.app/Contents/MacOS/LivePreview"
"$client" access
"$client" app --window com.apple.TextEdit --size 1280x736 \
  --endpoint "$PWD/live/.run/endpoint.json" --engine 'Qwen4 · MLX'
```

3. Keep the target in the background with a non-minimized window. Use a fresh document without other work open in that app. Type the instruction in the Live panel. A new message interrupts generation. Use Stop to cancel and pause the panel to disconnect. Stop the server with Ctrl-C.

The preview is an ad hoc signed development bundle, separate from `Live.app`. The access check is read-only. Window mode requires pre-existing Screen Recording and Accessibility permissions and exits if either is unavailable. A rebuild can change the signature. macOS may require permission again.

## Window size and video size

Leave the application window at its usual size. The upstream [Mac capture](mac/Sources/Live/Eyes.swift) scales it to the video dimensions. The default frame is 1280×736. Live splits the image into 32×32 tiles, and Qwen4 combines each group of four 16×16 patches into one visual token. The [action mapper](mac/Sources/Live/Hands.swift) converts the model's coordinate range back into window points. The existing Qwen4 prompt mentions 1280×720 and uses coordinates up to (1279, 735).

You can omit `--size` to use the client's saved size or default. To use a different aligned stream, for example, set `LIVE_OPTIONS='{"sizes":[[1920,1088]]}'` on the server for warm-up and `--size 1920x1088` on the client. No GUI action depends on a particular slide layout or a fixed window size.

## Behavior and limits

- The client can launch an installed target without activation. It follows the front visible window within the selected process and can transition to a different document or dialog. Check the preview first. On a stream change the client invalidates earlier input and waits up to two seconds for a usable first frame per start attempt. It retries an interrupted stream. A minimized, hidden or ambiguous surface can still stall capture. When the target becomes the foreground app, the window client pauses. Some apps still raise themselves, ignore events addressed to the process, or use a separate process for menus or file pickers.
- Window mode sends native events to the selected process. It does not move the system pointer, paste through the user's clipboard, or switch to global input if delivery fails. The Swift window client rejects key chords, individual key commands, held modifiers and control characters other than paragraph breaks. Already delivered input, including the beginning of a typed string, remains visible after a correction.
- [MLX session adapter](backends/mlx.py) runs one model worker while Live receives frames and instructions. [Inference](backends/mlx_model.py) uses MLX-VLM's Qwen4 hybrid cache and XGrammar for the one-event answer. Reasoning runs before the constrained answer. The decoder reserves up to 128 tokens (at most a quarter of the limit) for the answer. If the output is still cut short, the session stops and the panel reports the token limit. A partially streamed text edit may be visible. Cache matching includes text tokens, image positions, dimensions and RGB digests. A changed prefix requires another prefill. Image embeddings use only the suffix, while rotary positions use all grids. Each client starts with an empty cache.
- Live decodes the video continuously. The worker uses the newest eligible frame, skips unchanged idle views and can prime a changed view at most twice per second. The upstream CUDA vision scheduling, speculative draft model and microphone path are outside this configuration. The adapter relies on the pinned MLX-VLM cache and position APIs.
- Default logs under `live/.run/mlx-*` contain numeric timings and failure flags. For a local coordinate trace, set `LIVE_OPTIONS='{"trace_pointer":true}'` before starting the server. It prints pointer commands and coordinates to the server terminal. Set `LIVE_TRACE_WINDOW=1` on the client for local button-down coordinates and the receiving surface size. The private endpoint contains a credential. Share neither. Do not enable `dump` on a private desktop. Live's full debug dumps can include screenshots, instructions and model output.

## Checks

```sh
.venv/bin/python -B -m unittest tests.test_mlx tests.test_mlx_transport
LIVE_LOOPBACK=1 cargo test --manifest-path live/net/Cargo.toml \
  --target-dir live/net/target --locked --release --test loopback
```

For a standalone Swift check using only Command Line Tools, see [WindowChecks](mac/Tests/WindowChecks/main.swift). With the server stopped and `MLX_MODEL` set, `.venv/bin/python -B -m unittest tests.test_mlx_metal` loads the local weights and checks two in-memory images, prefix reuse and interruption. It sends no desktop events. Evaluate actual task completion separately in the visible client. See the [observed results and limitations](MLX-RESULTS.md).
