// Read only the input embeddings for each short description. No generation.
#include "llama.h"
#include <cstdio>
#include <iostream>
#include <string>
#include <vector>
#include <unistd.h>
int main(int argc, char ** argv) {
    if (argc != 2) return 1;
    FILE * out = fdopen(dup(STDOUT_FILENO), "wb");
    if (!out || dup2(STDERR_FILENO, STDOUT_FILENO) < 0) return 2;
    llama_backend_init();
    auto params = llama_model_default_params();
    params.use_mmap = true;
    params.use_extra_bufts = false;
    params.n_gpu_layers = 0;
    auto * model = llama_model_load_from_file(argv[1], params);
    if (!model || llama_model_n_embd(model) != 2048) return 3;
    const auto * vocab = llama_model_get_vocab(model);
    std::string line;
    while (std::getline(std::cin, line)) {
        llama_token ids[128];
        int n = llama_tokenize(vocab, line.data(), line.size(), ids, 128, false, false);
        if (n < 1 || n > 128) return 4;
        std::vector<float> rows(n*2048);
        if (llama_model_token_embd(model, ids, n, rows.data()) != 0) return 5;
        std::vector<float> avg(2048);
        for (size_t i = 0; i < rows.size(); ++i) avg[i % 2048] += rows[i]/n;
        if (fwrite(avg.data(), sizeof(float), avg.size(), out) != avg.size()) return 6;
    }
    llama_model_free(model);
    llama_backend_free();
    return 0;
}
