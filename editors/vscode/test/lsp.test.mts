import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import * as fs from "node:fs";
import * as path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SERVER_JS = path.resolve(__dirname, "../dist/server.js");
const SCHEMAS_DIR = path.resolve(__dirname, "../../../tests/schemas");

interface RpcMessage {
  jsonrpc: "2.0";
  id?: number;
  method?: string;
  params?: unknown;
  result?: unknown;
  error?: unknown;
}

class LspClientHarness {
  private proc;
  private nextId = 1;
  private buf = Buffer.alloc(0);
  private pending = new Map<number, { resolve: (v: unknown) => void; reject: (e: unknown) => void }>();
  public notifications: RpcMessage[] = [];
  private notifWaiters: Array<{
    method: string;
    predicate?: (m: RpcMessage) => boolean;
    resolve: (m: RpcMessage) => void;
  }> = [];

  constructor() {
    this.proc = spawn(process.execPath, [SERVER_JS, "--stdio"], {
      stdio: ["pipe", "pipe", "pipe"],
    });
    this.proc.stdout.on("data", (chunk: Buffer) => this.onData(chunk));
  }

  private onData(chunk: Buffer): void {
    this.buf = Buffer.concat([this.buf, chunk]);
    while (true) {
      const headerEnd = this.buf.indexOf("\r\n\r\n");
      if (headerEnd < 0) return;
      const header = this.buf.subarray(0, headerEnd).toString("ascii");
      const m = /Content-Length:\s*(\d+)/i.exec(header);
      if (!m) throw new Error(`Invalid LSP header: ${header}`);
      const len = Number(m[1]);
      const bodyStart = headerEnd + 4;
      if (this.buf.length < bodyStart + len) return;
      const json = this.buf.subarray(bodyStart, bodyStart + len).toString("utf8");
      this.buf = this.buf.subarray(bodyStart + len);
      const msg = JSON.parse(json) as RpcMessage;
      if (msg.id !== undefined && this.pending.has(msg.id)) {
        const p = this.pending.get(msg.id)!;
        this.pending.delete(msg.id);
        if (msg.error) p.reject(new Error(JSON.stringify(msg.error)));
        else p.resolve(msg.result);
      } else if (msg.method) {
        this.notifications.push(msg);
        const idx = this.notifWaiters.findIndex(
          (w) => w.method === msg.method && (!w.predicate || w.predicate(msg)),
        );
        if (idx >= 0) {
          const [w] = this.notifWaiters.splice(idx, 1);
          w.resolve(msg);
        }
      }
    }
  }

  private send(msg: RpcMessage): void {
    const body = Buffer.from(JSON.stringify(msg), "utf8");
    const header = Buffer.from(`Content-Length: ${body.length}\r\n\r\n`, "ascii");
    this.proc.stdin.write(Buffer.concat([header, body]));
  }

  request<T = unknown>(method: string, params: unknown): Promise<T> {
    const id = this.nextId++;
    return new Promise<T>((resolve, reject) => {
      this.pending.set(id, { resolve: resolve as (v: unknown) => void, reject });
      this.send({ jsonrpc: "2.0", id, method, params });
    });
  }

  notify(method: string, params: unknown): void {
    this.send({ jsonrpc: "2.0", method, params });
  }

  waitForNotification(
    method: string,
    timeoutMs = 4000,
    predicate?: (m: RpcMessage) => boolean,
  ): Promise<RpcMessage> {
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error(`Timed out waiting for ${method}`)), timeoutMs);
      this.notifWaiters.push({
        method,
        predicate,
        resolve: (m) => {
          clearTimeout(timer);
          resolve(m);
        },
      });
    });
  }

  async close(): Promise<void> {
    try {
      await this.request("shutdown", null);
      this.notify("exit", null);
    } catch {
      // ignore
    }
    this.proc.kill();
  }
}

