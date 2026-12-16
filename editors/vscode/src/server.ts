import * as fs from "node:fs";
import * as path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import {
  CodeLens,
  CodeLensRefreshRequest,
  CompletionItem,
  CompletionItemKind,
  createConnection,
  Diagnostic,
  DiagnosticSeverity,
  DocumentLink,
  DocumentSymbol,
  Hover,
  InsertTextFormat,
  Location,
  MarkupKind,
  Position,
  ProposedFeatures,
  Range,
  SemanticTokensBuilder,
  SymbolKind,
  TextDocumentSyncKind,
  TextDocuments,
  TextEdit,
  WorkspaceEdit,
  type InitializeParams,
  type InitializeResult,
} from "vscode-languageserver/node.js";
import { TextDocument } from "vscode-languageserver-textdocument";
import {
  LEB128_MAX_BITS,
  compileBistroProject,
  formatBitRange,
  formatByteBitRange,
  formatFieldWireSummary,
  formatTypeDisplay,
  hex32,
  parseFixedPrim,
  parseQnormPrim,
  typeLenBits,
  typeMaxBits,
  typeMinBits,
  type CompiledUnit,
  type ConstDecl,
  type Decl,
  type SourceRange,
  type StructField,
  type TypeRef,
} from "../../bistro-core/src/index.ts";
import { createNodeFileLoader } from "../../bistro-core/src/node-loader.ts";

interface BistroSettings {
  includePaths: string[];
  namingWarnings: boolean;
  codeLens: { enable: boolean };
}

const DEFAULT_SETTINGS: BistroSettings = {
  includePaths: [],
  namingWarnings: true,
  codeLens: { enable: true },
};

const SEMANTIC_TOKEN_TYPES = [
  "namespace",
  "type",
  "enum",
  "struct",
  "enumMember",
  "property",
  "variable",
  "keyword",
  "modifier",
];
const SEMANTIC_TOKEN_MODIFIERS = ["declaration", "readonly"];

const connection = createConnection(ProposedFeatures.all);
const documents = new TextDocuments(TextDocument);

let workspaceFolders: string[] = [];
let globalSettings: BistroSettings = { ...DEFAULT_SETTINGS };
let hasConfigurationCapability = false;
let hasCodeLensRefreshCapability = false;

const unitCache = new Map<string, CompiledUnit>();
const expandedFieldHints = new Set<string>();

function uriToFsPath(uri: string): string {
  try {
    if (uri.startsWith("file://")) return path.resolve(fileURLToPath(uri));
  } catch {
    // fallback
  }
  return uri;
}

function fsPathToUri(fsPath: string): string {
  if (fsPath.startsWith("file://") || fsPath.startsWith("<")) return fsPath;
  try {
    return pathToFileURL(path.resolve(fsPath)).toString();
  } catch {
    return fsPath;
  }
}

function toLspRange(r: SourceRange): Range {
  return Range.create(
    Position.create(Math.max(0, r.start.line - 1), Math.max(0, r.start.col - 1)),
    Position.create(Math.max(0, r.end.line - 1), Math.max(0, r.end.col - 1)),
  );
}

function posInRange(pos: Position, r: SourceRange): boolean {
  const line = pos.line + 1;
  const col = pos.character + 1;
  if (line < r.start.line || line > r.end.line) return false;
  if (line === r.start.line && col < r.start.col) return false;
  if (line === r.end.line && col > r.end.col) return false;
  return true;
}

function resolveIncludeDirs(settings: BistroSettings): string[] {
  const out = new Set<string>();
  for (const raw of settings.includePaths) {
    if (!raw) continue;
    if (path.isAbsolute(raw)) {
      out.add(path.resolve(raw));
    } else if (workspaceFolders.length > 0) {
      for (const wf of workspaceFolders) out.add(path.resolve(wf, raw));
    } else {
      out.add(path.resolve(raw));
    }
  }
  for (const wf of workspaceFolders) out.add(wf);
  return [...out];
}

function buildOverlays(): Map<string, string> {
  const overlays = new Map<string, string>();
  for (const doc of documents.all()) {
    const fsPath = uriToFsPath(doc.uri);
    overlays.set(fsPath, doc.getText());
    try {
      const real = fs.realpathSync(fsPath);
      overlays.set(real, doc.getText());
    } catch {
      // unsaved or virtual file
    }
  }
  return overlays;
}

async function getSettings(): Promise<BistroSettings> {
  if (!hasConfigurationCapability) return globalSettings;
  try {
    const cfg = (await connection.workspace.getConfiguration("bistro")) as Partial<BistroSettings> | null;
    if (!cfg) return DEFAULT_SETTINGS;
    return {
      includePaths: Array.isArray(cfg.includePaths) ? cfg.includePaths : [],
      namingWarnings: cfg.namingWarnings !== false,
      codeLens: { enable: cfg.codeLens?.enable !== false },
    };
  } catch {
    return globalSettings;
  }
}

function compileDocument(doc: TextDocument, settings: BistroSettings): CompiledUnit {
  const fsPath = uriToFsPath(doc.uri);
  let canonicalFile = fsPath;
  try {
    canonicalFile = fs.realpathSync(fsPath);
  } catch {
    // file may not exist on disk yet
  }
  const loader = createNodeFileLoader({
    includeDirs: resolveIncludeDirs(settings),
    overlays: buildOverlays(),
  });
  const unit = compileBistroProject(doc.getText(), {
    file: canonicalFile,
    loader,
    namingWarnings: settings.namingWarnings,
  });
  unitCache.set(doc.uri, unit);
  return unit;
}

async function validateDocument(doc: TextDocument): Promise<CompiledUnit> {
  const settings = await getSettings();
  const unit = compileDocument(doc, settings);

  const rootFile = unit.root.file;
  const diags: Diagnostic[] = [];
  for (const d of unit.diagnostics) {
    if (d.range.file !== rootFile) continue;
    diags.push({
      severity: d.severity === "error" ? DiagnosticSeverity.Error : DiagnosticSeverity.Warning,
      range: toLspRange(d.range),
      message: d.message,
      source: "bistro",
      code: d.code,
    });
  }

  connection.sendDiagnostics({ uri: doc.uri, diagnostics: diags });
  return unit;
}

