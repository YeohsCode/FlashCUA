#include "Protocol.hpp"
#include <turbojpeg.h>
#include <openssl/evp.h>
#include <iostream>
#include <thread>
#include <algorithm>

namespace cpm {
using Clock = std::chrono::steady_clock;
string field(const Object &o, const char *key) {
    auto p = o.if_contains(key);
    return p && p->is_string() ? string(p->as_string()) : "";
}
string safeCode(const Object &o, const char *key) {
    auto s = field(o, key);
    if (s.empty() || s.size() > 50 ||
        s.find_first_not_of("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-.") != string::npos)
        return "unknown";
    return s;
}
int number(const Object &o, const char *key, int fallback) {
    auto p = o.if_contains(key);
    if (!p || !p->is_number()) return fallback;
    boost::system::error_code error;
    int val = p->to_number<int>(error);
    return error ? fallback : val;
}
Object init(const string &prompt, Array tools) {
    Object system{{"segments", Array{Object{{"kind", "text"}, {"text", prompt}}}}, {"tools", std::move(tools)}};
    return {{"type", "session.init"}, {"payload", Object{{"fc_duplex", true}, {"generate_audio", false},
        {"max_slice_nums", 4}, {"system", std::move(system)}}}};
}
struct Busy {};
static void start(Stream &stream, const Object &settings, const std::function<bool()> &cancelled) {
    if (cancelled()) throw runtime_error("Cancelled before start");
    const auto began = Clock::now();
    stream.send(settings);
    while (!cancelled() && Clock::now() - began < 40s) {
        Object o;
        if (!stream.next(o, 40ms)) continue;
        string type = field(o, "type");
        if (type == "session.queue_done") continue;
        if (type == "error" || type == "session.error") {
            auto *detail = o.if_contains("error");
            const auto &err = detail && detail->is_object() ? detail->as_object() : o;
            auto code = safeCode(err, "code");
            if (code == "server_busy") throw Busy{};
            throw runtime_error("ModelBest error " + code);
        }
        if (type != "session.created" || field(o, "mode") != "full_duplex")
            throw runtime_error("Expected full-duplex session, received " + safeCode(o, "type") + " " + safeCode(o, "code"));
        auto &cfg = o.at("session_config").as_object();
        if (field(cfg, "input_mode") != "omni" || cfg.at("generate_audio") != false ||
            (cfg.contains("fc_duplex") && cfg.at("fc_duplex") != true) ||
            (cfg.contains("model") && field(cfg, "model") != "MiniCPM-o-5.5") ||
            (cfg.contains("unit_policy") && number(cfg.at("unit_policy").as_object(), "unit_sec", 1) != 1))
            throw runtime_error("Incompatible ModelBest session configuration");
        std::cerr << "model_family=" << safeCode(o,"model_family") << " config_fields=";
        for (const auto &item : cfg) std::cerr << item.key() << ",";
        std::cerr << '\n';
        std::cerr << "MiniCPM-o-5.5 full_duplex omni audio_output=off fc="
                  << (cfg.contains("fc_duplex") ? "confirmed" : "requested")
                  << " slices=" << number(cfg, "max_slice_nums") << " init_ms="
                  << std::chrono::duration_cast<std::chrono::milliseconds>(Clock::now() - began).count() << '\n';
        return;
    }
    throw runtime_error("Session setup cancelled or timed out");
}
// Retry only explicit capacity failures prior to any image or user data.
std::unique_ptr<Stream> connect(const char *config, const Object &settings, const std::function<bool()> &cancelled,
                                std::chrono::seconds maxWait) {
    auto until = Clock::now() + maxWait;
    int delay = 3;
    while (!cancelled()) {
        try {
            auto stream = std::make_unique<Stream>(config);
            start(*stream, settings, cancelled);
            return stream;
        } catch (const Busy &) {
            if (Clock::now() + std::chrono::seconds(delay) > until) throw runtime_error("ModelBest server_busy after bounded retries");
            std::cerr << "ModelBest server_busy retry_in_s=" << delay << '\n';
            for (int i = 0; i < delay * 10 && !cancelled(); ++i) std::this_thread::sleep_for(100ms);
            delay = std::min(15, delay * 2);
        }
    }
    throw runtime_error("Session cancelled");
}
static string base64(const uint8_t *p, size_t n) {
    if (n > 8 << 20) throw runtime_error("Image too large");
    string encoded(4 * ((n + 2) / 3) + 1, '\0');
    auto used = EVP_EncodeBlock(reinterpret_cast<unsigned char *>(encoded.data()), p, int(n));
    if (used < 0 || size_t(used) + 1 != encoded.size()) throw runtime_error("Encoding failed");
    encoded.resize(size_t(used));
    return encoded;
}
Object unit(const string &id, const Frame &frame) {
    if (!frame.rgb || !frame.width || !frame.height || frame.rgb->size() != size_t(frame.width) * frame.height * 3)
        throw runtime_error("Invalid live frame");
    std::unique_ptr<void, decltype(&tj3Destroy)> jpeg(tj3Init(TJINIT_COMPRESS), tj3Destroy);
    unsigned char *out = nullptr;
    size_t len = 0;
    if (!jpeg || tj3Set(jpeg.get(), TJPARAM_QUALITY, 85) || tj3Set(jpeg.get(), TJPARAM_SUBSAMP, TJSAMP_420))
        throw runtime_error("JPEG setup failed");
    auto error = tj3Compress8(jpeg.get(), frame.rgb->data(), frame.width, 0, frame.height, TJPF_RGB, &out, &len);
    std::unique_ptr<unsigned char, decltype(&tj3Free)> output(out, tj3Free);
    if (error || !out || !len) throw runtime_error("JPEG compression failed");
    static const auto silence = base64(Bytes(16000 * 4, 0).data(), 16000 * 4);
    return {{"type", "input.append"}, {"input", Object{{"input_id", id}, {"audio_base64", silence},
        {"video_frames", Array{base64(out, len)}}}}};
}
Object event(const string &id, const string &content) {
    return {{"type", "input.standalone_event"}, {"event_id", id}, {"content", content}};
}
Object result(const string &id, const string &content) {
    return {{"type", "input.tool_result"}, {"tool_call_id", id}, {"content", content}};
}
Object argsOf(const Object &call) {
    auto p = call.if_contains("arguments");
    if (p && p->is_object()) return p->as_object();
    if (p && p->is_string()) {
        boost::system::error_code err;
        auto args = json::parse(p->as_string(), err);
        if (!err && args.is_object()) return args.as_object();
    }
    throw runtime_error("Expected a function argument object");
}
} // namespace cpm
