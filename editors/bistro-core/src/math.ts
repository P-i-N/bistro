import type { TypeRef } from "./types.ts";

export function ceilLog2(n: number): number {
  if (n <= 1) return 0;
  return (n - 1).toString(2).length;
}

export function parseFixedPrim(base: string): { kind: "ubits" | "sbits"; width: number } | null {
  const m = /^(ubits|sbits)(0|[1-9]\d*)$/.exec(base);
  if (!m) return null;
  return { kind: m[1] as "ubits" | "sbits", width: Number(m[2]) };
}

export function hasLeadingZeroPrim(base: string): boolean {
  return /^(ubits|sbits|qnorm)0\d+$/.test(base);
}

export function parseQnormPrim(base: string): number | null {
  const m = /^qnorm(0|[1-9]\d*)$/.exec(base);
  return m ? Number(m[1]) : null;
}

export function fnv1a32(str: string): number {
  const bytes = new TextEncoder().encode(str);
  let h = 0x811c9dc5;
  for (let i = 0; i < bytes.length; i++) {
    h ^= bytes[i];
    h = Math.imul(h, 0x01000193) >>> 0;
  }
  return h >>> 0;
}

export function hex32(u: number): string {
  return "0x" + (u >>> 0).toString(16).toUpperCase().padStart(8, "0");
}

const _fBuf = new ArrayBuffer(8);
const _fView = new DataView(_fBuf);

export function f32ToBits(v: number): number {
  _fView.setFloat32(0, v, true);
  return _fView.getUint32(0, true);
}

export function bitsToF32(u: number): number {
  _fView.setUint32(0, u >>> 0, true);
  return _fView.getFloat32(0, true);
}

export function f64ToBits(v: number): bigint {
  _fView.setFloat64(0, v, true);
  return _fView.getBigUint64(0, true);
}

export function bitsToF64(u: bigint): number {
  _fView.setBigUint64(0, BigInt.asUintN(64, u), true);
  return _fView.getFloat64(0, true);
}

export function f32BitsCanonHex(v: number): string {
  if (v === 0) return "00000000";
  return f32ToBits(v).toString(16).padStart(8, "0");
}

export interface ExactDecimal {
  coeff: bigint;
  scale: number;
  num: number;
}

export function parseDecimalExact(rawStr: string): ExactDecimal | { error: string } {
  let s = rawStr.replace(/_/g, "");
  let neg = false;
  if (s.startsWith("-")) {
    neg = true;
    s = s.slice(1);
  } else if (s.startsWith("+")) {
    s = s.slice(1);
  }
  const parts = s.split(/[eE]/);
  if (parts.length > 2) return { error: `Invalid number '${rawStr}'` };
  if (parts.length === 2 && !/^[+-]?[0-9]+$/.test(parts[1])) {
    return { error: `Invalid number '${rawStr}'` };
  }
  const exp = parts.length === 2 ? Number(parts[1]) : 0;
  if (!Number.isSafeInteger(exp)) {
    return { error: `Decimal exponent out of range in '${rawStr}'` };
  }
  const dotParts = parts[0].split(".");
  if (dotParts.length > 2) return { error: `Invalid number '${rawStr}'` };
  const intP = dotParts[0];
  if (!intP || !/^(?:0|[1-9][0-9]*)$/.test(intP)) {
    return { error: `Invalid number '${rawStr}'` };
  }
  const fracP = dotParts.length === 2 ? dotParts[1] : "";
  if (dotParts.length === 2 && !/^[0-9]+$/.test(fracP)) {
    return { error: `Invalid number '${rawStr}'` };
  }
  const digits = (intP + fracP).replace(/^0+/, "") || "0";
  if (digits === "0") return { coeff: 0n, scale: 0, num: 0 };
  let scale = fracP.length - exp;
  if (Math.abs(scale) > 2000) {
    return { error: `Decimal exponent out of supported range in '${rawStr}'` };
  }
  let coeff = BigInt(digits);
  if (neg) coeff = -coeff;
  if (scale < 0) {
    coeff *= 10n ** BigInt(-scale);
    scale = 0;
  }
  while (scale > 0 && coeff !== 0n && coeff % 10n === 0n) {
    coeff /= 10n;
    scale--;
  }
  const num = Number(rawStr.replace(/_/g, ""));
  return { coeff, scale, num: num === 0 ? 0 : num };
}

