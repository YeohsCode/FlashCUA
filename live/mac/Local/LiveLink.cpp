#include "LiveLink.hpp"
#include <iomanip>
#include <sstream>
using namespace std::chrono_literals;

// Re-evaluate a proposal if the desktop changed while a local model was
// generating it. Compare in memory only. Ignore small compression changes,
// caret blinking and pointers.
static bool changedScreen(const Frame &a, const Frame &b) {
    if (!a.rgb || !b.rgb || a.width != b.width || a.height != b.height) return true;
    if (a.rgb == b.rgb) return false;
    size_t differences = 0;
    for (size_t i = 0; i + 2 < a.rgb->size(); i += 12) {
        const auto p = a.rgb->data() + i, q = b.rgb->data() + i;
        if (abs(p[0] - q[0]) + abs(p[1] - q[1]) + abs(p[2] - q[2]) > 90)
            ++differences;
    }
    return differences * 12 * 50 > a.rgb->size();
}

void LiveLink::receive(const volatile sig_atomic_t &stopping) {
    Bytes buf(8 << 20);
    bool resync = false;
    while (!stopping) {
        LnInfo info{};
        int r = ln_recv(link, buf.data(), buf.size(), 50000, &info);
        if (r == -1) break;
        if (r != 1 || info.len > buf.size()) continue;
        if (info.kind == 1) {
            Frame f;
            if (!decoder.decode(buf.data(), info.len, f)) {
                decoder.reset();
                std::lock_guard guard(mutex);
                latest = {};
                if (!resync) {
                    ++resyncs;
                    ++epoch;
                    log("{\"resync\":true}");
                    std::cerr << "Frame lost, asking for keyframe\n";
                    resync = true;
                }
            } else {
                resync = false;
                std::lock_guard guard(mutex);
                latest = std::move(f);
            }
        } else if (info.kind == 131 && info.len > 8) {
            std::lock_guard guard(mutex);
            acceptRequest(string(reinterpret_cast<const char *>(buf.data() + 8), info.len - 8));
        } else if (info.kind == 132) {
            std::lock_guard guard(mutex);
            control(string(reinterpret_cast<const char *>(buf.data()), info.len));
        }
        changed.notify_one();
    }
    std::lock_guard guard(mutex);
    closed = true;
    ++epoch;
    changed.notify_one();
}

