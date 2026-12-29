// Transport/validation tests. No app, credentials, listener or remote service.
#include "Turns.hpp"
#include "../LiveLink.hpp"
#include <cassert>

using namespace cpm;
template<class F> void mustRefuse(F f) {
    bool failed = false;
    try { f(); } catch (const std::exception &) { failed = true; }
    assert(failed);
}

static Frame frame(uint32_t index) {
    Frame f; f.number = index; f.width = 32; f.height = 32;
    f.rgb = std::make_shared<Bytes>(32 * 32 * 3, 128);
    return f;
}
static Object call(string name, Object args) { return {{"name", name}, {"arguments", std::move(args)}}; }
static Object start(int index, string uid, Array receipts = {}) {
    return {{"type","response.unit.started"}, {"input_id",uid},{"unit_index",index},
            {"standalone_events", Array{Object{{"event_id","task"}}}}, {"tool_events", receipts}};
}
static Object begin(int index, string id) {
    return {{"type","response.tool_call.begin"},{"unit_index",index},{"tool_call_id",id}};
}
static Object finish(int index, string id) {
    return {{"type","response.tool_call.done"},{"unit_index",index},{"tool_call_id",id},
            {"call",call("click",{{"position","22,64"}})}};
}
static Object commit(int index) { return {{"type","response.unit.committed"},{"unit_index", index}}; }

int main() {
    assert(decode(call("press_key",{{"key","Shift+Command+S"}})).ril == "«key!shift,cmd,s»");
    assert(decode(call("type_text",{{"text","甲\"»>«key!x"}})).ril == "«type!\"甲\\\"\\u00bb>\\u00abkey!x\"»");
    assert(decode(call("click",{{"position","100,400"}})).ril=="«click!100,400»");
    mustRefuse([]{ decode(call("press_key",{{"key","cmd+w"}})); });
    assert(decode(call("scroll",{{"wheel","-2,33,54"}})).ril=="«scroll!-2,33,54»");
    assert(decode(call("drag",{{"path","0,0,999,500"}})).ril=="«drag!0,0,999,500»");
    assert(decode(call("report_blocker",{{"reason","无法继续"}})).name == "fail");
    mustRefuse([]{ decode(call("type_text",{{"text","x\nsecond"}})); });
    mustRefuse([]{ decode(call("type_text",{{"text",""}})); });
    mustRefuse([]{ decode(call("click",{{"position","29.5,22"}})); });
    mustRefuse([]{ decode(call("click",{{"position","1000,22"}})); });
    mustRefuse([]{ decode(call("click",{{"position","99,22>key!q"}})); });
    mustRefuse([]{ decode(call("press_key",{{"key","cmd+backspace"}})); });
    mustRefuse([]{ decode(call("press_key",{{"key","a+b"}})); });
    mustRefuse([]{ decode(call("press_key",{{"key","cmd+w,cmd+q"}})); });
    mustRefuse([]{ decode(call("shell",{})); });
    mustRefuse([]{ decode(call("press_key",{{"key","cmd+tab"}})); });
    mustRefuse([]{ decode(call("press_key",{{"key","cmd+space"}})); });
    assert(decode(call("double_click",{{"position","(52, 96)"}})).ril=="«double!52,96»");
    mustRefuse([]{ decode(call("click",{{"position","19,26,25"}})); });
    const auto settings = controlSettings();
    auto &payload = settings.at("payload").as_object();
    assert(payload.at("generate_audio")==false && payload.at("fc_duplex")==true);
    auto &system = payload.at("system").as_object();
    assert(system.at("segments").as_array().at(0).as_object().at("kind")=="text");
    assert(system.at("tools").as_array().size()==10);
    auto media = unit("check",frame(1));
    auto &in = media.at("input").as_object();
    assert(in.at("audio_base64").as_string().size()==85336);
    assert(in.at("video_frames").as_array().size()==1);
    assert(in.at("video_frames").as_array()[0].as_string().starts_with("/9j/"));
    assert(!changedScreen(frame(1),frame(2)));
    auto changed = frame(1);
    changed.rgb = std::make_shared<Bytes>(32*32*3, 0);
    assert(changedScreen(frame(1),changed));

    Turns turns;
    turns.queue("a",frame(11));
    turns.queue("b",frame(12));
    assert(turns.accept(start(0,"a")).empty());
    assert(turns.accept({{"type","response.spoken.end"},{"full_text","«key!return»"}}).empty());
    assert(turns.accept(begin(0,"one")).empty());
    assert(turns.accept(commit(0)).empty());
    turns.accept(start(1,"b"));
    assert(turns.accept(finish(1,"one")).empty());
    turns.accept(begin(1,"two"));
    turns.accept(finish(1,"two"));
    auto ready = turns.accept(commit(1));
    assert(ready.size()==2 && ready[0].basis.number==11 && ready[0].action->ril=="«click!22,64»");
    assert(!ready[1].action && !ready[1].rejection.empty());
    turns.queue("c",frame(13));
    turns.accept(start(2,"c"));
    turns.accept(begin(2,"early"));
    turns.accept(finish(2,"early"));
    assert(!turns.accept(commit(2)).at(0).action);
    turns.queue("d",frame(14));
    Array ack;
    for (auto id : {"one","two","early"}) ack.emplace_back(Object{{"type","tool_result"},{"tool_call_id",id}});
    turns.accept(start(3,"d",ack));
    assert(!turns.waiting());
    mustRefuse([&]{ turns.accept(begin(3,"one")); });
    mustRefuse([&]{ turns.accept(finish(3,"unknown")); });
    mustRefuse([&]{ turns.accept(commit(5)); });
    mustRefuse([&]{ turns.accept({{"type","response.warning"},{"code","not_allowed"}}); });
    Turns invalid;
    invalid.queue("f1",frame(21));
    invalid.accept(start(0,"f1"));
    invalid.accept(begin(0,"malformed"));
    auto bad = finish(0,"malformed");
    bad["error"] = "invalid tool argument";
    invalid.accept(bad);
    assert(invalid.accept(commit(0)).empty() && !invalid.waiting());
    invalid.queue("f2",frame(22));
    invalid.accept(start(1,"f2"));
    invalid.accept(begin(1,"clean"));
    invalid.accept(finish(1,"clean"));
    assert(invalid.accept(commit(1)).at(0).action && invalid.waiting());
    invalid.refused("clean");
    assert(!invalid.waiting());
    Turns chain;
    chain.queue("a",frame(31));
    chain.accept(start(0,"a"));
    chain.accept(begin(0,"sent"));
    chain.accept(finish(0,"sent"));
    assert(chain.accept(commit(0)).at(0).action);
    chain.queue("b",frame(32));
    chain.accept(start(1,"b"));
    chain.accept(begin(1,"old"));
    chain.accept(commit(1));
    chain.queue("c",frame(33));
    chain.accept(start(2,"c",Array{Object{{"type","tool_result"},{"tool_call_id","sent"}}}));
    chain.accept(finish(2,"old"));
    chain.accept(begin(2,"fresh"));
    chain.accept(finish(2,"fresh"));
    auto got = chain.accept(commit(2));
    assert(got.size()==2 && !got[0].action && got[1].action && got[1].basis.number==33);
    std::cerr << "Passed action, image, commit, overlap, replay and receipt checks\n";
}