export function normalizeDecimalStr(d: ExactDecimal): string {
  if (d.coeff === 0n) return "0";
  const neg = d.coeff < 0n;
  const absStr = (neg ? -d.coeff : d.coeff).toString();
  let out: string;
  if (d.scale === 0) out = absStr;
  else if (absStr.length <= d.scale) out = "0." + "0".repeat(d.scale - absStr.length) + absStr;
  else out = absStr.slice(0, absStr.length - d.scale) + "." + absStr.slice(absStr.length - d.scale);
  return neg ? "-" + out : out;
}

export function floatToF16Bits(val: number): number {
  _fView.setFloat64(0, val, true);
  const x = _fView.getBigUint64(0, true);
  const sign = Number((x >> 63n) & 1n) << 15;
  const exp = Number((x >> 52n) & 0x7ffn);
  const frac = x & 0xfffffffffffffn;
  if (exp === 0x7ff) {
    if (frac === 0n) return sign | 0x7c00;
    let nanFrac = Number(frac >> 42n);
    if (nanFrac === 0) nanFrac = 1;
    return sign | 0x7e00 | nanFrac;
  }
  const newExp = exp - 1008;
  if (newExp >= 31) return sign | 0x7c00;
  if (newExp <= 0) {
    if (newExp < -10) return sign;
    const sig = 0x10000000000000n | frac;
    const shift = BigInt(43 - newExp);
    const halfBit = 1n << (shift - 1n);
    const remMask = (1n << shift) - 1n;
    let mant = Number(sig >> shift);
    const rem = sig & remMask;
    if (rem > halfBit || (rem === halfBit && (mant & 1) !== 0)) mant++;
    return (sign | mant) & 0xffff;
  }
  let mant = Number(frac >> 42n);
  const rem = frac & 0x3ffffffffffn;
  if (rem > 0x20000000000n || (rem === 0x20000000000n && (mant & 1) !== 0)) {
    mant++;
    if (mant === 0x400) {
      if (newExp + 1 >= 31) return sign | 0x7c00;
      return (sign | ((newExp + 1) << 10)) & 0xffff;
    }
  }
  return (sign | (newExp << 10) | mant) & 0xffff;
}

export function f16BitsToFloat(h: number): number {
  const sign = ((h & 0x8000) << 16) >>> 0;
  const exp = (h >>> 10) & 0x1f;
  const frac = h & 0x3ff;
  if (exp === 0) {
    if (frac === 0) return bitsToF32(sign);
    const clz = Math.clz32(frac);
    const shift = clz - 21;
    const m = (frac << shift) & 0x3ff;
    const e = 113 - shift;
    return bitsToF32((sign | (e << 23) | (m << 13)) >>> 0);
  }
  if (exp === 31) {
    if (frac === 0) return bitsToF32((sign | 0x7f800000) >>> 0);
    return bitsToF32((sign | 0x7fc00000 | (frac << 13)) >>> 0);
  }
  return bitsToF32((sign | ((exp + 112) << 23) | (frac << 13)) >>> 0);
}

export function quantizeQNormVal(t: TypeRef, v: number): number | null {
  if (typeof v !== "number" || Number.isNaN(v)) return null;
  const min = t.qnormMin!;
  const max = t.qnormMax!;
  const width = t.qnormWidth!;
  let x = Math.fround(v);
  if (x < min || x > max) {
    if (!t.clamped) return null;
    x = x < min ? min : max;
  }
  if (t.qnormSymmetric) {
    const M = (1 << (width - 1)) - 1;
    if (x === 0) return 0;
    const qa = Math.max(0, Math.min(M, Math.floor((Math.abs(x) / max) * M + 0.5)));
    return x < 0 ? -qa : qa;
  }
  const M = (1 << width) - 1;
  const q = Math.floor(((x - min) / (max - min)) * M + 0.5);
  return Math.max(0, Math.min(M, q));
}

