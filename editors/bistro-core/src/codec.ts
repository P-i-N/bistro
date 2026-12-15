import { formatTypeDisplay } from "./analyzer.ts";
import {
  bigIntToJsVal,
  bitsToF32,
  bitsToF64,
  ceilLog2,
  dequantizeFixedVal,
  dequantizeQNormVal,
  f16BitsToFloat,
  f32ToBits,
  f64ToBits,
  floatToF16Bits,
  parseFixedPrim,
  parseQnormPrim,
  quantizeFixedVal,
  quantizeQNormVal,
  signExtendBigInt,
} from "./math.ts";
import {
  FLOAT_BITS,
  VARINT_BYTES,
  type CompiledUnit,
  type Decl,
  type EnumDecl,
  type EnumItem,
  type MessageDecl,
  type StructDecl,
  type StructField,
  type TypeRef,
  type UnionDecl,
  type UnionVariant,
} from "./types.ts";

export interface FieldColor {
  solid: string;
  light: string;
  bg: string;
  lightBg: string;
}

export const FIELD_PALETTE: FieldColor[] = [
  { solid: "#38bdf8", light: "#0369a1", bg: "rgba(56, 189, 248, 0.14)", lightBg: "rgba(3, 105, 161, 0.10)" },
  { solid: "#34d399", light: "#047857", bg: "rgba(52, 211, 153, 0.14)", lightBg: "rgba(4, 120, 87, 0.10)" },
  { solid: "#f59e0b", light: "#b45309", bg: "rgba(245, 158, 11, 0.14)", lightBg: "rgba(180, 83, 9, 0.10)" },
  { solid: "#f472b6", light: "#be185d", bg: "rgba(244, 114, 182, 0.14)", lightBg: "rgba(190, 24, 93, 0.10)" },
  { solid: "#2dd4bf", light: "#0f766e", bg: "rgba(45, 212, 191, 0.14)", lightBg: "rgba(15, 118, 110, 0.10)" },
  { solid: "#fb923c", light: "#c2410c", bg: "rgba(251, 146, 60, 0.14)", lightBg: "rgba(194, 65, 12, 0.10)" },
  { solid: "#60a5fa", light: "#1d4ed8", bg: "rgba(96, 165, 250, 0.14)", lightBg: "rgba(29, 78, 216, 0.10)" },
  { solid: "#fb7185", light: "#be123c", bg: "rgba(251, 113, 133, 0.14)", lightBg: "rgba(190, 18, 60, 0.10)" },
  { solid: "#a3e635", light: "#4d7c0f", bg: "rgba(163, 230, 53, 0.13)", lightBg: "rgba(77, 124, 15, 0.10)" },
  { solid: "#94a3b8", light: "#475569", bg: "rgba(148, 163, 184, 0.16)", lightBg: "rgba(71, 85, 105, 0.11)" },
];

export type SubBitInfo = string | { targetPath: string; dotColor: string; text: string } | null;

export interface AnnotatedBit {
  index: number;
  bit: number;
  segId: number;
  isControl: boolean;
  isPad: boolean;
  role: string;
  path: string;
  shortLabel: string;
  color: FieldColor | null;
  subInfo: SubBitInfo;
}

export interface AnnotatedSegment {
  id: number;
  startBit: number;
  bitCount: number;
  streamBits: string;
  path: string;
  shortLabel: string;
  role: string;
  isControl: boolean;
  isPad?: boolean;
  isOmitted?: boolean;
  typeLabel: string;
  rawBits?: bigint;
  valueDesc: string;
  color: FieldColor | null;
  perBitInfo?: SubBitInfo[];
}

export type ModeOverride = "auto" | "mode0" | "mode1";

export interface ModeSummary {
  declName: string;
  nested: boolean;
  isMessage: boolean;
  maskBits: number;
  maskWireBits?: number;
  useMasked: boolean;
  canonicalMasked?: boolean;
  forced?: boolean;
  forcedMode?: "mode0" | "mode1" | null;
  netSavings: number;
  wouldSave?: number;
}

export interface EncodeResult {
  wireBytes: Uint8Array;
  bits: AnnotatedBit[];
  segments: AnnotatedSegment[];
  payloadBits: number;
  padBits: number;
  controlBits: number;
  dataBits: number;
  modeSummary: ModeSummary | null;
}

export interface DecodeResult extends EncodeResult {
  trailingBytes: number;
  decodedValue: unknown;
}

type PacketDecl = StructDecl | MessageDecl | UnionDecl;

const _utf8Enc = new TextEncoder();
const _utf8Dec = new TextDecoder("utf-8", { fatal: true });

function colorForKey(key: string, map: Map<string, FieldColor>): FieldColor {
  let c = map.get(key);
  if (!c) {
    c = FIELD_PALETTE[map.size % FIELD_PALETTE.length];
    map.set(key, c);
  }
  return c;
}

export function parseHexStringToBytes(str: string): Uint8Array {
  const cleaned = str.trim();
  if (!cleaned) return new Uint8Array(0);
  const stripped = cleaned
    .replace(/[\[\]{}();]/g, " ")
    .replace(/0x/gi, " ")
    .replace(/([0-9a-fA-F]+)u\b/g, "$1")
    .replace(/[,:\-_]+/g, " ")
    .trim();
  if (!stripped) return new Uint8Array(0);
  const parts = stripped.split(/\s+/);
  if (parts.length === 1 && parts[0].length > 2) {
    const h = parts[0];
    if (h.length % 2 !== 0 || !/^[0-9a-fA-F]+$/.test(h)) throw new Error(`Invalid hex string "${str}"`);
    const out = new Uint8Array(h.length / 2);
    for (let i = 0; i < out.length; i++) out[i] = parseInt(h.slice(i * 2, i * 2 + 2), 16);
    return out;
  }
  const out = new Uint8Array(parts.length);
  for (let i = 0; i < parts.length; i++) {
    if (!/^[0-9a-fA-F]{1,2}$/.test(parts[i])) throw new Error(`Invalid hex byte "${parts[i]}" at index ${i}`);
    out[i] = parseInt(parts[i], 16);
  }
  return out;
}

function parseBytesInput(val: unknown, label: string): Uint8Array {
  if (val === undefined || val === null) return new Uint8Array(0);
  if (val instanceof Uint8Array) return val;
  if (ArrayBuffer.isView(val)) return new Uint8Array(val.buffer, val.byteOffset, val.byteLength);
  if (Array.isArray(val)) {
    const out = new Uint8Array(val.length);
    for (let i = 0; i < val.length; i++) {
      const b = Number(val[i]);
      if (!Number.isInteger(b) || b < 0 || b > 255) {
        throw new Error(`OutOfRange: ${label}[${i}] = ${val[i]} (expected byte 0..255)`);
      }
      out[i] = b;
    }
    return out;
  }
  if (typeof val === "string") {
    const clean = val.trim().replace(/^0x/i, "").replace(/[\s_:-]+/g, "");
    if (clean.length % 2 !== 0 || !/^[0-9a-fA-F]*$/.test(clean)) {
      throw new Error(`OutOfRange: ${label}: invalid hex string "${val}"`);
    }
    const out = new Uint8Array(clean.length / 2);
    for (let i = 0; i < out.length; i++) out[i] = parseInt(clean.slice(i * 2, i * 2 + 2), 16);
    return out;
  }
  throw new Error(`OutOfRange: ${label}: expected Uint8Array, byte[], or hex string`);
}

function toBigIntExact(v: unknown, label: string): bigint {
  if (typeof v === "bigint") return v;
  if (typeof v === "number" && Number.isSafeInteger(v)) return BigInt(v);
  if (typeof v === "string" && /^-?(?:0|[1-9][0-9]*|0[xX][0-9a-fA-F]+)$/.test(v.trim())) {
    return BigInt(v.trim());
  }
  throw new Error(`OutOfRange: ${label}: expected safe integer, got ${String(v)}`);
}

function resolveEnumBigInt(v: unknown, enumDecl: EnumDecl, label: string): EnumItem {
  if (typeof v === "string") {
    const it = enumDecl.byName.get(v);
    if (!it) throw new Error(`OutOfRange: ${label}: unknown ${enumDecl.name} enumerator "${v}"`);
    return it;
  }
  if (typeof v === "boolean") throw new Error(`OutOfRange: ${label}: boolean is not a valid ${enumDecl.name}`);
  const bi = toBigIntExact(v, label);
  const it = enumDecl.byVal.get(bi);
  if (!it) throw new Error(`OutOfRange: ${label}: ${bi} is not a defined ${enumDecl.name} enumerator`);
  return it;
}

function defaultBaseVal(t: TypeRef): unknown {
  if (t.resolved) {
    if (t.resolved.kind === "enum") return 0n;
    if (t.resolved.kind === "flags") return 0n;
    if (t.resolved.kind === "union") {
      const v0 = t.resolved.variants[0];
      return v0.type ? { [v0.name]: defaultFieldVal(v0.type) } : v0.name;
    }
    return {};
  }
  if (t.base === "bool") return false;
  if (t.base in FLOAT_BITS || t.base === "fixed" || parseQnormPrim(t.base) !== null) return 0.0;
  return 0;
}

function defaultFieldVal(t: TypeRef): unknown {
  if (t.optional) return null;
  const sz = t.arraySize ?? 0;
  if (t.base === "bytes") return t.arrayKind === "fixed" ? new Uint8Array(sz) : new Uint8Array(0);
  if (t.base === "string") return t.arrayKind === "fixed" ? "\0".repeat(sz) : "";
  if (t.base === "ascii") return t.arrayKind === "fixed" ? " ".repeat(sz) : "";
  if (t.arrayKind === "bounded") return [];
  if (t.arrayKind === "fixed") return t.elemOptional ? Array(sz).fill(null) : Array.from({ length: sz }, () => defaultBaseVal(t));
  return defaultBaseVal(t);
}

function zeroDecodedDecl(decl: StructDecl | MessageDecl): Record<string, unknown> {
  const obj: Record<string, unknown> = {};
  for (const f of decl.fields) {
    if (f.kind === "field" && f.type) obj[f.name] = zeroDecodedField(f.type);
  }
  return obj;
}

function zeroDecodedField(t: TypeRef): unknown {
  if (t.optional) return null;
  const sz = t.arraySize ?? 0;
  if (t.base === "bytes") return t.arrayKind === "fixed" ? Array(sz).fill(0) : [];
  if (t.base === "string") return t.arrayKind === "fixed" ? "\0".repeat(sz) : "";
  if (t.base === "ascii") return "";
  if (t.arrayKind === "bounded") return [];
  if (t.arrayKind === "fixed") return t.elemOptional ? Array(sz).fill(null) : Array.from({ length: sz }, () => zeroDecodedBase(t));
  return zeroDecodedBase(t);
}

function zeroDecodedBase(t: TypeRef): unknown {
  if (t.resolved) {
    if (t.resolved.kind === "enum") return t.resolved.byVal.get(0n)?.name ?? 0;
    if (t.resolved.kind === "flags") return t.resolved.width >= 32 ? 0n : 0;
    if (t.resolved.kind === "struct" || t.resolved.kind === "message") return zeroDecodedDecl(t.resolved);
    return null;
  }
  if (t.base === "bool") return false;
  if (t.base in FLOAT_BITS || t.base === "fixed" || parseQnormPrim(t.base) !== null) return 0;
  return 0;
}

function resolveUnionInput(
  val: unknown,
  unionDecl: UnionDecl,
  path: string,
): { idx: number; variant: UnionVariant; payload: unknown } {
  if (val === undefined || val === null) {
    const v0 = unionDecl.variants[0];
    return { idx: 0, variant: v0, payload: v0.type ? defaultFieldVal(v0.type) : null };
  }
  if (typeof val === "string") {
    const idx = unionDecl.variants.findIndex((v) => v.name === val);
    if (idx < 0) throw new Error(`OutOfRange: ${path}: unknown ${unionDecl.name} variant "${val}"`);
    const vr = unionDecl.variants[idx];
    if (vr.type !== null) throw new Error(`OutOfRange: ${path}: variant "${val}" requires a payload`);
    return { idx, variant: vr, payload: null };
  }
  if (typeof val === "object" && !Array.isArray(val) && !ArrayBuffer.isView(val)) {
    const rec = val as Record<string, unknown>;
    if ("$variant" in rec) {
      const idx = unionDecl.variants.findIndex((v) => v.name === rec.$variant);
      if (idx < 0) throw new Error(`OutOfRange: ${path}: unknown ${unionDecl.name} variant "${rec.$variant}"`);
      return { idx, variant: unionDecl.variants[idx], payload: rec.$value };
    }
    const keys = Object.keys(rec).filter((k) => k !== "$type");
    if (keys.length === 1) {
      const idx = unionDecl.variants.findIndex((v) => v.name === keys[0]);
      if (idx >= 0) {
        const vr = unionDecl.variants[idx];
        const p = rec[keys[0]];
        if (vr.type === null && p !== null && p !== undefined) {
          throw new Error(`OutOfRange: ${path}.${vr.name}: unit variant takes no payload`);
        }
        return { idx, variant: vr, payload: p };
      }
    }
    if ("tag" in rec && ("value" in rec || keys.length <= 2)) {
      const tagKey = rec.tag;
      const idx =
        typeof tagKey === "number"
          ? tagKey
          : unionDecl.variants.findIndex((v) => v.name === String(tagKey));
      if (idx < 0 || idx >= unionDecl.variants.length) {
        throw new Error(`OutOfRange: ${path}: invalid ${unionDecl.name} tag "${tagKey}"`);
      }
      const vr = unionDecl.variants[idx];
      return { idx, variant: vr, payload: vr.type ? (rec.value ?? defaultFieldVal(vr.type)) : null };
    }
  }
  throw new Error(`OutOfRange: ${path}: specify ${unionDecl.name} as { variantName: value } or "UnitVariant"`);
}

function checkValidUnicodeStr(str: unknown, label = "string"): asserts str is string {
  if (typeof str !== "string") throw new Error(`OutOfRange: ${label}: expected string`);
  for (let i = 0; i < str.length; i++) {
    const c = str.charCodeAt(i);
    if (c >= 0xd800 && c <= 0xdbff) {
      if (i + 1 >= str.length) throw new Error(`OutOfRange: ${label}: unpaired UTF-16 surrogate`);
      const lo = str.charCodeAt(i + 1);
      if (lo < 0xdc00 || lo > 0xdfff) throw new Error(`OutOfRange: ${label}: unpaired UTF-16 surrogate`);
      i++;
    } else if (c >= 0xdc00 && c <= 0xdfff) {
      throw new Error(`OutOfRange: ${label}: unpaired UTF-16 surrogate`);
    }
  }
}

