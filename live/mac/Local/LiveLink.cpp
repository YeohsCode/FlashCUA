#include "LiveLink.hpp"
#include <iomanip>
#include <sstream>
using namespace std::chrono_literals;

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
    int repeats = 0;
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
            repeats = 0;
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
        const auto current = epoch.load();
        used = f.number;
        const auto instruction = request, user = pending;
        std::ostringstream stamp;
        if (inputDone) stamp << "Taken " << std::fixed << std::setprecision(2)
                             << (f.captured - inputDone) / 1000 << " s after the last action. ";
        if (f.x != UINT16_MAX) stamp << "Pointer: "
            << (model.grid() ? f.x : f.x * (f.width - 1) / 999) << ","
            << (model.grid() ? f.y : f.y * (f.height - 1) / 999) << ".";
        if (!feedback.empty()) stamp << "\nRejected by client: " << feedback;
        const auto cancelled = [&] { return epoch.load() != current; };
        const double t = nowMs();
        guard.unlock();
        string ril;
        try {
            ril = model.decide(f, instruction, user, stamp.str(), cancelled);
        } catch (const std::exception &e) {
            std::cerr << "Inference stopped: " << e.what() << '\n';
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
        pending.clear();
        feedback.clear();
        const string name = ril.substr(2, ril.find('!') - 2);
        repeats = (previous == ril) ? repeats + 1 : 1;
        previous = ril;
        if (repeats > (name == "noop" ? 10 : 3)) {
            running = false;
            log("{\"stuck\":true}");
            std::cerr << "Stopped: repeated " << name << '\n';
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
                  << " since_input_ms=" << (inputDone ? int(f.captured - inputDone) : -1) << '\n';
        if (name == "done" || name == "fail" || name == "answer") running = false;
    }
    model.clear();
}
