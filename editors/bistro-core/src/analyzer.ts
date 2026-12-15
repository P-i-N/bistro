import { ceilLog2, fnv1a32, hasLeadingZeroPrim, parseFixedPrim, parseQnormPrim } from "./math.ts";
import { parseBistroFile } from "./parser.ts";
import {
  FLOAT_BITS,
  LEB128_MAX_BITS,
  MAX_ARRAY_BOUND,
  MAX_FIELDS,
  MAX_MEMBERS,
  MAX_PACKET_BITS,
  MAX_PACKET_BYTES,
  MAX_UNION_VARIANTS,
  VARINT_BYTES,
  type CompiledUnit,
  type ConstDecl,
  type Decl,
  type Diagnostic,
  type FileLoader,
  type SchemaFile,
  type SourceRange,
  type StructField,
  type SymbolReference,
  type TypeRef,
} from "./types.ts";

const LOWER_SNAKE_RE = /^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$/;
const UPPER_CAMEL_RE = /^[A-Z][A-Za-z0-9]*$/;
const UPPER_SNAKE_RE = /^[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)*$/;

export function typeLenBits(t: TypeRef, masked = false): number {
  if (t.arrayKind !== "bounded" || t.arraySize === null) return 0;
  return masked ? ceilLog2(t.arraySize) : ceilLog2(t.arraySize + 1);
}

export function baseMinBits(t: TypeRef): number {
  if (t.resolved) return t.resolved.minBits;
  if (t.base === "bool") return 1;
  if (t.base === "bytes" || t.base === "string") return 8;
  if (t.base === "ascii") return 7;
  if (t.base === "int") return t.rangeWidth ?? 0;
  if (t.base === "fixed") return t.fixedWidth ?? 0;
  if (parseQnormPrim(t.base) !== null) return t.qnormWidth ?? 0;
  if (t.base in FLOAT_BITS) return FLOAT_BITS[t.base];
  if (t.base in VARINT_BYTES) return 8;
  const fp = parseFixedPrim(t.base);
  return fp ? fp.width : 0;
}

export function typeMinBits(t: TypeRef): number {
  if (t.optional) return 1;
  if (t.arrayKind === "bounded") return typeLenBits(t, false);
  const e = t.elemOptional || t.sparse ? 1 : baseMinBits(t);
  if (t.arrayKind === "fixed" && t.arraySize !== null) return t.arraySize * e;
  return e;
}

export function baseMaxBits(t: TypeRef): number {
  if (t.resolved) return t.resolved.maxBits;
  if (t.base === "bool") return 1;
  if (t.base === "bytes" || t.base === "string") return 8;
  if (t.base === "ascii") return 7;
  if (t.base === "int") return t.rangeWidth ?? 0;
  if (t.base === "fixed") return t.fixedWidth ?? 0;
  if (parseQnormPrim(t.base) !== null) return t.qnormWidth ?? 0;
  if (t.base in FLOAT_BITS) return FLOAT_BITS[t.base];
  if (t.base in LEB128_MAX_BITS) return LEB128_MAX_BITS[t.base];
  const fp = parseFixedPrim(t.base);
  return fp ? fp.width : 0;
}

export function typeMaxBits(t: TypeRef): number {
  const e = baseMaxBits(t) + (t.sparse ? 1 : 0) + (t.elemOptional ? 1 : 0);
  let b = e;
  if (t.arrayKind === "fixed" && t.arraySize !== null) b = t.arraySize * e;
  else if (t.arrayKind === "bounded" && t.arraySize !== null) b = typeLenBits(t, false) + t.arraySize * e;
  return b + (t.optional ? 1 : 0);
}

export function typeHasAlign(t: TypeRef): boolean {
  if (!t.resolved) return false;
  if (t.resolved.kind === "struct" || t.resolved.kind === "message" || t.resolved.kind === "union") {
    return t.resolved.hasAlign;
  }
  return false;
}

export function typeCanBeZero(t: TypeRef): boolean {
  if (t.optional || t.elemOptional || t.sparse || t.arrayKind === "bounded") return true;
  if (t.base === "ascii") return false;
  if (t.base === "int") {
    return t.rangeMin !== null && t.rangeMin !== undefined && t.rangeMax !== null && t.rangeMax !== undefined
      ? t.rangeMin <= 0n && t.rangeMax >= 0n
      : false;
  }
  if (parseQnormPrim(t.base) !== null) {
    return (t.qnormMin ?? 1) <= 0 && (t.qnormMax ?? -1) >= 0;
  }
  if (t.base === "fixed") {
    return (t.fixedMin ?? 1) <= 0 && (t.fixedMax ?? -1) >= 0;
  }
  if (!t.resolved) return true;
  if (t.resolved.kind === "union") return false;
  if (t.resolved.kind === "flags") return true;
  if (t.resolved.kind === "enum") return t.resolved.hasZero;
  return t.resolved.canBeZero;
}

export function baseZeroBits(t: TypeRef): number {
  if (t.resolved) {
    if (t.resolved.kind === "enum") return t.resolved.isVarint ? 8 : t.resolved.width;
    if (t.resolved.kind === "flags") return t.resolved.width;
    if (t.resolved.kind === "struct" || t.resolved.kind === "message") return t.resolved.zeroBits;
    return 0;
  }
  if (t.base === "bool") return 1;
  if (t.base === "bytes" || t.base === "string") return 8;
  if (t.base === "ascii") return 7;
  if (t.base === "int") return t.rangeWidth ?? 0;
  if (t.base === "fixed") return t.fixedWidth ?? 0;
  if (parseQnormPrim(t.base) !== null) return t.qnormWidth ?? 0;
  if (t.base in FLOAT_BITS) return FLOAT_BITS[t.base];
  if (t.base in VARINT_BYTES) return 8;
  const fp = parseFixedPrim(t.base);
  return fp ? fp.width : 0;
}

export function typeZeroBits(t: TypeRef): number {
  if (t.optional) return 1;
  if (t.arrayKind === "bounded") return typeLenBits(t, false);
  const e = t.elemOptional || t.sparse ? 1 : baseZeroBits(t);
  return t.arrayKind === "fixed" && t.arraySize !== null ? t.arraySize * e : e;
}

