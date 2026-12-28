#include "src/meshoptimizer.h"

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <vector>

static std::vector<unsigned char> read_file(const char* path) {
    FILE* f = fopen(path, "rb");
    if (!f) {
        fprintf(stderr, "cannot open %s\n", path);
        exit(2);
    }
    fseek(f, 0, SEEK_END);
    long sz = ftell(f);
    fseek(f, 0, SEEK_SET);
    std::vector<unsigned char> buf((size_t)sz);
    if (sz > 0 && fread(buf.data(), 1, (size_t)sz, f) != (size_t)sz) {
        fprintf(stderr, "short read %s\n", path);
        exit(2);
    }
    fclose(f);
    return buf;
}

static void write_file(const char* path, const unsigned char* data, size_t size) {
    FILE* f = fopen(path, "wb");
    if (!f) {
        fprintf(stderr, "cannot write %s\n", path);
        exit(2);
    }
    if (size > 0 && fwrite(data, 1, size, f) != size) {
        fprintf(stderr, "short write %s\n", path);
        exit(2);
    }
    fclose(f);
}

int main(int argc, char** argv) {
    if (argc < 2) {
        fprintf(stderr, "usage: meshopt_oracle <cmd> ...\n");
        return 2;
    }
    const char* cmd = argv[1];

    if (strcmp(cmd, "decode") == 0) {
        // decode <mode:ATTRIBUTES|TRIANGLES|INDICES> <filter:NONE|OCTAHEDRAL|QUATERNION|EXPONENTIAL|COLOR> <count> <stride> <in> <out>
        if (argc != 8) return 2;
        const char* mode = argv[2];
        const char* filter = argv[3];
        size_t count = strtoull(argv[4], nullptr, 10);
        size_t stride = strtoull(argv[5], nullptr, 10);
        std::vector<unsigned char> src = read_file(argv[6]);
        std::vector<unsigned char> dst(count * stride);

        int rc = -99;
        if (strcmp(mode, "ATTRIBUTES") == 0) {
            rc = meshopt_decodeVertexBuffer(dst.data(), count, stride, src.data(), src.size());
        } else if (strcmp(mode, "TRIANGLES") == 0) {
            rc = meshopt_decodeIndexBuffer(dst.data(), count, stride, src.data(), src.size());
        } else if (strcmp(mode, "INDICES") == 0) {
            rc = meshopt_decodeIndexSequence(dst.data(), count, stride, src.data(), src.size());
        } else {
            fprintf(stderr, "bad mode: %s\n", mode);
            return 2;
        }
        if (rc != 0) {
            printf("ERR %d\n", rc);
            return 1;
        }

        if (strcmp(filter, "OCTAHEDRAL") == 0) {
            meshopt_decodeFilterOct(dst.data(), count, stride);
        } else if (strcmp(filter, "QUATERNION") == 0) {
            meshopt_decodeFilterQuat(dst.data(), count, stride);
        } else if (strcmp(filter, "EXPONENTIAL") == 0) {
            meshopt_decodeFilterExp(dst.data(), count, stride);
        } else if (strcmp(filter, "COLOR") == 0) {
            meshopt_decodeFilterColor(dst.data(), count, stride);
        } else if (strcmp(filter, "NONE") != 0) {
            fprintf(stderr, "bad filter: %s\n", filter);
            return 2;
        }

        write_file(argv[7], dst.data(), dst.size());
        printf("OK %zu\n", dst.size());
        return 0;
    }

    if (strcmp(cmd, "encode-vertex") == 0) {
        // encode-vertex <ver:0|1> <level:0|1|2|3> <count> <stride> <in> <out>
        if (argc != 8) return 2;
        int ver = atoi(argv[2]);
        int level = atoi(argv[3]);
        size_t count = strtoull(argv[4], nullptr, 10);
        size_t stride = strtoull(argv[5], nullptr, 10);
        std::vector<unsigned char> src = read_file(argv[6]);
        if (src.size() != count * stride) return 3;
        meshopt_encodeVertexVersion(ver);
        size_t bound = meshopt_encodeVertexBufferBound(count, stride);
        std::vector<unsigned char> dst(bound);
        size_t sz = meshopt_encodeVertexBufferLevel(dst.data(), dst.size(), src.data(), count, stride, level, ver);
        if (sz == 0) return 1;
        dst.resize(sz);
        write_file(argv[7], dst.data(), dst.size());
        printf("OK %zu\n", sz);
        return 0;
    }

    if (strcmp(cmd, "encode-tri") == 0) {
        // encode-tri <ver:0|1> <count> <stride:2|4> <vertex_count> <in> <out>
        if (argc != 8) return 2;
        int ver = atoi(argv[2]);
        size_t count = strtoull(argv[3], nullptr, 10);
        size_t stride = strtoull(argv[4], nullptr, 10);
        size_t vcount = strtoull(argv[5], nullptr, 10);
        std::vector<unsigned char> src = read_file(argv[6]);
        if (src.size() != count * stride) return 3;
        std::vector<unsigned int> idx(count);
        if (stride == 2) {
            for (size_t i = 0; i < count; ++i) {
                uint16_t v = 0;
                memcpy(&v, src.data() + i * 2, 2);
                idx[i] = v;
            }
        } else {
            memcpy(idx.data(), src.data(), count * 4);
        }
        meshopt_encodeIndexVersion(ver);
        size_t bound = meshopt_encodeIndexBufferBound(count, vcount);
        std::vector<unsigned char> dst(bound);
        size_t sz = meshopt_encodeIndexBuffer(dst.data(), dst.size(), idx.data(), count);
        if (sz == 0) return 1;
        dst.resize(sz);
        write_file(argv[7], dst.data(), dst.size());
        printf("OK %zu\n", sz);
        return 0;
    }

    if (strcmp(cmd, "encode-seq") == 0) {
        // encode-seq <ver:0|1> <count> <stride:2|4> <vertex_count> <in> <out>
        if (argc != 8) return 2;
        int ver = atoi(argv[2]);
        size_t count = strtoull(argv[3], nullptr, 10);
        size_t stride = strtoull(argv[4], nullptr, 10);
        size_t vcount = strtoull(argv[5], nullptr, 10);
        std::vector<unsigned char> src = read_file(argv[6]);
        if (src.size() != count * stride) return 3;
        std::vector<unsigned int> idx(count);
        if (stride == 2) {
            for (size_t i = 0; i < count; ++i) {
                uint16_t v = 0;
                memcpy(&v, src.data() + i * 2, 2);
                idx[i] = v;
            }
        } else {
            memcpy(idx.data(), src.data(), count * 4);
        }
        meshopt_encodeIndexVersion(ver);
        size_t bound = meshopt_encodeIndexSequenceBound(count, vcount);
        std::vector<unsigned char> dst(bound);
        size_t sz = meshopt_encodeIndexSequence(dst.data(), dst.size(), idx.data(), count);
        if (sz == 0) return 1;
        dst.resize(sz);
        write_file(argv[7], dst.data(), dst.size());
        printf("OK %zu\n", sz);
        return 0;
    }

    fprintf(stderr, "unknown cmd: %s\n", cmd);
    return 2;
}
