# MiniCPM-o 5.5 GUI test

The goal was to create and save a new three-slide Chinese presentation
on the theoretical basis of AI world models, with a different real photo
on each slide and independently chosen layouts. Only Live received the
typed task. The model controlled PowerPoint through native GUI events.
No saved deck met the requirements. There is no completion time.

| Mode | Submissions | Seconds from submission to stop | Outcome |
| --- | ---: | --- | --- |
| Earlier shared desktop | 8 | 122.026, 120.949, 109.425, 13.929, 10.459, 6.984, 56.621, 35.267 | Capacity delays, invalid calls, focus changes and repeated inputs |
| Existing signed Live in window mode | 5 | 22.744, 6.004, 3.072, 0.969, 6.000 | Three missing video streams and two provider warnings |

The sum of the 13 intervals was 514.449 seconds, including capacity waits.
These were debugging attempts with changing code. In the 3.072 second
run the first local video arrived after 152 ms, the provider acknowledged
the task after 1.101 s and Live acknowledged a click after 1.376 s.
PowerPoint remained on its start screen. The provider returned
`response.warning not_allowed` in two runs. The cause is unconfirmed.

The old client could select a hidden window wider than the visible
document. The new selector is covered by offline tests only. It was
not installed over the authorized copy. The final attempt received no
video before timeout and could not exercise the corrected provider error
handling. Focus isolation and document-window transitions need live tests.
A separate solid-color API probe completed a tool round trip. It does
not count toward the presentation results.
