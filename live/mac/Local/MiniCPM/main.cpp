#include "../Endpoint.hpp"
#include "Turns.hpp"
#include "WindowTarget.hpp"
#include <algorithm>
#include <iostream>


namespace cpm {
class Desktop {
    LivePeer &peer;
    WindowTarget &target;
    const char *config;
    const uint64_t epoch;
    const double began;
    string goal;
    Turns turns;
    int rejected = 0, repeated = 0, reminders = 0;
    std::optional<WindowTarget::Observation> prior;
    int observed = 0, focusChanges = 0, pointerChanges = 0;
    string previous;
    Frame before;
    uint16_t width = 0, height = 0;
    struct Pending { string id; double sent; uint32_t number; };
    std::optional<Pending> pending;
    bool cancelled() const { return stopping || peer.epoch.load() != epoch; }
    int elapsed() const { return int(nowMs() - began); }

    void observe() {
        auto now = target.observe();
        if (prior) {
            ++observed;
            if (now.frontmost != prior->frontmost) ++focusChanges;
            if (now.x != prior->x || now.y != prior->y) ++pointerChanges;
            if (now.activations != prior->activations || (now.targetInFront && !prior->targetInFront))
                throw runtime_error("Target became active during background input, stopped");
        }
        prior = now;
    }

    bool dispatch(Stream &socket, Proposal &p) {
        string reason = p.rejection;
        std::unique_lock lock(peer.mutex);
        if (cancelled()) return true;
        const Frame &live = peer.latest;
        if (p.action && reason.empty()) {
            auto &a = *p.action;
            if (pending || peer.issued != peer.acknowledged || p.basis.acted < peer.issued ||
                p.basis.captured < peer.inputDone + 40) reason = "新画面还没有包含前一操作的结果。";
            else if (!live.rgb || nowMs() - live.captured > 800 || changedScreen(p.basis, live))
                reason = "画面已经变化，请根据当前画面重新定位。";
            else if (a.name == "done" && !peer.lastInput)
                reason = "尚未发生任何键鼠操作，请先执行用户要求。";
            else if (a.ril == previous && repeated >= 3)
                throw runtime_error("Repeated GUI action");
            else if (a.ril == previous && (a.name == "type" || a.name == "key") && repeated >= 2)
                throw runtime_error("Repeated keyboard event");
            if (reason.empty()) {
                repeated = (a.ril == previous) ? repeated + 1 : 1;
                previous = a.ril;
                rejected = reminders = 0;
                peer.feedback.clear();
                if (!a.terminal()) peer.lastInput = peer.issued + 1;
                if (!a.terminal()) { observe(); before = live; }
                peer.transmit(p.basis, a.ril);
                std::cerr << "step=" << peer.issued << " event=" << a.name
                          << " frame=" << p.basis.number << " latest=" << live.number
                          << " age_ms=" << int(nowMs() - p.basis.captured) << " elapsed_ms=" << elapsed();
                if (a.name == "click" || a.name == "double" || a.name == "right" || a.name == "triple" ||
                    a.name == "move" || a.name == "drag" || a.name == "scroll" ||
                    (a.name == "key" && (a.ril.find(',') != string::npos || a.ril.size() > 9))) std::cerr << " event_detail=" << a.ril;
                std::cerr << '\n';
                if (a.terminal()) {
                    peer.running = false;
                    socket.send(result(p.id, "已结束本次任务。"));
                    return true;
                }
                pending.emplace(Pending{p.id, nowMs(), peer.issued});
                return false;
            }
        }
        lock.unlock();
        turns.refused(p.id);
        std::cerr << "refused=" << (p.action ? p.action->name : "unavailable") << " reason=" << reason
                  << " elapsed_ms=" << elapsed() << '\n';
        socket.send(result(p.id, "未执行。" + reason + "等看清下一帧后再继续。"));
        return false;
    }