async function validateAllOpen(): Promise<void> {
  for (const doc of documents.all()) {
    await validateDocument(doc);
  }
}

function getOrCompile(uri: string): CompiledUnit | null {
  const cached = unitCache.get(uri);
  if (cached) return cached;
  const doc = documents.get(uri);
  if (!doc) return null;
  return compileDocument(doc, globalSettings);
}

connection.onInitialize((params: InitializeParams): InitializeResult => {
  hasConfigurationCapability = Boolean(params.capabilities.workspace?.configuration);
  hasCodeLensRefreshCapability = Boolean(params.capabilities.workspace?.codeLens?.refreshSupport);
  workspaceFolders = (params.workspaceFolders ?? []).map((wf) => uriToFsPath(wf.uri));
  if (workspaceFolders.length === 0 && params.rootUri) {
    workspaceFolders = [uriToFsPath(params.rootUri)];
  } else if (workspaceFolders.length === 0 && params.rootPath) {
    workspaceFolders = [path.resolve(params.rootPath)];
  }

  return {
    capabilities: {
      textDocumentSync: TextDocumentSyncKind.Full,
      hoverProvider: true,
      definitionProvider: true,
      referencesProvider: true,
      renameProvider: { prepareProvider: true },
      documentSymbolProvider: true,
      documentLinkProvider: { resolveProvider: false },
      completionProvider: {
        triggerCharacters: [".", "<", "[", ":", '"', "("],
      },
      codeLensProvider: { resolveProvider: false },
      semanticTokensProvider: {
        legend: {
          tokenTypes: SEMANTIC_TOKEN_TYPES,
          tokenModifiers: SEMANTIC_TOKEN_MODIFIERS,
        },
        full: true,
      },
    },
  };
});

connection.onDidChangeConfiguration(async (change) => {
  if (!hasConfigurationCapability && change.settings?.bistro) {
    const cfg = change.settings.bistro as Partial<BistroSettings>;
    globalSettings = {
      includePaths: Array.isArray(cfg.includePaths) ? cfg.includePaths : [],
      namingWarnings: cfg.namingWarnings !== false,
      codeLens: { enable: cfg.codeLens?.enable !== false },
    };
  } else {
    globalSettings = await getSettings();
  }
  await validateAllOpen();
});

documents.onDidOpen(async ({ document }) => {
  globalSettings = await getSettings();
  await validateDocument(document);
});

documents.onDidChangeContent(async () => {
  // Revalidate all open docs so edits to imported files propagate immediately
  await validateAllOpen();
});

documents.onDidClose(({ document }) => {
  unitCache.delete(document.uri);
  const prefix = `${document.uri}::`;
  for (const key of expandedFieldHints) {
    if (key.startsWith(prefix)) expandedFieldHints.delete(key);
  }
  connection.sendDiagnostics({ uri: document.uri, diagnostics: [] });
});

connection.onRequest(
  "bistro/toggleFieldHints",
  async (params: { uri: string; fqn: string }): Promise<{ expanded: boolean }> => {
    const key = `${params.uri}::${params.fqn}`;
    const expanded = !expandedFieldHints.has(key);
    if (expanded) expandedFieldHints.add(key);
    else expandedFieldHints.delete(key);
    if (hasCodeLensRefreshCapability) {
      await connection.sendRequest(CodeLensRefreshRequest.type);
    }
    return { expanded };
  },
);

/* ---------------- Hover Helpers ---------------- */

function formatDeclHover(d: Decl): string {
  const lines: string[] = [];
  if (d.kind === "enum") {
    lines.push("```bistro\nenum " + d.name + " : " + d.rawBaseType + "\n```");
    if (d.doc) lines.push(d.doc);
    const wire = formatByteBitRange(d.minBits, d.maxBits, false);
    lines.push(
      `**FQN:** \`${d.fqn}\`  \n**Wire:** ${wire}${d.isVarint ? " (LEB128)" : ""} · ${d.items.length} enumerators · **SchemaHash:** \`${hex32(d.schemaHash)}\``,
    );
    const preview = d.items
      .slice(0, 12)
      .map((it) => `\`${it.name} = ${it.value}\``)
      .join(", ");
    if (preview) lines.push(`**Values:** ${preview}${d.items.length > 12 ? ", …" : ""}`);
  } else if (d.kind === "flags") {
    lines.push("```bistro\nflags " + d.name + " : " + d.rawBaseType + "\n```");
    if (d.doc) lines.push(d.doc);
    lines.push(
      `**FQN:** \`${d.fqn}\`  \n**Wire:** ${formatByteBitRange(d.minBits, d.maxBits, false)} · valid mask \`0x${d.validMask.toString(16).toUpperCase()}\` · **SchemaHash:** \`${hex32(d.schemaHash)}\``,
    );
    const preview = d.items.map((it) => `\`${it.name} = bit ${it.bit}\``).join(", ");
    if (preview) lines.push(`**Bits:** ${preview}`);
  } else if (d.kind === "struct") {
    const namedCount = d.fields.filter((f) => f.kind === "field").length;
    lines.push("```bistro\nstruct " + d.name + "  // 0 header bits\n```");
    if (d.doc) lines.push(d.doc);
    lines.push(
      `**FQN:** \`${d.fqn}\`  \n**Wire:** ${formatByteBitRange(d.minBits, d.maxBits)} · ${namedCount} fields${d.canBeZero ? ` · zero form \`${d.zeroBits}b\`` : " · non-zeroable"}  \n**SchemaHash:** \`${hex32(d.schemaHash)}\``,
    );
  } else if (d.kind === "message") {
    const namedCount = d.fields.filter((f) => f.kind === "field").length;
    const maskInfo =
      d.maskBits === 0
        ? "no maskable fields (0b header, wire-identical to struct)"
        : d.maskBits === 1
          ? "1 maskable field (1b header, 0b mask in Mode 1)"
          : `${d.maskBits} bits mask (1b header + ${d.maskBits}b mask in Mode 1)`;
    lines.push("```bistro\nmessage " + d.name + "\n```");
    if (d.doc) lines.push(d.doc);
    lines.push(
      `**FQN:** \`${d.fqn}\`  \n**Wire:** ${formatByteBitRange(d.minBits, d.maxBits)} · ${namedCount} fields  \n**Zero-suppression:** ${maskInfo}${d.canBeZero ? ` · min zero form \`${d.zeroBits}b\`` : ""}  \n**SchemaHash:** \`${hex32(d.schemaHash)}\``,
    );
  } else if (d.kind === "union") {
    lines.push("```bistro\nunion " + d.name + "\n```");
    if (d.doc) lines.push(d.doc);
    lines.push(
      `**FQN:** \`${d.fqn}\`  \n**Wire:** ${formatByteBitRange(d.minBits, d.maxBits)} · \`${d.tagBits}b\` tag · ${d.variants.length} variants  \n**SchemaHash:** \`${hex32(d.schemaHash)}\``,
    );
  }
  return lines.join("\n\n");
}