describe("BISTRO LSP Server end-to-end", () => {
  it("provides diagnostics, hover, go-to-definition, CodeLens, inlay hints, completion, and rename", async () => {
    const lsp = new LspClientHarness();
    try {
      const initResult = await lsp.request<{ capabilities: Record<string, unknown> }>("initialize", {
        processId: process.pid,
        rootUri: pathToFileURL(SCHEMAS_DIR).toString(),
        capabilities: {},
      });
      assert.ok(initResult.capabilities.hoverProvider);
      assert.ok(initResult.capabilities.definitionProvider);
      assert.ok(initResult.capabilities.codeLensProvider);
      assert.equal(initResult.capabilities.inlayHintProvider, undefined);
      lsp.notify("initialized", {});

      const commandsPath = path.join(SCHEMAS_DIR, "commands.bistro");
      const commandsUri = pathToFileURL(commandsPath).toString();
      const commandsText = fs.readFileSync(commandsPath, "utf8");
      const commandsLines = commandsText.split("\n");
      const findLine = (needle: string): number => {
        const idx = commandsLines.findIndex((ln) => ln.includes(needle));
        assert.notEqual(idx, -1, `Could not find ${needle} in commands.bistro`);
        return idx;
      };
      const syntaxLine = findLine('syntax = "bistro1";');
      const commandEnumLine = findLine("enum Command : ubits3");
      const deviceStatusLine = findLine("message DeviceStatus {");
      const accelFieldLine = findLine("optional bist.common.AccelVec accel;");
      const valuesFieldLine = findLine("ubits4 values[..MAX_VALUES];");
      const tempCFieldLine = findLine("fixed<-40.0, 85.0, 0.25> temp_c;");

      const diagPromise = lsp.waitForNotification("textDocument/publishDiagnostics");
      lsp.notify("textDocument/didOpen", {
        textDocument: { uri: commandsUri, languageId: "bistro", version: 1, text: commandsText },
      });

      const diagMsg = await diagPromise;
      const diagParams = diagMsg.params as { uri: string; diagnostics: Array<{ severity: number; message: string }> };
      assert.equal(diagParams.uri, commandsUri);
      assert.equal(
        diagParams.diagnostics.filter((d) => d.severity === 1).length,
        0,
        `Unexpected errors: ${JSON.stringify(diagParams.diagnostics)}`,
      );

      // 1. Go to definition on `bist.common.AccelVec`
      const def = await lsp.request<{ uri: string; range: { start: { line: number } } } | null>(
        "textDocument/definition",
        {
          textDocument: { uri: commandsUri },
          position: { line: accelFieldLine, character: 25 },
        },
      );
      assert.ok(def, "Expected definition for bist.common.AccelVec");
      assert.ok(def.uri.endsWith("common.bistro"), `Expected common.bistro, got ${def.uri}`);
      assert.equal(def.range.start.line, 6);

      // 2. Hover on `fixed<-40.0, 85.0, 0.25> temp_c;`
      const hover = await lsp.request<{ contents: { value: string } } | null>("textDocument/hover", {
        textDocument: { uri: commandsUri },
        position: { line: tempCFieldLine, character: 10 },
      });
      assert.ok(hover);
      assert.match(hover.contents.value, /500.*steps|Fixed-point/);

      // 3. CodeLens includes root SchemaHash above `syntax`, X..Y bits (A..B bytes) on messages, Show/Hide toggle before Inspect
      const lenses = await lsp.request<Array<{ range: { start: { line: number } }; command?: { title: string; command: string; arguments?: unknown[] } }>>(
        "textDocument/codeLens",
        { textDocument: { uri: commandsUri } },
      );
      const rootSyntaxLens = lenses.find((l) => l.range.start.line === syntaxLine);
      assert.ok(rootSyntaxLens?.command?.command === "bistro.copySchemaHash");
      assert.match(rootSyntaxLens.command.title, /^SchemaHash 0x[0-9A-F]{8}$/);

      assert.ok(
        lenses.some(
          (l) =>
            l.command?.command === "bistro.copySchemaHash" &&
            /\d+(?:\.\.\d+)? bits? \(\d+(?:\.\.\d+)? bytes?\)/.test(l.command.title) &&
            /\d+ bits? mask/.test(l.command.title) &&
            !/\/254 B/.test(l.command.title) &&
            /0x[0-9A-F]{8}/.test(l.command.title),
        ),
      );
      const dsLenses = lenses.filter((l) => l.range.start.line === deviceStatusLine); // message DeviceStatus
      assert.equal(dsLenses.length, 3);
      assert.equal(dsLenses[1].command?.command, "bistro.toggleFieldHints");
      assert.equal(dsLenses[1].command?.title, "Show field hints");
      assert.equal(dsLenses[2].command?.command, "bistro.openInspector");
      assert.equal(dsLenses[2].command?.title, "Inspect");
      assert.ok(lenses.every((l) => l.command?.command !== ""));

      // Toggle field hints ON for DeviceStatus and RangeFixedStruct
      const toggleOn = await lsp.request<{ expanded: boolean }>("bistro/toggleFieldHints", {
        uri: commandsUri,
        fqn: "bist.commands.DeviceStatus",
      });
      assert.equal(toggleOn.expanded, true);
      await lsp.request<{ expanded: boolean }>("bistro/toggleFieldHints", {
        uri: commandsUri,
        fqn: "bist.commands.RangeFixedStruct",
      });

      const lensesExpanded = await lsp.request<Array<{ range: { start: { line: number } }; command?: { title: string; command: string } }>>(
        "textDocument/codeLens",
        { textDocument: { uri: commandsUri } },
      );
      const dsHeaderExpanded = lensesExpanded.filter((l) => l.range.start.line === deviceStatusLine);
      assert.equal(dsHeaderExpanded[1].command?.title, "Hide field hints");
      const fieldHints = lensesExpanded.filter((l) => l.command?.command === "");
      assert.equal(fieldHints.length, 14); // 7 in DeviceStatus + 7 in RangeFixedStruct
      // Field hints show bits only (no byte counts) and int<min, max> shows "X bits (Y values)"
      assert.ok(fieldHints.every((l) => !/\bbytes?\b/.test(l.command!.title)));
      assert.ok(fieldHints.some((l) => /\d+\.\.\d+ bits/.test(l.command!.title)));
      assert.ok(fieldHints.some((l) => l.command!.title === "4 bits (11 values)")); // int<10, 20>

      // Toggle back OFF
      const toggleOff = await lsp.request<{ expanded: boolean }>("bistro/toggleFieldHints", {
        uri: commandsUri,
        fqn: "bist.commands.DeviceStatus",
      });
      assert.equal(toggleOff.expanded, false);
      await lsp.request<{ expanded: boolean }>("bistro/toggleFieldHints", {
        uri: commandsUri,
        fqn: "bist.commands.RangeFixedStruct",
      });
      const lensesCollapsed = await lsp.request<Array<{ command?: { command: string } }>>(
        "textDocument/codeLens",
        { textDocument: { uri: commandsUri } },
      );
      assert.ok(lensesCollapsed.every((l) => l.command?.command !== ""));

      // 5. Document links resolve `import "common.bistro";`
      const links = await lsp.request<Array<{ target?: string }>>("textDocument/documentLink", {
        textDocument: { uri: commandsUri },
      });
      assert.equal(links.length, 1);
      assert.ok(links[0].target?.endsWith("common.bistro"));

      // 6. Document symbols include DeviceStatus with child fields
      const symbols = await lsp.request<Array<{ name: string; children?: Array<{ name: string }> }>>(
        "textDocument/documentSymbol",
        { textDocument: { uri: commandsUri } },
      );
      const ds = symbols.find((s) => s.name === "DeviceStatus");
      assert.ok(ds && (ds.children?.length ?? 0) >= 7);

      // 7. Completion inside `[..` suggests visible constants
      const comp = await lsp.request<Array<{ label: string }>>("textDocument/completion", {
        textDocument: { uri: commandsUri },
        position: { line: valuesFieldLine, character: 21 },
      });
      assert.ok(comp.some((c) => c.label === "MAX_VALUES"));

      // 8. Rename `Command` updates enum decl + field reference
      const renameEdit = await lsp.request<{ changes?: Record<string, Array<{ newText: string }>> } | null>(
        "textDocument/rename",
        {
          textDocument: { uri: commandsUri },
          position: { line: commandEnumLine, character: 7 },
          newName: "BootCmd",
        },
      );
      assert.ok(renameEdit?.changes?.[commandsUri]);
      assert.ok(renameEdit.changes[commandsUri].length >= 2);

      // 9. Parenthesized element modifiers: diagnostics hint, go-to-definition, hover, and context-aware completion
      const elemUri = pathToFileURL(path.join(SCHEMAS_DIR, "elem_opt_virtual.bistro")).toString();
      const forElemUri = (m: RpcMessage): boolean => (m.params as { uri?: string })?.uri === elemUri;
      const badDiagP = lsp.waitForNotification("textDocument/publishDiagnostics", 4000, forElemUri);
      lsp.notify("textDocument/didOpen", {
        textDocument: {
          uri: elemUri,
          languageId: "bistro",
          version: 1,
          text: [
            'syntax = "bistro1";',
            "package bist.elem_test;",
            'import "common.bistro";',
            "message ElemTest {",
            "  optional optional ubits7 bad[..4];",
            "}",
          ].join("\n"),
        },
      });
      const badDiag = (await badDiagP).params as { diagnostics: Array<{ severity: number; message: string }> };
      assert.ok(badDiag.diagnostics.some((d) => d.severity === 1 && d.message.includes("optional (optional T)")));

      const okDiagP = lsp.waitForNotification("textDocument/publishDiagnostics", 4000, forElemUri);
      lsp.notify("textDocument/didChange", {
        textDocument: { uri: elemUri, version: 2 },
        contentChanges: [
          {
            text: [
              'syntax = "bistro1";',
              "package bist.elem_test;",
              'import "common.bistro";',
              "message ElemTest {",
              "  optional (optional sparse ubits7) readings[..8];",
              "  (optional bist.common.AccelVec) samples[4];",
              "  (optional ",
              "}",
            ].join("\n"),
          },
        ],
      });
      await okDiagP;

      // Hover on `optional (optional sparse ubits7) readings[..8];` (line 4)
      const elemHover = await lsp.request<{ contents: { value: string } } | null>("textDocument/hover", {
        textDocument: { uri: elemUri },
        position: { line: 4, character: 15 },
      });
      assert.ok(elemHover);
      assert.match(elemHover.contents.value, /optional \(optional sparse ubits7\)\[\.\.8\] readings;/);
      assert.match(elemHover.contents.value, /Element presence/);

      // Go-to-definition on `bist.common.AccelVec` inside `(...)` (line 5)
      const elemDef = await lsp.request<{ uri: string; range: { start: { line: number } } } | null>(
        "textDocument/definition",
        {
          textDocument: { uri: elemUri },
          position: { line: 5, character: 22 },
        },
      );
      assert.ok(elemDef?.uri.endsWith("common.bistro"));

      // Context-aware completion inside `(optional ` (line 6): includes element modifiers (`sparse`, `clamped`), excludes `reserved`, `string`
      const parenComp = await lsp.request<Array<{ label: string; detail?: string }>>("textDocument/completion", {
        textDocument: { uri: elemUri },
        position: { line: 6, character: 12 },
      });
      assert.ok(parenComp.some((c) => c.label === "sparse" && c.detail === "element modifier"));
      assert.ok(parenComp.some((c) => c.label === "clamped" && c.detail === "element modifier"));
      assert.ok(!parenComp.some((c) => c.label === "reserved"));
      assert.ok(!parenComp.some((c) => c.label === "string"));

      // 11. Wire constant directives (`bit`, `byte`), `0b` literals, leading-const warning, hover, Go-to-Def & completions
      const constUri = pathToFileURL(path.join(SCHEMAS_DIR, "const_virtual.bistro")).toString();
      const forConstUri = (m: RpcMessage) => (m.params as { uri?: string } | undefined)?.uri === constUri;
      const warnDiagP = lsp.waitForNotification("textDocument/publishDiagnostics", 4000, forConstUri);
      lsp.notify("textDocument/didOpen", {
        textDocument: {
          uri: constUri,
          languageId: "bistro",
          version: 1,
          text: [
            'syntax = "bistro1";',
            "package bist.const_test;",
            "const SYNC_A = 0xAA;",
            "const TOO_BIG = 300;",
            "message BadHeaderMsg {",
            "  bit 1;",
            "  reserved 7;",
            "  uint16 cmd;",
            "}",
          ].join("\n"),
        },
      });
      const warnDiag = (await warnDiagP).params as { diagnostics: Array<{ severity: number; message: string }> };
      assert.ok(
        warnDiag.diagnostics.some(
          (d) => d.severity === 2 && d.message.includes("follows the 1-bit message mode header"),
        ),
      );

      const cleanConstP = lsp.waitForNotification("textDocument/publishDiagnostics", 4000, forConstUri);
      lsp.notify("textDocument/didChange", {
        textDocument: { uri: constUri, version: 2 },
        contentChanges: [
          {
            text: [
              'syntax = "bistro1";',
              "package bist.const_test;",
              "const SYNC_A = 0xAA;",
              "const TOO_BIG = 300;",
              "struct DeviceFrame {",
              "  byte SYNC_A, 0b0101_0101;",
              "  bit 1;",
              "  reserved 7;",
              "  uint16 cmd;",
              "  byte ",
              "}",
            ].join("\n"),
          },
        ],
      });
      await cleanConstP;

      // Hover on `byte` keyword (line 5, col 2) -> wire constant hover card
      const byteHover = await lsp.request<{ contents: { value: string } } | null>("textDocument/hover", {
        textDocument: { uri: constUri },
        position: { line: 5, character: 3 },
      });
      assert.ok(byteHover);
      assert.match(byteHover.contents.value, /byte 0xAA, 0x55;/);
      assert.match(byteHover.contents.value, /InvalidConstant/);

      // Go-to-definition on `SYNC_A` inside `byte SYNC_A, ...;` (line 5, col 9) -> line 2
      const syncDef = await lsp.request<{ uri: string; range: { start: { line: number } } } | null>(
        "textDocument/definition",
        {
          textDocument: { uri: constUri },
          position: { line: 5, character: 9 },
        },
      );
      assert.equal(syncDef?.uri, constUri);
      assert.equal(syncDef?.range.start.line, 2);

      // Completion inside `byte ` (line 9, col 7) -> includes SYNC_A (<= 255), excludes TOO_BIG (300 > 255)
      const byteConstComp = await lsp.request<Array<{ label: string }>>("textDocument/completion", {
        textDocument: { uri: constUri },
        position: { line: 9, character: 7 },
      });
      assert.ok(byteConstComp.some((c) => c.label === "SYNC_A"));
      assert.ok(!byteConstComp.some((c) => c.label === "TOO_BIG"));
    } finally {
      await lsp.close();
    }
  });
});