    // A tool result acknowledges delivery only. An input frame must also
    // include this action ID before it can ground another proposal.
    void report(Stream &socket) {
        if (!pending) return;
        std::lock_guard lock(peer.mutex);
        if (cancelled()) return;
        if (!peer.feedback.empty()) throw runtime_error("Live rejected the event");
        if (nowMs() - pending->sent > 7000) throw runtime_error("Timed out waiting for Live receipt");
        if (peer.acknowledged != pending->number || peer.latest.acted < pending->number ||
            peer.latest.captured < peer.inputDone + 40) return;
        observe();
        bool changed = changedScreen(before, peer.latest);
        std::cerr << "post_input_visual_change=" << changed << " elapsed_ms=" << elapsed() << '\n';
        socket.send(result(pending->id, changed ? "已送达，画面变化。查看最新画面再决定下一步。" :
            "已送达，尚未观察到大幅变化。以实时画面为准，核实是否生效。"));
        before = {};
        pending.reset();
    }
public:
    // Construct under the Live mutex. No API connection while the panel
    // is idle. A stop or a typed clarification cancels this generation.
    Desktop(LivePeer &p, const char *path, WindowTarget &binding)
        : peer(p), target(binding), config(path), epoch(p.epoch.load()), began(p.started), goal(p.request) {}
    ~Desktop() {
        std::cerr << "comparisons=" << observed << " front_changes=" << focusChanges
                  << " pointer_changes=" << pointerChanges << '\n';
    }
    void run() {
        // A typed turn can arrive before ScreenCaptureKit's first frame.
        // Do not reserve a remote worker unless a fresh view exists.
        {
            std::unique_lock lock(peer.mutex);
            if (!peer.changed.wait_for(lock, 6s, [&] {
                   return cancelled() || (peer.latest.rgb && peer.latest.captured >= began);
                })) {
                std::cerr << "video_unavailable any=" << bool(peer.latest.rgb)
                          << " last_frame=" << peer.latest.number << " resyncs=" << peer.resyncs << '\n';
                throw runtime_error("No video from bound client");
            }
            if (cancelled()) return;
            const auto &rgb = *peer.latest.rgb;
            const auto range = std::minmax_element(rgb.begin(), rgb.end());
            if (rgb.empty() || *range.second - *range.first < 8)
                throw runtime_error("Window has only a uniform gray frame");
            std::cerr << "first_video_ms=" << elapsed() << " number=" << peer.latest.number
                      << " range=" << (*range.second - *range.first) << '\n';
        }
        auto socket = connect(config, controlSettings(), [&] { return cancelled(); }, 300s);
        if (cancelled()) return;
        observe();
        std::cerr << "connected_ms=" << elapsed() << " background=" << !prior->targetInFront << '\n';
        int video = 0;
        double next = nowMs(), lastCommit = next;
        bool goalSent = false;
        while (!cancelled()) {
            report(*socket);
            if (cancelled()) return;
            if (nowMs() - lastCommit > 15000) throw runtime_error("No committed video unit");
            if (nowMs() >= next) {
                observe();
                Frame current;
                {
                    std::lock_guard guard(peer.mutex);
                    current = peer.latest;
                }
                if (!current.rgb || nowMs() - current.captured > 800 || current.captured < began)
                    throw runtime_error("No recent Live video");
                if (!video) { width = current.width; height = current.height; }
                if (current.width != width || current.height != height)
                    throw runtime_error("Desktop dimensions changed");
                auto id = "frame_" + std::to_string(video);
                auto message = unit(id, current);
                turns.queue(id, current);
                if (cancelled()) return;
                if (!goalSent) {
                    socket->send(event("task", goal));
                    goalSent = true;
                }
                socket->send(std::move(message));
                if (video == 0 || (video % 10) == 0)
                    std::cerr << "uplink=" << video << " frame=" << current.number << " size="
                              << width << 'x' << height << " pending=" << bool(pending)
                              << " elapsed_ms=" << elapsed() << '\n';
                ++video;
                next = std::max(next + 1000, nowMs() + 900);
            }
            Object o;
            if (!socket->next(o, 15ms)) continue;
            if (cancelled()) return;
            bool hadTask = turns.hasTask();
            auto accepted = turns.accept(o);
            if (!hadTask && turns.hasTask()) std::cerr << "task_ack_ms=" << elapsed() << '\n';
            if (field(o,"type") != "response.unit.committed") continue;
            lastCommit = nowMs();
            if (!turns.hasTask() && turns.currentIndex() > 5) throw runtime_error("No user event receipt");
            for (auto &p : accepted) if (dispatch(*socket, p)) {
                if (!cancelled()) socket->close();
                return;
            }
            if (!accepted.empty() && !pending && ++rejected >= 6)
                throw runtime_error("Six consecutive video units with no valid action");
            if (turns.idle() >= 6 && !pending) {
                if (++reminders > 2) throw runtime_error("No committed function call");
                socket->send(event("idle_" + std::to_string(reminders),
                    "当前用户任务仍在进行中。根据最新画面继续操作。完成或遇阻请调用 finish_task。"));
                turns.reminded();
                std::cerr << "idle_check=" << reminders << " elapsed_ms=" << elapsed() << '\n';
            }
        }
    }
};

static void control(LivePeer &peer, const char *config, WindowTarget &target) {
    std::unique_lock guard(peer.mutex);
    while (!peer.closed && !stopping) {
        peer.changed.wait(guard, [&] { return peer.running || peer.closed || stopping; });
        if (peer.closed || stopping) break;
        const auto revision = peer.epoch.load();
        const auto resyncs = peer.resyncs;
        Desktop task(peer, config, target);
        peer.pending.clear();
        peer.log("{\"units\":[999,999]}");
        guard.unlock();
        try { task.run(); }
        catch (const std::exception &error) {
            std::cerr << "ModelBest session ended: " << error.what() << '\n';
        }
        guard.lock();
        if (peer.running && (revision == peer.epoch.load() || resyncs != peer.resyncs)) {
            peer.running = false;
            peer.log("{\"stuck\":true}");
        }
        if (!peer.running) peer.request.clear();
        std::cerr << "stream_closed elapsed_ms=" << int(nowMs() - peer.started) << '\n';
    }
}
} // namespace cpm

int main(int argc, char **argv) try {
    signal(SIGPIPE, SIG_IGN);
    if (argc == 3 && string(argv[1]) == "--check") return cpm::check(argv[2]);
    if (argc != 5 || string(argv[1]) != "--window")
        throw runtime_error("Usage: LiveCPM --check private-file | --window bundle-id Live.app private-file");
    signal(SIGINT, interrupt);
    signal(SIGTERM, interrupt);
    cpm::WindowTarget target(argv[2], argv[3]);
    Endpoint endpoint;
    target.launchClient();
    while (!stopping && target.alive()) {
        cpm::pumpMain();
        std::unique_ptr<Link, decltype(&ln_close)> link(ln_accept(endpoint.listener, 100), ln_close);
        if (!link) continue;
        LivePeer peer(link.get());
        std::cerr << "Live connected; no remote frames until the user submits a task\n";
        std::atomic<bool> ended{false};
        std::thread worker([&] { cpm::control(peer, argv[4], target); ended.store(true); });
        std::thread receiver([&] { peer.receive(stopping); });
        while (!ended.load()) {
            cpm::pumpMain();
            if (!target.alive()) stopping = 1;
        }
        receiver.join();
        worker.join();
        std::cerr << "Live disconnected\n";
    }
    return 0;
} catch (const std::exception &e) {
    std::cerr << "LiveCPM: " << e.what() << '\n';
    return 1;
}
