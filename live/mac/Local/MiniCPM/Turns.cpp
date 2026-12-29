#include "Turns.hpp"
#include <iostream>
#include <algorithm>
namespace cpm {
// Report only shape and protocol diagnostics, never screen text, arguments,
// identifiers, raw tool output, or the model's intermediate prose.
static bool failedCall(const Object &o) {
    auto e = o.if_contains("error");
    if (!e || e->is_null() || *e == false || *e == "" || *e == 0 ||
        (e->is_object() && e->as_object().empty()) || (e->is_array() && e->as_array().empty()))
        return false;
    // The service supplies the tool_result for parse errors. Never echo
    // the arguments or send a second result for the same identifier.
    std::cerr << "provider_parse_error=" << json::to_string(e->kind()) << '\n';
    return true;
}
void Turns::queue(const string &id, Frame frame) {
    if (queued.size() >= 5 || !frame.rgb || !queued.emplace(id,std::move(frame)).second)
        throw runtime_error("Invalid video unit or ModelBest not consuming video");
}
std::vector<Proposal> Turns::accept(const Object &o) {
    auto type = field(o,"type");
    if (type == "error" || type == "session.error" || type == "session.closed" || type == "response.warning") {
        auto *err = o.if_contains("error");
        // Classify protocol diagnostics locally without logging the model
        // reply, the user's text, or uploaded data. Unknown warnings stop.
        const auto msg = field(o, "message");
        if (type == "response.warning") {
            std::cerr << "warning unit=" << index << " bytes=" << msg.size();
            for (auto word : {"tool", "content", "moderation", "audit", "input", "output",
                              "generated", "speech", "text", "audio", "image", "video",
                              "not allowed", "rejected", "sensitive", "model", "invalid", "limit",
                              "safety", "policy", "frequency", "rate", "token", "duplicate",
                              "error", "protocol", "request", "session", "stream", "undo",
                              "违规", "审核", "内容", "风险", "安全", "工具", "敏感", "截断", "频率"})
                if (msg.find(word) != string::npos) std::cerr << " " << word;
            std::cerr << '\n';
        }
        throw runtime_error(safeCode(o, "type") + " " +
            safeCode(err && err->is_object() ? err->as_object() : o, "code") + " " + safeCode(o, "reason"));
    }
    if (type == "response.unit.started") {
        auto it = queued.find(field(o,"input_id"));
        if (current || index + 1 != number(o,"unit_index") || it == queued.end())
            throw runtime_error("Unmatched video unit");
        current = it->second;
        queued.erase(it);
        ++index;
        if (auto p = o.if_contains("standalone_events"); p && p->is_array())
            for (auto &e : p->as_array()) if (field(e.as_object(),"event_id") == "task") {
                tasked = true; lastActive = index;
            }
        if (auto p = o.if_contains("tool_events"); p && p->is_array())
            for (auto &e : p->as_array()) if (field(e.as_object(),"type") == "tool_result") {
                pendingResults.erase(field(e.as_object(),"tool_call_id"));
                lastActive = index;
            }
        return {};
    }
    if (type != "response.tool_call.begin" && type != "response.tool_call.done" &&
        type != "response.unit.committed") return {}; // speech/deltas cannot actuate
    if (!current || number(o,"unit_index") != index) throw runtime_error("Uncommitted or out-of-order event");
    if (type == "response.unit.committed") {
        current.reset();
        auto proposals = std::move(staged);
        staged.clear();
        // Refusals never changed the desktop. They cannot create a chain of
        // further refusals while the API acknowledges negative results.
        for (auto &p : proposals) if (p.action) pendingResults.insert(p.id);
        return proposals;
    }
    auto id = field(o,"tool_call_id");
    if (id.empty() || id.size() > 256) throw runtime_error("Invalid tool id");
    lastActive = index;
    bool selected = std::any_of(staged.begin(), staged.end(), [](const Proposal &p) { return p.action.has_value(); });
    if (type == "response.tool_call.begin") {
        if (!seen.insert(id).second || open.size() >= 8) throw runtime_error("Duplicate or excessive calls");
        // An ungrounded call started while an old action was in flight
        // may finish in this unit. It must not reserve a newer image.
        bool inFlight = std::any_of(open.begin(), open.end(), [](const auto &item) { return bool(item.second.rgb); });
        bool valid = tasked && !selected && !inFlight && pendingResults.empty();
        open.emplace(id, valid ? *current : Frame{});
        return {};
    }
    auto it = open.find(id);
    if (it == open.end()) throw runtime_error("Unknown completed call");
    Proposal p{id, it->second, {}, ""};
    open.erase(it);
    if (failedCall(o)) return {};
    auto payload = o.if_contains("call");
    if (payload && payload->is_object()) {
        auto &body = payload->as_object();
        auto name = field(body, "name");
        static const std::set<string> known{"click","double_click","right_click","move","press_key","type_text","scroll","drag","finish_task","report_blocker"};
        auto a = body.if_contains("arguments");
        std::cerr << "tool=" << (known.contains(name) ? name : "unknown")
                  << " unit=" << index << " args=" << (a ? json::to_string(a->kind()) : "missing")
                  << " eligible=" << bool(p.basis.rgb) << '\n';
    }
    if (!p.basis.rgb || selected) p.rejection = "尚未看到上次操作反馈或同屏多次调用，每次只执行一个动作。";
    else if (auto call = o.if_contains("call"); !call || !call->is_object()) p.rejection = "工具格式错误。";
    else {
        try { p.action = decode(call->as_object()); }
        catch (const std::runtime_error &e) { p.rejection = e.what(); }
    }
    staged.push_back(std::move(p));
    return {};
}
} // namespace cpm