function f32ToDyadic(v: number): { mant: bigint; exp: number } {
  const bits = f32ToBits(Math.abs(v));
  const rawExp = (bits >>> 23) & 0xff;
  const frac = bits & 0x7fffff;
  if (rawExp === 0) return { mant: BigInt(frac), exp: -149 };
  return { mant: BigInt(0x800000 | frac), exp: rawExp - 150 };
}

export function computeQnormExactZero(
  minF: number,
  maxF: number,
  width: number,
  symmetric: boolean,
): { exact: boolean; qZero: number } {
  if (symmetric) return { exact: true, qZero: 0 };
  if (minF === 0) return { exact: true, qZero: 0 };
  const M = (1 << width) - 1;
  if (maxF === 0) return { exact: true, qZero: M };
  if (minF < 0 && maxF > 0) {
    const a = f32ToDyadic(minF);
    const b = f32ToDyadic(maxF);
    const eMin = Math.min(a.exp, b.exp);
    const A = a.mant << BigInt(a.exp - eMin);
    const B = b.mant << BigInt(b.exp - eMin);
    const num = A * BigInt(M);
    const den = A + B;
    if (num % den === 0n) {
      return { exact: true, qZero: Number(num / den) };
    }
  }
  return { exact: false, qZero: 0 };
}

export function dequantizeQNormVal(t: TypeRef, q: number): number {
  const min = t.qnormMin!;
  const max = t.qnormMax!;
  const width = t.qnormWidth!;
  if (t.qnormSymmetric) {
    const m = (1 << (width - 1)) - 1;
    if (q === 0) return 0;
    if (q === m) return max;
    if (q === -m) return min;
    return Math.fround((q / m) * max);
  }
  const m = (1 << width) - 1;
  if (q === 0) return min;
  if (q === m) return max;
  if (t.qnormExactZero && q === t.qnormQZero) return 0;
  return Math.fround(min + (q / m) * (max - min));
}

export function quantizeFixedVal(t: TypeRef, v: number): number | null {
  if (typeof v !== "number" || Number.isNaN(v)) return null;
  const fixedMin = t.fixedMin!;
  const fixedMax = t.fixedMax!;
  const fixedStep = t.fixedStep!;
  const fixedSteps = t.fixedSteps!;
  let x = Math.fround(v);
  const minF = Math.fround(fixedMin);
  const maxF = Math.fround(fixedMax);
  if (x < minF || x > maxF) {
    if (!t.clamped) return null;
    x = x < minF ? minF : maxF;
  }
  const q = Math.floor((x - fixedMin) / fixedStep + 0.5);
  return Math.max(0, Math.min(fixedSteps, q));
}

export function dequantizeFixedVal(t: TypeRef, q: number): number {
  const fixedMin = t.fixedMin!;
  const fixedMax = t.fixedMax!;
  const fixedStep = t.fixedStep!;
  const fixedSteps = t.fixedSteps!;
  if (q === 0) return Math.fround(fixedMin);
  if (q === fixedSteps) return Math.fround(fixedMax);
  if (t.fixedExactZero && q === t.fixedQZero) return 0;
  return Math.fround(fixedMin + q * fixedStep);
}

export function signExtendBigInt(val: bigint, width: number): bigint {
  const w = BigInt(width);
  const signBit = 1n << (w - 1n);
  return (val & signBit) !== 0n ? val - (1n << w) : val;
}

export function bigIntToJsVal(bi: bigint): number | bigint {
  return bi >= BigInt(Number.MIN_SAFE_INTEGER) && bi <= BigInt(Number.MAX_SAFE_INTEGER)
    ? Number(bi)
    : bi;
}