function utf8BytesTrunc(str: string, cap: number, truncated: boolean, label = "string"): Uint8Array {
  checkValidUnicodeStr(str, label);
  let b = _utf8Enc.encode(str);
  if (truncated && b.length > cap) {
    let cut = cap;
    while (cut > 0 && (b[cut] & 0xc0) === 0x80) cut--;
    b = b.subarray(0, cut);
  }
  return b;
}

function isZeroBaseVal(t: TypeRef, val: unknown, path: string): boolean {
  if (t.resolved) {
    if (t.resolved.kind === "enum") return resolveEnumBigInt(val ?? 0, t.resolved, path).value === 0n;
    if (t.resolved.kind === "flags") {
      try {
        return toBigIntExact(val ?? 0, path) === 0n;
      } catch {
        return false;
      }
    }
    if (t.resolved.kind === "union") return false;
    return isZeroDeclVal(t.resolved, val ?? {}, path);
  }
  if (t.base === "bool") return val === undefined || val === false || val === 0;
  if (t.base === "ascii") return false;
  if (t.base === "float16") {
    if (val !== undefined && typeof val !== "number") return false;
    return (floatToF16Bits((val as number) ?? 0) & 0x7fff) === 0;
  }
  if (t.base === "float") {
    if (val !== undefined && typeof val !== "number") return false;
    return (f32ToBits((val as number) ?? 0) & 0x7fffffff) === 0;
  }
  if (t.base === "double") {
    if (val !== undefined && typeof val !== "number") return false;
    return (f64ToBits((val as number) ?? 0) & 0x7fffffffffffffffn) === 0n;
  }
  if (t.base === "int") {
    if (t.rangeMin! > 0n || t.rangeMax! < 0n) return false;
    try {
      let iv = toBigIntExact(val ?? 0, path);
      if (t.clamped) {
        if (iv < t.rangeMin!) iv = t.rangeMin!;
        else if (iv > t.rangeMax!) iv = t.rangeMax!;
      }
      return iv === 0n;
    } catch {
      return false;
    }
  }
  if (parseQnormPrim(t.base) !== null) {
    if (t.qnormMin! > 0 || t.qnormMax! < 0) return false;
    const q = quantizeQNormVal(t, (val as number) ?? 0);
    return q !== null && q === t.qnormQZero;
  }
  if (t.base === "fixed") {
    if (t.fixedMin! > 0 || t.fixedMax! < 0) return false;
    const q = quantizeFixedVal(t, (val as number) ?? 0);
    return q !== null && q === t.fixedQZero;
  }
  if (t.base in VARINT_BYTES) {
    return toBigIntExact(val ?? 0, path) === 0n;
  }
  const fp = parseFixedPrim(t.base);
  if (fp) {
    let iv = toBigIntExact(val ?? 0, path);
    if (t.clamped) {
      if (fp.kind === "ubits") {
        const hi = (1n << BigInt(fp.width)) - 1n;
        if (iv < 0n) iv = 0n;
        else if (iv > hi) iv = hi;
      } else {
        const lo = -(1n << BigInt(fp.width - 1));
        const hi = (1n << BigInt(fp.width - 1)) - 1n;
        if (iv < lo) iv = lo;
        else if (iv > hi) iv = hi;
      }
    }
    return iv === 0n;
  }
  return toBigIntExact(val ?? 0, path) === 0n;
}

function isZeroFieldVal(t: TypeRef, val: unknown, path: string): boolean {
  if (t.optional) return val === null || val === undefined;
  const sz = t.arraySize ?? 0;
  if (t.base === "bytes") {
    const b = parseBytesInput(val ?? defaultFieldVal(t), path);
    if (t.arrayKind === "fixed") return b.length === sz && b.every((x) => x === 0);
    const n = t.truncated ? Math.min(b.length, sz) : b.length;
    return n === 0;
  }
  if (t.base === "string") {
    const s = val ?? defaultFieldVal(t);
    if (typeof s !== "string") return false;
    checkValidUnicodeStr(s, path);
    if (t.arrayKind === "fixed") return s === "\0".repeat(sz);
    return utf8BytesTrunc(s, sz, t.truncated, path).length === 0;
  }
  if (t.base === "ascii") {
    if (t.arrayKind === "fixed") return false;
    const s = val ?? "";
    if (typeof s !== "string") return false;
    return utf8BytesTrunc(s, sz, t.truncated, path).length === 0;
  }
  if (t.arrayKind === "bounded") {
    const arr = val ?? [];
    if (!Array.isArray(arr)) return false;
    const n = t.truncated ? Math.min(arr.length, sz) : arr.length;
    return n === 0;
  }
  if (t.arrayKind === "fixed") {
    const arr = val ?? defaultFieldVal(t);
    if (!Array.isArray(arr) || arr.length !== sz) return false;
    if (t.elemOptional) return arr.every((el) => el === null || el === undefined);
    return arr.every((el, idx) => isZeroBaseVal(t, el, `${path}[${idx}]`));
  }
  return isZeroBaseVal(t, val, path);
}

function isZeroDeclVal(decl: StructDecl | MessageDecl, obj: unknown, path: string): boolean {
  if (!decl.canBeZero) return false;
  const src = (obj ?? {}) as Record<string, unknown>;
  return decl.fields.every((f) => (f.kind !== "field" ? true : isZeroFieldVal(f.type!, src[f.name], `${path}.${f.name}`)));
}

function leb128BitLen(uBig: bigint, maxBytes: number): number {
  let rem = uBig;
  let totalBits = 0;
  for (let i = 0; i < maxBytes; i++) {
    totalBits += 8;
    if (rem < 0x80n) return totalBits;
    rem >>= 7n;
  }
  return totalBits + maxBytes;
}

function measureBaseEndBit(t: TypeRef, val: unknown, pos: number): number {
  if (t.resolved) {
    const d = t.resolved;
    if (d.kind === "enum") {
      if (d.isVarint) {
        const nb = VARINT_BYTES[d.baseType];
        const it = resolveEnumBigInt(val ?? 0, d, d.name);
        let u = it.value;
        if (d.isSigned) {
          const w = BigInt(nb * 8);
          u = ((u << 1n) ^ (u >> (w - 1n))) & ((1n << w) - 1n);
        }
        return pos + leb128BitLen(u, nb);
      }
      return pos + d.width;
    }
    if (d.kind === "flags") return pos + d.width;
    return measureDeclEndBit(d, val, pos, null);
  }
  const b = t.base;
  if (b === "bool") return pos + 1;
  if (b === "float16") return pos + 16;
  if (b === "float") return pos + 32;
  if (b === "double") return pos + 64;
  if (b in VARINT_BYTES) {
    const nb = VARINT_BYTES[b];
    const iv = toBigIntExact(val ?? 0, b);
    let u = iv;
    if (!b.startsWith("u")) {
      const w = BigInt(nb * 8);
      u = ((iv << 1n) ^ (iv >> (w - 1n))) & ((1n << w) - 1n);
    }
    return pos + leb128BitLen(u, nb);
  }
  if (b === "int") return pos + t.rangeWidth!;
  if (b === "fixed") return pos + t.fixedWidth!;
  if (parseQnormPrim(b) !== null) return pos + t.qnormWidth!;
  return pos + parseFixedPrim(b)!.width;
}

function measureElemEndBit(t: TypeRef, val: unknown, pos: number): number {
  if (t.elemOptional) {
    pos += 1;
    if (val === null || val === undefined) return pos;
    return measureElemEndBit({ ...t, elemOptional: false }, val, pos);
  }
  if (t.sparse) {
    const z = isZeroBaseVal(t, val, "");
    pos += 1;
    return z ? pos : measureBaseEndBit(t, val, pos);
  }
  return measureBaseEndBit(t, val, pos);
}

function measureFieldEndBit(t: TypeRef, val: unknown, pos: number, masked: boolean): number {
  if (t.optional) {
    const present = val !== null && val !== undefined;
    pos += 1;
    if (!present) return pos;
    return measureFieldEndBit({ ...t, optional: false }, val, pos, false);
  }
  const sz = t.arraySize ?? 0;
  if (t.base === "bytes") {
    const b = parseBytesInput(val ?? defaultFieldVal(t), "bytes");
    if (t.arrayKind === "fixed") return pos + sz * 8;
    const n = t.truncated ? Math.min(b.length, sz) : b.length;
    const lb = masked ? ceilLog2(sz) : ceilLog2(sz + 1);
    return pos + lb + n * 8;
  }
  if (t.base === "string") {
    const s = (val ?? defaultFieldVal(t)) as string;
    const b = utf8BytesTrunc(s, sz, t.truncated && t.arrayKind === "bounded");
    if (t.arrayKind === "fixed") return pos + sz * 8;
    const lb = masked ? ceilLog2(sz) : ceilLog2(sz + 1);
    return pos + lb + b.length * 8;
  }
  if (t.base === "ascii") {
    const s = (val ?? defaultFieldVal(t)) as string;
    if (t.arrayKind === "fixed") return pos + sz * 7;
    const b = utf8BytesTrunc(s, sz, t.truncated, "ascii");
    const eff = t.truncated ? _utf8Dec.decode(b) : s;
    const n = Array.from(eff).length;
    const lb = masked ? ceilLog2(sz) : ceilLog2(sz + 1);
    return pos + lb + n * 7;
  }
  if (t.arrayKind === "bounded") {
    const arr = (val ?? []) as unknown[];
    const n = t.truncated ? Math.min(arr.length, sz) : arr.length;
    const lb = masked ? ceilLog2(sz) : ceilLog2(sz + 1);
    pos += lb;
    for (let i = 0; i < n; i++) pos = measureElemEndBit(t, arr[i], pos);
    return pos;
  }
  if (t.arrayKind === "fixed") {
    const arr = (val ?? defaultFieldVal(t)) as unknown[];
    for (let i = 0; i < sz; i++) pos = measureElemEndBit(t, arr[i], pos);
    return pos;
  }
  return measureElemEndBit(t, val, pos);
}

function describeConstDirective(
  f: StructField,
  cPath: string,
): { expectedRaw: bigint; shortLabel: string; typeLabel: string; valueDesc: string; perBitInfo: SubBitInfo[] } {
  const vals = f.constValues ?? [];
  if (f.kind === "bit") {
    let expectedRaw = 0n;
    const perBitInfo: SubBitInfo[] = [];
    for (let i = 0; i < vals.length; i++) {
      if (vals[i]) expectedRaw |= 1n << BigInt(i);
      perBitInfo.push(`${cPath}[${i}] = ${vals[i]}`);
    }
    return {
      expectedRaw,
      shortLabel: vals.length === 1 ? `bit ${vals[0]}` : `bit×${vals.length}`,
      typeLabel: vals.length <= 8 ? `bit ${vals.join(", ")}` : `bit (${vals.length}b)`,
      valueDesc: `[${vals.slice(0, 16).join(", ")}${vals.length > 16 ? ", …" : ""}] (${vals.length}b)`,
      perBitInfo,
    };
  }
  let expectedRaw = 0n;
  const perBitInfo: SubBitInfo[] = [];
  const hexList = vals.map((v) => `0x${v.toString(16).toUpperCase().padStart(2, "0")}`);
  for (let bi = 0; bi < vals.length; bi++) {
    const bv = vals[bi];
    expectedRaw |= BigInt(bv) << BigInt(bi * 8);
    for (let k = 0; k < 8; k++) {
      perBitInfo.push(`${cPath}[${bi}] = ${hexList[bi]} (bit ${k})`);
    }
  }
  return {
    expectedRaw,
    shortLabel: vals.length === 1 ? `byte ${hexList[0]}` : `byte×${vals.length}`,
    typeLabel: vals.length <= 4 ? `byte ${hexList.join(", ")}` : `byte (${vals.length}B)`,
    valueDesc: `[${hexList.slice(0, 6).join(" ")}${vals.length > 6 ? " …" : ""}] (${vals.length}B)`,
    perBitInfo,
  };
}

function measureDeclEndBit(decl: PacketDecl, rawVal: unknown, pos: number, forceMode: boolean | null = null): number {
  if (decl.kind === "union") {
    const { variant, payload } = resolveUnionInput(rawVal, decl, decl.name);
    pos += decl.tagBits;
    return variant.type ? measureFieldEndBit(variant.type, payload, pos, false) : pos;
  }
  const obj = (rawVal ?? {}) as Record<string, unknown>;
  const measureSeq = (useMasked: boolean, startPos: number): number => {
    let p = startPos;
    if (decl.kind === "message" && decl.maskBits > 0) {
      p += 1;
      if (useMasked && decl.maskBits > 1) p += decl.maskBits;
    }
    for (const f of decl.fields) {
      if (f.kind === "reserved") {
        p += f.reservedBits!;
        continue;
      }
      if (f.kind === "bit" || f.kind === "byte") {
        p += f.constBits!;
        continue;
      }
      if (f.kind === "align") {
        p += (f.alignBits! - (p % f.alignBits!)) % f.alignBits!;
        continue;
      }
      const z = useMasked && f.maskable && isZeroFieldVal(f.type!, obj[f.name], f.name);
      if (z) continue;
      p = measureFieldEndBit(f.type!, obj[f.name], p, useMasked && Boolean(f.maskable));
    }
    return p;
  };
  if (decl.kind === "message" && decl.maskBits > 0) {
    if (forceMode !== null) return measureSeq(forceMode, pos);
    let mask = 0n;
    let saved = 0;
    for (const f of decl.fields) {
      if (!f.maskable) continue;
      if (isZeroFieldVal(f.type!, obj[f.name], f.name)) saved += f.zeroBits;
      else {
        mask |= 1n << BigInt(f.maskIndex!);
        saved += f.maskedNonzeroSavings;
      }
    }
    if (decl.maskBits === 1 && mask !== 0n) return measureSeq(false, pos);
    if (decl.hasAlign) return Math.min(measureSeq(false, pos), measureSeq(true, pos));
    const useMasked = decl.maskBits === 1 ? mask === 0n : saved > decl.maskBits;
    return measureSeq(useMasked, pos);
  }
  return measureSeq(false, pos);
}

