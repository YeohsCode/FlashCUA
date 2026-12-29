// The only way to submit a task is through the client. No task arguments,
// frame files, UI automation APIs or pre-recorded replies.
#include "LiveLink.hpp"
#include <cerrno>
#include <cstdlib>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

static volatile sig_atomic_t stopping;
static void interrupt(int) { stopping = 1; }

// Never replace an existing user configuration or log credentials.
class Endpoint {
    string path;
    struct stat ours{};
public:
    Listener *listener;
    Endpoint() {
        auto home = std::getenv("HOME");
        if (!home) throw runtime_error("HOME unavailable");
        const string dir = string(home) + "/live";
        path = dir + "/endpoint.json";
        if (mkdir(dir.c_str(), 0700) && errno != EEXIST) throw runtime_error("Cannot create Live configuration directory");
        struct stat folder{};
        if (lstat(dir.c_str(), &folder) || !S_ISDIR(folder.st_mode) || folder.st_uid != getuid())
            throw runtime_error("Invalid Live configuration directory");
        uint8_t random[32];
        arc4random_buf(random, sizeof(random));
        const char digits[] = "0123456789abcdef";
        string key;
        for (auto b : random) { key += digits[b >> 4]; key += digits[b & 15]; }
        setenv("LIVE_BIND", "127.0.0.1", 1);
        setenv("LIVE_KEY", key.c_str(), 1);
        const auto port = uint16_t(49152 + arc4random_uniform(16384));
        listener = ln_listen(port);
        if (!listener) throw runtime_error("Cannot start local listener");
        const string address = "127.0.0.1:" + std::to_string(port);
        const string json = "{\"relay\":\"" + address + "\",\"asr\":\"0\",\"key\":\"" + key + "\"}\n";
        int fd = open(path.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, 0600);
        if (fd < 0) throw runtime_error("Cannot create endpoint.json without replacing an existing file");
        const bool ok = write(fd, json.data(), json.size()) == ssize_t(json.size()) && fstat(fd, &ours) == 0;
        close(fd);
        if (!ok) { unlink(path.c_str()); throw runtime_error("Cannot write endpoint.json"); }
        std::cerr << "Live waiting on " << address << " (typed input only)\n";
    }
    ~Endpoint() {
        struct stat st{};
        if (lstat(path.c_str(), &st) == 0 && st.st_ino == ours.st_ino && st.st_dev == ours.st_dev &&
            st.st_mtimespec.tv_sec == ours.st_mtimespec.tv_sec && st.st_mtimespec.tv_nsec == ours.st_mtimespec.tv_nsec)
            unlink(path.c_str());
    }
};

int main(int argc, char **argv) try {
    if (argc != 4) throw runtime_error("Usage: LiveMetal LIVE_SOURCE_ROOT MODEL.gguf MMPROJ.gguf");
    signal(SIGINT, interrupt);
    signal(SIGTERM, interrupt);
    Inference model(argv[1], argv[2], argv[3]);
    if (stopping) return 0;
    Endpoint endpoint;
    while (!stopping) {
        Owned<Link, ln_close> link(ln_accept(endpoint.listener, 300), ln_close);
        if (!link) continue;
        LiveLink session(link.get(), model);
        std::cerr << "Live client connected\n";
        std::thread worker([&] { session.infer(); });
        session.receive(stopping);
        worker.join();
        std::cerr << "Live client disconnected\n";
    }
    return 0;
} catch (const std::exception &e) {
    std::cerr << "LiveMetal: " << e.what() << '\n';
    return 1;
}
