#include "LiveLink.hpp"

// Re-evaluate a proposal if the desktop changed while a local model was
// generating it. Compare in memory only. Ignore small compression changes,
// caret blinking and pointers.
bool changedScreen(const Frame &a, const Frame &b) {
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

void LivePeer::receive(const volatile sig_atomic_t &stopping) {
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