export function serializeAnnotated(
  rootDecl: PacketDecl,
  rootValue: unknown,
  options: { forceMode0?: boolean; modeOverride?: ModeOverride } = {},
): EncodeResult {
  const modeOverride: ModeOverride = options.modeOverride ?? (options.forceMode0 ? "mode0" : "auto");
  const segments: AnnotatedSegment[] = [];
  const bits: AnnotatedBit[] = [];
  const colorMap = new Map<string, FieldColor>();

  const pushSegment = (
    seg: Omit<AnnotatedSegment, "id" | "startBit" | "streamBits">,
  ): number => {
    const id = segments.length;
    const startBit = bits.length;
    const count = seg.bitCount;
    const valBig = BigInt(seg.rawBits ?? 0n);
    const streamStr: number[] = [];
    for (let i = 0; i < count; i++) {
      const bit = Number((valBig >> BigInt(i)) & 1n);
      streamStr.push(bit);
      const subLabel = seg.perBitInfo ? seg.perBitInfo[i] : null;
      bits.push({
        index: startBit + i,
        bit,
        segId: id,
        isControl: seg.isControl,
        isPad: Boolean(seg.isPad),
        role: seg.role,
        path: seg.path,
        shortLabel: seg.shortLabel,
        color: seg.color,
        subInfo: subLabel,
      });
    }
    segments.push({ id, startBit, streamBits: streamStr.join(""), ...seg });
    return id;
  };

  const pushByteSpanSegment = (
    seg: Omit<AnnotatedSegment, "id" | "startBit" | "bitCount" | "streamBits">,
    byteArr: Uint8Array,
  ): void => {
    const id = segments.length;
    const startBit = bits.length;
    const streamChars: number[] = [];
    for (let bi = 0; bi < byteArr.length; bi++) {
      const byteVal = byteArr[bi];
      for (let k = 0; k < 8; k++) {
        const bit = (byteVal >>> k) & 1;
        streamChars.push(bit);
        bits.push({
          index: bits.length,
          bit,
          segId: id,
          isControl: false,
          isPad: false,
          role: "DATA",
          path: seg.path,
          shortLabel: seg.shortLabel,
          color: seg.color,
          subInfo: `${seg.path}[${bi}] = 0x${byteVal.toString(16).toUpperCase().padStart(2, "0")} (bit ${k})`,
        });
      }
    }
    segments.push({ id, startBit, bitCount: byteArr.length * 8, streamBits: streamChars.join(""), ...seg });
  };

  const pushAsciiSegment = (
    seg: Omit<AnnotatedSegment, "id" | "startBit" | "bitCount" | "streamBits">,
    cps: number[],
  ): void => {
    const id = segments.length;
    const startBit = bits.length;
    const streamChars: number[] = [];
    for (let ci = 0; ci < cps.length; ci++) {
      const cp = cps[ci];
      const chDesc = `'${String.fromCharCode(cp)}' (0x${cp.toString(16).toUpperCase().padStart(2, "0")})`;
      for (let k = 0; k < 7; k++) {
        const bit = (cp >>> k) & 1;
        streamChars.push(bit);
        bits.push({
          index: bits.length,
          bit,
          segId: id,
          isControl: false,
          isPad: false,
          role: "DATA",
          path: seg.path,
          shortLabel: seg.shortLabel,
          color: seg.color,
          subInfo: `${seg.path}[${ci}] = ${chDesc} (bit ${k})`,
        });
      }
    }
    segments.push({ id, startBit, bitCount: cps.length * 7, streamBits: streamChars.join(""), ...seg });
  };

  const writeVarUInt = (
    uBig: bigint,
    maxB: number,
    path: string,
    typeLabel: string,
    displayVal: string,
    color: FieldColor,
    shortLabel: string,
  ): void => {
    if (uBig < 0n || uBig >= 1n << BigInt(8 * maxB)) {
      throw new Error(`OutOfRange: ${path}: value out of range for ${typeLabel}`);
    }
    let rem = uBig;
    let rawBits = 0n;
    let bitLen = 0;
    for (let i = 0; i < maxB; i++) {
      const chunk = rem & 0x7fn;
      rem >>= 7n;
      const more = rem > 0n;
      const byteVal = chunk | (more ? 0x80n : 0n);
      rawBits |= byteVal << BigInt(bitLen);
      bitLen += 8;
      if (!more) break;
      if (i + 1 === maxB) {
        rawBits |= rem << BigInt(bitLen);
        bitLen += maxB;
      }
    }
    pushSegment({
      path,
      shortLabel,
      role: "DATA",
      isControl: false,
      typeLabel,
      bitCount: bitLen,
      rawBits,
      valueDesc: `${displayVal} [LEB128 ${bitLen}b]`,
      color,
    });
  };

  const writeBase = (t: TypeRef, val: unknown, path: string, colorKey: string, shortLabel: string): void => {
    const color = colorForKey(colorKey, colorMap);
    if (t.resolved) {
      const d = t.resolved;
      if (d.kind === "enum") {
        const it = resolveEnumBigInt(val ?? 0, d, path);
        const disp = `${d.name}::${it.name} (${it.value})`;
        if (d.isVarint) {
          const nb = VARINT_BYTES[d.baseType];
          if (d.isSigned) {
            const w = BigInt(nb * 8);
            const mask = (1n << w) - 1n;
            const zz = ((it.value << 1n) ^ (it.value >> (w - 1n))) & mask;
            writeVarUInt(zz, nb, path, `${d.name} : ${d.rawBaseType}`, `${disp} [zz=${zz}]`, color, shortLabel);
          } else {
            writeVarUInt(it.value, nb, path, `${d.name} : ${d.rawBaseType}`, disp, color, shortLabel);
          }
        } else {
          const mask = (1n << BigInt(d.width)) - 1n;
          pushSegment({
            path,
            shortLabel,
            role: "DATA",
            isControl: false,
            typeLabel: `${d.name} : ${d.rawBaseType}`,
            bitCount: d.width,
            rawBits: it.value & mask,
            valueDesc: disp,
            color,
          });
        }
        return;
      }
      if (d.kind === "flags") {
        if (typeof val === "boolean") {
          throw new Error(`OutOfRange: ${path}: expected bitmask integer for flags ${d.name}`);
        }
        const iv = toBigIntExact(val ?? 0, path);
        const hi = (1n << BigInt(d.width)) - 1n;
        if (iv < 0n || iv > hi || (iv & ~d.validMask) !== 0n) {
          throw new Error(`OutOfRange: ${path}: 0x${iv.toString(16)} has invalid bit(s) for flags ${d.name}`);
        }
        const names = d.items.filter((it) => (iv & (1n << BigInt(it.bit))) !== 0n).map((it) => it.name);
        pushSegment({
          path,
          shortLabel,
          role: "DATA",
          isControl: false,
          typeLabel: `${d.name} : ${d.rawBaseType}`,
          bitCount: d.width,
          rawBits: iv,
          valueDesc: names.length ? `${names.join(" | ")} (0x${iv.toString(16).toUpperCase()})` : "0",
          color,
        });
        return;
      }
      writeDecl(d, val, path);
      return;
    }

    const b = t.base;
    if (b === "bool") {
      if (val !== undefined && typeof val !== "boolean" && val !== 0 && val !== 1) {
        throw new Error(`OutOfRange: ${path}: expected boolean`);
      }
      const bv = Boolean(val);
      pushSegment({
        path,
        shortLabel,
        role: "DATA",
        isControl: false,
        typeLabel: "bool",
        bitCount: 1,
        rawBits: bv ? 1n : 0n,
        valueDesc: String(bv),
        color,
      });
      return;
    }
    if (b === "float16") {
      if (val !== undefined && typeof val !== "number") throw new Error(`OutOfRange: ${path}: expected number for float16`);
      const num = (val as number) ?? 0;
      const h = floatToF16Bits(num);
      const dec = f16BitsToFloat(h);
      pushSegment({
        path,
        shortLabel,
        role: "DATA",
        isControl: false,
        typeLabel: "float16",
        bitCount: 16,
        rawBits: BigInt(h),
        valueDesc: `${Number.isNaN(dec) ? "NaN" : Number(dec.toPrecision(5))} (0x${h.toString(16).toUpperCase().padStart(4, "0")})`,
        color,
      });
      return;
    }
    if (b === "float") {
      if (val !== undefined && typeof val !== "number") throw new Error(`OutOfRange: ${path}: expected number for float`);
      const num = (val as number) ?? 0;
      const u = f32ToBits(num);
      pushSegment({
        path,
        shortLabel,
        role: "DATA",
        isControl: false,
        typeLabel: "float",
        bitCount: 32,
        rawBits: BigInt(u),
        valueDesc: `${bitsToF32(u)} (0x${u.toString(16).toUpperCase().padStart(8, "0")})`,
        color,
      });
      return;
    }
    if (b === "double") {
      if (val !== undefined && typeof val !== "number") throw new Error(`OutOfRange: ${path}: expected number for double`);
      const num = (val as number) ?? 0;
      const u = f64ToBits(num);
      pushSegment({
        path,
        shortLabel,
        role: "DATA",
        isControl: false,
        typeLabel: "double",
        bitCount: 64,
        rawBits: u,
        valueDesc: `${num} (0x${u.toString(16).toUpperCase().padStart(16, "0")})`,
        color,
      });
      return;
    }
    if (b in VARINT_BYTES) {
      const nb = VARINT_BYTES[b];
      const w = BigInt(nb * 8);
      if (typeof val === "boolean") throw new Error(`OutOfRange: ${path}: expected integer`);
      const iv = toBigIntExact(val ?? 0, path);
      if (b.startsWith("u")) {
        writeVarUInt(iv, nb, path, b, `${iv} (0x${iv.toString(16).toUpperCase()})`, color, shortLabel);
      } else {
        const lo = -(1n << (w - 1n));
        const hi = (1n << (w - 1n)) - 1n;
        if (iv < lo || iv > hi) throw new Error(`OutOfRange: ${path}: ${iv} out of range for ${b}`);
        const mask = (1n << w) - 1n;
        const zz = ((iv << 1n) ^ (iv >> (w - 1n))) & mask;
        writeVarUInt(zz, nb, path, b, `${iv} (zz=${zz})`, color, shortLabel);
      }
      return;
    }
    if (b === "int") {
      if (typeof val === "boolean") throw new Error(`OutOfRange: ${path}: expected integer`);
      let iv = toBigIntExact(val ?? 0, path);
      if (iv < t.rangeMin! || iv > t.rangeMax!) {
        if (!t.clamped) throw new Error(`OutOfRange: ${path}: ${iv} outside [${t.rangeMin}, ${t.rangeMax}] for ${t.rawBase}`);
        iv = iv < t.rangeMin! ? t.rangeMin! : t.rangeMax!;
      }
      const enc = iv - t.rangeMin!;
      pushSegment({
        path,
        shortLabel,
        role: "DATA",
        isControl: false,
        typeLabel: t.rawBase,
        bitCount: t.rangeWidth!,
        rawBits: enc,
        valueDesc: `${iv} (enc=${enc})`,
        color,
      });
      return;
    }
    if (parseQnormPrim(b) !== null) {
      if (val !== undefined && typeof val !== "number") throw new Error(`OutOfRange: ${path}: expected number for ${t.rawBase}`);
      const num = (val as number) ?? 0;
      const q = quantizeQNormVal(t, num);
      if (q === null) throw new Error(`OutOfRange: ${path}: ${num} outside [${t.qnormMin}, ${t.qnormMax}] for ${t.rawBase}`);
      const dec = dequantizeQNormVal(t, q);
      if (t.qnormSymmetric) {
        const mask = (1n << BigInt(t.qnormWidth!)) - 1n;
        const m = (1 << (t.qnormWidth! - 1)) - 1;
        pushSegment({
          path,
          shortLabel,
          role: "DATA",
          isControl: false,
          typeLabel: t.rawBase,
          bitCount: t.qnormWidth!,
          rawBits: BigInt(q) & mask,
          valueDesc: `${Number(dec.toPrecision(5))} (q=${q}/${m})`,
          color,
        });
      } else {
        const m = (1 << t.qnormWidth!) - 1;
        pushSegment({
          path,
          shortLabel,
          role: "DATA",
          isControl: false,
          typeLabel: t.rawBase,
          bitCount: t.qnormWidth!,
          rawBits: BigInt(q),
          valueDesc: `${Number(dec.toPrecision(5))} (q=${q}/${m})`,
          color,
        });
      }
      return;
    }
    if (b === "fixed") {
      if (val !== undefined && typeof val !== "number") throw new Error(`OutOfRange: ${path}: expected number for ${t.rawBase}`);
      const num = (val as number) ?? 0;
      const q = quantizeFixedVal(t, num);
      if (q === null) throw new Error(`OutOfRange: ${path}: ${num} outside [${t.fixedMin}, ${t.fixedMax}] for ${t.rawBase}`);
      const dec = dequantizeFixedVal(t, q);
      pushSegment({
        path,
        shortLabel,
        role: "DATA",
        isControl: false,
        typeLabel: t.rawBase,
        bitCount: t.fixedWidth!,
        rawBits: BigInt(q),
        valueDesc: `${Number(dec.toPrecision(6))} (q=${q}/${t.fixedSteps})`,
        color,
      });
      return;
    }

    const fp = parseFixedPrim(b)!;
    if (fp.kind === "ubits") {
      if (typeof val === "boolean") throw new Error(`OutOfRange: ${path}: expected unsigned integer`);
      let iv = toBigIntExact(val ?? 0, path);
      const hi = (1n << BigInt(fp.width)) - 1n;
      if (iv < 0n || iv > hi) {
        if (!t.clamped) throw new Error(`OutOfRange: ${path}: ${iv} out of range for ${t.rawBase} [0..${hi}]`);
        iv = iv < 0n ? 0n : hi;
      }
      pushSegment({
        path,
        shortLabel,
        role: "DATA",
        isControl: false,
        typeLabel: t.rawBase,
        bitCount: fp.width,
        rawBits: iv,
        valueDesc: fp.width >= 8 ? `${iv} (0x${iv.toString(16).toUpperCase()})` : String(iv),
        color,
      });
    } else if (fp.kind === "sbits") {
      if (typeof val === "boolean") throw new Error(`OutOfRange: ${path}: expected signed integer`);
      let iv = toBigIntExact(val ?? 0, path);
      const lo = -(1n << BigInt(fp.width - 1));
      const hi = (1n << BigInt(fp.width - 1)) - 1n;
      if (iv < lo || iv > hi) {
        if (!t.clamped) throw new Error(`OutOfRange: ${path}: ${iv} out of range for ${t.rawBase} [${lo}..${hi}]`);
        iv = iv < lo ? lo : hi;
      }
      const mask = (1n << BigInt(fp.width)) - 1n;
      pushSegment({
        path,
        shortLabel,
        role: "DATA",
        isControl: false,
        typeLabel: t.rawBase,
        bitCount: fp.width,
        rawBits: iv & mask,
        valueDesc: String(iv),
        color,
      });
    }
  };

  const writeElem = (t: TypeRef, val: unknown, path: string, colorKey: string, shortLabel: string): void => {
    const color = colorForKey(colorKey, colorMap);
    if (t.elemOptional) {
      const present = val !== null && val !== undefined;
      const elemName = `${t.sparse ? "sparse " : ""}${t.clamped ? "clamped " : ""}${t.resolved ? t.resolved.name : t.rawBase}`;
      pushSegment({
        path,
        shortLabel: `${shortLabel}?`,
        role: "OPT",
        isControl: true,
        typeLabel: `optional ${elemName}`,
        bitCount: 1,
        rawBits: present ? 1n : 0n,
        valueDesc: present ? "1 (Some)" : "0 (None)",
        color,
      });
      if (!present) return;
      writeElem({ ...t, elemOptional: false }, val, path, colorKey, shortLabel);
      return;
    }
    if (t.sparse) {
      const isZero = isZeroBaseVal(t, val, path);
      pushSegment({
        path,
        shortLabel: `${shortLabel}~`,
        role: "SPARSE",
        isControl: true,
        typeLabel: `sparse ${t.resolved ? t.resolved.name : t.rawBase}`,
        bitCount: 1,
        rawBits: isZero ? 0n : 1n,
        valueDesc: isZero ? "0 (sparse zero)" : "1 (non-zero)",
        color,
      });
      if (isZero) return;
    }
    writeBase(t, val, path, colorKey, shortLabel);
  };

  const writeField = (
    t: TypeRef,
    val: unknown,
    path: string,
    colorKey: string,
    shortLabel: string,
    masked: boolean,
  ): void => {
    const color = colorForKey(colorKey, colorMap);
    if (t.optional) {
      const present = val !== null && val !== undefined;
      pushSegment({
        path,
        shortLabel: `${shortLabel}?`,
        role: "OPT",
        isControl: true,
        typeLabel: formatTypeDisplay(t),
        bitCount: 1,
        rawBits: present ? 1n : 0n,
        valueDesc: present ? "1 (Some)" : "0 (None)",
        color,
      });
      if (present) writeField({ ...t, optional: false }, val, path, colorKey, shortLabel, false);
      return;
    }

    const sz = t.arraySize ?? 0;

    if (t.base === "bytes") {
      let bytesArr = parseBytesInput(val ?? defaultFieldVal(t), path);
      if (t.arrayKind === "fixed") {
        if (bytesArr.length !== sz) throw new Error(`OutOfRange: ${path}: expected ${sz} bytes, got ${bytesArr.length}`);
      } else {
        if (t.truncated && bytesArr.length > sz) bytesArr = bytesArr.subarray(0, sz);
        const minLen = masked ? 1 : 0;
        if (bytesArr.length < minLen || bytesArr.length > sz) {
          throw new Error(`OutOfRange: ${path}: length ${bytesArr.length} outside [${minLen}..${sz}]`);
        }
        const lb = masked ? ceilLog2(sz) : ceilLog2(sz + 1);
        if (lb > 0) {
          const wireLen = masked ? bytesArr.length - 1 : bytesArr.length;
          pushSegment({
            path,
            shortLabel: `${shortLabel}.len`,
            role: "LEN",
            isControl: true,
            typeLabel: formatTypeDisplay(t),
            bitCount: lb,
            rawBits: BigInt(wireLen),
            valueDesc: masked ? `len=${bytesArr.length} (len-1=${wireLen})` : `len=${bytesArr.length}`,
            color,
          });
        }
      }
      if (bytesArr.length > 0) {
        const hexPreview =
          [...bytesArr.slice(0, 8)].map((x) => x.toString(16).toUpperCase().padStart(2, "0")).join(" ") +
          (bytesArr.length > 8 ? " …" : "");
        pushByteSpanSegment(
          {
            path,
            shortLabel,
            role: "DATA",
            isControl: false,
            typeLabel: formatTypeDisplay(t),
            valueDesc: `[${hexPreview}] (${bytesArr.length}B)`,
            color,
          },
          bytesArr,
        );
      }
      return;
    }

    if (t.base === "string") {
      const s = val ?? defaultFieldVal(t);
      if (typeof s !== "string") throw new Error(`OutOfRange: ${path}: expected string`);
      const bytesArr = utf8BytesTrunc(s, sz, t.truncated && t.arrayKind === "bounded", path);
      if (t.arrayKind === "fixed") {
        if (bytesArr.length !== sz) {
          throw new Error(`OutOfRange: ${path}: expected ${sz} UTF-8 bytes, got ${bytesArr.length}`);
        }
      } else {
        const minLen = masked ? 1 : 0;
        if (bytesArr.length < minLen || bytesArr.length > sz) {
          throw new Error(`OutOfRange: ${path}: UTF-8 byte length ${bytesArr.length} outside [${minLen}..${sz}]`);
        }
        const lb = masked ? ceilLog2(sz) : ceilLog2(sz + 1);
        if (lb > 0) {
          const wireLen = masked ? bytesArr.length - 1 : bytesArr.length;
          pushSegment({
            path,
            shortLabel: `${shortLabel}.len`,
            role: "LEN",
            isControl: true,
            typeLabel: formatTypeDisplay(t),
            bitCount: lb,
            rawBits: BigInt(wireLen),
            valueDesc: masked ? `len=${bytesArr.length} (len-1=${wireLen})` : `len=${bytesArr.length}`,
            color,
          });
        }
      }
      if (bytesArr.length > 0) {
        const decodedPreview = _utf8Dec.decode(bytesArr);
        pushByteSpanSegment(
          {
            path,
            shortLabel,
            role: "DATA",
            isControl: false,
            typeLabel: formatTypeDisplay(t),
            valueDesc: `${JSON.stringify(decodedPreview)} (${bytesArr.length}B)`,
            color,
          },
          bytesArr,
        );
      }
      return;
    }

    if (t.base === "ascii") {
      const s = val ?? defaultFieldVal(t);
      if (typeof s !== "string") throw new Error(`OutOfRange: ${path}: expected string for ascii`);
      const utf8Arr = utf8BytesTrunc(s, sz, t.truncated && t.arrayKind === "bounded", path);
      const effStr = t.arrayKind === "bounded" && t.truncated ? _utf8Dec.decode(utf8Arr) : s;
      const chars = Array.from(effStr);
      if (t.arrayKind === "fixed") {
        if (utf8Arr.length !== sz || chars.length !== sz) {
          throw new Error(
            `OutOfRange: ${path}: expected ${sz} UTF-8 bytes and ASCII chars, got ${utf8Arr.length} bytes / ${chars.length} chars`,
          );
        }
      } else {
        if (utf8Arr.length > sz) {
          throw new Error(`OutOfRange: ${path}: UTF-8 byte length ${utf8Arr.length} outside [0..${sz}]`);
        }
        const minLen = masked ? 1 : 0;
        if (chars.length < minLen || chars.length > sz) {
          throw new Error(`OutOfRange: ${path}: length ${chars.length} outside [${minLen}..${sz}]`);
        }
        const lb = masked ? ceilLog2(sz) : ceilLog2(sz + 1);
        if (lb > 0) {
          const wireLen = masked ? chars.length - 1 : chars.length;
          pushSegment({
            path,
            shortLabel: `${shortLabel}.len`,
            role: "LEN",
            isControl: true,
            typeLabel: formatTypeDisplay(t),
            bitCount: lb,
            rawBits: BigInt(wireLen),
            valueDesc: masked ? `len=${chars.length} (len-1=${wireLen})` : `len=${chars.length}`,
            color,
          });
        }
      }
      const cps: number[] = [];
      let outStr = "";
      for (let i = 0; i < chars.length; i++) {
        let cp = chars[i].codePointAt(0)!;
        if (cp < 0x20 || cp > 0x7e) {
          if (!t.clamped) {
            throw new Error(`OutOfRange: ${path}[${i}]: non-printable/non-ASCII codepoint U+${cp.toString(16).toUpperCase()}`);
          }
          cp = 0x3f;
        }
        cps.push(cp);
        outStr += String.fromCharCode(cp);
      }
      if (cps.length > 0) {
        pushAsciiSegment(
          {
            path,
            shortLabel,
            role: "DATA",
            isControl: false,
            typeLabel: formatTypeDisplay(t),
            valueDesc: `${JSON.stringify(outStr)} (${cps.length}×7b)`,
            color,
          },
          cps,
        );
      }
      return;
    }

    if (t.arrayKind === "bounded") {
      const rawArr = val ?? [];
      if (!Array.isArray(rawArr)) throw new Error(`OutOfRange: ${path}: expected Array`);
      const arr: unknown[] = t.truncated && rawArr.length > sz ? rawArr.slice(0, sz) : rawArr;
      const minLen = masked ? 1 : 0;
      if (arr.length < minLen || arr.length > sz) {
        throw new Error(`OutOfRange: ${path}: length ${arr.length} outside [${minLen}..${sz}]`);
      }
      const lb = masked ? ceilLog2(sz) : ceilLog2(sz + 1);
      if (lb > 0) {
        const wireLen = masked ? arr.length - 1 : arr.length;
        pushSegment({
          path,
          shortLabel: `${shortLabel}.len`,
          role: "LEN",
          isControl: true,
          typeLabel: formatTypeDisplay(t),
          bitCount: lb,
          rawBits: BigInt(wireLen),
          valueDesc: masked ? `len=${arr.length} (len-1=${wireLen})` : `len=${arr.length}`,
          color,
        });
      }
      for (let i = 0; i < arr.length; i++) writeElem(t, arr[i], `${path}[${i}]`, colorKey, `${shortLabel}[${i}]`);
      return;
    }

    if (t.arrayKind === "fixed") {
      const arr = val ?? defaultFieldVal(t);
      if (!Array.isArray(arr) || arr.length !== sz) {
        throw new Error(`OutOfRange: ${path}: expected fixed Array of length ${sz}`);
      }
      for (let i = 0; i < sz; i++) writeElem(t, arr[i], `${path}[${i}]`, colorKey, `${shortLabel}[${i}]`);
      return;
    }

    writeElem(t, val, path, colorKey, shortLabel);
  };

  let modeSummary: ModeSummary | null = null;

  function writeDecl(decl: PacketDecl, rawVal: unknown, pathPrefix: string): void {
    if (decl.kind === "union") {
      const { idx, variant, payload } = resolveUnionInput(rawVal, decl, pathPrefix || decl.name);
      const vPath = pathPrefix ? `${pathPrefix}.${variant.name}` : variant.name;
      const vColor = colorForKey(vPath, colorMap);
      if (decl.tagBits > 0) {
        pushSegment({
          path: pathPrefix || decl.name,
          shortLabel: `${decl.name}.tag`,
          role: "TAG",
          isControl: true,
          typeLabel: `union ${decl.name}`,
          bitCount: decl.tagBits,
          rawBits: BigInt(idx),
          valueDesc: `${variant.name} (tag=${idx})`,
          color: vColor,
        });
      }
      if (variant.type === null) {
        pushSegment({
          path: vPath,
          shortLabel: variant.name,
          role: "UNIT",
          isControl: false,
          typeLabel: "unit (0b)",
          bitCount: 0,
          rawBits: 0n,
          valueDesc: "unit (0 bits)",
          color: vColor,
        });
      } else {
        writeField(variant.type, payload, vPath, vPath, variant.name, false);
      }
      return;
    }

    if (
      rawVal !== undefined &&
      rawVal !== null &&
      (typeof rawVal !== "object" || Array.isArray(rawVal) || ArrayBuffer.isView(rawVal))
    ) {
      throw new Error(`OutOfRange: ${pathPrefix || decl.name}: expected plain object for ${decl.kind} ${decl.name}`);
    }
    const obj = (rawVal ?? {}) as Record<string, unknown>;
    const namedFields = decl.fields.filter((f) => f.kind === "field");
    const knownFields = new Set(namedFields.map((f) => f.name));
    for (const k of Object.keys(obj)) {
      if (k !== "$type" && !knownFields.has(k)) {
        const where = pathPrefix ? `${pathPrefix}.${k}` : k;
        throw new Error(
          `UnknownField: "${where}" is not a field of ${decl.kind} ${decl.name} (valid: ${namedFields.map((f) => f.name).join(", ") || "none"})`,
        );
      }
    }

    if (decl.kind === "message" && decl.maskBits > 0) {
      let mask = 0n;
      let saved = 0;
      const maskFields: Array<{ field: StructField; fPath: string; zero: boolean }> = [];
      for (const f of decl.fields) {
        if (f.kind !== "field") continue;
        const fPath = pathPrefix ? `${pathPrefix}.${f.name}` : f.name;
        colorForKey(fPath, colorMap);
        if (!f.maskable) continue;
        const zero = isZeroFieldVal(f.type!, obj[f.name], fPath);
        if (zero) saved += f.zeroBits;
        else {
          mask |= 1n << BigInt(f.maskIndex!);
          saved += f.maskedNonzeroSavings;
        }
        maskFields.push({ field: f, fPath, zero });
      }
      const maskWireBits = decl.maskBits === 1 ? 0 : decl.maskBits;
      let canonicalMasked: boolean;
      let netBitDelta: number;
      if (decl.maskBits === 1 && mask !== 0n) {
        canonicalMasked = false;
        netBitDelta = 0;
      } else if (decl.hasAlign) {
        const end0 = measureDeclEndBit(decl, obj, bits.length, false);
        const end1 = measureDeclEndBit(decl, obj, bits.length, true);
        canonicalMasked = end1 < end0;
        netBitDelta = end0 - end1;
      } else {
        canonicalMasked = decl.maskBits === 1 ? mask === 0n : saved > decl.maskBits;
        netBitDelta = saved - maskWireBits;
      }
      let useMasked: boolean;
      let forcedMode: "mode0" | "mode1" | null = null;
      if (modeOverride === "mode0") {
        useMasked = false;
        if (canonicalMasked) forcedMode = "mode0";
      } else if (modeOverride === "mode1") {
        if (decl.maskBits === 1 && mask !== 0n) {
          throw new Error(
            `Mode 1 unavailable: ${decl.name} has 1 maskable field (0-bit mask implies zero), which is currently non-zero`,
          );
        }
        useMasked = true;
        if (!canonicalMasked) forcedMode = "mode1";
      } else {
        useMasked = canonicalMasked;
      }

      if (!modeSummary) {
        modeSummary = {
          declName: decl.name,
          nested: Boolean(pathPrefix),
          isMessage: true,
          maskBits: decl.maskBits,
          maskWireBits,
          useMasked,
          canonicalMasked,
          forced: forcedMode !== null,
          forcedMode,
          netSavings: useMasked ? netBitDelta : 0,
          wouldSave: netBitDelta,
        };
      }

      const hdrValueDesc = useMasked
        ? forcedMode === "mode1"
          ? netBitDelta >= 0
            ? `Mode 1 (forced, saved ${netBitDelta}b)`
            : `Mode 1 (forced, +${-netBitDelta}b)`
          : `Mode 1 (saved ${netBitDelta}b)`
        : `Mode 0${forcedMode === "mode0" ? " (forced)" : ""}`;

      pushSegment({
        path: pathPrefix || decl.name,
        shortLabel: "hdr",
        role: "HDR",
        isControl: true,
        typeLabel: `message ${decl.name}`,
        bitCount: 1,
        rawBits: useMasked ? 1n : 0n,
        valueDesc: hdrValueDesc,
        color: null,
      });

      if (useMasked && decl.maskBits > 1) {
        const perBitInfo: SubBitInfo[] = maskFields.map((mf) => {
          const c = colorForKey(mf.fPath, colorMap);
          return {
            targetPath: mf.fPath,
            dotColor: c.solid,
            text: `mask[${mf.field.maskIndex}] → ${mf.fPath}: ${mf.zero ? `0 (omitted, saved ${mf.field.zeroBits}b)` : "1 (present)"}`,
          };
        });
        const activeCount = maskFields.filter((m) => !m.zero).length;
        pushSegment({
          path: pathPrefix || decl.name,
          shortLabel: "mask",
          role: "MASK",
          isControl: true,
          typeLabel: `${decl.maskBits}b mask`,
          bitCount: decl.maskBits,
          rawBits: mask,
          valueDesc: `${activeCount}/${decl.maskBits} active`,
          perBitInfo,
          color: null,
        });
      }

      let dirIdx = 0;
      for (const f of decl.fields) {
        if (f.kind === "reserved") {
          const rPath = pathPrefix ? `${pathPrefix}.(res#${dirIdx++})` : `(res#${dirIdx++})`;
          pushSegment({
            path: rPath,
            shortLabel: `res${f.reservedBits}`,
            role: "RES",
            isControl: false,
            isPad: true,
            typeLabel: `reserved ${f.reservedBits}`,
            bitCount: f.reservedBits!,
            rawBits: 0n,
            valueDesc: `${f.reservedBits} zero bit${f.reservedBits! > 1 ? "s" : ""}`,
            color: null,
          });
          continue;
        }
        if (f.kind === "bit" || f.kind === "byte") {
          const cPath = pathPrefix ? `${pathPrefix}.(${f.kind}#${dirIdx++})` : `(${f.kind}#${dirIdx++})`;
          const info = describeConstDirective(f, cPath);
          pushSegment({
            path: cPath,
            shortLabel: info.shortLabel,
            role: "CONST",
            isControl: true,
            typeLabel: info.typeLabel,
            bitCount: f.constBits!,
            rawBits: info.expectedRaw,
            valueDesc: info.valueDesc,
            perBitInfo: info.perBitInfo,
            color: null,
          });
          continue;
        }
        if (f.kind === "align") {
          const aPath = pathPrefix ? `${pathPrefix}.(aln${f.alignBits}#${dirIdx++})` : `(aln${f.alignBits}#${dirIdx++})`;
          const pad = (f.alignBits! - (bits.length % f.alignBits!)) % f.alignBits!;
          pushSegment({
            path: aPath,
            shortLabel: `aln${f.alignBits}`,
            role: "ALIGN",
            isControl: false,
            isPad: true,
            typeLabel: `align ${f.alignBits}`,
            bitCount: pad,
            rawBits: 0n,
            valueDesc: pad ? `${pad} zero bit${pad > 1 ? "s" : ""} (to mod ${f.alignBits})` : `aligned (mod ${f.alignBits})`,
            color: null,
          });
          continue;
        }
        const fPath = pathPrefix ? `${pathPrefix}.${f.name}` : f.name;
        const fColor = colorForKey(fPath, colorMap);
        if (useMasked && f.maskable && ((mask >> BigInt(f.maskIndex!)) & 1n) === 0n) {
          pushSegment({
            path: fPath,
            shortLabel: f.name,
            role: "OMITTED",
            isControl: false,
            isOmitted: true,
            typeLabel: formatTypeDisplay(f.type!),
            bitCount: 0,
            rawBits: 0n,
            valueDesc: `omitted (-${f.zeroBits}b)`,
            color: fColor,
          });
          continue;
        }
        writeField(f.type!, obj[f.name], fPath, fPath, f.name, useMasked && f.maskable);
      }
      return;
    }

    if (!pathPrefix && !modeSummary) {
      modeSummary = {
        declName: decl.name,
        nested: false,
        isMessage: decl.kind === "message",
        maskBits: 0,
        useMasked: false,
        netSavings: 0,
      };
    }
    let dirIdx = 0;
    for (const f of decl.fields) {
      if (f.kind === "reserved") {
        const rPath = pathPrefix ? `${pathPrefix}.(res#${dirIdx++})` : `(res#${dirIdx++})`;
        pushSegment({
          path: rPath,
          shortLabel: `res${f.reservedBits}`,
          role: "RES",
          isControl: false,
          isPad: true,
          typeLabel: `reserved ${f.reservedBits}`,
          bitCount: f.reservedBits!,
          rawBits: 0n,
          valueDesc: `${f.reservedBits} zero bit${f.reservedBits! > 1 ? "s" : ""}`,
          color: null,
        });
        continue;
      }
      if (f.kind === "bit" || f.kind === "byte") {
        const cPath = pathPrefix ? `${pathPrefix}.(${f.kind}#${dirIdx++})` : `(${f.kind}#${dirIdx++})`;
        const info = describeConstDirective(f, cPath);
        pushSegment({
          path: cPath,
          shortLabel: info.shortLabel,
          role: "CONST",
          isControl: true,
          typeLabel: info.typeLabel,
          bitCount: f.constBits!,
          rawBits: info.expectedRaw,
          valueDesc: info.valueDesc,
          perBitInfo: info.perBitInfo,
          color: null,
        });
        continue;
      }
      if (f.kind === "align") {
        const aPath = pathPrefix ? `${pathPrefix}.(aln${f.alignBits}#${dirIdx++})` : `(aln${f.alignBits}#${dirIdx++})`;
        const pad = (f.alignBits! - (bits.length % f.alignBits!)) % f.alignBits!;
        pushSegment({
          path: aPath,
          shortLabel: `aln${f.alignBits}`,
          role: "ALIGN",
          isControl: false,
          isPad: true,
          typeLabel: `align ${f.alignBits}`,
          bitCount: pad,
          rawBits: 0n,
          valueDesc: pad ? `${pad} zero bit${pad > 1 ? "s" : ""} (to mod ${f.alignBits})` : `aligned (mod ${f.alignBits})`,
          color: null,
        });
        continue;
      }
      const fPath = pathPrefix ? `${pathPrefix}.${f.name}` : f.name;
      writeField(f.type!, obj[f.name], fPath, fPath, f.name, false);
    }
  }

  writeDecl(rootDecl, rootValue, "");

  const payloadBits = bits.length;
  const padBits = (8 - (payloadBits % 8)) % 8;
  if (padBits > 0) {
    pushSegment({
      path: "(end pad)",
      shortLabel: "pad",
      role: "PAD",
      isControl: false,
      isPad: true,
      typeLabel: "zero pad",
      bitCount: padBits,
      rawBits: 0n,
      valueDesc: `${padBits} zero bit${padBits > 1 ? "s" : ""}`,
      color: null,
    });
  }

  const byteCount = bits.length / 8;
  const wireBytes = new Uint8Array(byteCount);
  for (let i = 0; i < bits.length; i++) if (bits[i].bit) wireBytes[i >>> 3] |= 1 << (i & 7);
  const controlBits = segments.filter((s) => s.isControl).reduce((acc, s) => acc + s.bitCount, 0);

  return {
    wireBytes,
    bits,
    segments,
    payloadBits,
    padBits,
    controlBits,
    dataBits: payloadBits - controlBits,
    modeSummary,
  };
}

