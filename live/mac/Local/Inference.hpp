#pragma once
#include "Frame.hpp"
#include "Policy.hpp"
#include <llama.h>
#include <mtmd-helper.h>
#include <functional>
#include <iostream>

template<class T, auto release> using Owned = std::unique_ptr<T, decltype(release)>;

class Inference {
    const Policy policy;
    Owned<llama_model, llama_model_free> model{nullptr, llama_model_free};
    Owned<mtmd_context, mtmd_free> vision{nullptr, mtmd_free};
    Owned<llama_context, llama_free> context{nullptr, llama_free};
    Owned<llama_sampler, llama_sampler_free> sampler{nullptr, llama_sampler_free};
    const llama_vocab *vocab;
    int position = 0;
    size_t used = 0;
    bool qwen4;
    string recent;
    static constexpr int batchSize = 1024;

    void ingest(const Frame &f, const string &prompt) {
        Owned<mtmd_bitmap, mtmd_bitmap_free> image(mtmd_bitmap_init(f.width, f.height, f.rgb->data()), mtmd_bitmap_free);
        Owned<mtmd_input_chunks, mtmd_input_chunks_free> chunks(mtmd_input_chunks_init(), mtmd_input_chunks_free);
        const mtmd_bitmap *images[] = {image.get()};
        mtmd_input_text input{prompt.data(), prompt.size(), false, true};
        if (!image || !chunks || mtmd_tokenize(vision.get(), chunks.get(), &input, images, 1))
            throw runtime_error("Vision tokenization failed");
        used += mtmd_helper_get_n_tokens(chunks.get());
        if (used + 512 > llama_n_ctx(context.get())) throw runtime_error("Request larger than context");
        if (mtmd_helper_eval_chunks(vision.get(), context.get(), chunks.get(), position, 0, batchSize, true, &position))
            throw runtime_error("Vision prefill failed");
    }
public:
    Inference(const string &root, const char *path, const char *projector) : policy(root) {
        auto logger = [](ggml_log_level level, const char *message, void *) {
            if (level == GGML_LOG_LEVEL_ERROR || level == GGML_LOG_LEVEL_WARN) fputs(message, stderr);
        };
        llama_log_set(logger, nullptr);
        mtmd_log_set(logger, nullptr);
        llama_backend_init();
        auto m = llama_model_default_params();
        m.n_gpu_layers = 999;
        model.reset(llama_model_load_from_file(path, m));
        if (!model) throw runtime_error("Cannot load GGUF model");
        char arch[128] = {};
        llama_model_meta_val_str(model.get(), "general.architecture", arch, sizeof(arch));
        qwen4 = string(arch).find("qwen4") == 0;
        if (!qwen4 && string(arch).find("qwen35") != 0) throw runtime_error("Unsupported chat template");
        vocab = llama_model_get_vocab(model.get());
        auto v = mtmd_context_params_default();
        v.use_gpu = true;
        v.n_threads = 6;
        // libmtmd recommends at least 1,024 vision tokens for Qwen-VL
        // grounding. This leaves the client's frame and input units alone.
        v.image_min_tokens = 1024;
        v.print_timings = false;
        vision.reset(mtmd_init_from_file(projector, model.get(), v));
        if (!vision || !mtmd_support_vision(vision.get())) throw runtime_error("A compatible vision projector is required");
        auto c = llama_context_default_params();
        c.n_ctx = 32768;
        c.n_batch = c.n_ubatch = batchSize;
        c.n_threads = c.n_threads_batch = 6;
        c.flash_attn_type = LLAMA_FLASH_ATTN_TYPE_AUTO;
        context.reset(llama_init_from_model(model.get(), c));
        if (!context) throw runtime_error("Cannot allocate context");
        sampler.reset(llama_sampler_chain_init(llama_sampler_chain_default_params()));
        auto grammar = llama_sampler_init_grammar(vocab, policy.grammar.c_str(), "root");
        if (!grammar) throw runtime_error("Invalid upstream RIL grammar");
        llama_sampler_chain_add(sampler.get(), grammar);
        llama_sampler_chain_add(sampler.get(), llama_sampler_init_top_k(20));
        llama_sampler_chain_add(sampler.get(), llama_sampler_init_top_p(0.95f, 1));
        llama_sampler_chain_add(sampler.get(), llama_sampler_init_temp(1.0f));
        llama_sampler_chain_add(sampler.get(), llama_sampler_init_dist(LLAMA_DEFAULT_SEED));
        std::cerr << "Ready for Live: " << arch << " with vision, RIL grammar, 32768 context\n";
    }
    bool grid() const { return !qwen4; }
    void remember(const string &action) {
        recent += action + "\n";
        if (recent.size() > 6000) recent.erase(0, recent.find('\n', recent.size() - 6000) + 1);
    }
    void clear(bool forget = true) {
        llama_memory_clear(llama_get_memory(context.get()), true);
        used = position = 0;
        if (forget) recent.clear();
    }
    string decide(const Frame &, const string &, const string &, const string &, const std::function<bool()> &);
};

