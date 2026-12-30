// Offline worker for the same decoder, vision weights and Metal kernels as Live.
// A separate executable uses the same SDK as the server even on an older Python.
#include "vision.h"
#include <cstdio>
#include <cstdint>
#include <memory>
#include <unistd.h>

void vision_set_max_slice_nums(vision_ctx *, int);

int main(int argc, char ** argv) {
    if (argc != 2) return 1;
    FILE * out = fdopen(dup(STDOUT_FILENO), "wb");
    if (!out || dup2(STDERR_FILENO, STDOUT_FILENO) < 0) return 2;
    vision_context_params params{};
    params.use_gpu = true;
    params.verbosity = GGML_LOG_LEVEL_WARN;
    std::unique_ptr<vision_ctx, decltype(&vision_free)> ctx(vision_init(argv[1], params), vision_free);
    if (!ctx) return 3;
    vision_set_max_slice_nums(ctx.get(), 1);
    uint32_t len;
    while (fread(&len, sizeof len, 1, stdin) == 1) {
        if (!len || len > 16*1024*1024) return 4;
        std::vector<uint8_t> bytes(len);
        vision_image_u8 image{};
        if (fread(bytes.data(), 1, len, stdin) != len ||
            !vision_image_load_from_bytes(bytes.data(), len, &image)) return 5;
        vision_image_plan plan{};
        std::vector<std::vector<float>> chunks;
        if (!vision_image_packed_encode(ctx.get(), 4, &image, chunks, &plan) ||
            chunks.size() != 1 || plan.chunks.size() != 1) return 6;
        const auto & tile = plan.chunks.front();
        const int dim = vision_n_mmproj_embd(ctx.get());
        const int shape[] = {tile.patch_y/4, tile.patch_x/4, dim};
        if (tile.patch_x % 4 || tile.patch_y % 4 || dim <= 0 ||
            chunks.front().size() != size_t(shape[0])*shape[1]*dim) return 7;
        if (fwrite(shape, sizeof shape, 1, out) != 1 ||
            fwrite(chunks.front().data(), sizeof(float), chunks.front().size(), out)
            != chunks.front().size() || fflush(out) != 0) return 8;
    }
    return 0;
}