export function decodeAnnotated(rootDecl: PacketDecl, wireInput: Uint8Array): DecodeResult {
  const totalBitsAvail = wireInput.length * 8;
  let bitPos = 0;
  const segments: AnnotatedSegment[] = [];
  const bits: AnnotatedBit[] = [];
  const colorMap = new Map<string, FieldColor>();

  const readRawBits = (count: number, label: string): bigint => {
    if (bitPos + count > totalBitsAvail) {
      throw new Error(
        `UnexpectedEof: needed ${count} bit${count === 1 ? "" : "s"} for ${label} at bit #${bitPos} (have ${totalBitsAvail}b)`,
      );
    }
    let val = 0n;
    for (let i = 0; i < count; i++) {
      const idx = bitPos + i;
      if ((wireInput[idx >>> 3] >>> (idx & 7)) & 1) val |= 1n << BigInt(i);
    }
    bitPos += count;
    return val;
  };

  const pushSegment = (
    seg: Omit<AnnotatedSegment, "id" | "startBit" | "streamBits">,
  ): number => {
    const id = segments.length;
    const startBit = bits.length;
    const count = seg.bitCount;
    const valBig = BigInt(seg.rawBits ?? 0n);
    const streamStr: number[] = [];
    for (let i = 0; i < count; i++) {
      const bit = Number((valBig >> BigInt(i)) & 1n);
      streamStr.push(bit);
      const subLabel = seg.perBitInfo ? seg.perBitInfo[i] : null;
      bits.push({
        index: startBit + i,
        bit,
        segId: id,
        isControl: seg.isControl,
        isPad: Boolean(seg.isPad),
        role: seg.role,
        path: seg.path,
        shortLabel: seg.shortLabel,
        color: seg.color,
        subInfo: subLabel,
      });
    }
    segments.push({ id, startBit, streamBits: streamStr.join(""), ...seg });
    return id;
  };

  const pushByteSpanSegment = (
    seg: Omit<AnnotatedSegment, "id" | "startBit" | "bitCount" | "streamBits">,
    byteArr: Uint8Array,
  ): void => {
    const id = segments.length;
    const startBit = bits.length;
    const streamChars: number[] = [];
    for (let bi = 0; bi < byteArr.length; bi++) {
      const byteVal = byteArr[bi];
      for (let k = 0; k < 8; k++) {
        const bit = (byteVal >>> k) & 1;
        streamChars.push(bit);
        bits.push({
          index: bits.length,
          bit,
          segId: id,
          isControl: false,
          isPad: false,
          role: "DATA",
          path: seg.path,
          shortLabel: seg.shortLabel,
          color: seg.color,
          subInfo: `${seg.path}[${bi}] = 0x${byteVal.toString(16).toUpperCase().padStart(2, "0")} (bit ${k})`,
        });
      }
    }
    segments.push({ id, startBit, bitCount: byteArr.length * 8, streamBits: streamChars.join(""), ...seg });
  };

  const pushAsciiSegment = (
    seg: Omit<AnnotatedSegment, "id" | "startBit" | "bitCount" | "streamBits">,
    cps: number[],
  ): void => {
    const id = segments.length;
    const startBit = bits.length;
    const streamChars: number[] = [];
    for (let ci = 0; ci < cps.length; ci++) {
      const cp = cps[ci];
      const chDesc = `'${String.fromCharCode(cp)}' (0x${cp.toString(16).toUpperCase().padStart(2, "0")})`;
      for (let k = 0; k < 7; k++) {
        const bit = (cp >>> k) & 1;
        streamChars.push(bit);
        bits.push({
          index: bits.length,
          bit,
          segId: id,
          isControl: false,
          isPad: false,
          role: "DATA",
          path: seg.path,
          shortLabel: seg.shortLabel,
          color: seg.color,
          subInfo: `${seg.path}[${ci}] = ${chDesc} (bit ${k})`,
        });
      }
    }
    segments.push({ id, startBit, bitCount: cps.length * 7, streamBits: streamChars.join(""), ...seg });
  };

  const readVarUInt = (
    maxB: number,
    path: string,
    typeLabel: string,
    color: FieldColor,
    shortLabel: string,
    formatVal: (u: bigint) => string,
  ): bigint => {
    let u = 0n;
    let rawBits = 0n;
    let bitLen = 0;
    for (let i = 0; i < maxB; i++) {
      const byteVal = readRawBits(8, path);
      rawBits |= byteVal << BigInt(bitLen);
      bitLen += 8;
      const chunk = byteVal & 0x7fn;
      const more = (byteVal & 0x80n) !== 0n;
      u |= chunk << BigInt(7 * i);
      if (!more) {
        if (i > 0 && chunk === 0n) {
          throw new Error(`InvalidVarint: ${path}: overlong LEB128 encoding`);
        }
        pushSegment({
          path,
          shortLabel,
          role: "DATA",
          isControl: false,
          typeLabel,
          bitCount: bitLen,
          rawBits,
          valueDesc: `${formatVal(u)} [LEB128 ${bitLen}b]`,
          color,
        });
        return u;
      }
    }
    const tail = readRawBits(maxB, path);
    if (tail === 0n) {
      throw new Error(`InvalidVarint: ${path}: overlong final LEB128 byte`);
    }
    rawBits |= tail << BigInt(bitLen);
    bitLen += maxB;
    u |= tail << BigInt(7 * maxB);
    pushSegment({
      path,
      shortLabel,
      role: "DATA",
      isControl: false,
      typeLabel,
      bitCount: bitLen,
      rawBits,
      valueDesc: `${formatVal(u)} [LEB128 ${bitLen}b]`,
      color,
    });
    return u;
  };

  let modeSummary: ModeSummary | null = null;

  const readBase = (t: TypeRef, path: string, colorKey: string, shortLabel: string): unknown => {
    const color = colorForKey(colorKey, colorMap);

    if (t.resolved) {
      const d = t.resolved;
      if (d.kind === "enum") {
        let rawVal: bigint;
        if (d.isVarint) {
          const nb = VARINT_BYTES[d.baseType];
          const u = readVarUInt(nb, path, `${d.name} : ${d.rawBaseType}`, color, shortLabel, (uv) => {
            const v = d.isSigned ? (uv >> 1n) ^ -(uv & 1n) : uv;
            const it = d.byVal.get(v);
            return it ? `${d.name}::${it.name} (${it.value})` : `INVALID (${v})`;
          });
          rawVal = d.isSigned ? (u >> 1n) ^ -(u & 1n) : u;
        } else {
          const raw = readRawBits(d.width, path);
          rawVal = d.isSigned ? signExtendBigInt(raw, d.width) : raw;
          const it = d.byVal.get(rawVal);
          if (!it) throw new Error(`InvalidEnum: ${path}: ${rawVal} is not a defined ${d.name} enumerator`);
          pushSegment({
            path,
            shortLabel,
            role: "DATA",
            isControl: false,
            typeLabel: `${d.name} : ${d.rawBaseType}`,
            bitCount: d.width,
            rawBits: raw,
            valueDesc: `${d.name}::${it.name} (${it.value})`,
            color,
          });
          return it.name;
        }
        const it = d.byVal.get(rawVal);
        if (!it) throw new Error(`InvalidEnum: ${path}: ${rawVal} is not a defined ${d.name} enumerator`);
        return it.name;
      }
      if (d.kind === "flags") {
        const raw = readRawBits(d.width, path);
        if ((raw & ~d.validMask) !== 0n) {
          throw new Error(`OutOfRange: ${path}: undefined bit(s) in flags ${d.name} (0x${raw.toString(16)})`);
        }
        const names = d.items.filter((it) => (raw & (1n << BigInt(it.bit))) !== 0n).map((it) => it.name);
        pushSegment({
          path,
          shortLabel,
          role: "DATA",
          isControl: false,
          typeLabel: `${d.name} : ${d.rawBaseType}`,
          bitCount: d.width,
          rawBits: raw,
          valueDesc: names.length ? `${names.join(" | ")} (0x${raw.toString(16).toUpperCase()})` : "0",
          color,
        });
        return d.width >= 32 ? raw : Number(raw);
      }
      return readDecl(d, path);
    }

    const b = t.base;
    if (b === "bool") {
      const raw = readRawBits(1, path);
      const bv = raw !== 0n;
      pushSegment({
        path,
        shortLabel,
        role: "DATA",
        isControl: false,
        typeLabel: "bool",
        bitCount: 1,
        rawBits: raw,
        valueDesc: String(bv),
        color,
      });
      return bv;
    }
    if (b === "float16") {
      const raw = readRawBits(16, path);
      const h = Number(raw);
      const dec = f16BitsToFloat(h);
      pushSegment({
        path,
        shortLabel,
        role: "DATA",
        isControl: false,
        typeLabel: "float16",
        bitCount: 16,
        rawBits: raw,
        valueDesc: `${Number.isNaN(dec) ? "NaN" : Number(dec.toPrecision(5))} (0x${h.toString(16).toUpperCase().padStart(4, "0")})`,
        color,
      });
      return dec;
    }
    if (b === "float") {
      const raw = readRawBits(32, path);
      const u = Number(raw);
      const dec = bitsToF32(u);
      pushSegment({
        path,
        shortLabel,
        role: "DATA",
        isControl: false,
        typeLabel: "float",
        bitCount: 32,
        rawBits: raw,
        valueDesc: `${dec} (0x${u.toString(16).toUpperCase().padStart(8, "0")})`,
        color,
      });
      return dec;
    }
    if (b === "double") {
      const raw = readRawBits(64, path);
      const dec = bitsToF64(raw);
      pushSegment({
        path,
        shortLabel,
        role: "DATA",
        isControl: false,
        typeLabel: "double",
        bitCount: 64,
        rawBits: raw,
        valueDesc: `${dec} (0x${raw.toString(16).toUpperCase().padStart(16, "0")})`,
        color,
      });
      return dec;
    }
    if (b in VARINT_BYTES) {
      const nb = VARINT_BYTES[b];
      if (b.startsWith("u")) {
        const u = readVarUInt(nb, path, b, color, shortLabel, (uv) => `${uv} (0x${uv.toString(16).toUpperCase()})`);
        return bigIntToJsVal(u);
      }
      const zz = readVarUInt(nb, path, b, color, shortLabel, (uv) => `${(uv >> 1n) ^ -(uv & 1n)} (zz=${uv})`);
      return bigIntToJsVal((zz >> 1n) ^ -(zz & 1n));
    }
    if (b === "int") {
      const raw = readRawBits(t.rangeWidth!, path);
      const span = t.rangeMax! - t.rangeMin!;
      if (raw > span) throw new Error(`OutOfRange: ${path}: encoded ${raw} > span ${span} for ${t.rawBase}`);
      const iv = t.rangeMin! + raw;
      pushSegment({
        path,
        shortLabel,
        role: "DATA",
        isControl: false,
        typeLabel: t.rawBase,
        bitCount: t.rangeWidth!,
        rawBits: raw,
        valueDesc: `${iv} (enc=${raw})`,
        color,
      });
      return bigIntToJsVal(iv);
    }
    if (parseQnormPrim(b) !== null) {
      const raw = readRawBits(t.qnormWidth!, path);
      if (t.qnormSymmetric) {
        const q = Number(signExtendBigInt(raw, t.qnormWidth!));
        if (q === -(1 << (t.qnormWidth! - 1))) {
          throw new Error(`OutOfRange: ${path}: forbidden minimum qnorm code ${q}`);
        }
        const m = (1 << (t.qnormWidth! - 1)) - 1;
        const dec = dequantizeQNormVal(t, q);
        pushSegment({
          path,
          shortLabel,
          role: "DATA",
          isControl: false,
          typeLabel: t.rawBase,
          bitCount: t.qnormWidth!,
          rawBits: raw,
          valueDesc: `${Number(dec.toPrecision(5))} (q=${q}/${m})`,
          color,
        });
        return dec;
      }
      const q = Number(raw);
      const m = (1 << t.qnormWidth!) - 1;
      const dec = dequantizeQNormVal(t, q);
      pushSegment({
        path,
        shortLabel,
        role: "DATA",
        isControl: false,
        typeLabel: t.rawBase,
        bitCount: t.qnormWidth!,
        rawBits: raw,
        valueDesc: `${Number(dec.toPrecision(5))} (q=${q}/${m})`,
        color,
      });
      return dec;
    }
    if (b === "fixed") {
      const raw = readRawBits(t.fixedWidth!, path);
      const q = Number(raw);
      if (q > t.fixedSteps!) throw new Error(`OutOfRange: ${path}: quantized ${q} > ${t.fixedSteps} for ${t.rawBase}`);
      const dec = dequantizeFixedVal(t, q);
      pushSegment({
        path,
        shortLabel,
        role: "DATA",
        isControl: false,
        typeLabel: t.rawBase,
        bitCount: t.fixedWidth!,
        rawBits: raw,
        valueDesc: `${Number(dec.toPrecision(6))} (q=${q}/${t.fixedSteps})`,
        color,
      });
      return dec;
    }

    const fp = parseFixedPrim(b);
    if (fp?.kind === "ubits") {
      const raw = readRawBits(fp.width, path);
      pushSegment({
        path,
        shortLabel,
        role: "DATA",
        isControl: false,
        typeLabel: t.rawBase,
        bitCount: fp.width,
        rawBits: raw,
        valueDesc: fp.width >= 8 ? `${raw} (0x${raw.toString(16).toUpperCase()})` : String(raw),
        color,
      });
      return bigIntToJsVal(raw);
    }
    if (fp?.kind === "sbits") {
      const raw = readRawBits(fp.width, path);
      const sv = signExtendBigInt(raw, fp.width);
      pushSegment({
        path,
        shortLabel,
        role: "DATA",
        isControl: false,
        typeLabel: t.rawBase,
        bitCount: fp.width,
        rawBits: raw,
        valueDesc: String(sv),
        color,
      });
      return bigIntToJsVal(sv);
    }
    throw new Error(`Unsupported base type ${b}`);
  };

  const readElem = (t: TypeRef, path: string, colorKey: string, shortLabel: string): unknown => {
    const color = colorForKey(colorKey, colorMap);
    if (t.elemOptional) {
      const raw = readRawBits(1, `${path}?`);
      const present = raw !== 0n;
      const elemName = `${t.sparse ? "sparse " : ""}${t.clamped ? "clamped " : ""}${t.resolved ? t.resolved.name : t.rawBase}`;
      pushSegment({
        path,
        shortLabel: `${shortLabel}?`,
        role: "OPT",
        isControl: true,
        typeLabel: `optional ${elemName}`,
        bitCount: 1,
        rawBits: raw,
        valueDesc: present ? "1 (Some)" : "0 (None)",
        color,
      });
      if (!present) return null;
      return readElem({ ...t, elemOptional: false }, path, colorKey, shortLabel);
    }
    if (t.sparse) {
      const raw = readRawBits(1, `${path}~`);
      const nonZero = raw !== 0n;
      pushSegment({
        path,
        shortLabel: `${shortLabel}~`,
        role: "SPARSE",
        isControl: true,
        typeLabel: `sparse ${t.resolved ? t.resolved.name : t.rawBase}`,
        bitCount: 1,
        rawBits: raw,
        valueDesc: nonZero ? "1 (non-zero)" : "0 (sparse zero)",
        color,
      });
      if (!nonZero) return zeroDecodedBase(t);
    }
    return readBase(t, path, colorKey, shortLabel);
  };

  const readField = (t: TypeRef, path: string, colorKey: string, shortLabel: string, masked: boolean): unknown => {
    const color = colorForKey(colorKey, colorMap);
    if (t.optional) {
      const raw = readRawBits(1, `${path}?`);
      const present = raw !== 0n;
      pushSegment({
        path,
        shortLabel: `${shortLabel}?`,
        role: "OPT",
        isControl: true,
        typeLabel: formatTypeDisplay(t),
        bitCount: 1,
        rawBits: raw,
        valueDesc: present ? "1 (Some)" : "0 (None)",
        color,
      });
      if (!present) return null;
      return readField({ ...t, optional: false }, path, colorKey, shortLabel, false);
    }

    const sz = t.arraySize ?? 0;

    if (t.base === "bytes") {
      let count = sz;
      if (t.arrayKind === "bounded") {
        const lb = masked ? ceilLog2(sz) : ceilLog2(sz + 1);
        const wireLen = lb > 0 ? Number(readRawBits(lb, `${path}.len`)) : 0;
        count = masked ? wireLen + 1 : wireLen;
        if (count > sz) throw new Error(`InvalidLength: ${path}: length ${count} > max ${sz}`);
        if (lb > 0) {
          pushSegment({
            path,
            shortLabel: `${shortLabel}.len`,
            role: "LEN",
            isControl: true,
            typeLabel: formatTypeDisplay(t),
            bitCount: lb,
            rawBits: BigInt(wireLen),
            valueDesc: masked ? `len=${count} (len-1=${wireLen})` : `len=${count}`,
            color,
          });
        }
      }
      const bytesArr = new Uint8Array(count);
      for (let i = 0; i < count; i++) bytesArr[i] = Number(readRawBits(8, `${path}[${i}]`));
      if (count > 0) {
        const hexPreview =
          [...bytesArr.slice(0, 8)].map((x) => x.toString(16).toUpperCase().padStart(2, "0")).join(" ") +
          (count > 8 ? " …" : "");
        pushByteSpanSegment(
          {
            path,
            shortLabel,
            role: "DATA",
            isControl: false,
            typeLabel: formatTypeDisplay(t),
            valueDesc: `[${hexPreview}] (${count}B)`,
            color,
          },
          bytesArr,
        );
      }
      return [...bytesArr].map((x) => x.toString(16).toUpperCase().padStart(2, "0")).join(" ");
    }

    if (t.base === "string") {
      let count = sz;
      if (t.arrayKind === "bounded") {
        const lb = masked ? ceilLog2(sz) : ceilLog2(sz + 1);
        const wireLen = lb > 0 ? Number(readRawBits(lb, `${path}.len`)) : 0;
        count = masked ? wireLen + 1 : wireLen;
        if (count > sz) throw new Error(`InvalidLength: ${path}: length ${count} > max ${sz}`);
        if (lb > 0) {
          pushSegment({
            path,
            shortLabel: `${shortLabel}.len`,
            role: "LEN",
            isControl: true,
            typeLabel: formatTypeDisplay(t),
            bitCount: lb,
            rawBits: BigInt(wireLen),
            valueDesc: masked ? `len=${count} (len-1=${wireLen})` : `len=${count}`,
            color,
          });
        }
      }
      const bytesArr = new Uint8Array(count);
      for (let i = 0; i < count; i++) bytesArr[i] = Number(readRawBits(8, `${path}[${i}]`));
      let str: string;
      try {
        str = _utf8Dec.decode(bytesArr);
      } catch {
        throw new Error(`OutOfRange: ${path}: invalid UTF-8 bytes`);
      }
      if (count > 0) {
        pushByteSpanSegment(
          {
            path,
            shortLabel,
            role: "DATA",
            isControl: false,
            typeLabel: formatTypeDisplay(t),
            valueDesc: `${JSON.stringify(str)} (${count}B)`,
            color,
          },
          bytesArr,
        );
      }
      return str;
    }

    if (t.base === "ascii") {
      let count = sz;
      if (t.arrayKind === "bounded") {
        const lb = masked ? ceilLog2(sz) : ceilLog2(sz + 1);
        const wireLen = lb > 0 ? Number(readRawBits(lb, `${path}.len`)) : 0;
        count = masked ? wireLen + 1 : wireLen;
        if (count > sz) throw new Error(`InvalidLength: ${path}: length ${count} > max ${sz}`);
        if (lb > 0) {
          pushSegment({
            path,
            shortLabel: `${shortLabel}.len`,
            role: "LEN",
            isControl: true,
            typeLabel: formatTypeDisplay(t),
            bitCount: lb,
            rawBits: BigInt(wireLen),
            valueDesc: masked ? `len=${count} (len-1=${wireLen})` : `len=${count}`,
            color,
          });
        }
      }
      const cps: number[] = [];
      let str = "";
      for (let i = 0; i < count; i++) {
        const cp = Number(readRawBits(7, `${path}[${i}]`));
        if (cp < 0x20 || cp > 0x7e) {
          throw new Error(`OutOfRange: ${path}[${i}]: non-printable ASCII 0x${cp.toString(16).toUpperCase()}`);
        }
        cps.push(cp);
        str += String.fromCharCode(cp);
      }
      if (cps.length > 0) {
        pushAsciiSegment(
          {
            path,
            shortLabel,
            role: "DATA",
            isControl: false,
            typeLabel: formatTypeDisplay(t),
            valueDesc: `${JSON.stringify(str)} (${cps.length}×7b)`,
            color,
          },
          cps,
        );
      }
      return str;
    }

    if (t.arrayKind === "bounded") {
      const lb = masked ? ceilLog2(sz) : ceilLog2(sz + 1);
      const wireLen = lb > 0 ? Number(readRawBits(lb, `${path}.len`)) : 0;
      const count = masked ? wireLen + 1 : wireLen;
      if (count > sz) throw new Error(`InvalidLength: ${path}: length ${count} > max ${sz}`);
      if (lb > 0) {
        pushSegment({
          path,
          shortLabel: `${shortLabel}.len`,
          role: "LEN",
          isControl: true,
          typeLabel: formatTypeDisplay(t),
          bitCount: lb,
          rawBits: BigInt(wireLen),
          valueDesc: masked ? `len=${count} (len-1=${wireLen})` : `len=${count}`,
          color,
        });
      }
      const arr: unknown[] = [];
      for (let i = 0; i < count; i++) arr.push(readElem(t, `${path}[${i}]`, colorKey, `${shortLabel}[${i}]`));
      return arr;
    }

    if (t.arrayKind === "fixed") {
      const arr: unknown[] = [];
      for (let i = 0; i < sz; i++) arr.push(readElem(t, `${path}[${i}]`, colorKey, `${shortLabel}[${i}]`));
      return arr;
    }

    return readElem(t, path, colorKey, shortLabel);
  };

  function readDecl(decl: PacketDecl, pathPrefix: string): unknown {
    if (decl.kind === "union") {
      const idx = decl.tagBits > 0 ? Number(readRawBits(decl.tagBits, `${decl.name}.tag`)) : 0;
      if (idx >= decl.variants.length) {
        throw new Error(`InvalidTag: ${pathPrefix || decl.name}: tag ${idx} >= ${decl.variants.length}`);
      }
      const variant = decl.variants[idx];
      const vPath = pathPrefix ? `${pathPrefix}.${variant.name}` : variant.name;
      const vColor = colorForKey(vPath, colorMap);
      if (decl.tagBits > 0) {
        pushSegment({
          path: pathPrefix || decl.name,
          shortLabel: `${decl.name}.tag`,
          role: "TAG",
          isControl: true,
          typeLabel: `union ${decl.name}`,
          bitCount: decl.tagBits,
          rawBits: BigInt(idx),
          valueDesc: `${variant.name} (tag=${idx})`,
          color: vColor,
        });
      }
      if (variant.type === null) {
        pushSegment({
          path: vPath,
          shortLabel: variant.name,
          role: "UNIT",
          isControl: false,
          typeLabel: "unit (0b)",
          bitCount: 0,
          rawBits: 0n,
          valueDesc: "unit (0 bits)",
          color: vColor,
        });
        return variant.name;
      }
      return { [variant.name]: readField(variant.type, vPath, vPath, variant.name, false) };
    }

    const out: Record<string, unknown> = {};
    if (decl.kind === "message" && decl.maskBits > 0) {
      const maskFields: Array<{ field: StructField; fPath: string }> = [];
      for (const f of decl.fields) {
        if (f.kind !== "field") continue;
        const fPath = pathPrefix ? `${pathPrefix}.${f.name}` : f.name;
        colorForKey(fPath, colorMap);
        if (f.maskable) maskFields.push({ field: f, fPath });
      }
      const hdr = readRawBits(1, `${pathPrefix || decl.name}.hdr`);
      const useMasked = hdr === 1n;
      let mask = 0n;
      let saved = 0;

      if (useMasked) {
        if (decl.maskBits > 1) mask = readRawBits(decl.maskBits, `${pathPrefix || decl.name}.mask`);
        for (const mf of maskFields) {
          const isZero = ((mask >> BigInt(mf.field.maskIndex!)) & 1n) === 0n;
          saved += isZero ? mf.field.zeroBits : mf.field.maskedNonzeroSavings;
        }
      }
      const maskWireBits = decl.maskBits === 1 ? 0 : decl.maskBits;
      const netBitDelta = saved - maskWireBits;

      if (!modeSummary) {
        modeSummary = {
          declName: decl.name,
          nested: Boolean(pathPrefix),
          isMessage: true,
          maskBits: decl.maskBits,
          maskWireBits,
          useMasked,
          canonicalMasked: useMasked,
          forced: false,
          netSavings: useMasked ? netBitDelta : 0,
          wouldSave: netBitDelta,
        };
      }

      pushSegment({
        path: pathPrefix || decl.name,
        shortLabel: "hdr",
        role: "HDR",
        isControl: true,
        typeLabel: `message ${decl.name}`,
        bitCount: 1,
        rawBits: hdr,
        valueDesc: useMasked
          ? decl.maskBits === 1
            ? "Mode 1 (0b mask)"
            : `Mode 1 (saved ${netBitDelta}b)`
          : "Mode 0",
        color: null,
      });

      if (useMasked && decl.maskBits > 1) {
        const perBitInfo: SubBitInfo[] = maskFields.map((mf) => {
          const c = colorForKey(mf.fPath, colorMap);
          const zero = ((mask >> BigInt(mf.field.maskIndex!)) & 1n) === 0n;
          return {
            targetPath: mf.fPath,
            dotColor: c.solid,
            text: `mask[${mf.field.maskIndex}] → ${mf.fPath}: ${zero ? `0 (omitted, saved ${mf.field.zeroBits}b)` : "1 (present)"}`,
          };
        });
        const activeCount = maskFields.filter((mf) => ((mask >> BigInt(mf.field.maskIndex!)) & 1n) !== 0n).length;
        pushSegment({
          path: pathPrefix || decl.name,
          shortLabel: "mask",
          role: "MASK",
          isControl: true,
          typeLabel: `${decl.maskBits}b mask`,
          bitCount: decl.maskBits,
          rawBits: mask,
          valueDesc: `${activeCount}/${decl.maskBits} active`,
          perBitInfo,
          color: null,
        });
      }

      let dirIdx = 0;
      for (const f of decl.fields) {
        if (f.kind === "reserved") {
          const rPath = pathPrefix ? `${pathPrefix}.(res#${dirIdx++})` : `(res#${dirIdx++})`;
          const raw = readRawBits(f.reservedBits!, rPath);
          if (raw !== 0n) throw new Error(`InvalidPadding: non-zero reserved bits in ${rPath}`);
          pushSegment({
            path: rPath,
            shortLabel: `res${f.reservedBits}`,
            role: "RES",
            isControl: false,
            isPad: true,
            typeLabel: `reserved ${f.reservedBits}`,
            bitCount: f.reservedBits!,
            rawBits: 0n,
            valueDesc: `${f.reservedBits} zero bit${f.reservedBits! > 1 ? "s" : ""}`,
            color: null,
          });
          continue;
        }
        if (f.kind === "bit" || f.kind === "byte") {
          const cPath = pathPrefix ? `${pathPrefix}.(${f.kind}#${dirIdx++})` : `(${f.kind}#${dirIdx++})`;
          const info = describeConstDirective(f, cPath);
          const raw = readRawBits(f.constBits!, cPath);
          if (raw !== info.expectedRaw) {
            throw new Error(
              `InvalidConstant: constant mismatch in ${cPath} (expected 0x${info.expectedRaw.toString(16).toUpperCase()}, got 0x${raw.toString(16).toUpperCase()})`,
            );
          }
          pushSegment({
            path: cPath,
            shortLabel: info.shortLabel,
            role: "CONST",
            isControl: true,
            typeLabel: info.typeLabel,
            bitCount: f.constBits!,
            rawBits: raw,
            valueDesc: info.valueDesc,
            perBitInfo: info.perBitInfo,
            color: null,
          });
          continue;
        }
        if (f.kind === "align") {
          const aPath = pathPrefix ? `${pathPrefix}.(aln${f.alignBits}#${dirIdx++})` : `(aln${f.alignBits}#${dirIdx++})`;
          const pad = (f.alignBits! - (bitPos % f.alignBits!)) % f.alignBits!;
          if (pad > 0) {
            const raw = readRawBits(pad, aPath);
            if (raw !== 0n) throw new Error(`InvalidPadding: non-zero alignment bits in ${aPath}`);
          }
          pushSegment({
            path: aPath,
            shortLabel: `aln${f.alignBits}`,
            role: "ALIGN",
            isControl: false,
            isPad: true,
            typeLabel: `align ${f.alignBits}`,
            bitCount: pad,
            rawBits: 0n,
            valueDesc: pad ? `${pad} zero bit${pad > 1 ? "s" : ""} (to mod ${f.alignBits})` : `aligned (mod ${f.alignBits})`,
            color: null,
          });
          continue;
        }
        const fPath = pathPrefix ? `${pathPrefix}.${f.name}` : f.name;
        const fColor = colorForKey(fPath, colorMap);
        if (useMasked && f.maskable && ((mask >> BigInt(f.maskIndex!)) & 1n) === 0n) {
          pushSegment({
            path: fPath,
            shortLabel: f.name,
            role: "OMITTED",
            isControl: false,
            isOmitted: true,
            typeLabel: formatTypeDisplay(f.type!),
            bitCount: 0,
            rawBits: 0n,
            valueDesc: `omitted (-${f.zeroBits}b)`,
            color: fColor,
          });
          out[f.name] = zeroDecodedField(f.type!);
          continue;
        }
        out[f.name] = readField(f.type!, fPath, fPath, f.name, useMasked && f.maskable);
      }
      return out;
    }

    if (!pathPrefix && !modeSummary) {
      modeSummary = {
        declName: decl.name,
        nested: false,
        isMessage: decl.kind === "message",
        maskBits: 0,
        useMasked: false,
        netSavings: 0,
      };
    }
    let dirIdx = 0;
    for (const f of decl.fields) {
      if (f.kind === "reserved") {
        const rPath = pathPrefix ? `${pathPrefix}.(res#${dirIdx++})` : `(res#${dirIdx++})`;
        const raw = readRawBits(f.reservedBits!, rPath);
        if (raw !== 0n) throw new Error(`InvalidPadding: non-zero reserved bits in ${rPath}`);
        pushSegment({
          path: rPath,
          shortLabel: `res${f.reservedBits}`,
          role: "RES",
          isControl: false,
          isPad: true,
          typeLabel: `reserved ${f.reservedBits}`,
          bitCount: f.reservedBits!,
          rawBits: 0n,
          valueDesc: `${f.reservedBits} zero bit${f.reservedBits! > 1 ? "s" : ""}`,
          color: null,
        });
        continue;
      }
      if (f.kind === "bit" || f.kind === "byte") {
        const cPath = pathPrefix ? `${pathPrefix}.(${f.kind}#${dirIdx++})` : `(${f.kind}#${dirIdx++})`;
        const info = describeConstDirective(f, cPath);
        const raw = readRawBits(f.constBits!, cPath);
        if (raw !== info.expectedRaw) {
          throw new Error(
            `InvalidConstant: constant mismatch in ${cPath} (expected 0x${info.expectedRaw.toString(16).toUpperCase()}, got 0x${raw.toString(16).toUpperCase()})`,
          );
        }
        pushSegment({
          path: cPath,
          shortLabel: info.shortLabel,
          role: "CONST",
          isControl: true,
          typeLabel: info.typeLabel,
          bitCount: f.constBits!,
          rawBits: raw,
          valueDesc: info.valueDesc,
          perBitInfo: info.perBitInfo,
          color: null,
        });
        continue;
      }
      if (f.kind === "align") {
        const aPath = pathPrefix ? `${pathPrefix}.(aln${f.alignBits}#${dirIdx++})` : `(aln${f.alignBits}#${dirIdx++})`;
        const pad = (f.alignBits! - (bitPos % f.alignBits!)) % f.alignBits!;
        if (pad > 0) {
          const raw = readRawBits(pad, aPath);
          if (raw !== 0n) throw new Error(`InvalidPadding: non-zero alignment bits in ${aPath}`);
        }
        pushSegment({
          path: aPath,
          shortLabel: `aln${f.alignBits}`,
          role: "ALIGN",
          isControl: false,
          isPad: true,
          typeLabel: `align ${f.alignBits}`,
          bitCount: pad,
          rawBits: 0n,
          valueDesc: pad ? `${pad} zero bit${pad > 1 ? "s" : ""} (to mod ${f.alignBits})` : `aligned (mod ${f.alignBits})`,
          color: null,
        });
        continue;
      }
      const fPath = pathPrefix ? `${pathPrefix}.${f.name}` : f.name;
      out[f.name] = readField(f.type!, fPath, fPath, f.name, false);
    }
    return out;
  }

  const decodedValue = readDecl(rootDecl, "");
  const payloadBits = bits.length;
  const padBits = (8 - (payloadBits % 8)) % 8;
  if (padBits > 0) {
    const padRaw = readRawBits(padBits, "(end pad)");
    if (padRaw !== 0n) {
      throw new Error(
        `InvalidPadding: non-zero trailing end-padding bits (0b${padRaw.toString(2).padStart(padBits, "0")})`,
      );
    }
    pushSegment({
      path: "(end pad)",
      shortLabel: "pad",
      role: "PAD",
      isControl: false,
      isPad: true,
      typeLabel: "zero pad",
      bitCount: padBits,
      rawBits: 0n,
      valueDesc: `${padBits} zero bit${padBits > 1 ? "s" : ""}`,
      color: null,
    });
  }

  const consumedBytes = bits.length / 8;
  const wireBytes = wireInput.slice(0, consumedBytes);
  const trailingBytes = wireInput.length - consumedBytes;
  const controlBits = segments.filter((s) => s.isControl).reduce((acc, s) => acc + s.bitCount, 0);

  return {
    wireBytes,
    trailingBytes,
    decodedValue,
    bits,
    segments,
    payloadBits,
    padBits,
    controlBits,
    dataBits: payloadBits - controlBits,
    modeSummary,
  };
}

