#pragma once
#include "Frame.hpp"
#include <iostream>
#include <stdexcept>
#include <string>
using std::string;
using std::runtime_error;
#include <atomic>
#include <csignal>
#include <condition_variable>
#include <mutex>
#include <thread>
#include <mach/mach_time.h>
#include <json-c/json.h>
extern "C" {
#include "../Sources/CLiveNet/include/livenet.h"
struct Listener;
Listener *ln_listen(uint16_t);
Link *ln_accept(const Listener *, uint64_t);
}

inline double nowMs() {
    static const double scale = [] {
        mach_timebase_info_data_t time{};
        mach_timebase_info(&time);
        return double(time.numer) / time.denom / 1e6;
    }();
    return mach_absolute_time() * scale;
}

// No desktop APIs here. The upstream macOS client remains the sole owner
// of capture, RIL parsing, input delivery, the overlay and the stop key.
bool changedScreen(const Frame &, const Frame &);
struct LivePeer {
    Link *link;
    Decoder decoder;
    Frame latest;
    std::mutex mutex;
    std::condition_variable changed;
    std::atomic<uint64_t> epoch{0};
    bool closed = false, running = false;
    string request, pending, feedback;
    uint32_t issued = 0, acknowledged = 0, lastInput = 0;
    double inputDone = 0, started = 0;
    int resyncs = 0;
    explicit LivePeer(Link *l) : link(l) {}

    void log(const string &s) {
        ln_send(link, 133, reinterpret_cast<const uint8_t *>(s.data()), s.size());
    }
    // Wire format of one *complete* model-generated event. Fragmentary
    // output must never cause keystrokes if inference is interrupted.
    void transmit(const Frame &f, const string &ril) {
        const uint32_t n = ++issued;
        const uint16_t len = uint16_t(ril.size());
        Bytes message(12 + len);
        message[0] = message[9] = 1;
        memcpy(&message[1], &n, 4);
        memcpy(&message[5], &f.number, 4);
        memcpy(&message[10], &len, 2);
        memcpy(&message[12], ril.data(), len);
        ln_send(link, 193, message.data(), message.size());
    }
    void acceptRequest(string text) {
        if (text.empty()) return;
        ++epoch;
        if (running) {
            request += "\n" + text;
            pending += "\n" + text;
        } else {
            request = pending = text;
            started = nowMs();
            inputDone = 0;
            lastInput = 0;
            feedback.clear();
        }
        running = true;
        std::cerr << "Typed request from Live panel, " << text.size() << " bytes\n";
    }
    void control(const string &data) {
        std::unique_ptr<json_object, decltype(&json_object_put)> obj(json_tokener_parse(data.c_str()), json_object_put);
        if (!obj) return;
        auto get = [&](const char *k) { return json_object_object_get(obj.get(), k); };
        if (get("stop")) {
            ++epoch; running = false; pending.clear(); request.clear();
            std::cerr << "Stopped by user\n";
        }
        if (auto p = get("ping")) log("{\"pong\":" + std::to_string(json_object_get_double(p)) +
                                     ",\"at\":" + std::to_string(nowMs()) + "}");
        if (get("did") && get("done") && json_object_get_int64(get("did")) == issued) {
            const auto completed = json_object_get_double(get("done"));
            // A wait has a receipt too. The user interface did not receive
            // an input in that case, so keep the previous input's time.
            if (issued == lastInput) inputDone = completed;
            if (acknowledged != issued) {
                acknowledged = issued;
                std::cerr << "client_ack=" << issued << " elapsed_ms=" << int(completed - started) << '\n';
            }
        }
        if (auto e = get("error")) feedback = json_object_get_string(e);
    }
    void receive(const volatile sig_atomic_t &stopping);
};

class Inference;
struct LiveLink : LivePeer {
    Inference &model;
    LiveLink(Link *l, Inference &m) : LivePeer(l), model(m) {}
    void infer();
};