function formatConstHover(c: ConstDecl): string {
  const lines = ["```bistro\nconst " + c.name + " = " + c.value.toString() + ";\n```"];
  if (c.doc) lines.push(c.doc);
  lines.push(`**FQN:** \`${c.fqn}\` · hex \`0x${(c.value < 0n ? -c.value : c.value).toString(16).toUpperCase()}\``);
  return lines.join("\n\n");
}

function formatTypeRefHover(t: TypeRef, field?: StructField): string {
  const lines: string[] = [];
  const header = field
    ? `${formatTypeDisplay(t)} ${field.name};`
    : formatTypeDisplay(t);
  lines.push("```bistro\n" + header + "\n```");
  if (field?.doc) lines.push(field.doc);

  const details: string[] = [];
  const minB = field ? field.minBits : typeMinBits(t);
  const maxB = field ? field.maxBits : typeMaxBits(t);
  if (t.base === "int" && t.rangeMin !== undefined && t.rangeMax !== undefined && t.rangeWidth) {
    const valCount = t.rangeMax! - t.rangeMin! + 1n;
    const valLabel = valCount === 1n ? "1 value" : `${valCount} values`;
    details.push(`**Wire:** ${formatBitRange(minB, maxB)} (${valLabel})`);
    details.push(`**Range:** \`[${t.rangeMin}, ${t.rangeMax}]\` (\`${valLabel}\`, \`${t.rangeWidth}b\` unsigned offset)`);
  } else {
    details.push(`**Wire:** ${formatBitRange(minB, maxB)}`);
  }

  if (t.base === "int" && t.rangeMin !== undefined && t.rangeMax !== undefined && t.rangeWidth) {
    // range already included above
  } else if (t.base === "fixed" && t.fixedWidth && t.fixedSteps !== undefined) {
    details.push(
      `**Fixed-point:** \`${t.fixedWidth}b\` · \`${t.fixedSteps}\` steps · step \`${t.fixedStepDec}\` · range \`[${t.fixedMinDec}, ${t.fixedMaxDec}]\`${t.fixedExactZero ? ` · exact zero at \`q=${t.fixedQZero}\`` : ""}`,
    );
  } else if (parseQnormPrim(t.base) !== null && t.qnormWidth) {
    const m = t.qnormSymmetric ? (1 << (t.qnormWidth - 1)) - 1 : (1 << t.qnormWidth) - 1;
    const step = t.qnormSymmetric ? t.qnormMax! / m : (t.qnormMax! - t.qnormMin!) / m;
    details.push(
      `**Quantized float:** \`${t.qnormWidth}b\` (${t.qnormSymmetric ? "symmetric signed" : "asymmetric unsigned"}, \`M=${m}\`, resolution ≈ \`${Number(step.toPrecision(4))}\`${t.qnormExactZero ? ` · exact zero at \`q=${t.qnormQZero}\`` : ""})`,
    );
  } else if (t.base in LEB128_MAX_BITS) {
    details.push(`**Bounded LEB128:** \`8..${LEB128_MAX_BITS[t.base]}b\`${t.base.startsWith("i") ? " (ZigZag signed)" : ""}`);
  } else if (t.base === "ascii") {
    details.push("**Encoding:** 7-bit printable ASCII (`0x20..0x7E`)");
  } else if (t.base === "string") {
    details.push("**Encoding:** 8-bit valid UTF-8 bytes");
  } else {
    const fp = parseFixedPrim(t.base);
    if (fp) {
      const rangeStr =
        fp.kind === "ubits"
          ? `[0, ${(1n << BigInt(fp.width)) - 1n}]`
          : `[${-(1n << BigInt(fp.width - 1))}, ${(1n << BigInt(fp.width - 1)) - 1n}]`;
      details.push(`**Integer:** \`${fp.width}b\` ${fp.kind === "ubits" ? "unsigned" : "two's complement signed"} \`${rangeStr}\``);
    }
  }

  if (t.arrayKind === "bounded" && t.arraySize !== null) {
    const lb0 = typeLenBits(t, false);
    const lb1 = typeLenBits(t, true);
    details.push(
      `**Bounded array:** \`0..${t.arraySize}\` items · length prefix \`${lb0}b\`${lb1 < lb0 ? ` (\`${lb1}b\` when masked in Mode 1)` : ""}`,
    );
  } else if (t.arrayKind === "fixed" && t.arraySize !== null) {
    details.push(`**Fixed array:** \`${t.arraySize}\` elements inline (0 length bits)`);
  }

  if (t.elemOptional) {
    details.push(
      `**Element presence:** \`1b\` per-element optional flag (\`0\` = absent${t.sparse ? ", `10` = zero (`2b`), `11` + payload = non-zero" : ", `1` + payload = present"})`,
    );
  }

  if (field) {
    if (field.maskable) {
      details.push(`**Message mask:** maskable at \`mask[${field.maskIndex}]\` (omitting zero saves \`${field.zeroBits}b\`)`);
    } else {
      details.push(`**Message mask:** inline (not masked${field.zeroBits > 0 ? `, zero form \`${field.zeroBits}b\`` : ""})`);
    }
  }

  lines.push(details.join("  \n"));

  if (t.resolved) {
    lines.push("---\n" + formatDeclHover(t.resolved));
  }
  return lines.join("\n\n");
}

connection.onHover((params): Hover | null => {
  const unit = getOrCompile(params.textDocument.uri);
  if (!unit) return null;
  const root = unit.root;
  const pos = params.position;

  // Check symbol references first (type refs, const refs, imports)
  for (const ref of unit.references) {
    if (ref.range.file !== root.file || !posInRange(pos, ref.range)) continue;
    if (ref.kind === "const" && ref.targetFqn) {
      const c = unit.consts.get(ref.targetFqn);
      if (c) {
        return {
          contents: { kind: MarkupKind.Markdown, value: formatConstHover(c) },
          range: toLspRange(ref.range),
        };
      }
    } else if (ref.kind === "type" && ref.targetFqn) {
      const d = unit.types.get(ref.targetFqn);
      if (d) {
        return {
          contents: { kind: MarkupKind.Markdown, value: formatDeclHover(d) },
          range: toLspRange(ref.range),
        };
      }
    } else if (ref.kind === "import" && ref.targetFile) {
      const sf = unit.files.get(ref.targetFile);
      const count = sf ? sf.decls.length + sf.consts.length : 0;
      return {
        contents: {
          kind: MarkupKind.Markdown,
          value: `**Import:** \`${ref.name}\`  \nResolved: \`${ref.targetFile}\`${sf ? `  \nPackage \`${sf.package}\` (${count} declarations)` : ""}`,
        },
        range: toLspRange(ref.range),
      };
    }
  }

  // Check constants
  for (const c of root.consts) {
    if (posInRange(pos, c.range)) {
      return {
        contents: { kind: MarkupKind.Markdown, value: formatConstHover(c) },
        range: toLspRange(c.nameRange),
      };
    }
  }

  // Check declarations and members
  for (const d of root.decls) {
    if (posInRange(pos, d.nameRange)) {
      return {
        contents: { kind: MarkupKind.Markdown, value: formatDeclHover(d) },
        range: toLspRange(d.nameRange),
      };
    }
    if (d.kind === "struct" || d.kind === "message") {
      for (const f of d.fields) {
        if (!posInRange(pos, f.range)) continue;
        if (f.kind === "reserved") {
          return {
            contents: {
              kind: MarkupKind.Markdown,
              value: `\`reserved ${f.reservedBits};\`  \nWrites **${f.reservedBits}** zero bits (strictly verified as \`0\` on decode; emits no host struct field).`,
            },
            range: toLspRange(f.range),
          };
        }
        if (f.kind === "align") {
          return {
            contents: {
              kind: MarkupKind.Markdown,
              value: `\`align ${f.alignBits};\`  \nPads **0..${f.alignBits! - 1}** zero bits to reach a multiple of **${f.alignBits}** bits from packet start (strictly verified on decode).`,
            },
            range: toLspRange(f.range),
          };
        }
        if (f.kind === "bit") {
          const vals = f.constValues ?? [];
          return {
            contents: {
              kind: MarkupKind.Markdown,
              value: `\`bit ${vals.join(", ")};\`  \nWrites **${f.constBits}** constant wire ${f.constBits === 1 ? "bit" : "bits"} LSB-first (strictly verified on decode with \`InvalidConstant\`; emits no host struct field).`,
            },
            range: toLspRange(f.range),
          };
        }
        if (f.kind === "byte") {
          const vals = f.constValues ?? [];
          const hexes = vals.map((v) => `0x${v.toString(16).toUpperCase().padStart(2, "0")}`);
          return {
            contents: {
              kind: MarkupKind.Markdown,
              value: `\`byte ${hexes.join(", ")};\`  \nWrites **${vals.length}** constant wire ${vals.length === 1 ? "byte" : "bytes"} (**${f.constBits}** bits, LSB-first; strictly verified on decode with \`InvalidConstant\`; emits no host struct field).`,
            },
            range: toLspRange(f.range),
          };
        }
        if (f.type) {
          return {
            contents: { kind: MarkupKind.Markdown, value: formatTypeRefHover(f.type, f) },
            range: toLspRange(f.range),
          };
        }
      }
    } else if (d.kind === "union") {
      for (let i = 0; i < d.variants.length; i++) {
        const v = d.variants[i];
        if (!posInRange(pos, v.range)) continue;
        if (!v.type) {
          return {
            contents: {
              kind: MarkupKind.Markdown,
              value: `**Unit variant** \`${d.name}::${v.name}\`  \n**Tag:** \`${i}\` (${d.tagBits}b) · **Payload:** \`0b\``,
            },
            range: toLspRange(v.range),
          };
        }
        return {
          contents: {
            kind: MarkupKind.Markdown,
            value: `**Union variant** \`${d.name}::${v.name}\` (tag \`${i}\`, \`${d.tagBits}b\` tag)\n\n${formatTypeRefHover(v.type)}`,
          },
          range: toLspRange(v.range),
        };
      }
    }
  }

  return null;
});

