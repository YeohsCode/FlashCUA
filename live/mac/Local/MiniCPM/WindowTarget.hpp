#pragma once
#include <cstdint>
namespace cpm {
// The Live client owns both capture and input. The service just binds the
// client at launch and samples aggregate interference indicators locally.
void pumpMain();
class WindowTarget {
public:
    WindowTarget(const char *bundleId, const char *clientPath);
    ~WindowTarget();
    WindowTarget(const WindowTarget &) = delete;
    WindowTarget &operator=(const WindowTarget &) = delete;
    void launchClient();
    bool alive() const;
    struct Observation {
        int32_t frontmost;
        double x, y;
        uint64_t activations;
        bool targetInFront;
    };
    Observation observe() const;
private:
    struct Pair;
    Pair *pair;
};
} // namespace cpm