export function canonicalTypeSig(t: TypeRef): string {
  let sig: string;
  if (t.resolved) {
    const p: Record<Decl["kind"], string> = {
      enum: "E",
      flags: "F",
      struct: "S",
      message: "M",
      union: "U",
    };
    sig = `${p[t.resolved.kind]}(${t.resolved.fqn})`;
  } else if (t.base === "bool") sig = "b";
  else if (t.base === "bytes") sig = "bytes";
  else if (t.base === "string") sig = "str";
  else if (t.base === "ascii") sig = "asc";
  else if (t.base === "int") sig = `r(${t.rangeMin},${t.rangeMax})`;
  else if (parseQnormPrim(t.base) !== null) sig = `qn${t.qnormWidth}(${t.qnormMinHex},${t.qnormMaxHex})`;
  else if (t.base === "fixed") sig = `fx(${t.fixedMinDec},${t.fixedMaxDec},${t.fixedStepDec})`;
  else if (t.base in VARINT_BYTES) sig = `v${t.base.startsWith("u") ? "u" : "s"}${VARINT_BYTES[t.base] * 8}`;
  else if (t.base in FLOAT_BITS) sig = `f${FLOAT_BITS[t.base]}`;
  else {
    const fp = parseFixedPrim(t.base);
    sig = fp ? `${fp.kind === "ubits" ? "u" : "s"}${fp.width}` : `?(${t.base})`;
  }
  if (t.sparse) sig = `~${sig}`;
  if (t.elemOptional) sig = `(?${sig})`;
  if (t.arrayKind === "fixed") sig += `[${t.arraySize}]`;
  else if (t.arrayKind === "bounded") sig += `[..${t.arraySize}]`;
  if (t.optional) sig = `?${sig}`;
  return sig;
}

function canonicalMemberSig(f: StructField): string {
  if (f.kind === "reserved") return `_res:${f.reservedBits}`;
  if (f.kind === "align") return `_aln:${f.alignBits}`;
  if (f.kind === "bit") return `_bit:${(f.constValues ?? []).join("")}`;
  if (f.kind === "byte") {
    return `_byte:0x${(f.constValues ?? []).map((v) => v.toString(16).padStart(2, "0")).join("")}`;
  }
  return `${f.name}:${canonicalTypeSig(f.type!)}`;
}

export function computeCanonicalDesc(typeMap: Map<string, Decl>): string {
  const fqns = [...typeMap.keys()].sort((a, b) => (a < b ? -1 : a > b ? 1 : 0));
  const parts: string[] = [];
  for (const fqn of fqns) {
    const d = typeMap.get(fqn)!;
    if (d.kind === "enum") {
      const enumSig = d.isVarint
        ? `v${d.baseType.startsWith("u") ? "u" : "s"}${d.width}`
        : `${d.isSigned ? "s" : "u"}${d.width}`;
      const sortedItems = [...d.items].sort((a, b) => (a.value < b.value ? -1 : a.value > b.value ? 1 : 0));
      parts.push(`E:${fqn}:${enumSig}:${sortedItems.map((it) => `${it.name}=${it.value}`).join(",")};`);
    } else if (d.kind === "flags") {
      const sortedItems = [...d.items].sort((a, b) => a.bit - b.bit);
      parts.push(`F:${fqn}:u${d.width}:${sortedItems.map((it) => `${it.name}=${it.bit}`).join(",")};`);
    } else if (d.kind === "struct" || d.kind === "message") {
      const tag = d.kind === "struct" ? "S" : "M";
      parts.push(`${tag}:${fqn}:${d.fields.map(canonicalMemberSig).join(",")};`);
    } else if (d.kind === "union") {
      parts.push(
        `U:${fqn}:${d.variants.map((v) => `${v.name}:${v.type ? canonicalTypeSig(v.type) : "unit"}`).join(",")};`,
      );
    }
  }
  return parts.join("");
}

export function formatTypeDisplay(t: TypeRef): string {
  let base = t.rawBase || t.base;
  if (t.resolved) base = t.resolved.name;
  let arr = "";
  if (t.arrayKind === "fixed") arr = `[${t.arraySize}]`;
  else if (t.arrayKind === "bounded") arr = `[..${t.arraySize}]`;
  if (t.elemOptional || (t.parenthesizedElem && (t.sparse || t.clamped))) {
    const emods: string[] = [];
    if (t.elemOptional) emods.push("optional");
    if (t.sparse) emods.push("sparse");
    if (t.clamped) emods.push("clamped");
    const inner = emods.length ? `(${emods.join(" ")} ${base})` : `(${base})`;
    const omods: string[] = [];
    if (t.optional) omods.push("optional");
    if (t.truncated) omods.push("truncated");
    return (omods.length ? omods.join(" ") + " " : "") + inner + arr;
  }
  const mods: string[] = [];
  if (t.optional) mods.push("optional");
  if (t.sparse) mods.push("sparse");
  if (t.clamped) mods.push("clamped");
  if (t.truncated) mods.push("truncated");
  return (mods.length ? mods.join(" ") + " " : "") + base + arr;
}

export function formatBytesBits(bytes: number, bits: number): string {
  return `${bits} ${bits === 1 ? "bit" : "bits"} (${bytes} ${bytes === 1 ? "byte" : "bytes"})`;
}

export function formatBitRange(minBits: number, maxBits: number): string {
  if (minBits === maxBits) return `${maxBits} ${maxBits === 1 ? "bit" : "bits"}`;
  return `${minBits}..${maxBits} bits`;
}

export function formatByteBitRange(minBits: number, maxBits: number, alwaysShowBytes = true): string {
  const minBytes = Math.ceil(minBits / 8);
  const maxBytes = Math.ceil(maxBits / 8);
  const bitPart = formatBitRange(minBits, maxBits);
  if (!alwaysShowBytes) {
    return bitPart;
  }
  const bytePart =
    minBytes === maxBytes
      ? `${maxBytes} ${maxBytes === 1 ? "byte" : "bytes"}`
      : `${minBytes}..${maxBytes} bytes`;
  return `${bitPart} (${bytePart})`;
}

export function formatFieldWireSummary(f: StructField): string {
  if (f.kind === "reserved") {
    return `reserved ${formatBitRange(f.reservedBits ?? 0, f.reservedBits ?? 0)}`;
  }
  if (f.kind === "align") {
    const a = f.alignBits ?? 8;
    return `align ${a} bits (${formatBitRange(0, a - 1)})`;
  }
  if (f.kind === "bit") {
    const vals = f.constValues ?? [];
    const preview = vals.length <= 16 ? vals.join(", ") : `${vals.slice(0, 16).join(", ")}, …`;
    return `const bit [${preview}] (${formatBitRange(f.constBits ?? 0, f.constBits ?? 0)})`;
  }
  if (f.kind === "byte") {
    const vals = f.constValues ?? [];
    const hexes = vals.slice(0, 8).map((v) => `0x${v.toString(16).toUpperCase().padStart(2, "0")}`);
    const preview = vals.length <= 8 ? hexes.join(", ") : `${hexes.join(", ")}, …`;
    return `const byte [${preview}] (${formatByteBitRange(f.constBits ?? 0, f.constBits ?? 0)})`;
  }
  const t = f.type!;
  const parts: string[] = [];
  if (t.base === "int" && t.rangeSpan !== undefined) {
    const valCount = t.rangeSpan + 1n;
    const valLabel = valCount === 1n ? "1 value" : `${valCount} values`;
    parts.push(`${formatBitRange(f.minBits, f.maxBits)} (${valLabel})`);
  } else {
    parts.push(formatBitRange(f.minBits, f.maxBits));
  }
  if (t.base === "fixed" && t.fixedSteps !== undefined) {
    parts.push(`${t.fixedSteps} steps`);
  } else if (parseQnormPrim(t.base) !== null && t.qnormWidth) {
    parts.push(t.qnormSymmetric ? "sym" : "asym");
  } else if (t.base in LEB128_MAX_BITS && t.arrayKind === "none" && !t.optional && !t.elemOptional && !t.sparse) {
    parts.push("LEB128");
  }
  if (t.arrayKind === "bounded") {
    parts.push(`${typeLenBits(t, false)}b len`);
  }
  if (f.maskable) parts.push(`mask[${f.maskIndex}]`);
  return parts.join(" · ");
}