/* ---------------- Go to Definition ---------------- */

connection.onDefinition((params): Location | null => {
  const unit = getOrCompile(params.textDocument.uri);
  if (!unit) return null;
  const root = unit.root;
  const pos = params.position;

  for (const ref of unit.references) {
    if (ref.range.file !== root.file || !posInRange(pos, ref.range)) continue;
    if (ref.kind === "import" && ref.targetFile) {
      return Location.create(fsPathToUri(ref.targetFile), Range.create(0, 0, 0, 0));
    }
    if (ref.targetFile && ref.targetRange) {
      return Location.create(fsPathToUri(ref.targetFile), toLspRange(ref.targetRange));
    }
  }
  return null;
});

/* ---------------- Find All References ---------------- */

function findTargetFqnAt(unit: CompiledUnit, file: string, pos: Position): { fqn: string; declRange: SourceRange; declFile: string } | null {
  for (const ref of unit.references) {
    if (ref.range.file === file && posInRange(pos, ref.range) && ref.targetFqn && ref.targetFile && ref.targetRange) {
      return { fqn: ref.targetFqn, declRange: ref.targetRange, declFile: ref.targetFile };
    }
  }
  const sf = unit.files.get(file);
  if (sf) {
    for (const c of sf.consts) {
      if (posInRange(pos, c.nameRange)) return { fqn: c.fqn, declRange: c.nameRange, declFile: sf.file };
    }
    for (const d of sf.decls) {
      if (posInRange(pos, d.nameRange)) return { fqn: d.fqn, declRange: d.nameRange, declFile: sf.file };
    }
  }
  return null;
}

