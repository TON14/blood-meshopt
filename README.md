# meshopt

[![CI](https://github.com/TON14/blood-meshopt/actions/workflows/ci.yml/badge.svg)](https://github.com/TON14/blood-meshopt/actions/workflows/ci.yml)
[![Conformance](https://github.com/TON14/blood-meshopt/actions/workflows/conformance.yml/badge.svg)](https://github.com/TON14/blood-meshopt/actions/workflows/conformance.yml)
[![Benchmarks](https://github.com/TON14/blood-meshopt/actions/workflows/benchmarks.yml/badge.svg)](https://github.com/TON14/blood-meshopt/actions/workflows/benchmarks.yml)
[![BloodPkg](https://bloodpkg.org/badge/ton14/blood-meshopt.svg)](https://bloodpkg.org/pkg/ton14/blood-meshopt/)

Pure-Blood, zero-FFI, zero-`unsafe` **meshoptimizer** bitstream decoder and post-decompression filters (`namespace meshopt`, `caps: []`, `0` WASM imports), covering `KHR_meshopt_compression` and `EXT_meshopt_compression` (versions `0` and `1`).

## Blood Language Features Demonstrated

- **Portable SIMD (`std.simd.u8x16` / `f32x4`)** — [`vertex_simd.blood`](vertex_simd.blood) and [`filter_simd.blood`](filter_simd.blood) compile identically to native `x86-64` and `wasm32-unknown-unknown` with **0 imports** (no inline assembly, no FFI intrinsics).
- **Zero-allocation hot paths (`@budget`)** — [`meshopt_tests.blood`](meshopt_tests.blood) enforces zero heap allocations and zero buffer copies on decode/filter kernels via `@budget(max_heap_allocs: 0, max_buffer_copies: 0)`.
- **Property-based testing (`pkg/verify`)** — [`meshopt_tests.blood`](meshopt_tests.blood) exercises SIMD ↔ scalar equivalence and mutation/crash-freedom with `test_deps: [Dep { name: "verify", source: .Blood }]` while the library stays zero-dependency (`caps: []`).
- **Built-in benchmarking (`blood bench`)** — [`meshopt_bench.blood`](meshopt_bench.blood) defines deterministic `std.perf.Bencher` microbenchmarks with last-iteration checksums.
- **Strict static discipline** — [`blood-lint.json`](blood-lint.json) (`{"lexicon": true}`) passes with `0` findings and `0` library dead definitions (`blood lint --dead`).

## Features

- **Vertex buffer codec (`ATTRIBUTES`, v0 `0xa0` & v1 `0xa1`)** ([`vertex.blood`](vertex.blood), [`vertex_simd.blood`](vertex_simd.blood)): control modes `0..3`, LSB-first 1-bit and MSB-first 2/4-bit sentinel packing, channel modes `0` (byte deltas), `1` (16-bit LE deltas), and `2` (32-bit LE XOR with rotation).
- **Triangle index codec (`TRIANGLES`, v0 `0xe0` & v1 `0xe1`)** ([`index.blood`](index.blood)): 16-entry edge/vertex FIFOs, `codeaux` table validation, `last±1` (v1), `0xfe`/`0xff` reset/explicit encoding, 16-bit & 32-bit outputs; strictly rejects unwritten FIFO entries.
- **Index sequence codec (`INDICES`, v0 `0xd0` & v1 `0xd1`)** ([`index.blood`](index.blood)): dual-baseline zigzag LEB128 decoder (1–5 byte strict varint bounds).
- **Post-decompression filters** ([`filter.blood`](filter.blood), [`filter_simd.blood`](filter_simd.blood)): `OCTAHEDRAL` (stride `4`/`8`), `QUATERNION` (stride `8`), `EXPONENTIAL` (stride `4*k`), `COLOR` YCoCg (stride `4`/`8`).
- **Safety & capabilities**: `caps: []`, zero `unsafe`, zero FFI, overflow-checked length math (`DEFAULT_MAX_OUTPUT_BYTES = 512 MiB`, customizable `*_with_limit` entry points).

## Usage

```blood
let decoded = meshopt.decode_buffer(
    compressed_bytes,
    count,
    byte_stride,
    meshopt.parse_mode("ATTRIBUTES")?,
    meshopt.parse_filter("OCTAHEDRAL")?,
)?
```

Zero-allocation caller-owned buffer variant:

```blood
meshopt.decode_buffer_into(src, count, stride, .Triangles, .None, mut dst)?
```

## Verified Correctness

Differentially verified byte-for-byte against compiled C++ `zeux/meshoptimizer` `v1.3` (`-DMESHOPTIMIZER_NO_SIMD -O2`):

| Suite | Result |
|---|---|
| `KhronosGroup/glTF-Sample-Assets` (`BrainStem`, `DragonAttenuation`, `MeshoptCubeTest` — all `glTF-Meshopt*` variants) | **86 / 86 exact** |
| Synthetic `ATTRIBUTES` (`v0` & `v1`, levels `0/2/3`, strides `4..256`, counts `0..257`) | **468 / 468 exact** |
| Synthetic `TRIANGLES` (`v0` & `v1`, strides `2/4`, strips, soup, resets, high indices) | **32 / 32 exact** |
| Synthetic `INDICES` (`v0` & `v1`, strides `2/4`, bimodal, 5-byte varints) | **24 / 24 exact** |
| Post-decompression filters (`OCTAHEDRAL`, `QUATERNION`, `EXPONENTIAL`, `COLOR`) | **61 / 61 exact** |
| Mutation/random fuzzing & overflow bombs | **5,000 / 5,000, 0 crashes, 0 both-OK diffs, 0 false accepts** *(4 invalid mutated `TRIANGLES` rejected by strict unwritten-FIFO check)* |
| **Total differential suite** | **5,671 / 5,671 exact** |
| `blood check`, `blood lint`, `blood lint --dead`, `blood test` & `--release` | **0 errors, 0 findings, 0 lib dead defs, 11 / 11 PASS** |
| WASM smoke `cdylib` (`wasm32-unknown-unknown --release --opt z`) | **0 imports, 28,129 B raw / 11,980 B gzip (`-9`)** |

## Verified Performance

Warm in-process comparison (`bench/run.py`, schema `blood-bench-v1`, `warmup=10`, `iters=40`, exact SHA-256 parity across all 4 targets) on 16-core Linux `x86_64` (`AMD Ryzen 7 8840HS`, Blood `0.0.25`):

| Case | C++ SIMD (`-O3`) | C++ scalar (`-O2`) | **Blood `--release`** | **Blood WASM (V8)** | SHA-256 |
|---|---:|---:|---:|---:|---|
| `vertex_200k_v1` (4.00 MB) | 8552.2 MB/s (0.446 ms) | 2004.5 MB/s (1.903 ms) | **2140.5 MB/s (1.782 ms, 1.07× `cpp_scalar`)** | 1095.4 MB/s (3.482 ms) | exact |
| `vertex_200k_v0` (4.00 MB) | 5058.8 MB/s (0.754 ms) | 1189.7 MB/s (3.207 ms) | **2121.5 MB/s (1.798 ms, 1.78× `cpp_scalar`)** | **1297.1 MB/s (2.941 ms, 1.09× `cpp_scalar`)** | exact |
| `tris_600k` (2.38 MB) | 5680.1 MB/s (0.400 ms) | 5657.9 MB/s (0.401 ms) | 1362.1 MB/s (1.667 ms) | 923.1 MB/s (2.460 ms) | exact |
| `seq_200k` (0.80 MB) | 3937.7 MB/s (0.194 ms) | 4009.8 MB/s (0.190 ms) | 965.8 MB/s (0.790 ms) | 636.6 MB/s (1.198 ms) | exact |

`blood bench --samples 15` (portable `std.simd` BEFORE → AFTER on the same machine):

| Benchmark | BEFORE (scalar) | AFTER (`std.simd`) | Speedup | Instructions |
|---|---:|---:|---:|---:|
| `bench_vertex_ch0_4bit_200k` | 3.87 ms | **1.52 ms** | **2.55×** | 104.2M → 43.1M |
| `bench_vertex_ch0_mixed_200k` | 3.65 ms | **1.70 ms** | **2.14×** | 95.0M → 46.6M |
| `bench_vertex_ch1_mixed_200k` | 3.16 ms | **1.81 ms** | **1.75×** | 81.9M → 50.4M |
| `bench_filter_oct8_200k` | 1.41 ms | **1.27 ms** | **1.12×** | 26.3M → 13.8M |
| `bench_filter_oct16_200k` | 1.64 ms | **1.53 ms** | **1.07×** | 32.9M → 17.4M |
| `bench_filter_exp_200k` | 0.83 ms | 0.87 ms | scalar | 18.2M → 18.2M |

## Reproduce Locally

```sh
blood check && blood lint && blood test && blood test --release
blood bench --samples 15
python3 conformance/run.py --fetch
python3 bench/run.py --fetch
```

Workflows: [`.github/workflows/ci.yml`](.github/workflows/ci.yml), [`.github/workflows/conformance.yml`](.github/workflows/conformance.yml), [`.github/workflows/benchmarks.yml`](.github/workflows/benchmarks.yml).

## Scope & Limitations

- Decoders and filters only (no encoders, meshlet codec, or vertex-cache optimizers).
- Does not depend on `blood-gltf`; callers pass raw compressed `bufferView` slices and metadata directly.
- Safety guards reject zero/negative divisors, `COLOR` `K < 2`, and `EXP` `e < -126`; out-of-range YCoCg RGB values clamp to `[0, max]`.
- `decode_buffer_into` mutates `dst` in place without extra allocation; if a post-decompression filter fails, `dst` may hold unfiltered decoded bytes.
- C++ SIMD (`zeux/meshoptimizer` AVX2/SSE4.1 hand-tuned kernels) remains faster on vertex/triangle decoding; Blood's pure safe `std.simd.u8x16` beats scalar C++ on both vertex v0 and v1.

## License

MIT
