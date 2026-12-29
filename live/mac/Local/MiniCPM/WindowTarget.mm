#import <AppKit/AppKit.h>
#include "WindowTarget.hpp"
#include <stdexcept>
#include <string>
#include <memory>
#include <iostream>
#include <chrono>

namespace cpm {
void pumpMain() {
    @autoreleasepool {
        [[NSRunLoop currentRunLoop] runMode:NSDefaultRunLoopMode
                               beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.025]];
    }
}

struct WindowTarget::Pair {
    NSRunningApplication *target = nil, *client = nil;
    NSURL *panelURL = nil;
    id observer = nil;
    uint64_t activations = 0;
    ~Pair() {
        if (observer) [[[NSWorkspace sharedWorkspace] notificationCenter] removeObserver:observer];
    }
};

static NSRunningApplication *launch(NSURL *url, NSArray<NSString *> *args) {
    auto config = [NSWorkspaceOpenConfiguration configuration];
    config.activates = NO;
    config.addsToRecentItems = NO;
    config.promptsUserIfNeeded = NO;
    config.arguments = args;
    __block bool done = false;
    __block NSRunningApplication *result = nil;
    [[NSWorkspace sharedWorkspace] openApplicationAtURL:url configuration:config
        completionHandler:^(NSRunningApplication *app, NSError *error) {
            dispatch_async(dispatch_get_main_queue(), ^{
                if (!error) result = app;
                done = true;
            });
        }];
    using namespace std::chrono;
    const auto end = steady_clock::now() + seconds(20);
    while (!done && steady_clock::now() < end) pumpMain();
    if (!result || result.terminated) throw std::runtime_error("Cannot open the requested application in the background");
    return result;
}

static NSArray<NSRunningApplication *> *instances(NSString *bundle) {
    return [NSRunningApplication runningApplicationsWithBundleIdentifier:bundle];
}

static NSString *const liveID = @"dev.openlive.mac";
WindowTarget::WindowTarget(const char *bundleId, const char *clientPath) : pair(nullptr) {
    @autoreleasepool {
        auto p = std::make_unique<Pair>();
        auto name = [NSString stringWithUTF8String:bundleId];
        if (!name.length || [name isEqualToString:liveID]) throw std::runtime_error("Invalid target");
        p->panelURL = [[NSURL fileURLWithPath:[NSString stringWithUTF8String:clientPath]]
                       URLByResolvingSymlinksInPath];
        if (![[[NSBundle bundleWithURL:p->panelURL] bundleIdentifier] isEqualToString:liveID])
            throw std::runtime_error("Expected the signed Live.app");
        if (instances(liveID).count) throw std::runtime_error("Quit other Live panels before binding a window");
        auto apps = instances(name);
        if (apps.count > 1) throw std::runtime_error("Ambiguous target application");
        if (!apps.count) {
            auto url = [[NSWorkspace sharedWorkspace] URLForApplicationWithBundleIdentifier:name];
            if (!url) throw std::runtime_error("Target application not installed");
            p->target = launch(url, @[]);
        } else p->target = apps.firstObject;
        if (![p->target.bundleIdentifier isEqualToString:name] || p->target.processIdentifier <= 1)
            throw std::runtime_error("No unique target process");
        // Aggregate geometry only for capture troubleshooting. No window
        // titles or controls are read or supplied to the model.
        NSArray *info = CFBridgingRelease(CGWindowListCopyWindowInfo(kCGWindowListOptionAll, kCGNullWindowID));
        int count = 0, visible = 0;
        CGFloat largest = 0, largestVisible = 0;
        for (NSDictionary *window in info) {
            if ([window[(__bridge NSString *)kCGWindowOwnerPID] intValue] != p->target.processIdentifier) continue;
            NSDictionary *rect = window[(__bridge NSString *)kCGWindowBounds];
            CGFloat width = [rect[@"Width"] doubleValue];
            if (width < 201) continue;
            ++count;
            if (largest < width) largest = width;
            if ([window[(__bridge NSString *)kCGWindowIsOnscreen] boolValue]) {
                ++visible;
                if (largestVisible < width) largestVisible = width;
            }
        }
        std::cerr << "candidates=" << count << " visible=" << visible << " widest=" << largest
                  << " widest_visible=" << largestVisible << '\n';
        auto state = p.get();
        p->observer = [[[NSWorkspace sharedWorkspace] notificationCenter]
            addObserverForName:NSWorkspaceDidActivateApplicationNotification object:nil
            queue:NSOperationQueue.mainQueue usingBlock:^(NSNotification *n) {
                NSRunningApplication *app = n.userInfo[NSWorkspaceApplicationKey];
                if ([app isEqual:state->target]) ++state->activations;
            }];
        pair = p.release();
    }
}
WindowTarget::~WindowTarget() { delete pair; }

void WindowTarget::launchClient() {
    @autoreleasepool {
        auto pid = [NSString stringWithFormat:@"%d", pair->target.processIdentifier];
        // Run the actual panel. No --say, run/hands mode, global input,
        // overlay, task text, script, URL, document or model action here.
        pair->client = launch(pair->panelURL, @[@"app", @"--window", pid, @"-overlay", @"NO"]);
        if (![[pair->client.bundleURL URLByResolvingSymlinksInPath] isEqual:pair->panelURL] ||
            ![pair->client.bundleIdentifier isEqualToString:liveID])
            throw std::runtime_error("Unexpected Live client identity");
        std::cerr << "Live window mode: capture and keyboard/mouse bound to one process\n";
    }
}

bool WindowTarget::alive() const {
    @autoreleasepool {
        return pair->target && pair->client && !pair->target.terminated && !pair->client.terminated &&
               instances(liveID).count == 1;
    }
}

WindowTarget::Observation WindowTarget::observe() const {
    __block Observation result{};
    // The main run loop must keep turning for fresh NSWorkspace observations.
    dispatch_sync(dispatch_get_main_queue(), ^{
        @autoreleasepool {
            if (!alive()) return;
            auto app = NSWorkspace.sharedWorkspace.frontmostApplication;
            auto mouse = NSEvent.mouseLocation;
            result = {app.processIdentifier, mouse.x, mouse.y, pair->activations,
                      bool([app isEqual:pair->target])};
        }
    });
    if (!result.frontmost) throw std::runtime_error("Client, target or focus observation unavailable");
    return result;
}
} // namespace cpm