function sampleLiteralForBase(t: TypeRef, idx = 0): string {
  if (t.resolved) {
    const d = t.resolved;
    if (d.kind === "enum") {
      const pick = d.items[Math.min(1, d.items.length - 1)];
      return `${d.name}.${pick.name}`;
    }
    if (d.kind === "flags") {
      return `${d.name}.${d.items[0].name}`;
    }
    if (d.kind === "union") {
      const v = d.variants.find((x) => x.type !== null) || d.variants[0];
      return v.type ? `{ ${v.name}: ${sampleLiteralForField(v.type, 0)} }` : JSON.stringify(v.name);
    }
    const named = d.fields.filter((f) => f.kind === "field");
    return `{ ${named.map((f, fi) => `${f.name}: ${sampleLiteralForField(f.type!, fi)}`).join(", ")} }`;
  }
  const b = t.base;
  if (b === "bool") return idx % 2 === 0 ? "true" : "false";
  if (b === "float16") return "23.5";
  if (b === "float") return "1.25";
  if (b === "double") return "42.5";
  if (b === "uint64") return "1024n";
  if (b === "int64") return "-512n";
  if (b === "uint32" || b === "uint16") return String(42 + idx * 10);
  if (b === "int32" || b === "int16") return String(-12 - idx * 5);
  if (b === "int") {
    const mid = (t.rangeMin! + t.rangeMax!) / 2n;
    return (
      bigIntToJsVal(mid).toString() +
      (mid > BigInt(Number.MAX_SAFE_INTEGER) || mid < BigInt(Number.MIN_SAFE_INTEGER) ? "n" : "")
    );
  }
  if (b === "fixed") {
    const q = Math.min(t.fixedSteps!, 1 + idx);
    return String(Number((t.fixedMin! + q * t.fixedStep!).toPrecision(6)));
  }
  if (parseQnormPrim(b) !== null) {
    const mid = (t.qnormMin! + t.qnormMax!) / 2;
    return String(Number((idx % 2 === 0 ? t.qnormMax! : mid).toPrecision(4)));
  }
  const fp = parseFixedPrim(b);
  if (fp) {
    if (fp.kind === "ubits") return String(Math.min(5 + idx * 3, fp.width >= 31 ? 255 : (1 << fp.width) - 1));
    if (fp.kind === "sbits") {
      const cap = fp.width >= 31 ? 127 : (1 << (fp.width - 1)) - 1;
      return String(Math.max(-cap, Math.min(cap, idx % 2 === 0 ? -3 : 7)));
    }
  }
  return "1";
}

