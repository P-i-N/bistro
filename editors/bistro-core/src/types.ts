export const MAX_PACKET_BYTES = 254;
export const MAX_PACKET_BITS = MAX_PACKET_BYTES * 8; // 2032
export const MAX_FIELDS = 32;
export const MAX_MEMBERS = 64;
export const MAX_UNION_VARIANTS = 255;
export const MAX_ARRAY_BOUND = 254;

export const VARINT_BYTES: Record<string, number> = {
  uint16: 2,
  int16: 2,
  uint32: 4,
  int32: 4,
  uint64: 8,
  int64: 8,
};

export const LEB128_MAX_BITS: Record<string, number> = {
  uint16: 18,
  int16: 18,
  uint32: 36,
  int32: 36,
  uint64: 72,
  int64: 72,
};

export const FLOAT_BITS: Record<string, number> = {
  float16: 16,
  float: 32,
  double: 64,
};

export const VALID_ALIGNMENTS = new Set([2, 4, 8, 16, 32, 64]);

export const RESERVED_BASES = new Set([
  "bool",
  "uint8",
  "int8",
  "bytes",
  "string",
  "ascii",
  "int",
  "fixed",
  ...Object.keys(VARINT_BYTES),
  ...Object.keys(FLOAT_BITS),
]);

export const KEYWORDS = new Set([
  "syntax",
  "package",
  "import",
  "const",
  "enum",
  "flags",
  "struct",
  "message",
  "union",
  "optional",
  "sparse",
  "clamped",
  "truncated",
  "reserved",
  "align",
  "bit",
  "byte",
]);

export const MODIFIER_KEYWORDS = new Set(["optional", "sparse", "clamped", "truncated"]);

export interface SourcePos {
  /** 1-based line number */
  line: number;
  /** 1-based column number (UTF-16 code units) */
  col: number;
  /** 0-based offset into source text */
  offset: number;
}

export interface SourceRange {
  file: string;
  start: SourcePos;
  end: SourcePos;
}

export type DiagnosticSeverity = "error" | "warning";

export interface Diagnostic {
  severity: DiagnosticSeverity;
  message: string;
  range: SourceRange;
  code?: string;
}

export interface Token {
  kind: string;
  value: string;
  range: SourceRange;
}

export interface CommentToken {
  kind: "line" | "block";
  text: string;
  range: SourceRange;
}

export interface ImportStmt {
  path: string;
  range: SourceRange;
  pathRange: SourceRange;
  resolvedFile: string | null;
}

export interface ConstDecl {
  kind: "const";
  name: string;
  fqn: string;
  package: string;
  value: bigint;
  file: string;
  range: SourceRange;
  nameRange: SourceRange;
  doc?: string;
}

export interface EnumItem {
  name: string;
  value: bigint;
  range: SourceRange;
  nameRange: SourceRange;
  doc?: string;
}

export interface EnumDecl {
  kind: "enum";
  name: string;
  fqn: string;
  package: string;
  file: string;
  baseType: string;
  rawBaseType: string;
  baseTypeRange: SourceRange;
  width: number;
  isSigned: boolean;
  isVarint: boolean;
  items: EnumItem[];
  range: SourceRange;
  nameRange: SourceRange;
  doc?: string;
  minBits: number;
  minBytes: number;
  maxBits: number;
  maxBytes: number;
  hasZero: boolean;
  schemaHash: number;
  byName: Map<string, EnumItem>;
  byVal: Map<bigint, EnumItem>;
}

export interface FlagsItem {
  name: string;
  bit: number;
  bitBig: bigint;
  range: SourceRange;
  nameRange: SourceRange;
  doc?: string;
}

export interface FlagsDecl {
  kind: "flags";
  name: string;
  fqn: string;
  package: string;
  file: string;
  baseType: string;
  rawBaseType: string;
  baseTypeRange: SourceRange;
  width: number;
  items: FlagsItem[];
  range: SourceRange;
  nameRange: SourceRange;
  doc?: string;
  minBits: number;
  minBytes: number;
  maxBits: number;
  maxBytes: number;
  validMask: bigint;
  schemaHash: number;
}

export interface TypeRef {
  base: string;
  rawBase: string;
  baseRange: SourceRange;
  range: SourceRange;
  arrayKind: "none" | "fixed" | "bounded";
  arraySize: number | null;
  boundRef: string | null;
  boundRange: SourceRange | null;
  optional: boolean;
  elemOptional: boolean;
  sparse: boolean;
  clamped: boolean;
  truncated: boolean;
  parenthesizedElem: boolean;
  resolved: Decl | null;
  resolvedBoundConst?: ConstDecl | null;

