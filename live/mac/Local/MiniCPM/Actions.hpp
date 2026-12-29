#pragma once
#include "Protocol.hpp"

namespace cpm {
struct Action {
    string name, ril;
    bool terminal() const { return name == "done" || name == "fail"; }
};
// No raw code or model-written RIL is ever accepted. Each function maps
// to one event in the unmodified FlashCUA Mac reader.
Action decode(const Object &call);
Object controlSettings();
}