connection.onReferences((params): Location[] => {
  const unit = getOrCompile(params.textDocument.uri);
  if (!unit) return [];
  const target = findTargetFqnAt(unit, unit.root.file, params.position);
  if (!target) return [];

  const locations: Location[] = [];
  const seen = new Set<string>();
  const addLoc = (file: string, range: SourceRange): void => {
    const uri = fsPathToUri(file);
    const r = toLspRange(range);
    const key = `${uri}:${r.start.line}:${r.start.character}:${r.end.line}:${r.end.character}`;
    if (seen.has(key)) return;
    seen.add(key);
    locations.push(Location.create(uri, r));
  };

  if (params.context.includeDeclaration) {
    addLoc(target.declFile, target.declRange);
  }

  // Gather references from this unit AND any other cached open units
  const units = new Set<CompiledUnit>([unit, ...unitCache.values()]);
  for (const u of units) {
    for (const ref of u.references) {
      if (ref.targetFqn === target.fqn) {
        addLoc(ref.range.file, ref.range);
      }
    }
  }
  return locations;
});

/* ---------------- Rename Symbol ---------------- */

connection.onPrepareRename((params) => {
  const unit = getOrCompile(params.textDocument.uri);
  if (!unit) return null;
  const target = findTargetFqnAt(unit, unit.root.file, params.position);
  if (!target) return null;
  for (const ref of unit.references) {
    if (ref.range.file === unit.root.file && posInRange(params.position, ref.range)) {
      const parts = ref.name.split(".");
      const shortName = parts[parts.length - 1];
      const endCol = ref.range.end.col;
      const startCol = Math.max(ref.range.start.col, endCol - shortName.length);
      return {
        range: Range.create(ref.range.end.line - 1, startCol - 1, ref.range.end.line - 1, endCol - 1),
        placeholder: shortName,
      };
    }
  }
  const shortName = target.fqn.split(".").pop() || target.fqn;
  return { range: toLspRange(target.declRange), placeholder: shortName };
});

connection.onRenameRequest((params): WorkspaceEdit | null => {
  const unit = getOrCompile(params.textDocument.uri);
  if (!unit) return null;
  const target = findTargetFqnAt(unit, unit.root.file, params.position);
  if (!target) return null;
  if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(params.newName)) return null;

  const changes: Record<string, TextEdit[]> = {};
  const seen = new Set<string>();
  const addEdit = (file: string, range: Range, newText: string): void => {
    const uri = fsPathToUri(file);
    const key = `${uri}:${range.start.line}:${range.start.character}:${range.end.line}:${range.end.character}`;
    if (seen.has(key)) return;
    seen.add(key);
    if (!changes[uri]) changes[uri] = [];
    changes[uri].push(TextEdit.replace(range, newText));
  };

  addEdit(target.declFile, toLspRange(target.declRange), params.newName);

  const units = new Set<CompiledUnit>([unit, ...unitCache.values()]);
  for (const u of units) {
    for (const ref of u.references) {
      if (ref.targetFqn !== target.fqn) continue;
      const parts = ref.name.split(".");
      const replacement = parts.length > 1 ? `${parts.slice(0, -1).join(".")}.${params.newName}` : params.newName;
      addEdit(ref.range.file, toLspRange(ref.range), replacement);
    }
  }

  return { changes };
});

/* ---------------- Document Links (clickable imports) ---------------- */

connection.onDocumentLinks((params): DocumentLink[] => {
  const unit = getOrCompile(params.textDocument.uri);
  if (!unit) return [];
  const links: DocumentLink[] = [];
  for (const imp of unit.root.imports) {
    if (!imp.resolvedFile) continue;
    links.push({
      range: toLspRange(imp.pathRange),
      target: fsPathToUri(imp.resolvedFile),
      tooltip: `Open ${imp.resolvedFile}`,
    });
  }
  return links;
});

/* ---------------- Document Symbols (Outline) ---------------- */

connection.onDocumentSymbol((params): DocumentSymbol[] => {
  const unit = getOrCompile(params.textDocument.uri);
  if (!unit) return [];
  const out: DocumentSymbol[] = [];

  for (const c of unit.root.consts) {
    out.push({
      name: c.name,
      detail: `= ${c.value}`,
      kind: SymbolKind.Constant,
      range: toLspRange(c.range),
      selectionRange: toLspRange(c.nameRange),
    });
  }

  for (const d of unit.root.decls) {
    if (d.kind === "enum") {
      out.push({
        name: d.name,
        detail: `${d.rawBaseType} (${formatByteBitRange(d.minBits, d.maxBits, false)})`,
        kind: SymbolKind.Enum,
        range: toLspRange(d.range),
        selectionRange: toLspRange(d.nameRange),
        children: d.items.map((it) => ({
          name: it.name,
          detail: `= ${it.value}`,
          kind: SymbolKind.EnumMember,
          range: toLspRange(it.range),
          selectionRange: toLspRange(it.nameRange),
        })),
      });
    } else if (d.kind === "flags") {
      out.push({
        name: d.name,
        detail: `${d.rawBaseType} (${formatByteBitRange(d.minBits, d.maxBits, false)})`,
        kind: SymbolKind.Enum,
        range: toLspRange(d.range),
        selectionRange: toLspRange(d.nameRange),
        children: d.items.map((it) => ({
          name: it.name,
          detail: `bit ${it.bit}`,
          kind: SymbolKind.EnumMember,
          range: toLspRange(it.range),
          selectionRange: toLspRange(it.nameRange),
        })),
      });
    } else if (d.kind === "struct" || d.kind === "message") {
      const sizeRange = formatByteBitRange(d.minBits, d.maxBits);
      const maskDetail =
        d.kind === "message" && d.maskBits > 0
          ? `, ${d.maskBits} ${d.maskBits === 1 ? "bit" : "bits"} mask`
          : "";
      const detail = `${sizeRange}${maskDetail}`;
      out.push({
        name: d.name,
        detail,
        kind: d.kind === "message" ? SymbolKind.Class : SymbolKind.Struct,
        range: toLspRange(d.range),
        selectionRange: toLspRange(d.nameRange),
        children: d.fields
          .filter((f) => f.kind === "field")
          .map((f) => ({
            name: f.name,
            detail: formatTypeDisplay(f.type!),
            kind: SymbolKind.Field,
            range: toLspRange(f.range),
            selectionRange: toLspRange(f.nameRange),
          })),
      });
    } else if (d.kind === "union") {
      out.push({
        name: d.name,
        detail: `${formatByteBitRange(d.minBits, d.maxBits)}, tag ${d.tagBits}b`,
        kind: SymbolKind.Interface,
        range: toLspRange(d.range),
        selectionRange: toLspRange(d.nameRange),
        children: d.variants.map((v, idx) => ({
          name: v.name,
          detail: v.type ? `tag ${idx}: ${formatTypeDisplay(v.type)}` : `tag ${idx}: unit (0 bits)`,
          kind: SymbolKind.Field,
          range: toLspRange(v.range),
          selectionRange: toLspRange(v.nameRange),
        })),
      });
    }
  }

  return out;
});

