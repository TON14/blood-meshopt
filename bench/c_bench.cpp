#include "src/meshoptimizer.h"

#include <algorithm>
#include <chrono>
#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string>
#include <string.h>
#include <sys/resource.h>
#include <vector>

static std::vector<unsigned char> read_file(const char* path) {
    FILE* f = fopen(path, "rb");
    if (!f) { fprintf(stderr, "cannot open %s\n", path); exit(2); }
    if (fseek(f, 0, SEEK_END) != 0) { fprintf(stderr, "fseek failed %s\n", path); fclose(f); exit(2); }
    long sz = ftell(f);
    if (sz < 0) { fprintf(stderr, "ftell failed %s\n", path); fclose(f); exit(2); }
    if (fseek(f, 0, SEEK_SET) != 0) { fprintf(stderr, "fseek failed %s\n", path); fclose(f); exit(2); }
    std::vector<unsigned char> buf((size_t)sz);
    if (sz > 0 && fread(buf.data(), 1, (size_t)sz, f) != (size_t)sz) {
        fprintf(stderr, "short read %s\n", path); fclose(f); exit(2);
    }
    fclose(f);
    return buf;
}

static void write_file(const char* path, const unsigned char* data, size_t size) {
    FILE* f = fopen(path, "wb");
    if (!f) { fprintf(stderr, "cannot write %s\n", path); exit(2); }
    if (size > 0 && fwrite(data, 1, size, f) != size) {
        fprintf(stderr, "short write %s\n", path); exit(2);
    }
    fclose(f);
}

