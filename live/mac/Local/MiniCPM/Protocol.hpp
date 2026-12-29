#pragma once
#include "Stream.hpp"
#include "../Frame.hpp"
#include <functional>

namespace cpm {
string field(const Object &, const char *key);
string safeCode(const Object &, const char *key);
int number(const Object &, const char *key, int fallback = -1);
Object init(const string &prompt, Array tools);
std::unique_ptr<Stream> connect(const char *config, const Object &settings, const std::function<bool()> &cancelled,
                                std::chrono::seconds maxWait = 120s);
Object unit(const string &id, const Frame &frame);
Object event(const string &id, const string &content);
Object result(const string &id, const string &content);
Object argsOf(const Object &call);
int check(const char *config);
}