/* ---------------- Context-Aware Completion ---------------- */

const BUILTIN_TYPE_COMPLETIONS: Array<{ label: string; detail: string; insertText?: string }> = [
  { label: "bool", detail: "1-bit boolean" },
  { label: "uint8", detail: "8-bit fixed unsigned (alias for ubits8)" },
  { label: "int8", detail: "8-bit fixed signed (alias for sbits8)" },
  { label: "uint16", detail: "8..18b Bounded LEB128 unsigned" },
  { label: "int16", detail: "8..18b ZigZag + Bounded LEB128 signed" },
  { label: "uint32", detail: "8..36b Bounded LEB128 unsigned" },
  { label: "int32", detail: "8..36b ZigZag + Bounded LEB128 signed" },
  { label: "uint64", detail: "8..72b Bounded LEB128 unsigned" },
  { label: "int64", detail: "8..72b ZigZag + Bounded LEB128 signed" },
  { label: "ubits", detail: "Fixed W-bit unsigned (ubits1..ubits64)", insertText: "ubits${1:8}" },
  { label: "sbits", detail: "Fixed W-bit signed (sbits2..sbits64)", insertText: "sbits${1:8}" },
  { label: "int<min, max>", detail: "Constrained integer range", insertText: "int<${1:0}, ${2:100}>" },
  { label: "qnorm", detail: "Quantized float qnorm2..24<min, max>", insertText: "qnorm${1:10}<${2:-1.0}, ${3:1.0}>" },
  { label: "fixed<min, max, step>", detail: "Linearly scaled fixed-point float", insertText: "fixed<${1:-40.0}, ${2:85.0}, ${3:0.25}>" },
  { label: "float16", detail: "16-bit IEEE 754 binary16" },
  { label: "float", detail: "32-bit IEEE 754 binary32" },
  { label: "double", detail: "64-bit IEEE 754 binary64" },
  { label: "bytes", detail: "Raw byte array (requires [N] or [..Max])" },
  { label: "string", detail: "Valid UTF-8 byte string (requires [N] or [..Max])" },
  { label: "ascii", detail: "7-bit printable ASCII string (requires [N] or [..Max])" },
];

