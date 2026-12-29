#include "Endpoint.hpp"
#include "Inference.hpp"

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
