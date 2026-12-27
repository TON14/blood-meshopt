# meshopt

Pure-Blood, zero-FFI, zero-`unsafe` **meshoptimizer** bitstream decoder and post-decompression filters (`namespace meshopt`, `caps: []`), covering `KHR_meshopt_compression` and `EXT_meshopt_compression` (versions `0` and `1`).

## Features

- **Vertex buffer codec (`ATTRIBUTES`, v0 `0xa0` & v1 `0xa1`):**
  - Control modes `0` (`{0, 1, 2, 4}`), `1` (`{1, 2, 4, 8}`), `2` (zero plane), `3` (literal plane).
  - LSB-first 1-bit and MSB-first 2/4-bit sentinel packing.
  - Channel modes `0` (byte deltas), `1` (16-bit LE deltas), and `2` (32-bit LE XOR with rotation).
- **Triangle index codec (`TRIANGLES`, v0 `0xe0` & v1 `0xe1`):**
  - 16-entry edge and vertex FIFOs, `codeaux` table validation, `last±1` (v1), `0xfe`/`0xff` reset/explicit encoding, 16-bit & 32-bit outputs.
  - Strictly rejects reads from unwritten edge/vertex FIFO entries (without reserving `0xffffffff`).
- **Index sequence codec (`INDICES`, v0 `0xd0` & v1 `0xd1`):**
  - Dual-baseline zigzag LEB128 decoder (1–5 byte strict varint bounds), 16-bit & 32-bit outputs.
- **Post-decompression filters:**
  - `OCTAHEDRAL` (stride `4` / `8`), `QUATERNION` (stride `8`), `EXPONENTIAL` (stride `4*k`), `COLOR` YCoCg (stride `4` / `8`).
- **Safety & capabilities:**
  - `caps: []` (zero host capabilities, zero dependencies beyond `std`, zero `test_caps`).
  - Overflow-checked length math (`DEFAULT_MAX_OUTPUT_BYTES = 512 MiB`, customizable `*_with_limit` entry points).
  - Strict bounds checking on every varint, sentinel byte, channel mode, `codeaux` nibble, divisor, and exponent (`[-126, 127]`).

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

## Verification (`v0.1.0`)

Verified byte-for-byte against compiled C++ `zeux/meshoptimizer` `v1.3` (scalar reference, `-DMESHOPTIMIZER_NO_SIMD -O2`):

| Suite | Result |
|---|---|
| `KhronosGroup/glTF-Sample-Assets` (`BrainStem`, `DragonAttenuation`, `MeshoptCubeTest` — all `glTF-Meshopt*` variants) | **86 / 86 exact** |
| Synthetic `ATTRIBUTES` (`v0` & `v1`, levels `0/2/3`, strides `4..256`, counts `0..257`) | **468 / 468 exact** |
| Synthetic `TRIANGLES` (`v0` & `v1`, strides `2/4`, strips, soup, resets, high indices) | **32 / 32 exact** |
| Synthetic `INDICES` (`v0` & `v1`, strides `2/4`, bimodal, 5-byte varints) | **24 / 24 exact** |
| Post-decompression filters (`OCTAHEDRAL` 4/8 `K=2..16`, `QUATERNION` `K=4..16`, `EXPONENTIAL` 4..16, `COLOR` 4/8 `K=2..16`) | **61 / 61 exact** |
| Mutation/random fuzzing & overflow bombs | **5,000 / 5,000, 0 crashes, 0 both-OK diffs** *(4 invalid mutated `TRIANGLES` rejected by strict unwritten-FIFO check)* |
| `blood check`, `blood lint` (`{"lexicon": true}`), `blood test` | **0 errors, 0 findings, 7 / 7 PASS** |

### Throughput (200k vertices × 20 B: `792.2 KB` → `3.81 MB`, cold spawn + disk I/O + decode + write)

- `blood-meshopt` (safe, bounds-checked, overflow-checked, scalar): **7.01 ms best (544.0 MB/s)**, 7.44 ms median
- C++ `zeux/meshoptimizer` `v1.3` scalar `-O2`: **6.17 ms best (618.0 MB/s)**, 6.98 ms median

## Scope

- Decoders and filters only (no encoders, meshlet codec, or vertex-cache optimizers).
- Does not depend on `blood-gltf`; callers pass raw compressed `bufferView` slices and metadata directly.
- Color/Oct/Quat/Exp safety guards reject zero/negative divisors, `COLOR` `K < 2`, and `EXP` `e < -126`; out-of-range YCoCg RGB values clamp to `[0, max]` rather than wrapping.
- `decode_buffer_into` mutates `dst` in place without extra allocation; if a post-decompression filter fails, `dst` may hold unfiltered decoded bytes.

## License

MIT
