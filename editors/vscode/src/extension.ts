import * as fs from "node:fs";
import * as path from "node:path";
import * as vscode from "vscode";
import {
  LanguageClient,
  TransportKind,
  type LanguageClientOptions,
  type ServerOptions,
} from "vscode-languageclient/node";
import {
  compileBistroProject,
  formatBitRange,
  formatByteBitRange,
  formatFieldWireSummary,
  hex32,
  typeMaxBits,
  typeMinBits,
  type CompiledUnit,
  type Decl,
  type FileLoader,
  type SourceRange,
} from "../../bistro-core/src/index.ts";
import { createNodeFileLoader } from "../../bistro-core/src/node-loader.ts";

let client: LanguageClient | undefined;
let inspectorPanel: vscode.WebviewPanel | undefined;
let inspectorDocUri: string | undefined;
let outputChannel: vscode.OutputChannel | undefined;
let statusBarItem: vscode.StatusBarItem | undefined;
let statusCache: { uri: string; version: number; unit: CompiledUnit } | null = null;

function getIncludeDirs(): string[] {
  const cfg = vscode.workspace.getConfiguration("bistro");
  const raw = cfg.get<string[]>("includePaths", []);
  const folders = (vscode.workspace.workspaceFolders ?? []).map((f) => f.uri.fsPath);
  const dirs = new Set<string>();
  for (const p of raw) {
    if (!p) continue;
    if (path.isAbsolute(p)) dirs.add(path.resolve(p));
    else if (folders.length > 0) {
      for (const wf of folders) dirs.add(path.resolve(wf, p));
    } else {
      dirs.add(path.resolve(p));
    }
  }
  for (const wf of folders) dirs.add(wf);
  return [...dirs];
}

function buildEditorOverlays(): Map<string, string> {
  const overlays = new Map<string, string>();
  for (const doc of vscode.workspace.textDocuments) {
    if (doc.languageId !== "bistro" && !doc.fileName.endsWith(".bistro")) continue;
    const abs = path.resolve(doc.uri.fsPath);
    overlays.set(abs, doc.getText());
    try {
      overlays.set(fs.realpathSync(abs), doc.getText());
    } catch {
      // unsaved buffer
    }
  }
  return overlays;
}

interface SchemaBundlePayload {
  rootFile: string;
  rootName: string;
  files: Record<string, string>;
  importMap: Record<string, Record<string, string>>;
  selectedType?: string;
}

function buildSchemaBundle(doc: vscode.TextDocument, selectedType?: string): SchemaBundlePayload {
  const overlays = buildEditorOverlays();
  const baseLoader = createNodeFileLoader({
    includeDirs: getIncludeDirs(),
    overlays,
  });

  const files: Record<string, string> = {};
  const importMap: Record<string, Record<string, string>> = {};
  let rootFile = path.resolve(doc.uri.fsPath);
  try {
    rootFile = fs.realpathSync(rootFile);
  } catch {
    // unsaved buffer
  }
  files[rootFile] = doc.getText();

  const recordingLoader: FileLoader = {
    resolveImport(importPath: string, fromFile: string): string | null {
      const resolved = baseLoader.resolveImport(importPath, fromFile);
      if (resolved) {
        if (!importMap[fromFile]) importMap[fromFile] = {};
        importMap[fromFile][importPath] = resolved;
      }
      return resolved;
    },
    readFile(file: string): string | null {
      const content = baseLoader.readFile(file);
      if (content !== null) files[file] = content;
      return content;
    },
  };

  // Run compilation once to collect all reachable transitive imports
  compileBistroProject(doc.getText(), { file: rootFile, loader: recordingLoader, namingWarnings: false });

  return {
    rootFile,
    rootName: path.basename(doc.fileName),
    files,
    importMap,
    selectedType,
  };
}

function postSchemaToInspector(doc: vscode.TextDocument, selectedType?: string): void {
  if (!inspectorPanel) return;
  const bundle = buildSchemaBundle(doc, selectedType);
  inspectorPanel.title = `BISTRO Inspector — ${bundle.rootName}`;
  void inspectorPanel.webview.postMessage({ type: "schemaUpdate", payload: bundle });
}