export interface CompileOptions {
  file?: string;
  loader?: FileLoader;
  /** Skip naming convention warnings if false (default true). */
  namingWarnings?: boolean;
}

function basenameOf(filePath: string): string {
  const parts = filePath.replace(/\\/g, "/").split("/");
  return parts[parts.length - 1] || filePath;
}

export function compileBistroProject(rootText: string, options: CompileOptions = {}): CompiledUnit {
  const rootFile = options.file ?? "<memory>";
  const loader = options.loader;
  const includeWarnings = options.namingWarnings !== false;

  const files = new Map<string, SchemaFile>();
  const diagnostics: Diagnostic[] = [];
  const references: SymbolReference[] = [];
  const loading: string[] = [];

  const loadFile = (filePath: string, overrideText?: string): SchemaFile | null => {
    if (files.has(filePath)) return files.get(filePath)!;
    if (loading.includes(filePath)) {
      return null;
    }
    const text = overrideText !== undefined ? overrideText : loader?.readFile(filePath) ?? null;
    if (text === null) return null;

    loading.push(filePath);
    const sf = parseBistroFile(text, filePath);
    diagnostics.push(...sf.diagnostics);

    for (const imp of sf.imports) {
      if (!loader) {
        diagnostics.push({
          severity: "error",
          message: `Cannot resolve import '${imp.path}' (no file loader configured)`,
          range: imp.pathRange,
          code: "import.unresolved",
        });
        continue;
      }
      const resolved = loader.resolveImport(imp.path, filePath);
      if (!resolved) {
        diagnostics.push({
          severity: "error",
          message: `Cannot resolve import '${imp.path}'`,
          range: imp.pathRange,
          code: "import.unresolved",
        });
        continue;
      }
      imp.resolvedFile = resolved;
      references.push({
        kind: "import",
        name: imp.path,
        range: imp.pathRange,
        targetFile: resolved,
      });
      if (loading.includes(resolved)) {
        const chain = [...loading, resolved].map(basenameOf).join(" -> ");
        diagnostics.push({
          severity: "error",
          message: `Cyclic import detected: ${chain}`,
          range: imp.pathRange,
          code: "import.cycle",
        });
        continue;
      }
      if (!files.has(resolved)) {
        const child = loadFile(resolved);
        if (!child) {
          diagnostics.push({
            severity: "error",
            message: `Cannot read imported file '${imp.path}'`,
            range: imp.pathRange,
            code: "import.unreadable",
          });
        }
      }
    }

    loading.pop();
    files.set(filePath, sf);
    return sf;
  };

  const root = loadFile(rootFile, rootText)!;

  // Index declarations & constants across all loaded files
  const allTypes = new Map<string, Decl>();
  const allConsts = new Map<string, ConstDecl>();
  const declFile = new Map<string, SchemaFile>();
  const constFile = new Map<string, SchemaFile>();

  for (const sf of files.values()) {
    for (const c of sf.consts) {
      if (allConsts.has(c.fqn) || allTypes.has(c.fqn)) {
        diagnostics.push({
          severity: "error",
          message: `Duplicate declaration '${c.fqn}'`,
          range: c.nameRange,
          code: "sem.duplicate-decl",
        });
        continue;
      }
      if (c.value < -(1n << 63n) || c.value > (1n << 64n) - 1n) {
        diagnostics.push({
          severity: "error",
          message: `Constant ${c.fqn} value ${c.value} out of 64-bit integer range`,
          range: c.range,
          code: "sem.const-range",
        });
      }
      allConsts.set(c.fqn, c);
      constFile.set(c.fqn, sf);
    }
    for (const d of sf.decls) {
      if (allTypes.has(d.fqn) || allConsts.has(d.fqn)) {
        diagnostics.push({
          severity: "error",
          message: `Duplicate declaration '${d.fqn}'`,
          range: d.nameRange,
          code: "sem.duplicate-decl",
        });
        continue;
      }
      allTypes.set(d.fqn, d);
      declFile.set(d.fqn, sf);
    }
  }

  function resolveSymbol<T extends Decl | ConstDecl>(
    ref: string,
    kindLabel: "type" | "const",
    range: SourceRange,
    sf: SchemaFile,
    table: Map<string, T>,
    ownerMap: Map<string, SchemaFile>,
    visibleFiles: Set<string>,
  ): T | null {
    if (ref.includes(".")) {
      const hit = table.get(ref);
      if (!hit) {
        diagnostics.push({
          severity: "error",
          message: `Unknown ${kindLabel} '${ref}'`,
          range,
          code: `sem.unknown-${kindLabel}`,
        });
        return null;
      }
      const owner = ownerMap.get(hit.fqn)!;
      if (!visibleFiles.has(owner.file)) {
        diagnostics.push({
          severity: "error",
          message: `${kindLabel === "type" ? "Type" : "Const"} '${hit.fqn}' is not visible in ${basenameOf(sf.file)} (missing import '${basenameOf(owner.file)}')`,
          range,
          code: "sem.not-visible",
        });
        return null;
      }
      references.push({
        kind: kindLabel,
        name: ref,
        range,
        targetFqn: hit.fqn,
        targetFile: owner.file,
        targetRange: hit.nameRange,
      });
      return hit;
    }

    const sameKey = sf.package ? `${sf.package}.${ref}` : ref;
    const samePkg = table.get(sameKey);
    if (samePkg && visibleFiles.has(ownerMap.get(samePkg.fqn)!.file)) {
      references.push({
        kind: kindLabel,
        name: ref,
        range,
        targetFqn: samePkg.fqn,
        targetFile: ownerMap.get(samePkg.fqn)!.file,
        targetRange: samePkg.nameRange,
      });
      return samePkg;
    }

    const matches: T[] = [];
    for (const item of table.values()) {
      if (item.name === ref && visibleFiles.has(ownerMap.get(item.fqn)!.file)) {
        matches.push(item);
      }
    }
    if (matches.length === 1) {
      const hit = matches[0];
      references.push({
        kind: kindLabel,
        name: ref,
        range,
        targetFqn: hit.fqn,
        targetFile: ownerMap.get(hit.fqn)!.file,
        targetRange: hit.nameRange,
      });
      return hit;
    }
    if (matches.length > 1) {
      const fqns = matches.map((m) => m.fqn).join(", ");
      diagnostics.push({
        severity: "error",
        message: `Ambiguous ${kindLabel} '${ref}' (matches: ${fqns}); qualify with package`,
        range,
        code: "sem.ambiguous-symbol",
      });
      return null;
    }
    if (samePkg) {
      const owner = ownerMap.get(samePkg.fqn)!;
      diagnostics.push({
        severity: "error",
        message: `${kindLabel === "type" ? "Type" : "Const"} '${samePkg.fqn}' is not visible in ${basenameOf(sf.file)} (missing import '${basenameOf(owner.file)}')`,
        range,
        code: "sem.not-visible",
      });
      return null;
    }
    diagnostics.push({
      severity: "error",
      message: `Unknown ${kindLabel} '${ref}'`,
      range,
      code: `sem.unknown-${kindLabel}`,
    });
    return null;
  }

  const validateType = (t: TypeRef, sf: SchemaFile, visibleFiles: Set<string>): void => {
    if (t.base === "uint8") t.base = "ubits8";
    else if (t.base === "int8") t.base = "sbits8";

    if (t.arrayKind !== "none") {
      if (t.boundRef !== null) {
        const c = resolveSymbol(
          t.boundRef,
          "const",
          t.boundRange || t.range,
          sf,
          allConsts,
          constFile,
          visibleFiles,
        );
        if (c) {
          t.resolvedBoundConst = c;
          t.arraySize = Number(c.value);
        }
      }
      if (
        t.arraySize === null ||
        !Number.isInteger(t.arraySize) ||
        t.arraySize < 1 ||
        t.arraySize > MAX_ARRAY_BOUND
      ) {
        if (t.boundRef === null || t.resolvedBoundConst) {
          diagnostics.push({
            severity: "error",
            message: `Array bound must be in 1..${MAX_ARRAY_BOUND}`,
            range: t.boundRange || t.range,
            code: "sem.array-bound",
          });
        }
        t.arraySize = Math.max(1, Math.min(MAX_ARRAY_BOUND, t.arraySize ?? 1));
      }
    }

    if (t.parenthesizedElem) {
      if (t.arrayKind === "none") {
        diagnostics.push({
          severity: "error",
          message: "Parenthesized element type requires an array bound ('[N]' or '[..Max]')",
          range: t.range,
          code: "sem.paren-requires-array",
        });
      } else if (t.base === "bytes" || t.base === "string" || t.base === "ascii") {
        diagnostics.push({
          severity: "error",
          message: `Parenthesized element type is not allowed on '${t.base}'`,
          range: t.range,
          code: "sem.paren-invalid-base",
        });
      }
    }

    if (t.truncated && t.arrayKind !== "bounded") {
      diagnostics.push({
        severity: "error",
        message: "'truncated' is only allowed on bounded '[..Max]' arrays/strings",
        range: t.range,
        code: "sem.invalid-modifier",
      });
    }

    if (t.base === "int") {
      if (t.rangeMinRef) {
        const c = resolveSymbol(
          t.rangeMinRef,
          "const",
          t.rangeMinRange || t.range,
          sf,
          allConsts,
          constFile,
          visibleFiles,
        );
        if (c) t.rangeMin = c.value;
      }
      if (t.rangeMaxRef) {
        const c = resolveSymbol(
          t.rangeMaxRef,
          "const",
          t.rangeMaxRange || t.range,
          sf,
          allConsts,
          constFile,
          visibleFiles,
        );
        if (c) t.rangeMax = c.value;
      }
      if (t.rangeMin === null || t.rangeMin === undefined || t.rangeMax === null || t.rangeMax === undefined) {
        t.rangeWidth = 1;
        t.rangeSpan = 1n;
        return;
      }
      if (t.rangeMin >= t.rangeMax) {
        diagnostics.push({
          severity: "error",
          message: `int<min, max> requires min < max (${t.rangeMin} >= ${t.rangeMax})`,
          range: t.range,
          code: "sem.int-range",
        });
        t.rangeWidth = 1;
        t.rangeSpan = 1n;
        return;
      }
      if (t.rangeMin < 0n) {
        if (t.rangeMin < -(1n << 63n) || t.rangeMax > (1n << 63n) - 1n) {
          diagnostics.push({
            severity: "error",
            message: "Signed int<min, max> bounds must fit in int64",
            range: t.range,
            code: "sem.int-range",
          });
        }
        t.rangeSigned = true;
      } else {
        if (t.rangeMax > (1n << 64n) - 1n) {
          diagnostics.push({
            severity: "error",
            message: "Unsigned int<min, max> bounds must fit in uint64",
            range: t.range,
            code: "sem.int-range",
          });
        }
        t.rangeSigned = false;
      }
      const span = t.rangeMax - t.rangeMin;
      const w = span === 0n ? 0 : span.toString(2).length;
      if (w < 1 || w > 64) {
        diagnostics.push({
          severity: "error",
          message: `int<${t.rangeMin}, ${t.rangeMax}> span requires ${w} bits (max 64)`,
          range: t.range,
          code: "sem.int-range",
        });
      }
      t.rangeWidth = Math.max(1, Math.min(64, w));
      t.rangeSpan = span;
      t.rawBase = `int<${t.rangeMin}, ${t.rangeMax}>`;
      return;
    }

    if (parseQnormPrim(t.base) !== null || t.base === "fixed") return;
    if (hasLeadingZeroPrim(t.base)) {
      diagnostics.push({
        severity: "error",
        message: `Invalid leading zero in bit-width type '${t.base}'`,
        range: t.baseRange,
        code: "sem.invalid-bitwidth",
      });
      return;
    }

    const fp = parseFixedPrim(t.base);
    if (fp) {
      const [lo, hi] = fp.kind === "ubits" ? [1, 64] : [2, 64];
      if (fp.width < lo || fp.width > hi) {
        diagnostics.push({
          severity: "error",
          message: `Invalid bit width in '${t.base}' (allowed ${fp.kind}${lo}..${fp.kind}${hi})`,
          range: t.baseRange,
          code: "sem.invalid-bitwidth",
        });
      }
      return;
    }

    if (t.base === "bytes" || t.base === "string" || t.base === "ascii") {
      if (t.arrayKind === "none") {
        diagnostics.push({
          severity: "error",
          message: `'${t.base}' requires a fixed or bounded length (${t.base}[N] or ${t.base}[..Max])`,
          range: t.range,
          code: "sem.missing-length",
        });
      }
      if (t.sparse) {
        diagnostics.push({
          severity: "error",
          message: `'sparse' is not allowed on '${t.base}'`,
          range: t.range,
          code: "sem.invalid-modifier",
        });
      }
      if (t.clamped && t.base !== "ascii") {
        diagnostics.push({
          severity: "error",
          message: `'clamped' is not allowed on '${t.base}'`,
          range: t.range,
          code: "sem.invalid-modifier",
        });
      }
      return;
    }

    if (t.base === "bool" || t.base in VARINT_BYTES || t.base in FLOAT_BITS) {
      if (t.clamped) {
        diagnostics.push({
          severity: "error",
          message: `'clamped' is not allowed on '${t.base}'`,
          range: t.range,
          code: "sem.invalid-modifier",
        });
      }
      return;
    }

    if (t.clamped) {
      diagnostics.push({
        severity: "error",
        message: `'clamped' is not allowed on user-defined type '${t.base}'`,
        range: t.range,
        code: "sem.invalid-modifier",
      });
    }

    const d = resolveSymbol(t.base, "type", t.baseRange, sf, allTypes, declFile, visibleFiles);
    if (d) {
      t.resolved = d;
      t.base = d.fqn;
    }
  };

  // Validate declarations & resolve references
  for (const sf of files.values()) {
    const visibleFiles = new Set<string>([sf.file]);
    for (const imp of sf.imports) {
      if (imp.resolvedFile) visibleFiles.add(imp.resolvedFile);
    }

    for (const d of sf.decls) {
      if (d.kind === "enum") {
        if (d.items.length === 0) {
          diagnostics.push({
            severity: "error",
            message: `Enum ${d.fqn} must have at least 1 enumerator`,
            range: d.nameRange,
            code: "sem.empty-enum",
          });
        }
        const lo = d.isSigned ? -(1n << BigInt(d.width - 1)) : 0n;
        const hi = d.isSigned ? (1n << BigInt(d.width - 1)) - 1n : (1n << BigInt(d.width)) - 1n;
        const names = new Set<string>();
        const vals = new Set<bigint>();
        let hasZero = false;
        d.byName = new Map();
        d.byVal = new Map();
        for (const it of d.items) {
          if (names.has(it.name)) {
            diagnostics.push({
              severity: "error",
              message: `Duplicate enumerator '${it.name}' in ${d.fqn}`,
              range: it.nameRange,
              code: "sem.duplicate-enumerator",
            });
          }
          if (vals.has(it.value)) {
            diagnostics.push({
              severity: "error",
              message: `Duplicate enum value ${it.value} in ${d.fqn}`,
              range: it.range,
              code: "sem.duplicate-enum-value",
            });
          }
          if (it.value < lo || it.value > hi) {
            diagnostics.push({
              severity: "error",
              message: `Enum value ${it.value} out of range for ${d.baseType} ([${lo}, ${hi}])`,
              range: it.range,
              code: "sem.enum-range",
            });
          }
          names.add(it.name);
          vals.add(it.value);
          d.byName.set(it.name, it);
          d.byVal.set(it.value, it);
          if (it.value === 0n) hasZero = true;
        }
        if (d.items.length > 0 && !hasZero) {
          diagnostics.push({
            severity: "error",
            message: `Enum ${d.fqn} must define an enumerator with value 0`,
            range: d.nameRange,
            code: "sem.enum-missing-zero",
          });
        }
        d.hasZero = hasZero;
      } else if (d.kind === "flags") {
        if (d.items.length === 0) {
          diagnostics.push({
            severity: "error",
            message: `Flags ${d.fqn} must have at least 1 flag entry`,
            range: d.nameRange,
            code: "sem.empty-flags",
          });
        }
        const names = new Set<string>();
        const bitsSet = new Set<number>();
        let mask = 0n;
        for (const it of d.items) {
          if (names.has(it.name)) {
            diagnostics.push({
              severity: "error",
              message: `Duplicate flag '${it.name}' in ${d.fqn}`,
              range: it.nameRange,
              code: "sem.duplicate-flag",
            });
          }
          if (it.bitBig < 0n || it.bitBig >= BigInt(d.width)) {
            diagnostics.push({
              severity: "error",
              message: `Flag '${it.name}' bit index ${it.bitBig} out of range for ${d.baseType} (0..${d.width - 1})`,
              range: it.range,
              code: "sem.flag-range",
            });
          } else {
            if (bitsSet.has(it.bit)) {
              diagnostics.push({
                severity: "error",
                message: `Duplicate bit index ${it.bit} in ${d.fqn}`,
                range: it.range,
                code: "sem.duplicate-flag-bit",
              });
            }
            bitsSet.add(it.bit);
            mask |= 1n << BigInt(it.bit);
          }
          names.add(it.name);
        }
        d.validMask = mask;
      } else if (d.kind === "struct" || d.kind === "message") {
        const named = d.fields.filter((f) => f.kind === "field");
        const label = d.kind === "message" ? "Message" : "Struct";
        if (named.length > MAX_FIELDS) {
          diagnostics.push({
            severity: "error",
            message: `${label} ${d.fqn} has ${named.length} named fields (max ${MAX_FIELDS})`,
            range: d.nameRange,
            code: "sem.max-fields",
          });
        }
        if (d.fields.length > MAX_MEMBERS) {
          diagnostics.push({
            severity: "error",
            message: `${label} ${d.fqn} has ${d.fields.length} members (max ${MAX_MEMBERS})`,
            range: d.nameRange,
            code: "sem.max-members",
          });
        }
        const seen = new Set<string>();
        for (const f of named) {
          if (seen.has(f.name)) {
            diagnostics.push({
              severity: "error",
              message: `Duplicate field '${f.name}' in ${d.fqn}`,
              range: f.nameRange,
              code: "sem.duplicate-field",
            });
          }
          seen.add(f.name);
          validateType(f.type!, sf, visibleFiles);
        }
        for (const f of d.fields) {
          if (f.kind !== "bit" && f.kind !== "byte") continue;
          const hi = f.kind === "bit" ? 1n : 255n;
          const resolvedVals: number[] = [];
          for (const item of f.constItems ?? []) {
            let iv = item.val;
            if (item.ref !== null) {
              const c = resolveSymbol(
                item.ref,
                "const",
                item.range,
                sf,
                allConsts,
                constFile,
                visibleFiles,
              );
              if (c) {
                item.resolvedConst = c;
                iv = c.value;
              }
            }
            if (iv === null) {
              resolvedVals.push(0);
              continue;
            }
            if (iv < 0n || iv > hi) {
              diagnostics.push({
                severity: "error",
                message: `'${f.kind}' value must be in 0..${hi}, got ${iv}`,
                range: item.range,
                code: `sem.${f.kind}-range`,
              });
              resolvedVals.push(0);
            } else {
              resolvedVals.push(Number(iv));
            }
          }
          f.constValues = resolvedVals;
          f.constBits = resolvedVals.length * (f.kind === "bit" ? 1 : 8);
          f.constNonzero = resolvedVals.some((v) => v !== 0);
          f.minBits = f.constBits;
          f.maxBits = f.constBits;
          f.zeroBits = f.constNonzero ? 0 : f.constBits;
        }
      } else if (d.kind === "union") {
        if (d.variants.length === 0) {
          diagnostics.push({
            severity: "error",
            message: `Union ${d.fqn} must have at least 1 variant`,
            range: d.nameRange,
            code: "sem.empty-union",
          });
        } else if (d.variants.length > MAX_UNION_VARIANTS) {
          diagnostics.push({
            severity: "error",
            message: `Union ${d.fqn} has ${d.variants.length} variants (max ${MAX_UNION_VARIANTS})`,
            range: d.nameRange,
            code: "sem.max-variants",
          });
        }
        const seen = new Set<string>();
        for (const v of d.variants) {
          if (seen.has(v.name)) {
            diagnostics.push({
              severity: "error",
              message: `Duplicate variant '${v.name}' in ${d.fqn}`,
              range: v.nameRange,
              code: "sem.duplicate-variant",
            });
          }
          seen.add(v.name);
          if (v.type) validateType(v.type, sf, visibleFiles);
        }
      }
    }
  }

  // Topological sort + cycle detection
  const vstate = new Map<string, number>();
  const topo: Decl[] = [];
  const cyclicFqns = new Set<string>();

  const depsOf = (d: Decl): Decl[] => {
    const out: Decl[] = [];
    if (d.kind === "struct" || d.kind === "message") {
      for (const f of d.fields) {
        if (f.kind === "field" && f.type?.resolved) out.push(f.type.resolved);
      }
    } else if (d.kind === "union") {
      for (const v of d.variants) {
        if (v.type?.resolved) out.push(v.type.resolved);
      }
    }
    return out;
  };

  const visit = (d: Decl): void => {
    const st = vstate.get(d.fqn) ?? 0;
    if (st === 2) return;
    if (st === 1) {
      if (!cyclicFqns.has(d.fqn)) {
        cyclicFqns.add(d.fqn);
        diagnostics.push({
          severity: "error",
          message: `Cyclic type dependency involving ${d.fqn}`,
          range: d.nameRange,
          code: "sem.cyclic-type",
        });
      }
      return;
    }
    vstate.set(d.fqn, 1);
    for (const dep of depsOf(d)) visit(dep);
    vstate.set(d.fqn, 2);
    topo.push(d);
  };

  for (const d of allTypes.values()) visit(d);

  const minEndBase = (t: TypeRef, p: number): number => {
    if (
      t.resolved &&
      (t.resolved.kind === "struct" || t.resolved.kind === "message" || t.resolved.kind === "union") &&
      t.resolved.minDeltaMod64.length > 0
    ) {
      return p + t.resolved.minDeltaMod64[p & 63];
    }
    return p + baseMinBits(t);
  };

  const minEndType = (t: TypeRef, p: number): number => {
    if (t.optional) return p + 1;
    if (t.arrayKind === "bounded") return p + typeLenBits(t, false);
    if (t.elemOptional || t.sparse) return p + (t.arrayKind === "fixed" ? (t.arraySize ?? 1) : 1);
    if (t.arrayKind === "fixed") {
      const sz = t.arraySize ?? 0;
      if (typeHasAlign(t)) {
        for (let i = 0; i < sz; i++) p = minEndBase(t, p);
        return p;
      }
      return p + sz * baseMinBits(t);
    }
    return minEndBase(t, p);
  };

  const maxEndBase = (t: TypeRef, p: number): number => {
    if (
      t.resolved &&
      (t.resolved.kind === "struct" || t.resolved.kind === "message" || t.resolved.kind === "union") &&
      t.resolved.maxDeltaMod64.length > 0
    ) {
      return p + t.resolved.maxDeltaMod64[p & 63];
    }
    return p + baseMaxBits(t);
  };

  const maxEndType = (t: TypeRef, p: number): number => {
    if (t.optional) p += 1;
    const sp = (t.elemOptional ? 1 : 0) + (t.sparse ? 1 : 0);
    if (t.arrayKind === "bounded") {
      const sz = t.arraySize ?? 0;
      p += typeLenBits(t, false);
      if (typeHasAlign(t)) {
        for (let i = 0; i < sz; i++) p = maxEndBase(t, p + sp);
      } else {
        p += sz * (sp + baseMaxBits(t));
      }
      return p;
    }
    if (t.arrayKind === "fixed") {
      const sz = t.arraySize ?? 0;
      if (typeHasAlign(t)) {
        for (let i = 0; i < sz; i++) p = maxEndBase(t, p + sp);
      } else {
        p += sz * (sp + baseMaxBits(t));
      }
      return p;
    }
    return maxEndBase(t, p + sp);
  };

  const zeroEndBase = (t: TypeRef, p: number): number => {
    if (
      t.resolved &&
      (t.resolved.kind === "struct" || t.resolved.kind === "message") &&
      t.resolved.zeroDeltaMod64.length > 0
    ) {
      return p + t.resolved.zeroDeltaMod64[p & 63];
    }
    return p + baseZeroBits(t);
  };

  const zeroEndType = (t: TypeRef, p: number): number => {
    if (t.optional) return p + 1;
    if (t.arrayKind === "bounded") return p + typeLenBits(t, false);
    if (t.elemOptional || t.sparse) return p + (t.arrayKind === "fixed" ? (t.arraySize ?? 1) : 1);
    if (t.arrayKind === "fixed") {
      const sz = t.arraySize ?? 0;
      if (typeHasAlign(t)) {
        for (let i = 0; i < sz; i++) p = zeroEndBase(t, p);
        return p;
      }
      return p + sz * baseZeroBits(t);
    }
    return zeroEndBase(t, p);
  };

  // Compute zero-ability, bit budgets, maskability, and per-type SchemaHash
  const reachable = new Map<string, Map<string, Decl>>();
  for (const d of topo) {
    if (d.kind === "struct" || d.kind === "message") {
      for (const f of d.fields) {
        if (f.kind !== "field" || !f.type) continue;
        if (f.type.arrayKind !== "none" && f.type.resolved && baseMaxBits(f.type) === 0) {
          diagnostics.push({
            severity: "error",
            message: `Array element type '${f.type.base}' cannot have 0 wire bits`,
            range: f.range,
            code: "sem.zero-width-array-elem",
          });
        }
        if (f.type.sparse) {
          const baseT: TypeRef = {
            ...f.type,
            arrayKind: "none",
            arraySize: null,
            boundRef: null,
            optional: false,
            elemOptional: false,
            parenthesizedElem: false,
            sparse: false,
            truncated: false,
          };
          if (!typeCanBeZero(baseT) || baseZeroBits(baseT) < 2) {
            diagnostics.push({
              severity: "error",
              message: `'sparse' element type in ${d.fqn}.${f.name} must be zeroable with >= 2 zero-form bits`,
              range: f.range,
              code: "sem.invalid-sparse",
            });
          }
        }
        f.minBits = typeMinBits(f.type);
        f.maxBits = typeMaxBits(f.type);
      }
    } else if (d.kind === "union") {
      for (const v of d.variants) {
        if (v.type && v.type.arrayKind !== "none" && v.type.resolved && baseMaxBits(v.type) === 0) {
          diagnostics.push({
            severity: "error",
            message: `Array element type '${v.type.base}' cannot have 0 wire bits`,
            range: v.range,
            code: "sem.zero-width-array-elem",
          });
        }
      }
    }

    const memberCanBeZero = (f: StructField): boolean => {
      if (f.kind === "bit" || f.kind === "byte") return !f.constNonzero;
      if (f.kind !== "field") return true;
      return typeCanBeZero(f.type!);
    };

    if (d.kind === "struct") {
      d.hasAlign = d.fields.some((f) => f.kind === "align" || (f.kind === "field" && typeHasAlign(f.type!)));
      d.canBeZero = d.fields.every(memberCanBeZero);
      for (const f of d.fields) {
        if (f.kind === "reserved") f.zeroBits = f.reservedBits!;
        else if (f.kind === "bit" || f.kind === "byte") f.zeroBits = f.constNonzero ? 0 : f.constBits!;
        else if (f.kind === "align") f.zeroBits = 0;
        else f.zeroBits = typeCanBeZero(f.type!) ? typeZeroBits(f.type!) : 0;
      }
      const minDeltas: number[] = [];
      const maxDeltas: number[] = [];
      const zeroDeltas: number[] = [];
      const states = d.hasAlign ? 64 : 1;
      for (let s = 0; s < states; s++) {
        let pMin = s;
        let p = s;
        let pz = s;
        for (const f of d.fields) {
          if (f.kind === "reserved") {
            pMin += f.reservedBits!;
            p += f.reservedBits!;
            pz += f.reservedBits!;
          } else if (f.kind === "bit" || f.kind === "byte") {
            pMin += f.constBits!;
            p += f.constBits!;
            if (d.canBeZero) pz += f.constBits!;
          } else if (f.kind === "align") {
            const mask = f.alignBits! - 1;
            pMin += (f.alignBits! - (pMin & mask)) & mask;
            p += (f.alignBits! - (p & mask)) & mask;
            pz += (f.alignBits! - (pz & mask)) & mask;
          } else {
            pMin = minEndType(f.type!, pMin);
            p = maxEndType(f.type!, p);
            if (d.canBeZero) pz = zeroEndType(f.type!, pz);
          }
        }
        minDeltas.push(pMin - s);
        maxDeltas.push(p - s);
        if (d.canBeZero) zeroDeltas.push(pz - s);
      }
      d.minDeltaMod64 = minDeltas.length === 1 ? Array(64).fill(minDeltas[0]) : minDeltas;
      d.minBits = d.minDeltaMod64[0];
      d.maxDeltaMod64 = maxDeltas.length === 1 ? Array(64).fill(maxDeltas[0]) : maxDeltas;
      d.maxBits = d.maxDeltaMod64[0];
      if (d.canBeZero) {
        d.zeroDeltaMod64 = zeroDeltas.length === 1 ? Array(64).fill(zeroDeltas[0]) : zeroDeltas;
        d.zeroBits = Math.min(...zeroDeltas);
      } else {
        d.zeroDeltaMod64 = [];
        d.zeroBits = 0;
      }
    } else if (d.kind === "message") {
      d.hasAlign = d.fields.some((f) => f.kind === "align" || (f.kind === "field" && typeHasAlign(f.type!)));
      d.canBeZero = d.fields.every(memberCanBeZero);
      let midx = 0;
      for (const f of d.fields) {
        if (f.kind === "reserved") {
          f.zeroBits = f.reservedBits!;
          f.maskable = false;
          f.maskIndex = null;
          f.maskedNonzeroSavings = 0;
        } else if (f.kind === "bit" || f.kind === "byte") {
          f.zeroBits = f.constNonzero ? 0 : f.constBits!;
          f.maskable = false;
          f.maskIndex = null;
          f.maskedNonzeroSavings = 0;
        } else if (f.kind === "align") {
          f.zeroBits = 0;
          f.maskable = false;
          f.maskIndex = null;
          f.maskedNonzeroSavings = 0;
        } else {
          const cz = typeCanBeZero(f.type!);
          f.zeroBits = cz ? typeZeroBits(f.type!) : 0;
          f.maskable = cz && f.zeroBits >= 2;
          f.maskIndex = f.maskable ? midx++ : null;
          const sz = f.type!.arraySize ?? 0;
          f.maskedNonzeroSavings =
            f.maskable && f.type!.arrayKind === "bounded" && sz > 0 && (sz & (sz - 1)) === 0 ? 1 : 0;
        }
      }
      d.maskBits = midx;
      const header = d.maskBits > 0 ? 1 : 0;
      const maskWire = d.maskBits === 1 ? 0 : d.maskBits;
      const minDeltas: number[] = [];
      const maxDeltas: number[] = [];
      const zeroDeltas: number[] = [];
      const states = d.hasAlign ? 64 : 1;
      for (let s = 0; s < states; s++) {
        let pMin0 = s + header;
        let pMin1 = s + 1 + maskWire;
        let p = s + header;
        let pz0 = s + header;
        let pz1 = s + 1 + maskWire;
        for (const f of d.fields) {
          if (f.kind === "reserved") {
            pMin0 += f.reservedBits!;
            pMin1 += f.reservedBits!;
            p += f.reservedBits!;
            pz0 += f.reservedBits!;
            pz1 += f.reservedBits!;
          } else if (f.kind === "bit" || f.kind === "byte") {
            pMin0 += f.constBits!;
            pMin1 += f.constBits!;
            p += f.constBits!;
            if (d.canBeZero) {
              pz0 += f.constBits!;
              pz1 += f.constBits!;
            }
          } else if (f.kind === "align") {
            const mask = f.alignBits! - 1;
            pMin0 += (f.alignBits! - (pMin0 & mask)) & mask;
            pMin1 += (f.alignBits! - (pMin1 & mask)) & mask;
            p += (f.alignBits! - (p & mask)) & mask;
            pz0 += (f.alignBits! - (pz0 & mask)) & mask;
            pz1 += (f.alignBits! - (pz1 & mask)) & mask;
          } else {
            pMin0 = minEndType(f.type!, pMin0);
            if (!f.maskable) pMin1 = minEndType(f.type!, pMin1);
            p = maxEndType(f.type!, p);
            if (d.canBeZero) {
              pz0 = zeroEndType(f.type!, pz0);
              if (!f.maskable) pz1 = zeroEndType(f.type!, pz1);
            }
          }
        }
        const pMin = d.maskBits === 0 ? pMin0 : Math.min(pMin0, pMin1);
        minDeltas.push(pMin - s);
        maxDeltas.push(p - s);
        if (d.canBeZero) {
          const pz = d.maskBits === 0 ? pz0 : Math.min(pz0, pz1);
          zeroDeltas.push(pz - s);
        }
      }
      d.minDeltaMod64 = minDeltas.length === 1 ? Array(64).fill(minDeltas[0]) : minDeltas;
      d.minBits = d.minDeltaMod64[0];
      d.maxDeltaMod64 = maxDeltas.length === 1 ? Array(64).fill(maxDeltas[0]) : maxDeltas;
      d.maxBits = d.maxDeltaMod64[0];
      if (d.canBeZero) {
        d.zeroDeltaMod64 = zeroDeltas.length === 1 ? Array(64).fill(zeroDeltas[0]) : zeroDeltas;
        d.zeroBits = Math.min(...zeroDeltas);
      } else {
        d.zeroDeltaMod64 = [];
        d.zeroBits = 0;
      }
    } else if (d.kind === "union") {
      d.hasAlign = d.variants.some((v) => v.type !== null && typeHasAlign(v.type));
      d.tagBits = ceilLog2(d.variants.length);
      const minDeltas: number[] = [];
      const maxDeltas: number[] = [];
      const states = d.hasAlign ? 64 : 1;
      for (let s = 0; s < states; s++) {
        const pTag = s + d.tagBits;
        const pMinEnd =
          d.variants.length > 0
            ? Math.min(...d.variants.map((v) => (v.type ? minEndType(v.type, pTag) : pTag)))
            : pTag;
        const pEnd =
          d.variants.length > 0
            ? Math.max(...d.variants.map((v) => (v.type ? maxEndType(v.type, pTag) : pTag)))
            : pTag;
        minDeltas.push(pMinEnd - s);
        maxDeltas.push(pEnd - s);
      }
      d.minDeltaMod64 = minDeltas.length === 1 ? Array(64).fill(minDeltas[0]) : minDeltas;
      d.minBits = d.minDeltaMod64[0];
      d.maxDeltaMod64 = maxDeltas.length === 1 ? Array(64).fill(maxDeltas[0]) : maxDeltas;
      d.maxBits = d.maxDeltaMod64[0];
    }

    d.minBytes = Math.ceil(d.minBits / 8);
    d.maxBytes = Math.ceil(d.maxBits / 8);
    if (d.kind !== "enum" && d.kind !== "flags" && d.maxBits > MAX_PACKET_BITS) {
      const kindName = d.kind[0].toUpperCase() + d.kind.slice(1);
      diagnostics.push({
        severity: "error",
        message: `${kindName} ${d.fqn} max wire size is ${d.maxBytes} bytes (${d.maxBits} bits), exceeding the ${MAX_PACKET_BYTES}-byte (${MAX_PACKET_BITS}-bit) packet limit`,
        range: d.nameRange,
        code: "sem.packet-limit",
      });
    }

    const closure = new Map<string, Decl>([[d.fqn, d]]);
    for (const dep of depsOf(d)) {
      const depReach = reachable.get(dep.fqn);
      if (depReach) {
        for (const [k, v] of depReach) closure.set(k, v);
      }
    }
    reachable.set(d.fqn, closure);
    d.schemaHash = fnv1a32(computeCanonicalDesc(closure));
  }

  // Semantic layout warnings
  for (const sf of files.values()) {
    for (const d of sf.decls) {
      if (d.kind === "message" && d.maskBits > 0) {
        for (const f of d.fields) {
          if (f.kind === "field") break;
          if (f.kind === "bit" || f.kind === "byte") {
            diagnostics.push({
              severity: "warning",
              message: `leading '${f.kind}' in message ${d.fqn} follows the 1-bit message mode header on the wire (not wire bit 0); use 'struct' for a fixed wire header`,
              range: f.range,
              code: "sem.leading-const-in-message",
            });
            break;
          }
        }
      }
    }
  }

  // Naming warnings (matching tools/bistroc.py _check_naming_warnings)
  if (includeWarnings) {
    for (const sf of files.values()) {
      if (sf.package && sf.packageRange) {
        for (const seg of sf.package.split(".")) {
          if (!LOWER_SNAKE_RE.test(seg)) {
            diagnostics.push({
              severity: "warning",
              message: `package segment '${seg}' should be lower_snake_case`,
              range: sf.packageRange,
              code: "naming.package",
            });
          }
        }
      }
      for (const c of sf.consts) {
        if (!UPPER_SNAKE_RE.test(c.name)) {
          diagnostics.push({
            severity: "warning",
            message: `const name '${c.name}' should be UPPER_SNAKE_CASE`,
            range: c.nameRange,
            code: "naming.const",
          });
        }
      }
      for (const d of sf.decls) {
        if (!UPPER_CAMEL_RE.test(d.name)) {
          diagnostics.push({
            severity: "warning",
            message: `${d.kind} name '${d.name}' should be CamelCase`,
            range: d.nameRange,
            code: "naming.type",
          });
        }
        if (d.kind === "enum") {
          for (const it of d.items) {
            if (!UPPER_SNAKE_RE.test(it.name)) {
              diagnostics.push({
                severity: "warning",
                message: `enum value '${it.name}' in ${d.fqn} should be UPPER_SNAKE_CASE`,
                range: it.nameRange,
                code: "naming.enum-item",
              });
            }
          }
        } else if (d.kind === "flags") {
          for (const it of d.items) {
            if (!UPPER_SNAKE_RE.test(it.name)) {
              diagnostics.push({
                severity: "warning",
                message: `flag '${it.name}' in ${d.fqn} should be UPPER_SNAKE_CASE`,
                range: it.nameRange,
                code: "naming.flag-item",
              });
            }
          }
        } else if (d.kind === "struct" || d.kind === "message") {
          for (const f of d.fields) {
            if (f.kind === "field" && !LOWER_SNAKE_RE.test(f.name)) {
              diagnostics.push({
                severity: "warning",
                message: `field '${f.name}' in ${d.fqn} should be lower_snake_case`,
                range: f.nameRange,
                code: "naming.field",
              });
            }
          }
        } else if (d.kind === "union") {
          for (const v of d.variants) {
            if (v.type === null) {
              if (!UPPER_CAMEL_RE.test(v.name)) {
                diagnostics.push({
                  severity: "warning",
                  message: `unit variant '${v.name}' in ${d.fqn} should be CamelCase`,
                  range: v.nameRange,
                  code: "naming.unit-variant",
                });
              }
            } else {
              if (!LOWER_SNAKE_RE.test(v.name)) {
                diagnostics.push({
                  severity: "warning",
                  message: `variant '${v.name}' in ${d.fqn} should be lower_snake_case`,
                  range: v.nameRange,
                  code: "naming.variant",
                });
              }
            }
          }
        }
      }
    }
  }

  const canonicalDesc = computeCanonicalDesc(allTypes);
  const schemaHash = fnv1a32(canonicalDesc);

  return {
    root,
    files,
    types: allTypes,
    consts: allConsts,
    topo,
    reachable,
    schemaHash,
    canonicalDesc,
    diagnostics,
    references,
  };
}