void LiveLink::infer() {
    uint32_t used = UINT32_MAX;
    string previous;
    int repeats = 0, rejected = 0;
    double began = -1, sent = 0;
    model.clear();
    std::unique_lock guard(mutex);
    while (!closed) {
        if (!running) {
            changed.wait(guard, [&] { return running || closed; });
            continue;
        }
        if (began != started) {
            began = started;
            guard.unlock();
            model.clear();
            guard.lock();
            repeats = rejected = 0;
            previous.clear();
            sent = started;
            continue;
        }
        // Use only fresh frames acknowledged by the real client. Do not
        // advance after a dropped reply or a stalled capture.
        if (!latest.rgb || latest.number == used || latest.acted < issued ||
            latest.captured < std::max(started, inputDone + 40)) {
            if (nowMs() - sent > 8000) {
                running = false;
                log("{\"stuck\":true}");
                std::cerr << "Stopped: no fresh frame after acknowledgment\n";
            } else changed.wait_for(guard, 100ms);
            continue;
        }
        Frame f = latest;
        if (previous.empty()) {
            // Non-identifying capture diagnostics. Don't log pixels or text.
            const auto extremes = std::minmax_element(f.rgb->begin(), f.rgb->end());
            std::cerr << "received " << f.width << "x" << f.height
                      << " rgb_range=" << int(*extremes.first) << "-" << int(*extremes.second) << '\n';
        }
        const auto current = epoch.load();
        used = f.number;
        const auto instruction = request, user = pending;
        std::ostringstream stamp;
        if (inputDone > 0) stamp << "Taken " << std::fixed << std::setprecision(2)
                             << (f.captured - inputDone) / 1000 << " s after the last action. ";
        else if (model.grid() && !lastInput) stamp << "No keyboard or mouse input has been sent for this task. ";
        if (f.x != UINT16_MAX) stamp << "Pointer: "
            << (model.grid() ? f.x : f.x * (f.width - 1) / 999) << ","
            << (model.grid() ? f.y : f.y * (f.height - 1) / 999) << ".";
        if (!feedback.empty()) stamp << "\nFeedback on the previous proposal: " << feedback;
        const auto cancelled = [&] { return epoch.load() != current; };
        const bool initial = !lastInput;
        const double t = nowMs();
        guard.unlock();
        string ril;
        try {
            ril = model.decide(f, instruction, user, stamp.str(), initial, cancelled);
        } catch (const std::exception &e) {
            std::cerr << "Inference stopped: " << e.what() << " elapsed_ms=" << int(nowMs() - began) << '\n';
            model.clear();
        }
        guard.lock();
        if (cancelled()) { sent = nowMs(); continue; }
        if (ril.empty() || ril.size() > UINT16_MAX || !latest.rgb || nowMs() - latest.captured > 1000) {
            running = false;
            log("{\"stuck\":true}");
            std::cerr << "Stopped: missing valid response or live video\n";
            continue;
        }
        const string name = ril.substr(2, ril.find('!') - 2);
        const bool inspect = !model.observing() && name != "fail" && name != "noop" && name != "clear"
            && name != "point" && name != "note" && name != "mark" && name != "arrow" && name != "move";
        if (inspect) {
            const auto checked = latest;
            string verdict = "STALE";
            guard.unlock();
            try {
                if (!changedScreen(f, checked)) verdict = model.inspect(checked, instruction, ril, cancelled);
                else model.clear(false);
            } catch (const std::exception &e) {
                std::cerr << "Visual check unavailable: " << e.what() << '\n';
                model.clear(false);
                verdict = "UNAVAILABLE";
            }
            guard.lock();
            if (cancelled()) { sent = nowMs(); continue; }
            if (changedScreen(checked, latest) || nowMs() - latest.captured > 1000) verdict = "STALE";
            std::cerr << "proposal=" << name << " visual_check=" << verdict << '\n';
            if (verdict != "ALLOW") {
                feedback = "The proposed " + name + " was NOT executed. Reason: " + verdict
                    + ". Check the current screen. Choose a safe alternative or report a blocker.";
                sent = nowMs();
                if (++rejected >= 3 || verdict == "UNSAFE" || verdict == "UNAVAILABLE") {
                    running = false;
                    log("{\"stuck\":true}");
                    std::cerr << "Stopped before input: " << verdict << " elapsed_ms=" << int(sent - started) << '\n';
                }
                continue;
            }
            rejected = 0;
        }
        pending.clear();
        feedback.clear();
        if (name == "done" && (!lastInput || inputDone <= 0 || acknowledged < lastInput)) {
            log("{\"stuck\":true}");
            running = false;
            std::cerr << "Stopped: completion without acknowledged input\n";
            continue;
        }
        if (name == "click" || name == "right" || name == "double" || name == "drag" || name == "scroll" || name == "move") {
            const auto arg = ril.substr(ril.find('!') + 1);
            std::cerr << "pointer=" << arg.substr(0, arg.find_first_not_of("0123456789,-")) << '\n';
        }
        if (name == "key" && (ril.starts_with("«key!cmd,") || ril.starts_with("«key!command,")) &&
            ril.size() <= 26 && ril.find('"') == string::npos) std::cerr << "shortcut=" << ril << '\n';
        repeats = (previous == ril) ? repeats + 1 : 1;
        previous = ril;
        if (repeats > (name == "noop" && lastInput ? 10 : 3)) {
            running = false;
            log("{\"stuck\":true}");
            std::cerr << "Stopped: repeated " << name << " elapsed_ms=" << int(nowMs() - started) << '\n';
            continue;
        }
        log(model.grid() ? "{\"units\":[999,999]}" :
            "{\"units\":[" + std::to_string(f.width - 1) + "," + std::to_string(f.height - 1) + "]}");
        // Match live/session.py: only real keyboard or mouse input resets
        // elapsed time. Off-screen annotations and waits are observations.
        if (name != "noop" && name != "point" && name != "mark" && name != "note" &&
            name != "arrow" && name != "clear" && name != "done" && name != "fail" && name != "answer")
            lastInput = issued + 1;
        transmit(f, ril);
        model.remember(ril);
        sent = nowMs();
        std::cerr << "frame=" << used << " latest=" << latest.number << " step=" << issued
                  << " event=" << name << " latency_ms=" << int(sent - t)
                  << " elapsed_ms=" << int(sent - started) << " resyncs=" << resyncs
                  << " since_input_ms=" << (inputDone > 0 ? int(f.captured - inputDone) : -1) << '\n';
        if (name == "done" || name == "fail" || name == "answer") running = false;
    }
    model.clear();
}