// Append the next observation to the live KV state. Keep text from the task
// and recent turns if old frames need to be evicted at the context limit.
inline string Inference::decide(const Frame &frame, const string &request, const string &newWords,
                               const string &stamp, const std::function<bool()> &cancelled) {
    if (used + 3072 > llama_n_ctx(context.get())) clear(false);
    string prefix, words = newWords;
    if (used == 0) {
        if (qwen4) prefix = "<|im_start|>system\nReasoning effort is set to off.<|im_end|>\n";
        prefix += "<|im_start|>system\n" + policy.system(frame.width, frame.height, grid()) + "<|im_end|>\n";
        words = request;
        if (!recent.empty()) words += "\nEarlier screenshots collapsed. Recent actions, already executed:\n" + recent;
    } else prefix = "<|im_end|>\n";
    // Chat roles from live/models/qwen.py. mtmd inserts the vision delimiters.
    prefix += (qwen4 && used) ? "<|im_start|>tool\n" : "<|im_start|>user\n";
    if (!qwen4) prefix += "<tool_response>\n";
    prefix += mtmd_get_marker(vision.get());
    if (!qwen4) prefix += "\n</tool_response>";
    prefix += "\n" + stamp;
    if (!words.empty()) {
        if (qwen4 && used) prefix += "\n<|im_end|>\n<|im_start|>user\n";
        else prefix += qwen4 ? "\n" : "\nUser: ";
        prefix += words;
    }
    prefix += "<|im_end|>\n<|im_start|>assistant\n";
    prefix += qwen4 ? "<think></think>" : "<think>\n\n</think>\n\n";
    ingest(frame, prefix);
    llama_sampler_reset(sampler.get());
    string action;
    for (int i = 0; i < 512; ++i) {
        if (cancelled()) { clear(false); return {}; }
        auto token = llama_sampler_sample(sampler.get(), context.get(), -1);
        if (llama_vocab_is_eog(vocab, token)) break;
        char buf[1024];
        int n = llama_token_to_piece(vocab, token, buf, sizeof(buf), 0, false);
        if (n < 0) throw runtime_error("Unable to decode generated token");
        action.append(buf, n);
        auto one = llama_batch_get_one(&token, 1);
        llama_pos pos[] = {position, position, position, 0};
        one.pos = pos;
        if (llama_decode(context.get(), one)) throw runtime_error("Token decoding failed");
        ++position;
        ++used;
        if (action.size() >= 2 && action.compare(action.size() - 2, 2, "»") == 0) break;
    }
    if (action.size() < 5 || action.substr(0, 2) != "«" || action.substr(action.size() - 2) != "»")
        throw runtime_error("Incomplete model response, no action sent");
    return action;
}