function sampleLiteralForField(t: TypeRef, idx = 0): string {
  if (t.optional) return idx === 0 ? sampleLiteralForField({ ...t, optional: false }, idx) : "null";
  if (t.sparse && t.arrayKind === "none") return idx === 0 ? sampleLiteralForBase(t, idx) : "0";
  const sz = t.arraySize ?? 1;
  if (t.base === "bytes") {
    const n = t.arrayKind === "fixed" ? sz : Math.min(2, sz);
    const hex = Array.from({ length: n }, (_, i) => ((0xa0 + i * 17) & 0xff).toString(16).toUpperCase().padStart(2, "0")).join(" ");
    return JSON.stringify(hex);
  }
  if (t.base === "string" || t.base === "ascii") {
    const n = t.arrayKind === "fixed" ? sz : Math.min(4, sz);
    return JSON.stringify("ok01".repeat(Math.ceil(n / 4)).slice(0, n));
  }
  if (t.arrayKind === "fixed") {
    return `[${Array.from({ length: sz }, (_, i) => {
      if (t.elemOptional && i === 0) return "null";
      if (t.sparse && i !== (t.elemOptional ? 2 : 1)) return "0";
      return sampleLiteralForBase(t, i);
    }).join(", ")}]`;
  }
  if (t.arrayKind === "bounded") {
    const n = Math.min(3, sz);
    return `[${Array.from({ length: n }, (_, i) => {
      if (t.elemOptional && i === 0) return "null";
      if (t.sparse && i < n - 1) return "0";
      return sampleLiteralForBase(t, i);
    }).join(", ")}]`;
  }
  return sampleLiteralForBase(t, idx);
}