connection.onCompletion((params): CompletionItem[] => {
  const doc = documents.get(params.textDocument.uri);
  const unit = getOrCompile(params.textDocument.uri);
  if (!doc || !unit) return [];

  const text = doc.getText();
  const offset = doc.offsetAt(params.position);
  const linePrefix = text.slice(text.lastIndexOf("\n", Math.max(0, offset - 1)) + 1, offset);

  const visibleFiles = new Set<string>([unit.root.file]);
  for (const imp of unit.root.imports) {
    if (imp.resolvedFile) visibleFiles.add(imp.resolvedFile);
  }

  // Inside [...], int<...>, or bit/byte directives -> suggest visible constants
  const constDirectiveMatch = /^\s*(bit|byte)\s+(?:[^;]*,\s*)?[A-Za-z0-9_.]*$/.exec(linePrefix);
  if (
    /\[(?:\.\.)?\s*[A-Za-z0-9_.]*$/.test(linePrefix) ||
    /\bint<[^>]*$/.test(linePrefix) ||
    constDirectiveMatch !== null
  ) {
    const maxConst = constDirectiveMatch ? (constDirectiveMatch[1] === "bit" ? 1n : 255n) : null;
    const items: CompletionItem[] = [];
    for (const c of unit.consts.values()) {
      if (!visibleFiles.has(c.file)) continue;
      if (maxConst !== null && (c.value < 0n || c.value > maxConst)) continue;
      const label = c.package === unit.root.package ? c.name : c.fqn;
      items.push({
        label,
        kind: CompletionItemKind.Constant,
        detail: `const = ${c.value}`,
        documentation: c.doc,
      });
    }
    return items;
  }

  // After enum/flags `:` -> suggest underlying integer types
  if (/^\s*enum\s+[A-Za-z_][A-Za-z0-9_]*\s*:\s*[A-Za-z0-9_]*$/.test(linePrefix)) {
    return ["ubits2", "ubits3", "ubits4", "ubits5", "ubits6", "ubits7", "uint8", "int8", "sbits4", "sbits8", "uint16", "int16", "uint32", "int32"].map((label) => ({
      label,
      kind: CompletionItemKind.TypeParameter,
      detail: "enum underlying integer type",
    }));
  }
  if (/^\s*flags\s+[A-Za-z_][A-Za-z0-9_]*\s*:\s*[A-Za-z0-9_]*$/.test(linePrefix)) {
    return ["ubits4", "uint8", "ubits16", "ubits32", "ubits64"].map((label) => ({
      label,
      kind: CompletionItemKind.TypeParameter,
      detail: "flags underlying unsigned type",
    }));
  }

  // Determine enclosing declaration (if any)
  let enclosing: Decl | null = null;
  for (const d of unit.root.decls) {
    if (posInRange(params.position, d.range)) {
      enclosing = d;
      break;
    }
  }

  // Inside struct / message / union body
  if (enclosing && (enclosing.kind === "struct" || enclosing.kind === "message" || enclosing.kind === "union")) {
    const items: CompletionItem[] = [];
    const insideElemParen = linePrefix.lastIndexOf("(") > linePrefix.lastIndexOf(")");

    // Modifiers
    const mods = insideElemParen
      ? enclosing.kind === "union"
        ? ["optional", "clamped"]
        : ["optional", "sparse", "clamped"]
      : enclosing.kind === "union"
        ? ["optional", "clamped", "truncated"]
        : ["optional", "sparse", "clamped", "truncated"];
    for (const m of mods) {
      items.push({
        label: m,
        kind: CompletionItemKind.Keyword,
        detail: insideElemParen ? "element modifier" : "field modifier",
      });
    }

    // Layout directives (struct/message only, outside parenthesized element type)
    if (!insideElemParen && enclosing.kind !== "union") {
      items.push(
        {
          label: "reserved",
          kind: CompletionItemKind.Keyword,
          detail: "Emit N zero bits (1..64)",
          insertText: "reserved ${1:2};",
          insertTextFormat: InsertTextFormat.Snippet,
        },
        {
          label: "align",
          kind: CompletionItemKind.Keyword,
          detail: "Align stream to 2/4/8/16/32/64 bits",
          insertText: "align ${1|2,4,8,16,32,64|};",
          insertTextFormat: InsertTextFormat.Snippet,
        },
        {
          label: "bit",
          kind: CompletionItemKind.Keyword,
          detail: "Emit constant wire bit(s) (0..1), verified on decode",
          insertText: "bit ${1:1};",
          insertTextFormat: InsertTextFormat.Snippet,
        },
        {
          label: "byte",
          kind: CompletionItemKind.Keyword,
          detail: "Emit constant wire byte(s) (0..255), verified on decode",
          insertText: "byte ${1:0xAA};",
          insertTextFormat: InsertTextFormat.Snippet,
        },
      );
    }

    if (!insideElemParen) {
      items.push({
        label: "(optional T)",
        kind: CompletionItemKind.Snippet,
        detail: "Array with per-element optional presence bits",
        insertText: "(optional ${1:uint8}) ${2:items}[..${3:8}];",
        insertTextFormat: InsertTextFormat.Snippet,
      });
    }

    // Built-in types (bytes/string/ascii cannot be wrapped in parenthesized element type)
    for (const bt of BUILTIN_TYPE_COMPLETIONS) {
      if (insideElemParen && (bt.label === "bytes" || bt.label === "string" || bt.label === "ascii")) {
        continue;
      }
      items.push({
        label: bt.label,
        kind: CompletionItemKind.TypeParameter,
        detail: bt.detail,
        insertText: bt.insertText,
        insertTextFormat: bt.insertText ? InsertTextFormat.Snippet : InsertTextFormat.PlainText,
      });
    }

    // Visible user types
    for (const d of unit.types.values()) {
      if (!visibleFiles.has(d.file)) continue;
      if (d.fqn === enclosing.fqn) continue;
      const label = d.package === unit.root.package ? d.name : d.fqn;
      items.push({
        label,
        kind:
          d.kind === "enum" || d.kind === "flags"
            ? CompletionItemKind.Enum
            : d.kind === "union"
              ? CompletionItemKind.Interface
              : CompletionItemKind.Struct,
        detail: `${d.kind} · ${formatByteBitRange(d.minBits, d.maxBits, d.kind !== "enum" && d.kind !== "flags")}`,
        documentation: d.doc,
      });
    }

    return items;
  }

  // Top-level keywords
  return [
    { label: "syntax", kind: CompletionItemKind.Keyword, insertText: 'syntax = "bistro1";', insertTextFormat: InsertTextFormat.Snippet },
    { label: "package", kind: CompletionItemKind.Keyword, insertText: "package ${1:my.pkg};", insertTextFormat: InsertTextFormat.Snippet },
    { label: "import", kind: CompletionItemKind.Keyword, insertText: 'import "${1:common.bistro}";', insertTextFormat: InsertTextFormat.Snippet },
    { label: "const", kind: CompletionItemKind.Keyword, insertText: "const ${1:MAX_ITEMS} = ${2:16};", insertTextFormat: InsertTextFormat.Snippet },
    { label: "enum", kind: CompletionItemKind.Keyword, insertText: "enum ${1:Mode} : ${2:ubits3} {\n  ${3:NONE} = 0;\n}", insertTextFormat: InsertTextFormat.Snippet },
    { label: "flags", kind: CompletionItemKind.Keyword, insertText: "flags ${1:StatusFlags} : ${2:uint8} {\n  ${3:READY} = 0;\n}", insertTextFormat: InsertTextFormat.Snippet },
    { label: "struct", kind: CompletionItemKind.Keyword, insertText: "struct ${1:MyStruct} {\n  $0\n}", insertTextFormat: InsertTextFormat.Snippet },
    { label: "message", kind: CompletionItemKind.Keyword, insertText: "message ${1:MyMessage} {\n  $0\n}", insertTextFormat: InsertTextFormat.Snippet },
    { label: "union", kind: CompletionItemKind.Keyword, insertText: "union ${1:Packet} {\n  $0\n}", insertTextFormat: InsertTextFormat.Snippet },
  ];
});

/* ---------------- CodeLens (Bit Budgets, SchemaHash & Inspect) ---------------- */

connection.onCodeLens(async (params): Promise<CodeLens[]> => {
  const settings = await getSettings();
  if (!settings.codeLens.enable) return [];
  const unit = getOrCompile(params.textDocument.uri);
  if (!unit) return [];

  const lenses: CodeLens[] = [];

  if (unit.root.syntaxRange) {
    const rootHash = hex32(unit.schemaHash);
    lenses.push({
      range: toLspRange(unit.root.syntaxRange),
      command: {
        title: `SchemaHash ${rootHash}`,
        command: "bistro.copySchemaHash",
        arguments: [unit.root.package || "root", rootHash],
      },
    });
  }

  for (const d of unit.root.decls) {
    const range = toLspRange(d.nameRange);
    const hashStr = hex32(d.schemaHash);

    if (d.kind === "message") {
      const maskPart =
        d.maskBits > 0
          ? ` · ${d.maskBits} ${d.maskBits === 1 ? "bit" : "bits"} mask`
          : " · inline";
      const showFields = expandedFieldHints.has(`${params.textDocument.uri}::${d.fqn}`);
      lenses.push({
        range,
        command: {
          title: `${formatByteBitRange(d.minBits, d.maxBits)}${maskPart} · ${hashStr}`,
          command: "bistro.copySchemaHash",
          arguments: [d.fqn, hashStr],
        },
      });
      if (d.fields.length > 0) {
        lenses.push({
          range,
          command: {
            title: showFields ? "Hide field hints" : "Show field hints",
            command: "bistro.toggleFieldHints",
            arguments: [params.textDocument.uri, d.fqn],
          },
        });
      }
      lenses.push({
        range,
        command: {
          title: "Inspect",
          command: "bistro.openInspector",
          arguments: [params.textDocument.uri, d.name],
        },
      });
      if (showFields) {
        for (const f of d.fields) {
          lenses.push({
            range: toLspRange(f.range),
            command: {
              title: formatFieldWireSummary(f),
              command: "",
            },
          });
        }
      }
    } else if (d.kind === "struct") {
      const showFields = expandedFieldHints.has(`${params.textDocument.uri}::${d.fqn}`);
      lenses.push({
        range,
        command: {
          title: `${formatByteBitRange(d.minBits, d.maxBits)} · ${hashStr}`,
          command: "bistro.copySchemaHash",
          arguments: [d.fqn, hashStr],
        },
      });
      if (d.fields.length > 0) {
        lenses.push({
          range,
          command: {
            title: showFields ? "Hide field hints" : "Show field hints",
            command: "bistro.toggleFieldHints",
            arguments: [params.textDocument.uri, d.fqn],
          },
        });
      }
      lenses.push({
        range,
        command: {
          title: "Inspect",
          command: "bistro.openInspector",
          arguments: [params.textDocument.uri, d.name],
        },
      });
      if (showFields) {
        for (const f of d.fields) {
          lenses.push({
            range: toLspRange(f.range),
            command: {
              title: formatFieldWireSummary(f),
              command: "",
            },
          });
        }
      }
    } else if (d.kind === "union") {
      const showFields = expandedFieldHints.has(`${params.textDocument.uri}::${d.fqn}`);
      lenses.push({
        range,
        command: {
          title: `${formatByteBitRange(d.minBits, d.maxBits)} · tag ${d.tagBits} ${d.tagBits === 1 ? "bit" : "bits"} · ${d.variants.length} variants · ${hashStr}`,
          command: "bistro.copySchemaHash",
          arguments: [d.fqn, hashStr],
        },
      });
      if (d.variants.length > 0) {
        lenses.push({
          range,
          command: {
            title: showFields ? "Hide field hints" : "Show field hints",
            command: "bistro.toggleFieldHints",
            arguments: [params.textDocument.uri, d.fqn],
          },
        });
      }
      lenses.push({
        range,
        command: {
          title: "Inspect",
          command: "bistro.openInspector",
          arguments: [params.textDocument.uri, d.name],
        },
      });
      if (showFields) {
        for (let i = 0; i < d.variants.length; i++) {
          const v = d.variants[i];
          const sizeLabel = v.type
            ? formatBitRange(typeMinBits(v.type), typeMaxBits(v.type))
            : "0 bits (unit)";
          lenses.push({
            range: toLspRange(v.range),
            command: {
              title: `tag ${i} · ${sizeLabel}`,
              command: "",
            },
          });
        }
      }
    } else if (d.kind === "enum") {
      lenses.push({
        range,
        command: {
          title: `${formatByteBitRange(d.minBits, d.maxBits, false)} · ${d.items.length} values · ${hashStr}`,
          command: "bistro.copySchemaHash",
          arguments: [d.fqn, hashStr],
        },
      });
    } else if (d.kind === "flags") {
      lenses.push({
        range,
        command: {
          title: `${formatByteBitRange(d.minBits, d.maxBits, false)} · mask 0x${d.validMask.toString(16).toUpperCase()} · ${hashStr}`,
          command: "bistro.copySchemaHash",
          arguments: [d.fqn, hashStr],
        },
      });
    }
  }
  return lenses;
});

/* ---------------- Semantic Tokens ---------------- */

connection.languages.semanticTokens.on((params) => {
  const builder = new SemanticTokensBuilder();
  const unit = getOrCompile(params.textDocument.uri);
  if (!unit) return builder.build();

  type SemToken = { line: number; col: number; len: number; typeIdx: number; modBits: number };
  const raw: SemToken[] = [];

  const pushRange = (r: SourceRange, typeIdx: number, modBits = 0): void => {
    if (r.file !== unit.root.file) return;
    if (r.start.line !== r.end.line) return;
    const len = r.end.col - r.start.col;
    if (len <= 0) return;
    raw.push({ line: r.start.line - 1, col: r.start.col - 1, len, typeIdx, modBits });
  };

  // Type indices: 0=namespace, 1=type, 2=enum, 3=struct, 4=enumMember, 5=property, 6=variable, 7=keyword, 8=modifier
  // Mod bits: 1=declaration, 2=readonly
  for (const c of unit.root.consts) {
    pushRange(c.nameRange, 6, 1 | 2);
  }
  for (const d of unit.root.decls) {
    if (d.kind === "enum" || d.kind === "flags") {
      pushRange(d.nameRange, 2, 1);
      for (const it of d.items) pushRange(it.nameRange, 4, 1 | 2);
    } else if (d.kind === "struct" || d.kind === "message") {
      pushRange(d.nameRange, 3, 1);
      for (const f of d.fields) {
        if (f.kind === "field") pushRange(f.nameRange, 5, 1);
      }
    } else if (d.kind === "union") {
      pushRange(d.nameRange, 1, 1);
      for (const v of d.variants) {
        pushRange(v.nameRange, v.type ? 5 : 4, 1);
      }
    }
  }
  for (const ref of unit.references) {
    if (ref.range.file !== unit.root.file) continue;
    if (ref.kind === "const") pushRange(ref.range, 6, 2);
    else if (ref.kind === "type") {
      const target = ref.targetFqn ? unit.types.get(ref.targetFqn) : null;
      const idx = target && (target.kind === "enum" || target.kind === "flags") ? 2 : 3;
      pushRange(ref.range, idx, 0);
    }
  }

  raw.sort((a, b) => a.line - b.line || a.col - b.col);
  let lastLine = -1;
  let lastEnd = -1;
  for (const t of raw) {
    if (t.line === lastLine && t.col < lastEnd) continue;
    builder.push(t.line, t.col, t.len, t.typeIdx, t.modBits);
    lastLine = t.line;
    lastEnd = t.col + t.len;
  }

  return builder.build();
});

documents.listen(connection);
connection.listen();