function getInspectorHtml(webview: vscode.Webview, extensionUri: vscode.Uri): string {
  const scriptUri = webview.asWebviewUri(vscode.Uri.joinPath(extensionUri, "dist", "webview.js"));
  const nonce = Array.from({ length: 24 }, () => Math.floor(Math.random() * 36).toString(36)).join("");

  return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'nonce-${nonce}';" />
<title>BISTRO Bitstream Inspector</title>
<style>
  :root {
    --bg: var(--vscode-editor-background);
    --surface: var(--vscode-sideBar-background, var(--vscode-editor-background));
    --header-bg: var(--vscode-editorGroupHeader-tabsBackground, var(--vscode-sideBar-background, var(--vscode-editor-background)));
    --section-hdr-bg: var(--vscode-sideBarSectionHeader-background, transparent);
    --section-hdr-fg: var(--vscode-sideBarSectionHeader-foreground, var(--vscode-foreground));
    --section-hdr-border: var(--vscode-sideBarSectionHeader-border, var(--vscode-panel-border, rgba(128,128,128,0.22)));
    --border: var(--vscode-panel-border, var(--vscode-widget-border, rgba(128,128,128,0.24)));
    --fg: var(--vscode-foreground, var(--vscode-editor-foreground));
    --fg-muted: var(--vscode-descriptionForeground, rgba(148,163,184,0.85));
    --focus: var(--vscode-focusBorder, #007fd4);
    --link: var(--vscode-textLink-foreground, #3794ff);
    --btn-bg: var(--vscode-button-background, #0e639c);
    --btn-hover: var(--vscode-button-hoverBackground, #1177bb);
    --btn-fg: var(--vscode-button-foreground, #ffffff);
    --btn2-bg: var(--vscode-button-secondaryBackground, rgba(128,128,128,0.18));
    --btn2-hover: var(--vscode-button-secondaryHoverBackground, rgba(128,128,128,0.28));
    --btn2-fg: var(--vscode-button-secondaryForeground, var(--fg));
    --input-bg: var(--vscode-input-background, var(--bg));
    --input-fg: var(--vscode-input-foreground, var(--fg));
    --input-border: var(--vscode-input-border, var(--border));
    --dropdown-bg: var(--vscode-dropdown-background, var(--input-bg));
    --dropdown-fg: var(--vscode-dropdown-foreground, var(--fg));
    --dropdown-border: var(--vscode-dropdown-border, var(--input-border));
    --badge-bg: var(--vscode-badge-background, rgba(128,128,128,0.22));
    --badge-fg: var(--vscode-badge-foreground, var(--fg));
    --list-hover: var(--vscode-list-hoverBackground, rgba(128,128,128,0.12));
    --list-sel-bg: var(--vscode-list-activeSelectionBackground, rgba(14,99,156,0.35));
    --list-sel-fg: var(--vscode-list-activeSelectionForeground, var(--fg));
    --tab-active-border: var(--vscode-panelTitle-activeBorder, var(--vscode-tab-activeBorderTop, var(--focus)));
    --tab-active-fg: var(--vscode-panelTitle-activeForeground, var(--fg));
    --tab-inactive-fg: var(--vscode-panelTitle-inactiveForeground, var(--fg-muted));
    --err-bg: var(--vscode-inputValidation-errorBackground, rgba(229, 83, 101, 0.14));
    --err-border: var(--vscode-inputValidation-errorBorder, var(--vscode-errorForeground, #f48771));
    --err-fg: var(--vscode-errorForeground, #f48771);
    --status-bg: var(--vscode-statusBar-background, var(--header-bg));
    --status-fg: var(--vscode-statusBar-foreground, var(--fg-muted));
    --status-border: var(--vscode-statusBar-border, var(--border));
    --mono: var(--vscode-editor-font-family, ui-monospace, SFMono-Regular, Menlo, Consolas, monospace);
    --mono-size: var(--vscode-editor-font-size, 12px);
    --sans: var(--vscode-font-family, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif);
    --sans-size: var(--vscode-font-size, 13px);
    --ctrl-bg: var(--vscode-editorWidget-background, rgba(128, 128, 128, 0.1));
    --ctrl-border: var(--vscode-descriptionForeground, rgba(148, 163, 184, 0.5));
    --pad-bg: repeating-linear-gradient(-45deg, rgba(148,163,184,0.05), rgba(148,163,184,0.05) 3px, rgba(148,163,184,0.14) 3px, rgba(148,163,184,0.14) 6px);
  }
  *, *::before, *::after { box-sizing: border-box; }
  html, body {
    margin: 0; padding: 0; height: 100%;
    background: var(--bg); color: var(--fg);
    font-family: var(--sans); font-size: var(--sans-size); line-height: 1.4;
  }
  body { display: flex; flex-direction: column; overflow: hidden; }

  ::-webkit-scrollbar { width: 10px; height: 10px; }
  ::-webkit-scrollbar-track { background: transparent; }
  ::-webkit-scrollbar-thumb { background: var(--vscode-scrollbarSlider-background, rgba(128,128,128,0.3)); }
  ::-webkit-scrollbar-thumb:hover { background: var(--vscode-scrollbarSlider-hoverBackground, rgba(128,128,128,0.5)); }
  ::-webkit-scrollbar-thumb:active { background: var(--vscode-scrollbarSlider-activeBackground, rgba(128,128,128,0.65)); }

  *:focus-visible { outline: 1px solid var(--focus); outline-offset: -1px; }

  /* Workbench top toolbar */
  .topbar {
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
    padding: 0 12px; min-height: 36px;
    background: var(--header-bg);
    border-bottom: 1px solid var(--border);
    flex-wrap: wrap;
  }
  .row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
  .file-title {
    font-size: 12px; font-weight: 600; color: var(--fg);
    margin-right: 4px;
  }
  .badge {
    font-family: var(--mono); font-size: 11px; padding: 2px 6px;
    border-radius: 2px; border: 1px solid transparent;
    background: var(--badge-bg); color: var(--badge-fg);
    cursor: pointer; user-select: none;
  }
  .badge:hover { border-color: var(--focus); }

  select {
    font-family: var(--sans); font-size: 12px; height: 24px;
    color: var(--dropdown-fg); background: var(--dropdown-bg);
    border: 1px solid var(--dropdown-border); border-radius: 2px;
    padding: 0 22px 0 6px; cursor: pointer;
  }
  button {
    font-family: var(--sans); font-size: 12px; height: 24px; line-height: 1;
    color: var(--btn2-fg); background: var(--btn2-bg);
    border: 1px solid transparent; border-radius: 2px;
    padding: 0 9px; cursor: pointer;
    display: inline-flex; align-items: center; gap: 4px;
  }
  button:hover { background: var(--btn2-hover); }
  button.primary, button.active {
    background: var(--btn-bg); color: var(--btn-fg);
  }
  button.primary:hover, button.active:hover { background: var(--btn-hover); }

  /* VS Code Panel Tabs (Encode / Decode) */
  .panel-tabs {
    display: inline-flex; align-items: stretch; gap: 14px; height: 35px;
  }
  .panel-tabs button {
    height: 100%; background: transparent; border: none; border-radius: 0;
    border-bottom: 2px solid transparent; padding: 0 2px;
    font-size: 11px; font-weight: 500; text-transform: uppercase; letter-spacing: 0.04em;
    color: var(--tab-inactive-fg);
  }
  .panel-tabs button:hover { background: transparent; color: var(--tab-active-fg); }
  .panel-tabs button.active {
    background: transparent; color: var(--tab-active-fg);
    border-bottom-color: var(--tab-active-border);
  }

  /* Compact segmented toggle (Auto / Mode 0, LSB / MSB) */
  .seg-tabs {
    display: inline-flex; border: 1px solid var(--input-border);
    border-radius: 2px; overflow: hidden; background: var(--input-bg);
  }
  .seg-tabs button {
    height: 22px; border: none; border-radius: 0; padding: 0 8px; font-size: 11px;
    background: transparent; color: var(--fg-muted);
  }
  .seg-tabs button:hover { background: var(--list-hover); color: var(--fg); }
  .seg-tabs button.active { background: var(--btn-bg); color: var(--btn-fg); }

  /* Flat workbench sections */
  .main { flex: 1; overflow-y: auto; display: flex; flex-direction: column; }
  .section {
    border-bottom: 1px solid var(--border);
    display: flex; flex-direction: column;
  }
  .section-hdr {
    display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;
    padding: 5px 12px; min-height: 28px;
    background: var(--section-hdr-bg);
    border-bottom: 1px solid var(--section-hdr-border);
  }
  .section-title {
    font-size: 11px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.04em;
    color: var(--section-hdr-fg);
  }
  .section-body { padding: 10px 12px; display: flex; flex-direction: column; gap: 8px; }
  .muted { color: var(--fg-muted); font-weight: 400; font-size: 11.5px; }

  textarea {
    width: 100%; min-height: 108px; resize: vertical;
    background: var(--input-bg); color: var(--input-fg);
    border: 1px solid var(--input-border); border-radius: 2px;
    padding: 7px 9px; font-family: var(--mono); font-size: var(--mono-size); line-height: 1.45;
  }
  .err-box {
    display: none; padding: 6px 10px;
    border: 1px solid var(--err-border); background: var(--err-bg);
    color: var(--err-fg); font-family: var(--mono); font-size: 11.5px; white-space: pre-wrap;
  }
  .err-box.show { display: block; }
  #schemaErr { border-left: none; border-right: none; border-top: none; }

  /* Paged view tabs inside section header */
  .view-tabs {
    display: inline-flex; align-items: stretch; gap: 14px; height: 28px;
  }
  .view-tabs button {
    height: 100%; background: transparent; border: none; border-radius: 0;
    border-bottom: 2px solid transparent; padding: 0 2px;
    font-size: 11px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.04em;
    color: var(--tab-inactive-fg);
  }
  .view-tabs button:hover { background: transparent; color: var(--tab-active-fg); }
  .view-tabs button.active {
    background: transparent; color: var(--tab-active-fg);
    border-bottom-color: var(--tab-active-border);
  }
  .view-page { display: none; flex-direction: column; gap: 8px; }
  .view-page.active { display: flex; }

  /* Bit-Stream Tape */
  .stream-tape { display: flex; flex-wrap: wrap; gap: 6px; align-items: flex-start; }
  .seg-group {
    border: 1px solid var(--seg-line, var(--border));
    background: var(--seg-bg, var(--ctrl-bg));
    border-radius: 2px; padding: 4px 6px; cursor: pointer;
  }
  .seg-group.is-ctrl { border-style: dashed; background: var(--ctrl-bg); border-color: var(--ctrl-border); }
  .seg-group.is-pad { background: var(--pad-bg); border-color: var(--border); }
  .seg-group.hl, .seg-group.pinned { outline: 1px solid var(--focus); outline-offset: 0; }
  .seg-head { display: flex; justify-content: space-between; gap: 8px; font-size: 10.5px; margin-bottom: 3px; }
  .seg-name { font-weight: 600; font-family: var(--mono); }
  .seg-width { color: var(--fg-muted); font-family: var(--mono); }
  .seg-bits { display: flex; gap: 2px; flex-wrap: wrap; }
  .bit-cell {
    width: 19px; height: 24px; border-radius: 2px; border: 1px solid var(--border);
    background: var(--bg); display: flex; flex-direction: column; align-items: center; justify-content: center;
    font-family: var(--mono); font-size: 11px; line-height: 1; position: relative;
  }
  .bit-cell.byte-start { border-left: 2px solid var(--link); }
  .bit-cell.hl { background: var(--btn-bg); color: var(--btn-fg); border-color: var(--btn-bg); }
  .bit-idx { font-size: 8px; color: var(--fg-muted); }
  .bit-cell.hl .bit-idx { color: inherit; opacity: 0.85; }
  .mask-dot { position: absolute; top: 2px; right: 2px; width: 4px; height: 4px; border-radius: 50%; }
  .seg-val {
    font-size: 10.5px; color: var(--fg-muted); font-family: var(--mono);
    margin-top: 3px; max-width: 240px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  }

  /* Hex Strip & Byte Blocks */
  .hex-strip { display: flex; flex-wrap: wrap; gap: 4px; }
  .hex-byte-btn { font-family: var(--mono); font-size: 11px; height: 22px; padding: 0 6px; }
  .hex-byte-btn.hl { background: var(--btn-bg); color: var(--btn-fg); }

  .bytes-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(186px, 1fr)); gap: 6px; }
  .byte-block { border: 1px solid var(--border); border-radius: 2px; padding: 6px; background: var(--surface); }
  .byte-block.hl { border-color: var(--focus); outline: 1px solid var(--focus); outline-offset: -1px; }
  .byte-hdr { display: flex; justify-content: space-between; font-family: var(--mono); font-size: 10.5px; color: var(--fg-muted); margin-bottom: 4px; }
  .byte-cells { display: grid; grid-template-columns: repeat(8, 1fr); gap: 2px; }
  .pbit {
    border: 1px solid var(--border); border-radius: 2px; padding: 2px 0;
    text-align: center; font-family: var(--mono); font-size: 10.5px; line-height: 1.05;
    cursor: pointer; position: relative; background: var(--bg);
  }
  .pbit.is-ctrl { border-style: dashed; background: var(--ctrl-bg); }
  .pbit.is-pad { background: var(--pad-bg); }
  .pbit.hl { outline: 1px solid var(--focus); outline-offset: -1px; }
  .pbit-b { display: block; font-size: 8px; opacity: 0.7; }

  /* Breakdown Table */
  table { width: 100%; border-collapse: collapse; font-family: var(--mono); font-size: 11.5px; }
  th, td { text-align: left; padding: 4px 8px; border-bottom: 1px solid var(--border); }
  th {
    color: var(--fg-muted); font-family: var(--sans); font-weight: 600;
    font-size: 11px; background: var(--surface);
  }
  tbody tr { cursor: pointer; }
  tbody tr:hover { background: var(--list-hover); }
  tbody tr.hl { background: var(--list-sel-bg); color: var(--list-sel-fg); }
  tbody tr.omitted-row { opacity: 0.6; font-style: italic; }
  .field-dot { display: inline-block; width: 7px; height: 7px; border-radius: 50%; margin-right: 6px; vertical-align: middle; }

  pre.decoded-out {
    margin: 0; padding: 8px; border-radius: 2px; border: 1px solid var(--input-border);
    background: var(--input-bg); color: var(--input-fg);
    font-family: var(--mono); font-size: var(--mono-size);
    max-height: 160px; overflow: auto; white-space: pre-wrap;
  }

  /* Native VS Code Status Bar Footer */
  .footer {
    border-top: 1px solid var(--status-border);
    background: var(--status-bg); color: var(--status-fg);
    padding: 0 12px; min-height: 22px;
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
    font-family: var(--mono); font-size: 11px;
  }
</style>
</head>
<body>
  <div class="topbar">
    <div class="row">
      <span class="file-title" id="fileTitle">BISTRO Inspector</span>
      <select id="rootTypeSelect" title="Select root struct, message, or union"></select>
      <span id="hashBadge" class="badge" title="Click to copy SchemaHash">0x00000000</span>
    </div>
    <div class="row">
      <div class="panel-tabs" id="modeTabs">
        <button type="button" data-mode="encode" class="active">Encode</button>
        <button type="button" data-mode="decode">Decode</button>
      </div>
      <div class="seg-tabs" id="overrideTabs">
        <button type="button" data-override="auto" class="active">Auto</button>
        <button type="button" data-override="mode0">Force Mode 0</button>
        <button type="button" data-override="mode1">Force Mode 1</button>
      </div>
    </div>
  </div>

  <div id="schemaErr" class="err-box"></div>

  <div class="main">
    <section class="section" id="encodeCard">
      <div class="section-hdr">
        <span class="section-title">Payload (JSON)</span>
        <div class="row">
          <button type="button" id="sampleBtn">Reset Sample</button>
        </div>
      </div>
      <div class="section-body">
        <textarea id="jsonInput" spellcheck="false"></textarea>
        <div id="payloadErr" class="err-box"></div>
      </div>
    </section>

    <section class="section" id="decodeCard" style="display:none;">
      <div class="section-hdr">
        <span class="section-title">Wire Hex Input</span>
        <div class="row">
          <span class="muted" id="decodeMeta"></span>
          <button type="button" id="useEncodedBtn">Use Last Encoded</button>
        </div>
      </div>
      <div class="section-body">
        <textarea id="hexInput" style="min-height:60px;" placeholder="e.g. 5D 41 or 0x5D, 0x41" spellcheck="false"></textarea>
        <div id="decodeErr" class="err-box"></div>
        <pre id="decodedPre" class="decoded-out"></pre>
      </div>
    </section>

    <section class="section" style="border-bottom:none; flex:1;">
      <div class="section-hdr" style="padding-top:0; padding-bottom:0;">
        <div class="view-tabs" id="viewTabs">
          <button type="button" data-view="stream" class="active">Bit-Stream</button>
          <button type="button" data-view="bytes">Wire Bytes</button>
          <button type="button" data-view="breakdown">Breakdown</button>
        </div>
        <span class="muted" id="streamSummary">—</span>
      </div>

      <div class="section-body">
        <div class="view-page active" id="viewStream">
          <div class="stream-tape" id="streamTape"></div>
        </div>

        <div class="view-page" id="viewBytes">
          <div class="row" style="justify-content:space-between;">
            <div class="seg-tabs" id="bitOrderTabs">
              <button type="button" data-order="lsb" class="active">LSB b0→b7</button>
              <button type="button" data-order="msb">MSB b7→b0</button>
            </div>
            <div class="row">
              <button type="button" id="copyHexBtn">Copy Hex</button>
              <button type="button" id="copyCppBtn">Copy C++</button>
            </div>
          </div>
          <div class="hex-strip" id="hexStrip"></div>
          <div class="bytes-grid" id="bytesGrid"></div>
        </div>

        <div class="view-page" id="viewBreakdown">
          <div class="muted" id="breakdownMeta"></div>
          <div style="overflow-x:auto;">
            <table>
              <thead>
                <tr>
                  <th>Field / Path</th>
                  <th>Role</th>
                  <th>Type</th>
                  <th>Bit Range</th>
                  <th>Bits (LSB→MSB)</th>
                  <th>Value</th>
                </tr>
              </thead>
              <tbody id="breakdownBody"></tbody>
            </table>
          </div>
        </div>
      </div>
    </section>
  </div>

  <div class="footer">
    <span id="inspLeft">Hover or click any bit, byte, or segment to inspect.</span>
    <span id="inspRight"></span>
  </div>

  <script nonce="${nonce}" src="${scriptUri}"></script>
</body>
</html>`;
}

function findBistrocScript(workspaceRoot?: string): string | null {
  const cfg = vscode.workspace.getConfiguration("bistro");
  const configured = cfg.get<string>("compiler.bistrocPath", "").trim();
  if (configured) {
    const resolved = path.isAbsolute(configured)
      ? configured
      : workspaceRoot
        ? path.resolve(workspaceRoot, configured)
        : path.resolve(configured);
    if (fs.existsSync(resolved)) return resolved;
  }

  const folders = workspaceRoot
    ? [workspaceRoot, ...(vscode.workspace.workspaceFolders ?? []).map((f) => f.uri.fsPath)]
    : (vscode.workspace.workspaceFolders ?? []).map((f) => f.uri.fsPath);
  for (const dir of folders) {
    const candidate = path.join(dir, "tools", "bistroc.py");
    if (fs.existsSync(candidate)) return candidate;
  }
  return null;
}

interface BistroTaskDefinition extends vscode.TaskDefinition {
  schema: string;
  includeDirs?: string[];
  cppOut?: string;
  csharpOut?: string;
  jsOut?: string;
  pythonOut?: string;
  packLayout?: boolean;
  clangFormat?: boolean;
  werror?: boolean;
}

function buildBistrocArgs(def: BistroTaskDefinition, workspaceRoot?: string): string[] {
  const args: string[] = [def.schema, "--print-info"];
  const incs = def.includeDirs ?? getIncludeDirs();
  for (const inc of incs) args.push("-I", inc);
  const resolveOut = (p?: string): string | undefined => {
    if (!p) return undefined;
    return path.isAbsolute(p) || !workspaceRoot ? p : path.resolve(workspaceRoot, p);
  };
  const cpp = resolveOut(def.cppOut);
  const cs = resolveOut(def.csharpOut);
  const js = resolveOut(def.jsOut);
  const py = resolveOut(def.pythonOut);
  if (cpp) args.push("--cpp-out", cpp);
  if (cs) args.push("--csharp-out", cs);
  if (js) args.push("--js-out", js);
  if (py) args.push("--python-out", py);
  if (def.packLayout) args.push("--pack-layout");
  if (def.clangFormat) args.push("--clang-format");
  if (def.werror) args.push("--Werror");
  return args;
}

function createBistroTask(def: BistroTaskDefinition, scope: vscode.WorkspaceFolder | vscode.TaskScope): vscode.Task | null {
  const wsRoot = typeof scope === "object" && "uri" in scope ? scope.uri.fsPath : undefined;
  const bistroc = findBistrocScript(wsRoot);
  if (!bistroc) return null;
  const pythonPath = vscode.workspace.getConfiguration("bistro").get<string>("compiler.pythonPath", "python3");
  const args = [bistroc, ...buildBistrocArgs(def, wsRoot)];
  const exec = new vscode.ProcessExecution(pythonPath, args, wsRoot ? { cwd: wsRoot } : undefined);
  return new vscode.Task(def, scope, `Compile ${path.basename(def.schema)}`, "bistro", exec);
}

function posInRange(pos: vscode.Position, r: SourceRange): boolean {
  const line = pos.line + 1;
  const col = pos.character + 1;
  if (line < r.start.line || line > r.end.line) return false;
  if (line === r.start.line && col < r.start.col) return false;
  if (line === r.end.line && col > r.end.col) return false;
  return true;
}

function lineInRange(line0: number, r: SourceRange): boolean {
  const line = line0 + 1;
  return line >= r.start.line && line <= r.end.line;
}

function getCompiledForDoc(doc: vscode.TextDocument): CompiledUnit {
  const uri = doc.uri.toString();
  if (statusCache && statusCache.uri === uri && statusCache.version === doc.version) {
    return statusCache.unit;
  }
  let rootFile = path.resolve(doc.uri.fsPath);
  try {
    rootFile = fs.realpathSync(rootFile);
  } catch {
    // unsaved buffer
  }
  const loader = createNodeFileLoader({
    includeDirs: getIncludeDirs(),
    overlays: buildEditorOverlays(),
  });
  const unit = compileBistroProject(doc.getText(), {
    file: rootFile,
    loader,
    namingWarnings: false,
  });
  statusCache = { uri, version: doc.version, unit };
  return unit;
}

function formatDeclBrief(d: Decl): string {
  if (d.kind === "message") {
    const maskPart =
      d.maskBits > 0 ? ` · ${d.maskBits} ${d.maskBits === 1 ? "bit" : "bits"} mask` : " · inline";
    return `${d.name} · ${formatByteBitRange(d.minBits, d.maxBits)}${maskPart}`;
  }
  if (d.kind === "struct") {
    return `${d.name} · ${formatByteBitRange(d.minBits, d.maxBits)}`;
  }
  if (d.kind === "union") {
    return `${d.name} · ${formatByteBitRange(d.minBits, d.maxBits)} · tag ${d.tagBits} ${d.tagBits === 1 ? "bit" : "bits"}`;
  }
  if (d.kind === "enum") {
    return `enum ${d.name} · ${formatByteBitRange(d.minBits, d.maxBits, false)} · ${d.items.length} values`;
  }
  return `flags ${d.name} · ${formatByteBitRange(d.minBits, d.maxBits, false)} · mask 0x${d.validMask.toString(16).toUpperCase()}`;
}

function updateStatusBar(editor?: vscode.TextEditor): void {
  if (!statusBarItem) return;
  const enabled = vscode.workspace.getConfiguration("bistro").get<boolean>("statusBar.enable", true);
  if (!enabled || !editor || editor.document.languageId !== "bistro") {
    statusBarItem.hide();
    return;
  }

  const doc = editor.document;
  const pos = editor.selection.active;
  const unit = getCompiledForDoc(doc);
  const root = unit.root;

  let text = "";
  let tooltip = "";
  let inspectType: string | undefined;

  // 1. Check constants on cursor line
  for (const c of root.consts) {
    if (lineInRange(pos.line, c.range)) {
      const hex = (c.value < 0n ? -c.value : c.value).toString(16).toUpperCase();
      text = `BISTRO: const ${c.name} = ${c.value} (0x${hex})`;
      tooltip = `${c.fqn} = ${c.value}`;
      break;
    }
  }

  // 2. Check declarations & members
  if (!text) {
    for (const d of root.decls) {
      if (!lineInRange(pos.line, d.range)) continue;
      if (d.kind === "struct" || d.kind === "message") {
        inspectType = d.name;
        const field = d.fields.find((f) => posInRange(pos, f.range) || lineInRange(pos.line, f.range));
        if (field) {
          const label = field.kind === "field" ? `${field.name} · ${formatFieldWireSummary(field)}` : formatFieldWireSummary(field);
          text = `BISTRO: ${label}`;
          tooltip = `${d.fqn} (${formatDeclBrief(d)})\nClick to inspect ${d.name}`;
        } else {
          text = `BISTRO: ${formatDeclBrief(d)}`;
          tooltip = `${d.fqn} · SchemaHash ${hex32(d.schemaHash)}\nClick to inspect ${d.name}`;
        }
      } else if (d.kind === "union") {
        inspectType = d.name;
        const vIdx = d.variants.findIndex((v) => posInRange(pos, v.range) || lineInRange(pos.line, v.range));
        if (vIdx >= 0) {
          const v = d.variants[vIdx];
          const size = v.type ? formatBitRange(typeMinBits(v.type), typeMaxBits(v.type)) : "0 bits (unit)";
          text = `BISTRO: ${v.name} · tag ${vIdx} · ${size}`;
          tooltip = `${d.fqn}::${v.name} (${formatDeclBrief(d)})\nClick to inspect ${d.name}`;
        } else {
          text = `BISTRO: ${formatDeclBrief(d)}`;
          tooltip = `${d.fqn} · SchemaHash ${hex32(d.schemaHash)}\nClick to inspect ${d.name}`;
        }
      } else if (d.kind === "enum") {
        const it = d.items.find((x) => lineInRange(pos.line, x.range));
        if (it) {
          text = `BISTRO: ${d.name}::${it.name} = ${it.value} · ${formatByteBitRange(d.minBits, d.maxBits, false)}`;
          tooltip = `${d.fqn} (${d.rawBaseType}) · SchemaHash ${hex32(d.schemaHash)}`;
        } else {
          text = `BISTRO: ${formatDeclBrief(d)}`;
          tooltip = `${d.fqn} · SchemaHash ${hex32(d.schemaHash)}`;
        }
      } else if (d.kind === "flags") {
        const it = d.items.find((x) => lineInRange(pos.line, x.range));
        if (it) {
          const bitMask = (1n << BigInt(it.bit)).toString(16).toUpperCase();
          text = `BISTRO: ${d.name}::${it.name} = bit ${it.bit} (0x${bitMask}) · ${formatByteBitRange(d.minBits, d.maxBits, false)}`;
          tooltip = `${d.fqn} (${d.rawBaseType}) · valid mask 0x${d.validMask.toString(16).toUpperCase()}`;
        } else {
          text = `BISTRO: ${formatDeclBrief(d)}`;
          tooltip = `${d.fqn} · SchemaHash ${hex32(d.schemaHash)}`;
        }
      }
      break;
    }
  }

  // 3. Fallback: file/package summary
  if (!text) {
    const pkg = root.package || path.basename(doc.fileName);
    text = `BISTRO: ${pkg} · ${hex32(unit.schemaHash)}`;
    tooltip = `Unit SchemaHash: ${hex32(unit.schemaHash)}\nClick to open Bitstream Inspector`;
  }

  statusBarItem.text = text;
  statusBarItem.tooltip = tooltip;
  statusBarItem.command = {
    title: "Open Bitstream Inspector",
    command: "bistro.openInspector",
    arguments: [doc.uri.toString(), inspectType],
  };
  statusBarItem.show();
}

export function activate(context: vscode.ExtensionContext): void {
  outputChannel = vscode.window.createOutputChannel("BISTRO");
  context.subscriptions.push(outputChannel);

  statusBarItem = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Right, 100);
  context.subscriptions.push(statusBarItem);

  // 1. Start Language Server
  const serverModule = context.asAbsolutePath(path.join("dist", "server.js"));
  const serverOptions: ServerOptions = {
    run: { module: serverModule, transport: TransportKind.ipc },
    debug: { module: serverModule, transport: TransportKind.ipc },
  };
  const clientOptions: LanguageClientOptions = {
    documentSelector: [{ scheme: "file", language: "bistro" }, { scheme: "untitled", language: "bistro" }],
    synchronize: {
      configurationSection: "bistro",
      fileEvents: vscode.workspace.createFileSystemWatcher("**/*.bistro"),
    },
  };

  client = new LanguageClient("bistroLanguageServer", "BISTRO Language Server", serverOptions, clientOptions);
  context.subscriptions.push(client);
  void client.start();

  // 2. Copy SchemaHash & Per-Declaration Field Hints Toggle Commands (invoked by CodeLens)
  context.subscriptions.push(
    vscode.commands.registerCommand("bistro.copySchemaHash", async (fqn?: string, hash?: string) => {
      if (!hash) return;
      await vscode.env.clipboard.writeText(hash);
      void vscode.window.showInformationMessage(`Copied SchemaHash${fqn ? ` for ${fqn}` : ""}: ${hash}`);
    }),
    vscode.commands.registerCommand("bistro.toggleFieldHints", async (uri?: string, fqn?: string) => {
      if (!client || !uri || !fqn) return;
      await client.sendRequest("bistro/toggleFieldHints", { uri, fqn });
    }),
  );

  // 3. Bitstream Inspector Webview Command
  context.subscriptions.push(
    vscode.commands.registerCommand("bistro.openInspector", async (uriArg?: string, typeName?: string) => {
      let targetDoc: vscode.TextDocument | undefined;
      if (uriArg) {
        const uri = vscode.Uri.parse(uriArg);
        targetDoc = await vscode.workspace.openTextDocument(uri);
      } else if (vscode.window.activeTextEditor?.document.languageId === "bistro") {
        targetDoc = vscode.window.activeTextEditor.document;
      } else {
        targetDoc = vscode.workspace.textDocuments.find((d) => d.languageId === "bistro");
      }

      if (!targetDoc) {
        void vscode.window.showWarningMessage("Open a .bistro schema file first to launch the Bitstream Inspector.");
        return;
      }

      inspectorDocUri = targetDoc.uri.toString();

      if (inspectorPanel) {
        inspectorPanel.reveal(vscode.ViewColumn.Beside);
        postSchemaToInspector(targetDoc, typeName);
        return;
      }

      inspectorPanel = vscode.window.createWebviewPanel(
        "bistroInspector",
        `BISTRO Inspector — ${path.basename(targetDoc.fileName)}`,
        vscode.ViewColumn.Beside,
        {
          enableScripts: true,
          retainContextWhenHidden: true,
          localResourceRoots: [vscode.Uri.joinPath(context.extensionUri, "dist")],
        },
      );

      inspectorPanel.webview.html = getInspectorHtml(inspectorPanel.webview, context.extensionUri);
      const initialDoc = targetDoc;
      const initialType = typeName;

      inspectorPanel.webview.onDidReceiveMessage(async (msg) => {
        if (msg.type === "ready") {
          postSchemaToInspector(initialDoc, initialType);
        } else if (msg.type === "copy" && typeof msg.text === "string") {
          await vscode.env.clipboard.writeText(msg.text);
          if (msg.label) void vscode.window.showInformationMessage(`Copied ${msg.label} to clipboard.`);
        }
      });

      inspectorPanel.onDidDispose(() => {
        inspectorPanel = undefined;
        inspectorDocUri = undefined;
      });
    }),
  );

  // Sync open inspector & status bar on edits, cursor moves, or active editor switches
  context.subscriptions.push(
    vscode.workspace.onDidChangeTextDocument((ev) => {
      if (ev.document.languageId !== "bistro") return;
      statusCache = null;
      if (vscode.window.activeTextEditor?.document === ev.document) {
        updateStatusBar(vscode.window.activeTextEditor);
      }
      if (!inspectorPanel || !inspectorDocUri) return;
      const target = vscode.workspace.textDocuments.find((d) => d.uri.toString() === inspectorDocUri);
      if (target) postSchemaToInspector(target);
    }),
    vscode.window.onDidChangeActiveTextEditor((editor) => {
      updateStatusBar(editor);
      if (!inspectorPanel || !editor || editor.document.languageId !== "bistro") return;
      inspectorDocUri = editor.document.uri.toString();
      postSchemaToInspector(editor.document);
    }),
    vscode.window.onDidChangeTextEditorSelection((ev) => {
      if (ev.textEditor.document.languageId === "bistro") {
        updateStatusBar(ev.textEditor);
      }
    }),
    vscode.workspace.onDidChangeConfiguration((ev) => {
      if (ev.affectsConfiguration("bistro")) {
        statusCache = null;
        updateStatusBar(vscode.window.activeTextEditor);
      }
    }),
  );

  updateStatusBar(vscode.window.activeTextEditor);

  // 4. Compile Schema via bistroc.py Command
  context.subscriptions.push(
    vscode.commands.registerCommand("bistro.compileSchema", async () => {
      const editor = vscode.window.activeTextEditor;
      if (!editor || editor.document.languageId !== "bistro") {
        void vscode.window.showWarningMessage("Open a .bistro file to compile with bistroc.py.");
        return;
      }
      if (editor.document.isDirty) await editor.document.save();

      const folder = vscode.workspace.getWorkspaceFolder(editor.document.uri);
      const cfg = vscode.workspace.getConfiguration("bistro");
      const def: BistroTaskDefinition = {
        type: "bistro",
        schema: editor.document.uri.fsPath,
        includeDirs: getIncludeDirs(),
        cppOut: cfg.get<string>("compiler.cppOut", "") || undefined,
        csharpOut: cfg.get<string>("compiler.csharpOut", "") || undefined,
        jsOut: cfg.get<string>("compiler.jsOut", "") || undefined,
        pythonOut: cfg.get<string>("compiler.pythonOut", "") || undefined,
        packLayout: cfg.get<boolean>("compiler.packLayout", false),
        clangFormat: cfg.get<boolean>("compiler.clangFormat", false),
        werror: cfg.get<boolean>("compiler.werror", false),
      };

      const task = createBistroTask(def, folder ?? vscode.TaskScope.Workspace);
      if (!task) {
        void vscode.window.showErrorMessage(
          "Could not locate tools/bistroc.py. Set 'bistro.compiler.bistrocPath' in settings.",
        );
        return;
      }
      await vscode.tasks.executeTask(task);
    }),
  );

  // 5. VS Code Task Provider (type: "bistro")
  context.subscriptions.push(
    vscode.tasks.registerTaskProvider("bistro", {
      provideTasks(): vscode.Task[] {
        const active = vscode.window.activeTextEditor?.document;
        if (!active || active.languageId !== "bistro") return [];
        const folder = vscode.workspace.getWorkspaceFolder(active.uri);
        const task = createBistroTask(
          { type: "bistro", schema: active.uri.fsPath },
          folder ?? vscode.TaskScope.Workspace,
        );
        return task ? [task] : [];
      },
      resolveTask(task: vscode.Task): vscode.Task | undefined {
        const def = task.definition as BistroTaskDefinition;
        if (!def.schema) return undefined;
        return createBistroTask(def, task.scope ?? vscode.TaskScope.Workspace) ?? undefined;
      },
    }),
  );
}

export async function deactivate(): Promise<void> {
  if (client) {
    await client.stop();
    client = undefined;
  }
}
