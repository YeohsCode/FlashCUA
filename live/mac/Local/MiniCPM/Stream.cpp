#include "Stream.hpp"
#include <boost/asio/ssl.hpp>
#include <boost/beast.hpp>
#include <boost/beast/ssl.hpp>
#include <net/if.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#include <deque>
#include <map>
#include <sstream>

namespace cpm {
namespace net = boost::asio;
namespace ssl = net::ssl;
namespace beast = boost::beast;
namespace ws = beast::websocket;
using tcp = net::ip::tcp;
using Error = boost::system::error_code;
static constexpr char host[] = "api.modelbest.cn";
static constexpr char route[] = "/v1/realtime?model=MiniCPM-o-5.5&mode=omni";

struct Config {
    string key, device, addr;
    explicit Config(const char *path) {
        // Read three literal assignments. Never source a shell file, follow a
        // link, forward to a user-provided host, or put a secret on argv.
        int raw = open(path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK);
        if (raw < 0) throw runtime_error("Cannot open ModelBest config");
        struct File { int fd; ~File() { ::close(fd); } } file{raw};
        struct stat st{};
        if (fstat(file.fd, &st) || !S_ISREG(st.st_mode) || (st.st_mode & 077) ||
            st.st_uid != getuid() || st.st_size <= 0 || st.st_size > 65536)
            throw runtime_error("Expected a private, owner-only ModelBest config file");
        string data(size_t(st.st_size), '\0');
        for (size_t pos = 0; pos < data.size();) {
            auto r = ::read(file.fd, data.data() + pos, data.size() - pos);
            if (r <= 0) throw runtime_error("Could not read ModelBest config");
            pos += size_t(r);
        }
        std::istringstream in(data);
        std::map<string, string*> fields{{"MODELBEST_API_KEY", &key},
            {"MODELBEST_INTERFACE", &device}, {"MODELBEST_IPV4", &addr}};
        for (string line; std::getline(in, line);) {
            auto n = line.find('=');
            if (n == string::npos) continue;
            auto it = fields.find(line.substr(0, n));
            if (it == fields.end()) continue;
            if (!it->second->empty()) throw runtime_error("Duplicate ModelBest setting");
            string value = line.substr(n + 1);
            if (value.ends_with('\r')) value.pop_back();
            if (value.empty() || value.size() > 2048 ||
                value.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_./+=-") != string::npos)
                throw runtime_error("Invalid ModelBest configuration value");
            *it->second = value;
        }
        if (key.empty() || device.empty() != addr.empty()) throw runtime_error("Invalid ModelBest configuration");
    }
};

struct Stream::Impl {
    net::io_context loop;
    ssl::context tls{ssl::context::tls_client};
    ws::stream<beast::ssl_stream<beast::tcp_stream>> socket{loop, tls};
    ws::response_type response;
    beast::flat_buffer input;
    std::deque<string> outgoing;
    std::deque<Object> incoming;
    string failure;
    bool closing = false;

    template<class Start> void handshake(Start start, const char *stage) {
        bool done = false;
        Error err;
        loop.restart();
        start([&](Error e) { err = e; done = true; });
        const auto end = std::chrono::steady_clock::now() + 12s;
        while (!done && loop.run_one_until(end)) {}
        if (!done) throw runtime_error(string(stage) + " timeout");
        if (!err) return;
        int http = int(response.result_int());
        if (http >= 300) throw runtime_error("ModelBest HTTP " + std::to_string(http));
        throw runtime_error(string(stage) + " failed (" + std::to_string(err.value()) + ")");
    }

