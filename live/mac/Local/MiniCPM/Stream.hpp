#pragma once
#include <boost/json.hpp>
#include <chrono>
#include <memory>
#include <string>
#include <stdexcept>

namespace cpm {
namespace json = boost::json;
using Object = json::object;
using Array = json::array;
using std::string;
using std::runtime_error;
using namespace std::chrono_literals;

// A single verified, non-redirecting WSS connection. Only the inference
// worker touches the socket. Reads and ordered writes progress together.
class Stream {
    struct Impl;
    std::unique_ptr<Impl> io;
public:
    explicit Stream(const char *privateFile);
    ~Stream();
    void send(Object message);
    bool next(Object &event, std::chrono::milliseconds timeout);
    void close();
};
} // namespace cpm
