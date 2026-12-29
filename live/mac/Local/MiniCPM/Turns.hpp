#pragma once
#include "Actions.hpp"
#include <map>
#include <optional>
#include <set>

namespace cpm {
struct Proposal {
    string id;
    Frame basis;
    std::optional<Action> action;
    string rejection;
};

// Follow a tool call across video units. The frame used *when the call
// began* must still be current. One commit cannot authorize two inputs.
class Turns {
    std::map<string,Frame> queued, open;
    std::set<string> seen, pendingResults;
    std::vector<Proposal> staged;
    std::optional<Frame> current;
    int index = -1, lastActive = -1;
    bool tasked = false;
public:
    void queue(const string &id, Frame frame);
    std::vector<Proposal> accept(const Object &message);
    int currentIndex() const { return index; }
    bool hasTask() const { return tasked; }
    bool waiting() const { return !open.empty() || !pendingResults.empty() || !staged.empty(); }
    int idle() const { return !current && tasked && !waiting() ? index - lastActive : 0; }
    void refused(const string &id) { pendingResults.erase(id); }
    void reminded() { lastActive = index; }
};
}