function sampleJsonForBase(t: TypeRef, idx = 0): unknown {
  if (t.resolved) {
    const d = t.resolved;
    if (d.kind === "enum") {
      const pick = d.items[Math.min(1, d.items.length - 1)];
      return pick.name;
    }
    if (d.kind === "flags") {
      const bitVal = 1n << BigInt(d.items[0].bit);
      return bitVal <= BigInt(Number.MAX_SAFE_INTEGER) ? Number(bitVal) : bitVal.toString();
    }
    if (d.kind === "union") {
      const v = d.variants.find((x) => x.type !== null) || d.variants[0];
      return v.type ? { [v.name]: sampleJsonForField(v.type, 0) } : v.name;
    }
    const obj: Record<string, unknown> = {};
    const named = d.fields.filter((f) => f.kind === "field");
    named.forEach((f, fi) => {
      obj[f.name] = sampleJsonForField(f.type!, fi);
    });
    return obj;
  }
  const b = t.base;
  if (b === "bool") return idx % 2 === 0;
  if (b === "float16") return 23.5;
  if (b === "float") return 1.25;
  if (b === "double") return 42.5;
  if (b === "uint64") return 1024;
  if (b === "int64") return -512;
  if (b === "uint32" || b === "uint16") return 42 + idx * 10;
  if (b === "int32" || b === "int16") return -12 - idx * 5;
  if (b === "int") {
    const mid = (t.rangeMin! + t.rangeMax!) / 2n;
    return mid >= BigInt(Number.MIN_SAFE_INTEGER) && mid <= BigInt(Number.MAX_SAFE_INTEGER)
      ? Number(mid)
      : mid.toString();
  }
  if (b === "fixed") {
    const q = Math.min(t.fixedSteps!, 1 + idx);
    return Number((t.fixedMin! + q * t.fixedStep!).toPrecision(6));
  }
  if (parseQnormPrim(b) !== null) {
    const mid = (t.qnormMin! + t.qnormMax!) / 2;
    return Number((idx % 2 === 0 ? t.qnormMax! : mid).toPrecision(4));
  }
  const fp = parseFixedPrim(b);
  if (fp) {
    if (fp.kind === "ubits") return Math.min(5 + idx * 3, fp.width >= 31 ? 255 : (1 << fp.width) - 1);
    if (fp.kind === "sbits") {
      const cap = fp.width >= 31 ? 127 : (1 << (fp.width - 1)) - 1;
      return Math.max(-cap, Math.min(cap, idx % 2 === 0 ? -3 : 7));
    }
  }
  return 1;
}

