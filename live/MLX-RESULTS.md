# Apple Silicon validation

The development branch starts at FlashCUA `ab2b1b1`. This run uses an M4 Pro with 64 GiB, macOS 15.5 and the pinned Qwen4-35B-A3B MLX 4-bit vision snapshot in [MLX.md](MLX.md). Tests below measure different things. The in-memory checks do not exercise desktop input.

## Local engine

- The Python CPU and transport suite had 124 passes and 56 skips, including the opt-in Metal test. The macOS test fixture supplies a temporary directory to the simulated ninfer service because macOS lacks `/dev/shm`.
- Rust release loopback and six standalone Swift checks passed. XCTest was unavailable with Command Line Tools on this machine.
- Six aligned video sizes from 448×256 to 1920×1088, including portrait, matched the processor grid and placeholder count.
- With reasoning off, a first diagnostic located the green square but emitted `point` instead of the requested `click`. The test failed. With the upstream low reasoning setting and greedy sampling, the real Metal test then returned two clicks inside the targets. The screen changed between them. The table is from the final pointer-only build. It also tested the reasoning limit and rejected key commands, modified clicks and chained commands.

| Synthetic target center | Predicted click | Cached / prompt tokens | First token | End of action |
| --- | --- | --- | --- | --- |
| (280, 368) | (280, 366) | 1975 / 1990 | 0.361 s | 2.154 s |
| (1000, 368) | (1000, 366) | 2062 / 3019 | 2.735 s | 4.240 s |

The first row excludes a 9.15 s idle prefill. An interrupt during a new prefill returned after 1.76 s and added no turn to the history. These single-run figures do not establish typical latency or a speedup over upstream.

## Visible desktop trials

The local server took about 33 s to initialize and warm up in the first run. Each visible trial used the standard Live sampling settings, typed instructions and a 1280×736 window video stream. The editor chose its own window size (1600×900 points). The same short request asked for three illustrated slides on a Bering Strait bridge construction plan. A pass requires three populated, relevant slides and a visible illustration. A click receipt and a thumbnail count are insufficient. Times below are readings from the Live panel through manual Stop unless specified. They exclude preparation and reconnection.

- Before enabling pointer navigation, a separate 18.2 s request used a keyboard shortcut to open a new document. The subsequent 211.8 s trial produced two populated slides and a third with only a heading. A picture chooser was open with no image inserted. This run was interrupted when the input requirement changed. It does not qualify as a pointer-only run.
- For the pointer-only test, the operator dismissed the previous file picker and clicked Home before timing. No slide content, layout or sequence of actions was provided. The model tried Create four times, switched to New, then double-clicked the blank presentation. A new window was visible by 58.7 s. A status-bar click later opened a language sheet. Capture stopped with ScreenCaptureKit error -3815. At 222.2 s the slide was still empty. Of 25 turns, 15 used the pointer and 8 requested text. No key commands were issued. Seven text turns had client receipts without visible slide content.
- After Stop the operator dismissed the language sheet with Cancel. A fresh connection to that blank document also failed to enter visible text in 68.9 s (two text turns). This reproduced the symptom independently of the initial window transition.
- The next build preserved normal mouse event subtypes, checked input at the Mac delivery boundary and required a usable frame on window reconnection. Several variables changed. A successful edit cannot isolate any one change as the cause. Recovery from that exact language sheet remains unverified.
- From the existing blank document, the unchanged request produced a title by 30.7 s, three slide thumbnails by 56.5 s, and visible text on all three slides by 123.1 s. The model opened the picture menu and attempted seven clicks near the stock image row. The menu remained open. At 187.6 s the operator stopped the trial with no picture and no saved file. The server logged 28 turns, 20 pointer actions, 7 text actions, no keyboard commands and no rejected actions. The cover had an orphaned final character. The generated figures were not verified. This is a failed illustrated-slide task even though text entry worked.

## Separate follow-ups on the same draft

The next build paired button-down and button-up event numbers and included optional tracing of receiving window geometry. A separate request to add a relevant illustration without opening personal files took 136.4 s before Stop. All 15 pointer actions had client receipts. Four clicks targeted the third row of a 182×104 child window with local coordinates (97, 63), (52, 63), (102, 63), and (102, 63). The menu stayed open. This narrows the failure to background menu interaction. It does not establish whether the app accepted those events. No shortcut, GUI macro or content generation API was used.

A separate diagram request ended after 17.7 s with a plan and no visible edit. A follow-up ran for 146.3 s before Stop. It switched tabs and tried to open a shape palette but added no illustration. Capture reported two errors (1003), after which the presentation view was available again. On inspection the client was sending an app-local deactivation when changing capture surfaces. This can dismiss the very popover the next turn needs. The client now cancels stale input without deactivating the app during a capture change. Stop and disconnect still end local editing. The window panel uses a neutral message icon for replies because the end of a turn is not proof of a completed task.

In the next check a separate request specified the shape tool. The shape gallery stayed visible from 31.7 s through 53.1 s. At 64.7 s the run ended with no shape on the slide. Two clicks were sent. One stale action was rejected. No client Stop event appeared in the server log. The interval and the automatic stop path are consistent with exhaustion of the 1,500-token budget, but the earlier version did not log the reason. The latest build records the limit, displays an explanation and reserves up to 128 tokens within the existing budget for the answer.

The final build repeated the same shape request. In 197.4 s it produced 23 turns, including 22 pointer actions and zero key commands. The client rejected three actions as the target changed. The shape gallery opened and the model dragged a blue rectangle and lines onto the slide. The finished view showed lines crossing the text and no recognizable bridge illustration. The model ended its turn without reaching the token limit. The observed outcome still failed the illustration criterion. This draft has no verified saved file.

All follow-ups used separate prompts and timers. None of the intervals above is a successful end-to-end time. No screenshot, model weights, endpoint credential or per-user session data is included in the branch.
