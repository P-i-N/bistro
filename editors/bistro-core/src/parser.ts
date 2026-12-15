import { tokenizeBistro } from "./lexer.ts";
import {
  ceilLog2,
  f32BitsCanonHex,
  hasLeadingZeroPrim,
  normalizeDecimalStr,
  parseDecimalExact,
  parseFixedPrim,
  parseQnormPrim,
} from "./math.ts";
import {
  KEYWORDS,
  LEB128_MAX_BITS,
  MODIFIER_KEYWORDS,
  RESERVED_BASES,
  VALID_ALIGNMENTS,
  VARINT_BYTES,
  type CommentToken,
  type ConstDecl,
  type ConstDirectiveItem,
  type Decl,
  type Diagnostic,
  type EnumDecl,
  type EnumItem,
  type FlagsDecl,
  type FlagsItem,
  type ImportStmt,
  type MessageDecl,
  type SchemaFile,
  type SourceRange,
  type StructDecl,
  type StructField,
  type Token,
  type TypeRef,
  type UnionDecl,
  type UnionVariant,
} from "./types.ts";

class ParseBail extends Error {}

function isBuiltinBase(base: string): boolean {
  return RESERVED_BASES.has(base) || parseFixedPrim(base) !== null || parseQnormPrim(base) !== null;
}

function spanRange(a: SourceRange, b: SourceRange): SourceRange {
  return { file: a.file, start: a.start, end: b.end };
}

function attachDocComment(comments: CommentToken[], startLine: number): string | undefined {
  const lines: string[] = [];
  let expectedLine = startLine - 1;
  for (let i = comments.length - 1; i >= 0; i--) {
    const c = comments[i];
    if (c.range.end.line === expectedLine) {
      lines.unshift(c.text);
      expectedLine = c.range.start.line - 1;
    } else if (c.range.end.line < expectedLine) {
      break;
    }
  }
  const joined = lines.filter((s) => s.length > 0).join("\n").trim();
  return joined.length > 0 ? joined : undefined;
}