  // int<min, max>
  rangeMin?: bigint | null;
  rangeMax?: bigint | null;
  rangeMinRef?: string | null;
  rangeMaxRef?: string | null;
  rangeMinRange?: SourceRange | null;
  rangeMaxRange?: SourceRange | null;
  rangeWidth?: number;
  rangeSigned?: boolean;
  rangeSpan?: bigint;

  // qnormW<min, max>
  qnormWidth?: number;
  qnormMin?: number;
  qnormMax?: number;
  qnormMinHex?: string;
  qnormMaxHex?: string;
  qnormSymmetric?: boolean;
  qnormExactZero?: boolean;
  qnormQZero?: number;

  // fixed<min, max, step>
  fixedMinDec?: string;
  fixedMaxDec?: string;
  fixedStepDec?: string;
  fixedMin?: number;
  fixedMax?: number;
  fixedStep?: number;
  fixedSteps?: number;
  fixedWidth?: number;
  fixedExactZero?: boolean;
  fixedQZero?: number;
}

export interface ConstDirectiveItem {
  val: bigint | null;
  ref: string | null;
  range: SourceRange;
  resolvedConst?: ConstDecl | null;
}

export interface StructField {
  kind: "field" | "reserved" | "align" | "bit" | "byte";
  name: string;
  type: TypeRef | null;
  reservedBits?: number;
  alignBits?: number;
  constItems?: ConstDirectiveItem[];
  constValues?: number[];
  constBits?: number;
  constNonzero?: boolean;
  range: SourceRange;
  nameRange: SourceRange;
  doc?: string;
  maskable: boolean;
  maskIndex: number | null;
  zeroBits: number;
  minBits: number;
  maxBits: number;
  maskedNonzeroSavings: number;
}

export interface StructDecl {
  kind: "struct";
  name: string;
  fqn: string;
  package: string;
  file: string;
  fields: StructField[];
  range: SourceRange;
  nameRange: SourceRange;
  doc?: string;
  hasAlign: boolean;
  canBeZero: boolean;
  zeroBits: number;
  minBits: number;
  minBytes: number;
  maxBits: number;
  maxBytes: number;
  minDeltaMod64: number[];
  maxDeltaMod64: number[];
  zeroDeltaMod64: number[];
  schemaHash: number;
}

export interface MessageDecl {
  kind: "message";
  name: string;
  fqn: string;
  package: string;
  file: string;
  fields: StructField[];
  range: SourceRange;
  nameRange: SourceRange;
  doc?: string;
  hasAlign: boolean;
  canBeZero: boolean;
  maskBits: number;
  zeroBits: number;
  minBits: number;
  minBytes: number;
  maxBits: number;
  maxBytes: number;
  minDeltaMod64: number[];
  maxDeltaMod64: number[];
  zeroDeltaMod64: number[];
  schemaHash: number;
}

export interface UnionVariant {
  name: string;
  type: TypeRef | null;
  range: SourceRange;
  nameRange: SourceRange;
  doc?: string;
}

export interface UnionDecl {
  kind: "union";
  name: string;
  fqn: string;
  package: string;
  file: string;
  variants: UnionVariant[];
  range: SourceRange;
  nameRange: SourceRange;
  doc?: string;
  hasAlign: boolean;
  tagBits: number;
  minBits: number;
  minBytes: number;
  maxBits: number;
  maxBytes: number;
  minDeltaMod64: number[];
  maxDeltaMod64: number[];
  schemaHash: number;
}

export type Decl = EnumDecl | FlagsDecl | StructDecl | MessageDecl | UnionDecl;

export interface SchemaFile {
  file: string;
  syntax: string | null;
  syntaxRange: SourceRange | null;
  package: string;
  packageRange: SourceRange | null;
  imports: ImportStmt[];
  consts: ConstDecl[];
  decls: Decl[];
  tokens: Token[];
  comments: CommentToken[];
  diagnostics: Diagnostic[];
}

export interface SymbolReference {
  kind: "type" | "const" | "import";
  name: string;
  range: SourceRange;
  targetFqn?: string;
  targetFile?: string;
  targetRange?: SourceRange;
}

export interface CompiledUnit {
  root: SchemaFile;
  files: Map<string, SchemaFile>;
  types: Map<string, Decl>;
  consts: Map<string, ConstDecl>;
  topo: Decl[];
  reachable: Map<string, Map<string, Decl>>;
  schemaHash: number;
  canonicalDesc: string;
  diagnostics: Diagnostic[];
  references: SymbolReference[];
}

export interface FileLoader {
  /** Resolve an import string relative to `fromFile`; return canonical file id/path or null if not found. */
  resolveImport(importPath: string, fromFile: string): string | null;
  /** Read UTF-8 text of a resolved file id/path, or null if unreadable. */
  readFile(file: string): string | null;
}
