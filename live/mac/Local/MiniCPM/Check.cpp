// Real API check only. No local listener, desktop feed, or input transport.
#include "Protocol.hpp"
#include <iostream>
#include <random>

namespace cpm {
int check(const char *config) {
    constexpr auto schema = R"([{"type":"function","function":{"name":"identify_color","description":"报告当前画面中占面积最大的颜色","parameters":{"type":"object","properties":{"color":{"type":"string","enum":["red","green","blue"]}},"required":["color"]}}}])";
    auto before = std::chrono::steady_clock::now();
    auto connection = connect(config, init("你是实时视觉工具助手。用户指令通过外部事件到达。收到指令前只观察。收到指令后必须立即调用 identify_color 工具报告实时画面中面积最大的颜色。禁止口述。收到工具结果后安静等待。", json::parse(schema).as_array()), [] { return false; });
    Stream &stream = *connection;
    auto now = std::chrono::steady_clock::now();
    std::cerr << "connect_and_init_ms=" << std::chrono::duration_cast<std::chrono::milliseconds>(now - before).count() << '\n';
    const unsigned channel = std::random_device{}() % 3;
    Frame sample;
    sample.width = 1280; sample.height = 736;
    auto pixels = std::make_shared<Bytes>(size_t(sample.width) * sample.height * 3);
    for (size_t i = channel; i < pixels->size(); i += 3) (*pixels)[i] = 255;
    sample.rgb = std::move(pixels);
    int seq = 0, active = -1;
    bool goal = false, matched = false, replied = false;
    string begun, finished;
    const char *names[] = {"red","green","blue"};
    auto next = now;
    while (std::chrono::steady_clock::now() - now < 18s) {
        if (std::chrono::steady_clock::now() >= next) {
            if (seq == 1) stream.send(event("probe", "用户任务：现在就调用 identify_color 工具，选择当前画面颜色 red、green 或 blue。"));
            if (seq == 7 && begun.empty()) stream.send(event("retry", "请继续用户任务，必须调用 identify_color 工具。"));
            stream.send(unit("test_" + std::to_string(seq++), sample));
            next += 1s;
        }
        Object o;
        if (!stream.next(o, 25ms)) continue;
        auto type = field(o, "type");
        if (type == "response.non_spoken.end" || type == "response.spoken.end")
            std::cerr << "probe " << type << " reason=" << safeCode(o,"reason") << '\n';
        if (type == "response.tool_call.begin" || type == "response.tool_call.done")
            std::cerr << "probe " << type << " unit=" << number(o, "unit_index") << '\n';
        if (type == "response.unit.started") {
            active = number(o, "unit_index");
            if (auto events = o.if_contains("standalone_events"); events && events->is_array())
                for (auto &item : events->as_array()) goal |= field(item.as_object(), "event_id") == "probe";
            if (auto events = o.if_contains("tool_events"); events && events->is_array() && replied)
                for (auto &item : events->as_array()) {
                    auto &e = item.as_object();
                    if (field(e, "type") == "tool_result" && field(e, "tool_call_id") == finished) {
                        std::cerr << "probe committed=1 result_ack=1 correct=" << matched << " units=" << seq << '\n';
                        stream.close();
                        return matched ? 0 : 2;
                    }
                }
        } else if (type == "response.tool_call.begin" && goal && !replied && begun.empty()) {
            begun = field(o, "tool_call_id");
        } else if (type == "response.tool_call.done" && !begun.empty() && field(o, "tool_call_id") == begun) {
            if (const auto *err = o.if_contains("error"); err && !err->is_null() && *err != "" && *err != false)
                throw runtime_error("Provider reported a probe argument error");
            auto &call = o.at("call").as_object();
            if (field(call, "name") != "identify_color") throw runtime_error("Unexpected probe call");
            matched = field(argsOf(call), "color") == names[channel];
            finished = begun;
        } else if (type == "response.unit.committed" && active >= 0 && active == number(o, "unit_index")) {
            std::cerr << "probe unit=" << active << " goal=" << goal << " call=" << !finished.empty() << '\n';
            if (!finished.empty() && !replied) {
                stream.send(result(finished, "已记录此次判别，请静默。"));
                replied = true;
            }
        } else if (type == "error" || type == "session.error" || type == "session.closed" || type == "response.warning")
            throw runtime_error(safeCode(o,"type") + " " + safeCode(o,"code") + " " + safeCode(o,"reason"));
    }
    stream.close();
    throw runtime_error("No verified tool round trip in probe");
}
} // namespace cpm
