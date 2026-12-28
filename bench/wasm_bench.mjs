import fs from "node:fs";
import crypto from "node:crypto";
import { performance } from "node:perf_hooks";

const args = process.argv.slice(2);
if (args.length !== 7) {
  throw new Error("usage: wasm_bench.mjs <wasm> <mode> <count> <stride> <in> <warmup> <iters>");
}
const [wasmPath, modeStr, countStr, strideStr, inPath, warmupStr, itersStr] = args;
const count = BigInt(countStr);
const stride = BigInt(strideStr);
let mode;
if (modeStr === "ATTRIBUTES") mode = 0;
else if (modeStr === "TRIANGLES") mode = 1;
else if (modeStr === "INDICES") mode = 2;
else throw new Error(`unsupported modeStr: ${modeStr}`);

const warmup = Number(warmupStr);
const iters = Number(itersStr);
if (!Number.isInteger(warmup) || warmup < 0 || !Number.isInteger(iters) || iters < 1) {
  throw new Error(`invalid warmup/iters: ${warmupStr}/${itersStr}`);
}
const outLenBig = count * stride;
if (outLenBig < 0n || outLenBig > BigInt(0x7fffffff)) {
  throw new Error(`outLen out of range: ${outLenBig}`);
}
const outLen = Number(outLenBig);
const src = fs.readFileSync(inPath);

const wasmBytes = fs.readFileSync(wasmPath);
const mod = new WebAssembly.Module(wasmBytes);
const imports = WebAssembly.Module.imports(mod);
if (imports.length !== 0) {
  throw new Error(`expected 0 imports, got ${imports.length}`);
}
const instance = new WebAssembly.Instance(mod, {});
const ex = instance.exports;
if (typeof ex.__wasm_call_ctors === "function") ex.__wasm_call_ctors();

const srcPtr = src.length > 0 ? (ex.blood_alloc(src.length, 16) >>> 0) : 0;
const dstPtr = outLen > 0 ? (ex.blood_alloc(outLen, 16) >>> 0) : 0;
if (src.length > 0 && !srcPtr) throw new Error("blood_alloc(src) failed");
if (outLen > 0 && !dstPtr) throw new Error("blood_alloc(dst) failed");
if (src.length > 0) new Uint8Array(ex.memory.buffer, srcPtr, src.length).set(src);

for (let i = 0; i < warmup; i++) {
  const rc = ex.wasm_decode_into(srcPtr, src.length, count, stride, mode, dstPtr, outLen);
  if (rc !== 0) throw new Error(`warmup rc=${rc}`);
}
const times = [];
for (let i = 0; i < iters; i++) {
  const t0 = performance.now();
  const rc = ex.wasm_decode_into(srcPtr, src.length, count, stride, mode, dstPtr, outLen);
  const t1 = performance.now();
  if (rc !== 0) throw new Error(`iter ${i} rc=${rc}`);
  times.push(t1 - t0);
}
times.sort((a, b) => a - b);
const med = times[Math.floor(times.length / 2)];
const p95 = times[Math.floor((times.length - 1) * 0.95)];
const sha = outLen > 0
  ? crypto.createHash("sha256").update(new Uint8Array(ex.memory.buffer, dstPtr, outLen)).digest("hex")
  : crypto.createHash("sha256").digest("hex");
if (srcPtr) ex.blood_free(srcPtr, src.length);
if (dstPtr) ex.blood_free(dstPtr, outLen);
const mb_s = med > 0 ? (outLen / (1024 * 1024)) / (med / 1000) : 0;
console.log(JSON.stringify({ median_ms: med, p95_ms: p95, throughput_mb_s: mb_s, out_bytes: outLen, output_sha256: sha }));