static double percentile(std::vector<double>& v, double p) {
    std::sort(v.begin(), v.end());
    if (v.empty()) return 0.0;
    size_t idx = (p == 0.50) ? (v.size() / 2) : (size_t)(p * (double)(v.size() - 1));
    return v[idx];
}

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    const char* cmd = argv[1];
    if (strcmp(cmd, "gen") == 0) {
        // gen <out_dir>
        if (argc != 3) return 2;
        std::string dir = argv[2];
        // Generate 200k vertices x 20B (position+normal+uv) realistic quantized mesh
        const size_t count = 200000;
        const size_t stride = 20;
        std::vector<unsigned char> verts(count * stride);
        for (size_t i = 0; i < count; ++i) {
            uint32_t x = (uint32_t)((i * 3) % 4096) + 1000;
            uint32_t y = (uint32_t)((i * 5) % 4096) + 2000;
            uint32_t z = (uint32_t)((i / 512) * 7) + 3000;
            uint16_t u = (uint16_t)((i * 11) % 65536);
            uint16_t v = (uint16_t)((i * 13) % 65536);
            int8_t nx = (int8_t)(((i * 17) % 120) - 60);
            int8_t ny = (int8_t)(((i * 19) % 120) - 60);
            int8_t nz = 100;
            unsigned char* p = verts.data() + i * stride;
            memcpy(p + 0, &x, 4);
            memcpy(p + 4, &y, 4);
            memcpy(p + 8, &z, 4);
            memcpy(p + 12, &u, 2);
            memcpy(p + 14, &v, 2);
            p[16] = (unsigned char)nx;
            p[17] = (unsigned char)ny;
            p[18] = (unsigned char)nz;
            p[19] = 1;
        }
        std::vector<unsigned char> enc_v(meshopt_encodeVertexBufferBound(count, stride));
        size_t sz_v = meshopt_encodeVertexBufferLevel(enc_v.data(), enc_v.size(), verts.data(), count, stride, 2, 1);
        if (sz_v == 0) { fprintf(stderr, "encode vertex v1 failed\n"); return 1; }
        write_file((dir + "/vertex_200k_v1.bin").c_str(), enc_v.data(), sz_v);

        std::vector<unsigned char> enc_v0(meshopt_encodeVertexBufferBound(count, stride));
        size_t sz_v0 = meshopt_encodeVertexBufferLevel(enc_v0.data(), enc_v0.size(), verts.data(), count, stride, 2, 0);
        if (sz_v0 == 0) { fprintf(stderr, "encode vertex v0 failed\n"); return 1; }
        write_file((dir + "/vertex_200k_v0.bin").c_str(), enc_v0.data(), sz_v0);

        // Triangle grid indices (~200k triangles -> 600k indices)
        const size_t side = 316; // 315*315*2 = 198,450 tris
        std::vector<uint32_t> tris;
        tris.reserve((side - 1) * (side - 1) * 6);
        for (size_t y = 0; y + 1 < side; ++y) {
            for (size_t x = 0; x + 1 < side; ++x) {
                uint32_t a = (uint32_t)(y * side + x);
                uint32_t b = a + 1;
                uint32_t c = a + (uint32_t)side;
                uint32_t d = c + 1;
                tris.push_back(a); tris.push_back(b); tris.push_back(c);
                tris.push_back(b); tris.push_back(d); tris.push_back(c);
            }
        }
        std::vector<unsigned char> enc_t(meshopt_encodeIndexBufferBound(tris.size(), side * side));
        size_t sz_t = meshopt_encodeIndexBuffer(enc_t.data(), enc_t.size(), tris.data(), tris.size());
        if (sz_t == 0) { fprintf(stderr, "encode tris failed\n"); return 1; }
        write_file((dir + "/tris_600k.bin").c_str(), enc_t.data(), sz_t);

        // Index sequence (200k u32)
        std::vector<uint32_t> seq(200000);
        for (size_t i = 0; i < seq.size(); ++i) seq[i] = (uint32_t)(i + (i % 7));
        std::vector<unsigned char> enc_s(meshopt_encodeIndexSequenceBound(seq.size(), seq.size() + 10));
        size_t sz_s = meshopt_encodeIndexSequence(enc_s.data(), enc_s.size(), seq.data(), seq.size());
        if (sz_s == 0) { fprintf(stderr, "encode seq failed\n"); return 1; }
        write_file((dir + "/seq_200k.bin").c_str(), enc_s.data(), sz_s);

        printf("{\"vertex_count\":%zu,\"vertex_stride\":%zu,\"vertex_v1_bytes\":%zu,\"vertex_v0_bytes\":%zu,\"tris_count\":%zu,\"tris_bytes\":%zu,\"seq_count\":%zu,\"seq_bytes\":%zu}\n",
            count, stride, sz_v, sz_v0, tris.size(), sz_t, seq.size(), sz_s);
        return 0;
    }

    if (strcmp(cmd, "bench") == 0) {
        // bench <mode> <count> <stride> <in> <out> <warmup> <iters>
        if (argc != 9) return 2;
        const char* mode = argv[2];
        size_t count = strtoull(argv[3], nullptr, 10);
        size_t stride = strtoull(argv[4], nullptr, 10);
        if (stride != 0 && count > SIZE_MAX / stride) { fprintf(stderr, "size overflow\n"); return 2; }
        size_t total = count * stride;
        std::vector<unsigned char> src = read_file(argv[5]);
        const char* out_path = argv[6];
        int warmup = atoi(argv[7]);
        int iters = atoi(argv[8]);
        if (warmup < 0 || iters < 1) { fprintf(stderr, "invalid warmup/iters\n"); return 2; }
        if (strcmp(mode, "FILTER_OCT") == 0 && src.size() != total) { fprintf(stderr, "FILTER_OCT src size mismatch\n"); return 2; }
        std::vector<unsigned char> dst(total);

        auto run_once = [&]() -> int {
            if (strcmp(mode, "ATTRIBUTES") == 0)
                return meshopt_decodeVertexBuffer(dst.data(), count, stride, src.data(), src.size());
            if (strcmp(mode, "TRIANGLES") == 0)
                return meshopt_decodeIndexBuffer(dst.data(), count, stride, src.data(), src.size());
            if (strcmp(mode, "INDICES") == 0)
                return meshopt_decodeIndexSequence(dst.data(), count, stride, src.data(), src.size());
            if (strcmp(mode, "FILTER_OCT") == 0) {
                if (total > 0) memcpy(dst.data(), src.data(), total);
                meshopt_decodeFilterOct(dst.data(), count, stride);
                return 0;
            }
            return -99;
        };

        for (int i = 0; i < warmup; ++i) {
            if (run_once() != 0) return 1;
        }
        std::vector<double> times_ms;
        times_ms.reserve((size_t)iters);
        volatile unsigned char sink = 0;
        for (int i = 0; i < iters; ++i) {
            auto t0 = std::chrono::steady_clock::now();
            int rc = run_once();
            auto t1 = std::chrono::steady_clock::now();
            if (rc != 0) return 1;
            if (!dst.empty()) sink = (unsigned char)(sink ^ dst[0] ^ dst[dst.size() - 1]);
            times_ms.push_back(std::chrono::duration<double, std::milli>(t1 - t0).count());
        }
        (void)sink;
        write_file(out_path, dst.data(), dst.size());
        struct rusage ru;
        getrusage(RUSAGE_SELF, &ru);
        double med = percentile(times_ms, 0.50);
        double p95 = percentile(times_ms, 0.95);
        double mb_s = (med > 0.0) ? (((double)dst.size() / (1024.0 * 1024.0)) / (med / 1000.0)) : 0.0;
        printf("{\"median_ms\":%.4f,\"p95_ms\":%.4f,\"throughput_mb_s\":%.2f,\"peak_rss_kb\":%ld,\"out_bytes\":%zu}\n",
            med, p95, mb_s, ru.ru_maxrss, dst.size());
        return 0;
    }
    return 2;
}
