import fs from "node:fs";
import crypto from "node:crypto";
import { performance } from "node:perf_hooks";

const [wasmPath, modeStr, countStr, strideStr, inPath, warmupStr, itersStr] = process.argv.slice(2);
const count = BigInt(countStr);
const stride = BigInt(strideStr);
const mode = modeStr === "ATTRIBUTES" ? 0 : modeStr === "TRIANGLES" ? 1 : 2;
const warmup = Number(warmupStr);
const iters = Number(itersStr);
const src = fs.readFileSync(inPath);
const outLen = Number(count * stride);

const wasmBytes = fs.readFileSync(wasmPath);
const mod = new WebAssembly.Module(wasmBytes);
const imports = WebAssembly.Module.imports(mod);
if (imports.length !== 0) {
  throw new Error(`expected 0 imports, got ${imports.length}`);
}
const instance = new WebAssembly.Instance(mod, {});
const ex = instance.exports;
const srcPtr = ex.blood_alloc(src.length, 16) >>> 0;
const dstPtr = ex.blood_alloc(outLen, 16) >>> 0;
if (!srcPtr || !dstPtr) throw new Error("blood_alloc failed");
new Uint8Array(ex.memory.buffer, srcPtr, src.length).set(src);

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
const sha = crypto.createHash("sha256").update(new Uint8Array(ex.memory.buffer, dstPtr, outLen)).digest("hex");
ex.blood_free(srcPtr, src.length);
ex.blood_free(dstPtr, outLen);
const mb_s = (outLen / (1024 * 1024)) / (med / 1000);
console.log(JSON.stringify({ median_ms: med, p95_ms: p95, throughput_mb_s: mb_s, out_bytes: outLen, output_sha256: sha }));