export function parseBistroFile(text: string, file = "<memory>"): SchemaFile {
  const { tokens, comments, diagnostics } = tokenizeBistro(text, file);
  let pos = 0;

  const peek = (off = 0): Token => tokens[Math.min(pos + off, tokens.length - 1)];
  const prev = (): Token => tokens[Math.max(0, pos - 1)];
  const advance = (): Token => {
    const t = tokens[pos];
    if (pos < tokens.length - 1) pos++;
    return t;
  };

  const addError = (message: string, range: SourceRange, code?: string): void => {
    diagnostics.push({ severity: "error", message, range, code });
  };

  const expect = (kind: string, val?: string): Token => {
    const tok = peek();
    if (tok.kind !== kind || (val !== undefined && tok.value !== val)) {
      const want = val !== undefined ? `'${val}'` : kind;
      addError(`Expected ${want}, got '${tok.value || tok.kind}'`, tok.range, "parse.expected");
      throw new ParseBail();
    }
    return advance();
  };

  const syncTo = (stopKinds: Set<string>, topLevelKeywords?: Set<string>): void => {
    while (peek().kind !== "EOF") {
      const tok = peek();
      if (stopKinds.has(tok.kind)) {
        if (tok.kind === ";") advance();
        return;
      }
      if (topLevelKeywords && tok.kind === "IDENT" && topLevelKeywords.has(tok.value)) {
        return;
      }
      advance();
    }
  };

  const parseBigUInt = (): { val: bigint; range: SourceRange } => {
    const tok = expect("INT");
    const clean = tok.value.replace(/_/g, "");
    if (!/^(?:0|[1-9][0-9]*|0[xX][0-9a-fA-F]+|0[bB][01]+)$/.test(clean)) {
      addError(`Invalid integer literal '${tok.value}'`, tok.range, "parse.invalid-int");
      return { val: 0n, range: tok.range };
    }
    try {
      return { val: BigInt(clean), range: tok.range };
    } catch {
      addError(`Invalid integer literal '${tok.value}'`, tok.range, "parse.invalid-int");
      return { val: 0n, range: tok.range };
    }
  };

  const parseBigInt = (): { val: bigint; range: SourceRange } => {
    let negTok: Token | null = null;
    if (peek().kind === "-") negTok = advance();
    const u = parseBigUInt();
    return {
      val: negTok ? -u.val : u.val,
      range: negTok ? spanRange(negTok.range, u.range) : u.range,
    };
  };

  const parseDecimalTok = (): {
    dec: { coeff: bigint; scale: number; num: number };
    range: SourceRange;
  } => {
    let negTok: Token | null = null;
    if (peek().kind === "-") negTok = advance();
    const tok = peek();
    if (tok.kind !== "INT" && tok.kind !== "FLOAT") {
      addError(`Expected number, got '${tok.value || tok.kind}'`, tok.range, "parse.expected-number");
      throw new ParseBail();
    }
    advance();
    const range = negTok ? spanRange(negTok.range, tok.range) : tok.range;
    if (tok.kind === "INT" && /^0[xXbB]/.test(tok.value)) {
      const label = /^0[bB]/.test(tok.value) ? "Binary" : "Hex";
      addError(`${label} literal '${tok.value}' not allowed here`, tok.range, "parse.hex-not-allowed");
      return { dec: { coeff: 0n, scale: 0, num: 0 }, range };
    }
    const parsed = parseDecimalExact((negTok ? "-" : "") + tok.value);
    if ("error" in parsed) {
      addError(parsed.error, range, "parse.invalid-decimal");
      return { dec: { coeff: 0n, scale: 0, num: 0 }, range };
    }
    return { dec: parsed, range };
  };

  const parseQualIdent = (): { name: string; range: SourceRange } => {
    const first = expect("IDENT");
    const parts = [first.value];
    let lastRange = first.range;
    while (peek().kind === ".") {
      advance();
      const next = expect("IDENT");
      parts.push(next.value);
      lastRange = next.range;
    }
    return { name: parts.join("."), range: spanRange(first.range, lastRange) };
  };

  const parseBound = (): { val: bigint | null; ref: string | null; range: SourceRange } => {
    if (peek().kind === "INT" || peek().kind === "-") {
      const b = parseBigInt();
      return { val: b.val, ref: null, range: b.range };
    }
    const r = parseQualIdent();
    return { val: null, ref: r.name, range: r.range };
  };

  const expectDeclName = (kind: string): Token => {
    const tok = expect("IDENT");
    if (KEYWORDS.has(tok.value) || isBuiltinBase(tok.value) || hasLeadingZeroPrim(tok.value)) {
      addError(
        `Invalid ${kind} name '${tok.value}' (reserved keyword or built-in type)`,
        tok.range,
        "parse.invalid-name",
      );
    }
    return tok;
  };

  const parseType = (allowSparse: boolean): TypeRef => {
    const mods = new Set<string>();
    let firstRange: SourceRange | null = null;
    while (
      peek().kind === "IDENT" &&
      MODIFIER_KEYWORDS.has(peek().value) &&
      peek(1).kind !== "."
    ) {
      const m = advance();
      if (!firstRange) firstRange = m.range;
      if (m.value === "sparse" && !allowSparse) {
        addError("'sparse' modifier is not allowed on union variants", m.range, "parse.sparse-in-union");
      }
      if (mods.has(m.value)) {
        const hint =
          m.value === "optional"
            ? " (use 'optional (optional T) name[..Max];' for an optional array of optional elements)"
            : "";
        addError(`Duplicate modifier '${m.value}'${hint}`, m.range, "parse.duplicate-modifier");
      }
      mods.add(m.value);
    }
    let parenthesized = false;
    const elemMods = new Set<string>();
    if (peek().kind === "(") {
      const parenTok = advance();
      parenthesized = true;
      if (!firstRange) firstRange = parenTok.range;
      if (mods.has("sparse")) {
        addError(
          "'sparse' is an element modifier; place it inside '(...)' (e.g. 'optional (optional sparse T) name[..Max];')",
          parenTok.range,
          "parse.outer-sparse",
        );
      }
      if (mods.has("clamped")) {
        addError("'clamped' is an element modifier; place it inside '(...)'", parenTok.range, "parse.outer-clamped");
      }
      while (
        peek().kind === "IDENT" &&
        MODIFIER_KEYWORDS.has(peek().value) &&
        peek(1).kind !== "."
      ) {
        const em = advance();
        if (em.value === "truncated") {
          addError(
            "'truncated' applies to the bounded array '[..Max]'; place it before '(...)'",
            em.range,
            "parse.inner-truncated",
          );
        } else if (em.value === "sparse" && !allowSparse) {
          addError("'sparse' modifier is not allowed on union variants", em.range, "parse.sparse-in-union");
        } else if (elemMods.has(em.value)) {
          addError(`Duplicate element modifier '${em.value}'`, em.range, "parse.duplicate-modifier");
        }
        elemMods.add(em.value);
      }
    }
    const q = parseQualIdent();
    if (!firstRange) firstRange = q.range;
    let endRange = q.range;

    const t: TypeRef = {
      base: q.name,
      rawBase: q.name,
      baseRange: q.range,
      range: spanRange(firstRange, endRange),
      arrayKind: "none",
      arraySize: null,
      boundRef: null,
      boundRange: null,
      optional: mods.has("optional"),
      elemOptional: elemMods.has("optional"),
      sparse: parenthesized ? elemMods.has("sparse") : mods.has("sparse"),
      clamped: parenthesized ? elemMods.has("clamped") : mods.has("clamped"),
      truncated: mods.has("truncated"),
      parenthesizedElem: parenthesized,
      resolved: null,
    };

    if (q.name === "int") {
      expect("<");
      const rmin = parseBound();
      expect(",");
      const rmax = parseBound();
      const close = expect(">");
      endRange = close.range;
      t.rangeMin = rmin.val;
      t.rangeMinRef = rmin.ref;
      t.rangeMinRange = rmin.range;
      t.rangeMax = rmax.val;
      t.rangeMaxRef = rmax.ref;
      t.rangeMaxRange = rmax.range;
    } else if (hasLeadingZeroPrim(q.name) && q.name.startsWith("qnorm")) {
      addError(`Invalid leading zero in type '${q.name}'`, q.range, "parse.invalid-qnorm");
      if (peek().kind === "<") {
        advance();
        while (peek().kind !== ">" && peek().kind !== ";" && peek().kind !== "EOF") advance();
        if (peek().kind === ">") endRange = advance().range;
      }
    } else if (parseQnormPrim(q.name) !== null) {
      const w = parseQnormPrim(q.name)!;
      if (w < 2 || w > 24) {
        addError(
          `Invalid bit width in '${q.name}' (allowed qnorm2..qnorm24)`,
          q.range,
          "parse.invalid-qnorm",
        );
      }
      expect("<");
      const dmin = parseDecimalTok();
      expect(",");
      const dmax = parseDecimalTok();
      const close = expect(">");
      endRange = close.range;
      let minF = Math.fround(dmin.dec.num);
      let maxF = Math.fround(dmax.dec.num);
      if (!Number.isFinite(minF) || !Number.isFinite(maxF)) {
        addError("qnorm bounds must be finite float32", spanRange(dmin.range, dmax.range), "parse.qnorm-bounds");
      } else if (!(minF < maxF)) {
        addError(`qnorm requires min < max (${minF} >= ${maxF})`, dmax.range, "parse.qnorm-bounds");
      }
      if (minF === 0) minF = 0;
      if (maxF === 0) maxF = 0;
      t.qnormWidth = Math.max(2, Math.min(24, w));
      t.qnormMin = minF;
      t.qnormMax = maxF;
      t.qnormMinHex = f32BitsCanonHex(minF);
      t.qnormMaxHex = f32BitsCanonHex(maxF);
      t.qnormSymmetric = minF === -maxF;
      t.qnormQZero = 0;
      if (!t.qnormSymmetric && minF <= 0 && maxF >= 0 && maxF > minF) {
        const M = (1 << t.qnormWidth) - 1;
        t.qnormQZero = Math.min(M, Math.max(0, Math.floor(((0 - minF) / (maxF - minF)) * M + 0.5)));
      }
      t.rawBase = `${q.name}<${normalizeDecimalStr(dmin.dec)}, ${normalizeDecimalStr(dmax.dec)}>`;
    } else if (q.name === "fixed") {
      expect("<");
      const dmin = parseDecimalTok();
      expect(",");
      const dmax = parseDecimalTok();
      expect(",");
      const dstep = parseDecimalTok();
      const close = expect(">");
      endRange = close.range;

      const scale = Math.max(dmin.dec.scale, dmax.dec.scale, dstep.dec.scale);
      const sMin = dmin.dec.coeff * 10n ** BigInt(scale - dmin.dec.scale);
      const sMax = dmax.dec.coeff * 10n ** BigInt(scale - dmax.dec.scale);
      const sStep = dstep.dec.coeff * 10n ** BigInt(scale - dstep.dec.scale);

      let validFixed = true;
      if (dstep.dec.coeff <= 0n) {
        addError("fixed step must be > 0", dstep.range, "parse.fixed-step");
        validFixed = false;
      } else if (sMin >= sMax) {
        addError("fixed requires min < max", dmax.range, "parse.fixed-bounds");
        validFixed = false;
      } else if ((sMax - sMin) % sStep !== 0n) {
        addError("fixed (max - min) must be an exact multiple of step", dstep.range, "parse.fixed-step");
        validFixed = false;
      }

      const stepsBig = validFixed ? (sMax - sMin) / sStep : 1n;
      if (validFixed && (stepsBig < 1n || stepsBig > BigInt((1 << 24) - 1))) {
        addError(
          `fixed step count ${stepsBig} out of range 1..${(1 << 24) - 1}`,
          dstep.range,
          "parse.fixed-steps",
        );
        validFixed = false;
      }
      if (
        validFixed &&
        (!Number.isFinite(dmin.dec.num) ||
          !Number.isFinite(dmax.dec.num) ||
          !Number.isFinite(dstep.dec.num) ||
          !(dstep.dec.num > 0))
      ) {
        addError("fixed min/max/step must be finite float values", dmin.range, "parse.fixed-bounds");
        validFixed = false;
      }
      const minF = Math.fround(dmin.dec.num);
      const maxF = Math.fround(dmax.dec.num);
      if (validFixed && (!Number.isFinite(minF) || !Number.isFinite(maxF) || !(minF < maxF))) {
        addError(
          "fixed bounds must be finite float32 with f32(min) < f32(max)",
          spanRange(dmin.range, dmax.range),
          "parse.fixed-bounds",
        );
      }

      t.fixedMinDec = normalizeDecimalStr(dmin.dec);
      t.fixedMaxDec = normalizeDecimalStr(dmax.dec);
      t.fixedStepDec = normalizeDecimalStr(dstep.dec);
      t.fixedMin = dmin.dec.num === 0 ? 0 : dmin.dec.num;
      t.fixedMax = dmax.dec.num === 0 ? 0 : dmax.dec.num;
      t.fixedStep = dstep.dec.num;
      t.fixedSteps = validFixed ? Number(stepsBig) : 1;
      t.fixedWidth = ceilLog2(t.fixedSteps + 1);
      t.fixedExactZero = false;
      t.fixedQZero = 0;
      if (validFixed && sMin <= 0n && sMax >= 0n) {
        if (-sMin % sStep === 0n) {
          t.fixedExactZero = true;
          t.fixedQZero = Number(-sMin / sStep);
        } else {
          t.fixedQZero = Math.min(
            t.fixedSteps,
            Math.max(0, Math.floor((0 - t.fixedMin) / t.fixedStep + 0.5)),
          );
        }
      }
      t.rawBase = `fixed<${t.fixedMinDec}, ${t.fixedMaxDec}, ${t.fixedStepDec}>`;
    }

    if (parenthesized) {
      if (peek().kind === "[") {
        addError(
          "Array bounds must follow the field name, outside '(...)' (e.g. '(optional uint8) items[..8];')",
          peek().range,
          "parse.array-placement",
        );
        while (peek().kind !== "]" && peek().kind !== ")" && peek().kind !== ";" && peek().kind !== "EOF") advance();
        if (peek().kind === "]") advance();
      }
      const closeParen = expect(")");
      endRange = closeParen.range;
    }

    if (peek().kind === "[") {
      addError(
        "Array bounds must follow the field name (e.g. 'uint8 items[..8];')",
        peek().range,
        "parse.array-placement",
      );
      while (peek().kind !== "]" && peek().kind !== ";" && peek().kind !== "EOF") advance();
      if (peek().kind === "]") advance();
    }

    t.range = spanRange(firstRange, endRange);
    return t;
  };

  const parseArraySuffix = (t: TypeRef): void => {
    if (peek().kind !== "[") return;
    advance();
    if (peek().kind === "DOTDOT") {
      advance();
      t.arrayKind = "bounded";
    } else {
      t.arrayKind = "fixed";
    }
    const b = parseBound();
    if (b.val !== null) t.arraySize = Number(b.val);
    else t.boundRef = b.ref;
    t.boundRange = b.range;
    const close = expect("]");
    t.range = spanRange(t.range, close.range);
  };

  const TOP_LEVEL = new Set([
    "syntax",
    "package",
    "import",
    "const",
    "enum",
    "flags",
    "struct",
    "message",
    "union",
  ]);

  let syntax: string | null = null;
  let syntaxRange: SourceRange | null = null;
  let pkg = "";
  let packageRange: SourceRange | null = null;
  const imports: ImportStmt[] = [];
  const consts: ConstDecl[] = [];
  const decls: Decl[] = [];

  // Header: syntax = "bistro1";
  if (peek().kind === "IDENT" && peek().value === "syntax") {
    try {
      const kw = advance();
      expect("=");
      const syn = expect("STRING");
      syntax = syn.value;
      if (syn.value !== "bistro1") {
        addError(
          `Unsupported syntax '${syn.value}' (expected 'bistro1')`,
          syn.range,
          "parse.unsupported-syntax",
        );
      }
      const semi = expect(";");
      syntaxRange = spanRange(kw.range, semi.range);
    } catch (err) {
      if (!(err instanceof ParseBail)) throw err;
      syncTo(new Set([";"]), TOP_LEVEL);
    }
  } else {
    addError(`Expected 'syntax = "bistro1";' at start of file`, peek().range, "parse.missing-syntax");
  }

  // Header: package a.b.c;
  if (peek().kind === "IDENT" && peek().value === "package") {
    try {
      const kw = advance();
      const q = parseQualIdent();
      pkg = q.name;
      packageRange = q.range;
      expect(";");
      if (!syntaxRange) syntaxRange = kw.range;
    } catch (err) {
      if (!(err instanceof ParseBail)) throw err;
      syncTo(new Set([";"]), TOP_LEVEL);
    }
  } else {
    addError("Expected 'package <name>;' declaration", peek().range, "parse.missing-package");
  }

  let seenDecl = false;

  while (peek().kind !== "EOF") {
    const tok = peek();
    if (tok.kind === "IDENT" && tok.value === "import") {
      try {
        const kw = advance();
        const s = expect("STRING");
        const semi = expect(";");
        if (seenDecl) {
          addError(
            "'import' declarations must appear before type/const declarations",
            spanRange(kw.range, semi.range),
            "parse.import-order",
          );
        }
        imports.push({
          path: s.value,
          range: spanRange(kw.range, semi.range),
          pathRange: s.range,
          resolvedFile: null,
        });
      } catch (err) {
        if (!(err instanceof ParseBail)) throw err;
        syncTo(new Set([";"]), TOP_LEVEL);
      }
      continue;
    }

    if (tok.kind === "IDENT" && tok.value === "const") {
      seenDecl = true;
      try {
        const kw = advance();
        const nameTok = expectDeclName("const");
        expect("=");
        const iv = parseBigInt();
        const semi = expect(";");
        const fqn = pkg ? `${pkg}.${nameTok.value}` : nameTok.value;
        consts.push({
          kind: "const",
          name: nameTok.value,
          fqn,
          package: pkg,
          value: iv.val,
          file,
          range: spanRange(kw.range, semi.range),
          nameRange: nameTok.range,
          doc: attachDocComment(comments, kw.range.start.line),
        });
      } catch (err) {
        if (!(err instanceof ParseBail)) throw err;
        syncTo(new Set([";"]), TOP_LEVEL);
      }
      continue;
    }

    if (tok.kind === "IDENT" && tok.value === "enum") {
      seenDecl = true;
      try {
        const kw = advance();
        const nameTok = expectDeclName("enum");
        expect(":");
        const wTok = expect("IDENT");
        const rb = wTok.value;
        let baseType = "ubits8";
        let width = 8;
        if (rb === "uint8") {
          baseType = "ubits8";
          width = 8;
        } else if (rb === "int8") {
          baseType = "sbits8";
          width = 8;
        } else if (rb in VARINT_BYTES) {
          baseType = rb;
          width = VARINT_BYTES[rb] * 8;
        } else if (hasLeadingZeroPrim(rb)) {
          addError(`Invalid enum underlying type '${rb}'`, wTok.range, "parse.invalid-enum-base");
        } else {
          const fp = parseFixedPrim(rb);
          if (fp && fp.kind === "ubits" && fp.width >= 1 && fp.width <= 64) {
            baseType = rb;
            width = fp.width;
          } else if (fp && fp.kind === "sbits" && fp.width >= 2 && fp.width <= 64) {
            baseType = rb;
            width = fp.width;
          } else {
            addError(`Invalid enum underlying type '${rb}'`, wTok.range, "parse.invalid-enum-base");
          }
        }
        expect("{");
        const items: EnumItem[] = [];
        while (peek().kind !== "}" && peek().kind !== "EOF") {
          try {
            const itTok = expect("IDENT");
            if (KEYWORDS.has(itTok.value)) {
              addError(`Reserved keyword '${itTok.value}'`, itTok.range, "parse.reserved-keyword");
            }
            expect("=");
            const iv = parseBigInt();
            const semi = expect(";");
            items.push({
              name: itTok.value,
              value: iv.val,
              range: spanRange(itTok.range, semi.range),
              nameRange: itTok.range,
              doc: attachDocComment(comments, itTok.range.start.line),
            });
          } catch (err) {
            if (!(err instanceof ParseBail)) throw err;
            syncTo(new Set([";", "}"]));
          }
        }
        const close = peek().kind === "}" ? advance() : prev();
        if (close.kind !== "}") {
          addError("Expected '}' to close enum", peek().range, "parse.expected");
        }
        const isSigned = baseType.startsWith("sbits") || baseType.startsWith("int");
        const isVarint = baseType in VARINT_BYTES;
        const minBits = isVarint ? 8 : width;
        const maxBits = isVarint ? LEB128_MAX_BITS[baseType] : width;
        const fqn = pkg ? `${pkg}.${nameTok.value}` : nameTok.value;
        const enumDecl: EnumDecl = {
          kind: "enum",
          name: nameTok.value,
          fqn,
          package: pkg,
          file,
          baseType,
          rawBaseType: rb,
          baseTypeRange: wTok.range,
          width,
          isSigned,
          isVarint,
          items,
          range: spanRange(kw.range, close.range),
          nameRange: nameTok.range,
          doc: attachDocComment(comments, kw.range.start.line),
          minBits,
          minBytes: Math.ceil(minBits / 8),
          maxBits,
          maxBytes: Math.ceil(maxBits / 8),
          hasZero: false,
          schemaHash: 0,
          byName: new Map(),
          byVal: new Map(),
        };
        decls.push(enumDecl);
      } catch (err) {
        if (!(err instanceof ParseBail)) throw err;
        syncTo(new Set(["}", ";"]), TOP_LEVEL);
      }
      continue;
    }

    if (tok.kind === "IDENT" && tok.value === "flags") {
      seenDecl = true;
      try {
        const kw = advance();
        const nameTok = expectDeclName("flags");
        expect(":");
        const wTok = expect("IDENT");
        const rb = wTok.value;
        let baseType = "ubits8";
        let width = 8;
        if (rb === "uint8") {
          baseType = "ubits8";
          width = 8;
        } else if (hasLeadingZeroPrim(rb)) {
          addError(`Invalid flags underlying type '${rb}'`, wTok.range, "parse.invalid-flags-base");
        } else {
          const fp = parseFixedPrim(rb);
          if (fp && fp.kind === "ubits" && fp.width >= 1 && fp.width <= 64) {
            baseType = rb;
            width = fp.width;
          } else {
            addError(`Invalid flags underlying type '${rb}'`, wTok.range, "parse.invalid-flags-base");
          }
        }
        expect("{");
        const items: FlagsItem[] = [];
        while (peek().kind !== "}" && peek().kind !== "EOF") {
          try {
            const itTok = expect("IDENT");
            if (KEYWORDS.has(itTok.value)) {
              addError(`Reserved keyword '${itTok.value}'`, itTok.range, "parse.reserved-keyword");
            }
            expect("=");
            const bv = parseBigUInt();
            const semi = expect(";");
            items.push({
              name: itTok.value,
              bit: Number(bv.val),
              bitBig: bv.val,
              range: spanRange(itTok.range, semi.range),
              nameRange: itTok.range,
              doc: attachDocComment(comments, itTok.range.start.line),
            });
          } catch (err) {
            if (!(err instanceof ParseBail)) throw err;
            syncTo(new Set([";", "}"]));
          }
        }
        const close = peek().kind === "}" ? advance() : prev();
        if (close.kind !== "}") {
          addError("Expected '}' to close flags", peek().range, "parse.expected");
        }
        const fqn = pkg ? `${pkg}.${nameTok.value}` : nameTok.value;
        const flagsDecl: FlagsDecl = {
          kind: "flags",
          name: nameTok.value,
          fqn,
          package: pkg,
          file,
          baseType,
          rawBaseType: rb,
          baseTypeRange: wTok.range,
          width,
          items,
          range: spanRange(kw.range, close.range),
          nameRange: nameTok.range,
          doc: attachDocComment(comments, kw.range.start.line),
          minBits: width,
          minBytes: Math.ceil(width / 8),
          maxBits: width,
          maxBytes: Math.ceil(width / 8),
          validMask: 0n,
          schemaHash: 0,
        };
        decls.push(flagsDecl);
      } catch (err) {
        if (!(err instanceof ParseBail)) throw err;
        syncTo(new Set(["}", ";"]), TOP_LEVEL);
      }
      continue;
    }

    if (tok.kind === "IDENT" && (tok.value === "struct" || tok.value === "message")) {
      seenDecl = true;
      try {
        const kw = advance();
        const dkind = kw.value as "struct" | "message";
        const nameTok = expectDeclName(dkind);
        expect("{");
        const fields: StructField[] = [];
        let resIdx = 0;
        let alnIdx = 0;
        let bitIdx = 0;
        let byteIdx = 0;
        while (peek().kind !== "}" && peek().kind !== "EOF") {
          try {
            if (peek().kind === "IDENT" && peek().value === "reserved") {
              const rkw = advance();
              const nb = parseBigInt();
              const semi = expect(";");
              const nbits = Number(nb.val);
              if (nb.val < 1n || nb.val > 64n) {
                addError(
                  `reserved bit count must be in 1..64, got ${nb.val}`,
                  nb.range,
                  "parse.reserved-range",
                );
              }
              fields.push({
                kind: "reserved",
                name: `__reserved_${resIdx++}`,
                reservedBits: Math.max(1, Math.min(64, nbits)),
                type: null,
                range: spanRange(rkw.range, semi.range),
                nameRange: rkw.range,
                doc: attachDocComment(comments, rkw.range.start.line),
                maskable: false,
                maskIndex: null,
                zeroBits: Math.max(1, Math.min(64, nbits)),
                minBits: Math.max(1, Math.min(64, nbits)),
                maxBits: Math.max(1, Math.min(64, nbits)),
                maskedNonzeroSavings: 0,
              });
            } else if (peek().kind === "IDENT" && peek().value === "align") {
              const akw = advance();
              const ab = parseBigInt();
              const semi = expect(";");
              const abits = Number(ab.val);
              if (!VALID_ALIGNMENTS.has(abits)) {
                addError(
                  `align must be 2, 4, 8, 16, 32, or 64, got ${ab.val}`,
                  ab.range,
                  "parse.align-range",
                );
              }
              fields.push({
                kind: "align",
                name: `__align_${alnIdx++}`,
                alignBits: VALID_ALIGNMENTS.has(abits) ? abits : 8,
                type: null,
                range: spanRange(akw.range, semi.range),
                nameRange: akw.range,
                doc: attachDocComment(comments, akw.range.start.line),
                maskable: false,
                maskIndex: null,
                zeroBits: 0,
                minBits: 0,
                maxBits: (VALID_ALIGNMENTS.has(abits) ? abits : 8) - 1,
                maskedNonzeroSavings: 0,
              });
            } else if (peek().kind === "IDENT" && (peek().value === "bit" || peek().value === "byte")) {
              const ckw = advance();
              const ckind = ckw.value as "bit" | "byte";
              const items: ConstDirectiveItem[] = [];
              const firstItem = parseBound();
              items.push({ val: firstItem.val, ref: firstItem.ref, range: firstItem.range });
              while (peek().kind === ",") {
                advance();
                const nextItem = parseBound();
                items.push({ val: nextItem.val, ref: nextItem.ref, range: nextItem.range });
              }
              const semi = expect(";");
              const nbits = items.length * (ckind === "bit" ? 1 : 8);
              fields.push({
                kind: ckind,
                name: ckind === "bit" ? `__bit_${bitIdx++}` : `__byte_${byteIdx++}`,
                constItems: items,
                constValues: [],
                constBits: nbits,
                constNonzero: false,
                type: null,
                range: spanRange(ckw.range, semi.range),
                nameRange: ckw.range,
                doc: attachDocComment(comments, ckw.range.start.line),
                maskable: false,
                maskIndex: null,
                zeroBits: nbits,
                minBits: nbits,
                maxBits: nbits,
                maskedNonzeroSavings: 0,
              });
            } else {
              const startTok = peek();
              const t = parseType(true);
              const fTok = expect("IDENT");
              if (KEYWORDS.has(fTok.value)) {
                addError(
                  `Field name '${fTok.value}' is a reserved keyword`,
                  fTok.range,
                  "parse.reserved-keyword",
                );
              }
              parseArraySuffix(t);
              const semi = expect(";");
              fields.push({
                kind: "field",
                name: fTok.value,
                type: t,
                range: spanRange(startTok.range, semi.range),
                nameRange: fTok.range,
                doc: attachDocComment(comments, startTok.range.start.line),
                maskable: false,
                maskIndex: null,
                zeroBits: 0,
                minBits: 0,
                maxBits: 0,
                maskedNonzeroSavings: 0,
              });
            }
          } catch (err) {
            if (!(err instanceof ParseBail)) throw err;
            syncTo(new Set([";", "}"]));
          }
        }
        const close = peek().kind === "}" ? advance() : prev();
        if (close.kind !== "}") {
          addError(`Expected '}' to close ${dkind}`, peek().range, "parse.expected");
        }
        const fqn = pkg ? `${pkg}.${nameTok.value}` : nameTok.value;
        if (dkind === "struct") {
          const decl: StructDecl = {
            kind: "struct",
            name: nameTok.value,
            fqn,
            package: pkg,
            file,
            fields,
            range: spanRange(kw.range, close.range),
            nameRange: nameTok.range,
            doc: attachDocComment(comments, kw.range.start.line),
            hasAlign: false,
            canBeZero: true,
            zeroBits: 0,
            minBits: 0,
            minBytes: 0,
            maxBits: 0,
            maxBytes: 0,
            minDeltaMod64: [],
            maxDeltaMod64: [],
            zeroDeltaMod64: [],
            schemaHash: 0,
          };
          decls.push(decl);
        } else {
          const decl: MessageDecl = {
            kind: "message",
            name: nameTok.value,
            fqn,
            package: pkg,
            file,
            fields,
            range: spanRange(kw.range, close.range),
            nameRange: nameTok.range,
            doc: attachDocComment(comments, kw.range.start.line),
            hasAlign: false,
            canBeZero: true,
            maskBits: 0,
            zeroBits: 0,
            minBits: 0,
            minBytes: 0,
            maxBits: 0,
            maxBytes: 0,
            minDeltaMod64: [],
            maxDeltaMod64: [],
            zeroDeltaMod64: [],
            schemaHash: 0,
          };
          decls.push(decl);
        }
      } catch (err) {
        if (!(err instanceof ParseBail)) throw err;
        syncTo(new Set(["}", ";"]), TOP_LEVEL);
      }
      continue;
    }

    if (tok.kind === "IDENT" && tok.value === "union") {
      seenDecl = true;
      try {
        const kw = advance();
        const nameTok = expectDeclName("union");
        expect("{");
        const variants: UnionVariant[] = [];
        while (peek().kind !== "}" && peek().kind !== "EOF") {
          try {
            if (peek().kind === "IDENT" && peek(1).kind === ";") {
              const vTok = advance();
              if (KEYWORDS.has(vTok.value) || isBuiltinBase(vTok.value) || hasLeadingZeroPrim(vTok.value)) {
                addError(
                  `Invalid unit variant name '${vTok.value}'`,
                  vTok.range,
                  "parse.invalid-name",
                );
              }
              const semi = expect(";");
              variants.push({
                name: vTok.value,
                type: null,
                range: spanRange(vTok.range, semi.range),
                nameRange: vTok.range,
                doc: attachDocComment(comments, vTok.range.start.line),
              });
            } else {
              const startTok = peek();
              const t = parseType(false);
              const vTok = expect("IDENT");
              if (KEYWORDS.has(vTok.value)) {
                addError(
                  `Variant name '${vTok.value}' is a reserved keyword`,
                  vTok.range,
                  "parse.reserved-keyword",
                );
              }
              parseArraySuffix(t);
              const semi = expect(";");
              variants.push({
                name: vTok.value,
                type: t,
                range: spanRange(startTok.range, semi.range),
                nameRange: vTok.range,
                doc: attachDocComment(comments, startTok.range.start.line),
              });
            }
          } catch (err) {
            if (!(err instanceof ParseBail)) throw err;
            syncTo(new Set([";", "}"]));
          }
        }
        const close = peek().kind === "}" ? advance() : prev();
        if (close.kind !== "}") {
          addError("Expected '}' to close union", peek().range, "parse.expected");
        }
        const fqn = pkg ? `${pkg}.${nameTok.value}` : nameTok.value;
        const decl: UnionDecl = {
          kind: "union",
          name: nameTok.value,
          fqn,
          package: pkg,
          file,
          variants,
          range: spanRange(kw.range, close.range),
          nameRange: nameTok.range,
          doc: attachDocComment(comments, kw.range.start.line),
          hasAlign: false,
          tagBits: 0,
          minBits: 0,
          minBytes: 0,
          maxBits: 0,
          maxBytes: 0,
          minDeltaMod64: [],
          maxDeltaMod64: [],
          schemaHash: 0,
        };
        decls.push(decl);
      } catch (err) {
        if (!(err instanceof ParseBail)) throw err;
        syncTo(new Set(["}", ";"]), TOP_LEVEL);
      }
      continue;
    }

    addError(`Expected declaration, got '${tok.value || tok.kind}'`, tok.range, "parse.unexpected-token");
    advance();
  }

  return {
    file,
    syntax,
    syntaxRange,
    package: pkg,
    packageRange,
    imports,
    consts,
    decls,
    tokens,
    comments,
    diagnostics,
  };
}