    explicit Impl(const Config &cfg) {
        tls.set_default_verify_paths();
        auto &layer = socket.next_layer();
        layer.set_verify_mode(ssl::verify_peer);
        layer.set_verify_callback(ssl::host_name_verification(host));
        if (!SSL_set_tlsext_host_name(layer.native_handle(), host) ||
            !SSL_set_min_proto_version(layer.native_handle(), TLS1_2_VERSION))
            throw runtime_error("TLS setup failed");
        auto &tcpStream = beast::get_lowest_layer(socket);
        auto &raw = tcpStream.socket();
        raw.open(tcp::v4());
        tcp::endpoint endpoint;
        if (!cfg.device.empty()) {
            auto dev = if_nametoindex(cfg.device.c_str());
            auto address = net::ip::make_address_v4(cfg.addr);
            const auto bytes = address.to_bytes();
            if (address.is_multicast() || address.is_loopback() || !bytes[0] ||
                bytes[0] == 10 || bytes[0] >= 224 || (bytes[0] == 169 && bytes[1] == 254) ||
                (bytes[0] == 172 && (bytes[1] & 240) == 16) || (bytes[0] == 192 && bytes[1] == 168))
                throw runtime_error("Invalid public ModelBest address");
            if (!dev || setsockopt(raw.native_handle(), IPPROTO_IP, IP_BOUND_IF, &dev, sizeof(dev)))
                throw runtime_error("Configured ModelBest interface unavailable");
            endpoint = {address, 443};
        } else {
            tcp::resolver resolve(loop);
            endpoint = resolve.resolve(tcp::v4(), host, "443").begin()->endpoint();
        }
        handshake([&](auto callback) { tcpStream.async_connect(endpoint, callback); }, "TCP");
        raw.set_option(tcp::no_delay(true));
        handshake([&](auto callback) { layer.async_handshake(ssl::stream_base::client, callback); }, "TLS");
        socket.set_option(ws::stream_base::decorator([key = cfg.key](ws::request_type &req) {
            req.set(beast::http::field::authorization, "Bearer " + key);
        }));
        socket.set_option(ws::stream_base::timeout::suggested(beast::role_type::client));
        socket.read_message_max(4 * 1024 * 1024);
        handshake([&](auto callback) { socket.async_handshake(response, host, route, callback); }, "WebSocket");
        socket.text(true);
        loop.restart();
        receive();
    }

    void receive() {
        socket.async_read(input, [this](Error e, size_t) {
            if (e) { failure = "WSS read failed (" + std::to_string(e.value()) + ")"; return; }
            Error parseError;
            auto msg = json::parse(beast::buffers_to_string(input.data()), parseError);
            input.consume(input.size());
            if (parseError || !msg.is_object() || !socket.got_text() || incoming.size() >= 256) {
                failure = "Invalid ModelBest response"; return;
            }
            incoming.push_back(std::move(msg.as_object()));
            if (!closing) receive();
        });
    }
    void write() {
        socket.async_write(net::buffer(outgoing.front()), [this](Error e, size_t) {
            if (e) { failure = "WSS write failed (" + std::to_string(e.value()) + ")"; return; }
            outgoing.pop_front();
            if (!outgoing.empty()) write();
        });
    }
    ~Impl() {
        Error ec;
        beast::get_lowest_layer(socket).socket().close(ec);
    }
};

Stream::Stream(const char *path) : io(std::make_unique<Impl>(Config(path))) {}
Stream::~Stream() = default;
void Stream::send(Object o) {
    if (io->closing || io->outgoing.size() >= 6) throw runtime_error("ModelBest upload stalled");
    io->outgoing.push_back(json::serialize(o));
    if (io->outgoing.size() == 1) io->write();
}
bool Stream::next(Object &event, std::chrono::milliseconds timeout) {
    const auto deadline = std::chrono::steady_clock::now() + timeout;
    while (io->failure.empty() && io->incoming.empty() && io->loop.run_one_until(deadline)) {}
    if (io->incoming.empty()) {
        if (!io->failure.empty()) throw runtime_error(io->failure);
        return false;
    }
    event = std::move(io->incoming.front());
    io->incoming.pop_front();
    return true;
}
void Stream::close() {
    if (io->closing || !io->failure.empty()) return;
    send({{"type", "session.close"}});
    io->closing = true;
    auto limit = std::chrono::steady_clock::now() + 500ms;
    while (!io->outgoing.empty() && io->failure.empty() && io->loop.run_one_until(limit)) {}
    if (io->outgoing.empty() && io->failure.empty()) {
        bool done = false;
        io->socket.async_close(ws::close_code::normal, [&](Error) { done = true; });
        while (!done && io->loop.run_one_until(limit)) {}
    }
}
} // namespace cpm
