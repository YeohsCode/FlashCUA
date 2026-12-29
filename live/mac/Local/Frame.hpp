// Live wire.py and ril/frame_codec.py framing for the local, in-memory Metal backend.
#pragma once
#include <cstdint>
#include <cstring>
#include <memory>
#include <vector>
#include <zlib.h>
extern "C" {
#include <libavcodec/avcodec.h>
#include <libswscale/swscale.h>
}

using Bytes = std::vector<uint8_t>;
template<typename T> T readLE(const uint8_t *p) {
    T n;
    std::memcpy(&n, p, sizeof(n));
    return n;
}

struct Frame {
    uint32_t number = 0, acted = 0;
    double captured = 0;
    uint16_t width = 0, height = 0, x = 0, y = 0;
    std::shared_ptr<const Bytes> rgb;
};

class Decoder {
    AVCodecContext *codec = nullptr;
    SwsContext *scale = nullptr;
    uint16_t sequence = 0;
    Frame previous;

    static bool inflateTo(const uint8_t *src, size_t length, Bytes &dst) {
        uLongf actual = dst.size();
        return uncompress(dst.data(), &actual, src, length) == Z_OK && actual == dst.size();
    }
    bool video(const uint8_t *src, size_t length, int w, int h, Bytes &rgb) {
        if (!codec) {
            const auto *hevc = avcodec_find_decoder(AV_CODEC_ID_HEVC);
            if (!hevc || !(codec = avcodec_alloc_context3(hevc))) return false;
            codec->thread_count = 4;
            codec->thread_type = FF_THREAD_SLICE;
            if (avcodec_open2(codec, hevc, nullptr)) return false;
        }
        auto packet = av_packet_alloc();
        auto pic = av_frame_alloc();
        bool ok = false;
        if (packet && pic && av_new_packet(packet, int(length)) == 0) {
            std::memcpy(packet->data, src, length);
            if (!avcodec_send_packet(codec, packet) && !avcodec_receive_frame(codec, pic)
                && !pic->decode_error_flags && pic->width == w && pic->height == h) {
                scale = sws_getCachedContext(scale, w, h, AVPixelFormat(pic->format),
                                             w, h, AV_PIX_FMT_RGB24, SWS_BILINEAR, nullptr, nullptr, nullptr);
                if (scale) {
                    const int *bt709 = sws_getCoefficients(SWS_CS_ITU709);
                    sws_setColorspaceDetails(scale, bt709, 0, bt709, 1, 0, 65536, 65536);
                    uint8_t *out[4] = {rgb.data()};
                    int stride[4] = {w * 3};
                    ok = sws_scale(scale, pic->data, pic->linesize, 0, h, out, stride) == h;
                }
            }
        }
        av_frame_free(&pic);
        av_packet_free(&packet);
        return ok;
    }
public:
    ~Decoder() { avcodec_free_context(&codec); sws_freeContext(scale); }
    void reset() { previous = {}; sequence = 0; avcodec_free_context(&codec); }

    bool decode(const uint8_t *p, size_t length, Frame &f) {
        if (length < 28) return false;
        f.number = readLE<uint32_t>(p);
        f.captured = readLE<double>(p + 4);
        const auto base = readLE<uint32_t>(p + 12);
        const int w = f.width = readLE<uint16_t>(p + 16);
        const int h = f.height = readLE<uint16_t>(p + 18);
        f.acted = readLE<uint32_t>(p + 20);
        f.x = readLE<uint16_t>(p + 24);
        f.y = readLE<uint16_t>(p + 26);
        p += 28; length -= 28;
        if (w < 32 || h < 32 || w > 4096 || h > 4096) return false;
        const bool whole = base == UINT32_MAX;
        if (!whole && (!previous.rgb || previous.number != base ||
                       previous.width != w || previous.height != h)) return false;
        if (!length && !whole) {
            f.rgb = previous.rgb;
            previous = f;
            return true;
        }
        if (length < 4) return false;
        auto out = std::make_shared<Bytes>(w * h * 3);
        if (!memcmp(p, "KEY1", 4)) {
            if (!whole || !inflateTo(p + 4, length - 4, *out)) return false;
        } else {
            const bool film = !memcmp(p, "H265", 4);
            const size_t header = film ? 8 : 12;
            if (length < header || (!film && (whole || memcmp(p, "RTD1", 4)))) return false;
            const int tile = film ? p[5] : readLE<uint16_t>(p + 4);
            if (tile < 1 || w % tile || h % tile) return false;
            const int cols = w / tile, total = cols * (h / tile);
            const size_t begin = header + (size_t(total) + 7) / 8;
            if (length <= begin) return false;
            Bytes changed;
            const uint8_t *src = p + begin;
            const size_t size = length - begin;
            const size_t row = size_t(tile) * 3;
            if (film) {
                if (p[4]) { avcodec_free_context(&codec); sequence = 0; }
                if ((whole && !p[4]) || readLE<uint16_t>(p + 6) != sequence++) return false;
                changed.resize(out->size());
                if (!video(src, size, w, h, changed)) return false;
                src = changed.data();
            }
            if (!whole) *out = *previous.rgb;
            size_t count = 0;
            auto selected = [&](int i) { return p[header + (size_t(i) >> 3)] & (1 << (i & 7)); };
            for (int i = 0; i < total; ++i) count += !!selected(i);
            if (!film) {
                if (count != readLE<uint32_t>(p + 8)) return false;
                const size_t expected = count * size_t(tile) * row;
                if (readLE<uint16_t>(p + 6) & 1) {
                    changed.resize(expected);
                    if (!inflateTo(src, size, changed)) return false;
                    src = changed.data();
                } else if (size != expected) return false;
            }
            if (whole && count != size_t(total)) return false;
            for (int i = 0; i < total; ++i) if (selected(i)) {
                size_t offset = size_t(i / cols * w + i % cols) * row;
                for (int y = 0; y < tile; ++y, offset += size_t(w) * 3) {
                    std::memcpy(out->data() + offset, film ? src + offset : src, row);
                    if (!film) src += row;
                }
            }
        }
        f.rgb = out;
        previous = f;
        return true;
    }
};