function sampleJsonForField(t: TypeRef, idx = 0): unknown {
  if (t.optional) return idx === 0 ? sampleJsonForField({ ...t, optional: false }, idx) : null;
  if (t.sparse && t.arrayKind === "none") return idx === 0 ? sampleJsonForBase(t, idx) : 0;
  const sz = t.arraySize ?? 1;
  if (t.base === "bytes") {
    const n = t.arrayKind === "fixed" ? sz : Math.min(2, sz);
    return Array.from({ length: n }, (_, i) => ((0xa0 + i * 17) & 0xff).toString(16).toUpperCase().padStart(2, "0")).join(" ");
  }
  if (t.base === "string" || t.base === "ascii") {
    const n = t.arrayKind === "fixed" ? sz : Math.min(4, sz);
    return "ok01".repeat(Math.ceil(n / 4)).slice(0, n);
  }
  if (t.arrayKind === "fixed") {
    return Array.from({ length: sz }, (_, i) => {
      if (t.elemOptional && i === 0) return null;
      if (t.sparse && i !== (t.elemOptional ? 2 : 1)) return 0;
      return sampleJsonForBase(t, i);
    });
  }
  if (t.arrayKind === "bounded") {
    const n = Math.min(3, sz);
    return Array.from({ length: n }, (_, i) => {
      if (t.elemOptional && i === 0) return null;
      if (t.sparse && i < n - 1) return 0;
      return sampleJsonForBase(t, i);
    });
  }
  return sampleJsonForBase(t, idx);
}

export function generateStarterJson(decl: PacketDecl): string {
  if (decl.kind === "union") {
    const v = decl.variants.find((x) => x.type !== null) ?? decl.variants[0];
    const sample = v.type ? { [v.name]: sampleJsonForField(v.type, 0) } : v.name;
    return JSON.stringify(sample, null, 2);
  }
  const obj: Record<string, unknown> = {};
  const named = decl.fields.filter((f) => f.kind === "field");
  named.forEach((f, i) => {
    obj[f.name] = sampleJsonForField(f.type!, i);
  });
  return JSON.stringify(obj, null, 2);
}

export function formatDecodedJson(val: unknown): string {
  return JSON.stringify(
    val,
    (_key, v) => (typeof v === "bigint" ? v.toString() : v),
    2,
  );
}

export function generateStarterJs(decl: PacketDecl): string {
  if (decl.kind === "union") {
    const lines = ["return {"];
    decl.variants.forEach((v, i) => {
      if (v.type === null) lines.push(`  ${JSON.stringify(v.name)}: ${JSON.stringify(v.name)},`);
      else lines.push(`  ${JSON.stringify(v.name)}: { ${v.name}: ${sampleLiteralForField(v.type, i)} },`);
    });
    lines.push("};");
    return lines.join("\n");
  }
  const named = decl.fields.filter((f) => f.kind === "field");
  if (decl.kind === "message" && decl.maskBits > 0) {
    const sparseLines: string[] = [];
    const fullLines: string[] = [];
    let kept = 0;
    named.forEach((f, i) => {
      fullLines.push(`    ${f.name}: ${sampleLiteralForField(f.type!, i)},`);
      if (!f.maskable || kept < Math.max(1, Math.floor(decl.maskBits / 2))) {
        sparseLines.push(`    ${f.name}: ${sampleLiteralForField(f.type!, i)},`);
        if (f.maskable) kept++;
      }
    });
    return ["return {", '  "Sparse": {', ...sparseLines, "  },", '  "Full": {', ...fullLines, "  },", "};"].join("\n");
  }
  return ["return {", ...named.map((f, i) => `  ${f.name}: ${sampleLiteralForField(f.type!, i)},`), "};"].join("\n");
}

export function formatDecodedJs(val: unknown, indent = 0): string {
  const pad = "  ".repeat(indent);
  const padIn = "  ".repeat(indent + 1);
  if (val === null) return "null";
  if (typeof val === "bigint") return `${val}n`;
  if (typeof val === "string") return JSON.stringify(val);
  if (typeof val === "number" || typeof val === "boolean") return String(val);
  if (Array.isArray(val)) {
    if (val.length === 0) return "[]";
    const prims = val.every((x) => x === null || typeof x !== "object");
    if (prims && val.length <= 16) return `[${val.map((x) => formatDecodedJs(x, 0)).join(", ")}]`;
    return `[\n${val.map((x) => `${padIn}${formatDecodedJs(x, indent + 1)}`).join(",\n")}\n${pad}]`;
  }
  const entries = Object.entries(val as Record<string, unknown>);
  if (entries.length === 0) return "{}";
  return `{\n${entries.map(([k, v]) => `${padIn}${k}: ${formatDecodedJs(v, indent + 1)}`).join(",\n")}\n${pad}}`;
}

const JS_RESERVED = new Set([
  "break", "case", "catch", "class", "const", "continue", "debugger", "default",
  "delete", "do", "else", "enum", "export", "extends", "false", "finally", "for",
  "function", "if", "implements", "import", "in", "instanceof", "interface", "let",
  "new", "null", "package", "private", "protected", "public", "return", "static",
  "super", "switch", "this", "throw", "true", "try", "typeof", "var", "void",
  "while", "with", "yield",
]);

function isValidJsParam(name: string): boolean {
  return /^[A-Za-z_$][A-Za-z0-9_$]*$/.test(name) && !JS_RESERVED.has(name);
}

export function buildJsScope(unit: CompiledUnit): { names: string[]; values: unknown[] } {
  const scope = new Map<string, unknown>();
  for (const c of unit.consts.values()) {
    if (isValidJsParam(c.name) && !scope.has(c.name)) scope.set(c.name, bigIntToJsVal(c.value));
  }
  for (const d of unit.types.values()) {
    if (d.kind === "enum") {
      const obj: Record<string, number | bigint> = {};
      for (const it of d.items) obj[it.name] = bigIntToJsVal(it.value);
      if (isValidJsParam(d.name)) scope.set(d.name, Object.freeze(obj));
    } else if (d.kind === "flags") {
      const obj: Record<string, number | bigint> = {};
      for (const it of d.items) {
        const bitVal = 1n << BigInt(it.bit);
        obj[it.name] = d.width >= 32 ? bitVal : Number(bitVal);
      }
      if (isValidJsParam(d.name)) scope.set(d.name, Object.freeze(obj));
    }
  }
  return { names: [...scope.keys()], values: [...scope.values()] };
}

export function isMultiInstanceMap(val: unknown, rootDecl: Decl): boolean {
  if (!val || typeof val !== "object" || Array.isArray(val) || ArrayBuffer.isView(val)) return false;
  const rec = val as Record<string, unknown>;
  const keys = Object.keys(rec);
  if (keys.length === 0) return false;
  if (rootDecl.kind === "union") {
    const vNames = new Set(rootDecl.variants.map((v) => v.name));
    if (keys.length === 1 && vNames.has(keys[0])) return false;
    if ("$variant" in rec || "tag" in rec) return false;
    return keys.every((k) => {
      const v = rec[k];
      return typeof v === "string" || (v !== null && typeof v === "object" && !Array.isArray(v));
    });
  }
  if (rootDecl.kind === "struct" || rootDecl.kind === "message") {
    const fNames = new Set(rootDecl.fields.filter((f) => f.kind === "field").map((f) => f.name));
    if (keys.some((k) => fNames.has(k))) return false;
    return keys.every((k) => {
      const v = rec[k];
      return v !== null && typeof v === "object" && !Array.isArray(v) && !ArrayBuffer.isView(v);
    });
  }
  return false;
}
