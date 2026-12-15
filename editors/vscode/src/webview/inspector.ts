import {
  compileBistroProject,
  decodeAnnotated,
  formatByteBitRange,
  formatDecodedJson,
  generateStarterJson,
  hex32,
  parseHexStringToBytes,
  serializeAnnotated,
  type CompiledUnit,
  type DecodeResult,
  type EncodeResult,
  type FieldColor,
  type FileLoader,
  type MessageDecl,
  type ModeOverride,
  type StructDecl,
  type UnionDecl,
} from "../../../bistro-core/src/index.ts";

declare function acquireVsCodeApi(): {
  postMessage(msg: unknown): void;
  getState(): unknown;
  setState(state: unknown): void;
};

type PacketDecl = StructDecl | MessageDecl | UnionDecl;

interface SchemaBundlePayload {
  rootFile: string;
  rootName: string;
  files: Record<string, string>;
  importMap: Record<string, Record<string, string>>;
  selectedType?: string;
}

const vscode = acquireVsCodeApi();

const els = {
  fileTitle: document.getElementById("fileTitle")!,
  rootTypeSelect: document.getElementById("rootTypeSelect") as HTMLSelectElement,
  hashBadge: document.getElementById("hashBadge")!,
  modeTabs: document.getElementById("modeTabs")!,
  overrideTabs: document.getElementById("overrideTabs")!,
  schemaErr: document.getElementById("schemaErr")!,
  encodeCard: document.getElementById("encodeCard")!,
  decodeCard: document.getElementById("decodeCard")!,
  sampleBtn: document.getElementById("sampleBtn")!,
  jsonInput: document.getElementById("jsonInput") as HTMLTextAreaElement,
  payloadErr: document.getElementById("payloadErr")!,
  hexInput: document.getElementById("hexInput") as HTMLTextAreaElement,
  decodeMeta: document.getElementById("decodeMeta")!,
  useEncodedBtn: document.getElementById("useEncodedBtn")!,
  decodeErr: document.getElementById("decodeErr")!,
  decodedPre: document.getElementById("decodedPre")!,
  viewTabs: document.getElementById("viewTabs")!,
  viewStream: document.getElementById("viewStream")!,
  viewBytes: document.getElementById("viewBytes")!,
  viewBreakdown: document.getElementById("viewBreakdown")!,
  streamSummary: document.getElementById("streamSummary")!,
  streamTape: document.getElementById("streamTape")!,
  bitOrderTabs: document.getElementById("bitOrderTabs")!,
  copyHexBtn: document.getElementById("copyHexBtn")!,
  copyCppBtn: document.getElementById("copyCppBtn")!,
  hexStrip: document.getElementById("hexStrip")!,
  bytesGrid: document.getElementById("bytesGrid")!,
  breakdownMeta: document.getElementById("breakdownMeta")!,
  breakdownBody: document.getElementById("breakdownBody")!,
  inspLeft: document.getElementById("inspLeft")!,
  inspRight: document.getElementById("inspRight")!,
};

const state = {
  unit: null as CompiledUnit | null,
  rootDecls: [] as PacketDecl[],
  selectedType: "",
  mode: "encode" as "encode" | "decode",
  modeOverride: "auto" as ModeOverride,
  activeView: "stream" as "stream" | "bytes" | "breakdown",
  byteOrder: "lsb" as "lsb" | "msb",
  jsonByType: new Map<string, string>(),
  result: null as (EncodeResult | DecodeResult) | null,
  activeDecl: null as PacketDecl | null,
  lastEncodedHex: "",
  hoverSegId: null as number | null,
  hoverBitIdx: null as number | null,
  hoverByteIdx: null as number | null,
  pinnedSegId: null as number | null,
  pinnedBitIdx: null as number | null,
  pinnedByteIdx: null as number | null,
};

function isLightTheme(): boolean {
  return (
    document.body.classList.contains("vscode-light") ||
    document.body.classList.contains("vscode-high-contrast-light")
  );
}

function fgColor(c: FieldColor | null): string {
  if (!c) return "var(--link)";
  return isLightTheme() ? c.light : c.solid;
}

function bgColor(c: FieldColor | null): string {
  if (!c) return "var(--ctrl-bg)";
  return isLightTheme() ? c.lightBg : c.bg;
}

function escapeHtml(s: string): string {
  return String(s).replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[ch] || ch);
}

function setErr(el: HTMLElement, msg: string | null): void {
  if (msg) {
    el.textContent = msg;
    el.classList.add("show");
  } else {
    el.textContent = "";
    el.classList.remove("show");
  }
}

function getSelectedDecl(): PacketDecl | null {
  return state.rootDecls.find((d) => d.name === state.selectedType) ?? state.rootDecls[0] ?? null;
}

function clearPins(): void {
  state.pinnedSegId = null;
  state.pinnedBitIdx = null;
  state.pinnedByteIdx = null;
  state.hoverSegId = null;
  state.hoverBitIdx = null;
  state.hoverByteIdx = null;
}

function updateHashBadge(): void {
  const decl = getSelectedDecl();
  if (decl) {
    els.hashBadge.textContent = hex32(decl.schemaHash);
    els.hashBadge.title = `Type SchemaHash (${decl.fqn}) — click to copy`;
  } else if (state.unit) {
    els.hashBadge.textContent = hex32(state.unit.schemaHash);
    els.hashBadge.title = "Unit SchemaHash — click to copy";
  }
}

function loadSchemaBundle(bundle: SchemaBundlePayload): void {
  els.fileTitle.textContent = bundle.rootName;
  const loader: FileLoader = {
    resolveImport(importPath: string, fromFile: string): string | null {
      return bundle.importMap[fromFile]?.[importPath] ?? null;
    },
    readFile(file: string): string | null {
      return bundle.files[file] ?? null;
    },
  };

  const rootText = bundle.files[bundle.rootFile] ?? "";
  const unit = compileBistroProject(rootText, {
    file: bundle.rootFile,
    loader,
    namingWarnings: false,
  });
  state.unit = unit;

  const errors = unit.diagnostics.filter((d) => d.severity === "error");
  if (errors.length > 0) {
    setErr(els.schemaErr, errors.map((e) => `Line ${e.range.start.line}:${e.range.start.col}: ${e.message}`).join("\n"));
  } else {
    setErr(els.schemaErr, null);
  }

  state.rootDecls = unit.root.decls.filter(
    (d): d is PacketDecl => d.kind === "struct" || d.kind === "message" || d.kind === "union",
  );

  els.rootTypeSelect.innerHTML = "";
  for (const d of state.rootDecls) {
    const opt = document.createElement("option");
    opt.value = d.name;
    opt.textContent = `${d.name} (${d.kind} · ${formatByteBitRange(d.minBits, d.maxBits)})`;
    els.rootTypeSelect.appendChild(opt);
  }

  if (bundle.selectedType && state.rootDecls.some((d) => d.name === bundle.selectedType)) {
    state.selectedType = bundle.selectedType;
  } else if (!state.rootDecls.some((d) => d.name === state.selectedType)) {
    state.selectedType = state.rootDecls[state.rootDecls.length - 1]?.name ?? "";
  }
  els.rootTypeSelect.value = state.selectedType;
  updateHashBadge();

  const decl = getSelectedDecl();
  if (decl && !state.jsonByType.has(decl.name)) {
    state.jsonByType.set(decl.name, generateStarterJson(decl));
  }
  if (decl) {
    els.jsonInput.value = state.jsonByType.get(decl.name) ?? "";
  }
  runPayload();
}

function runPayload(): void {
  if (state.mode === "encode") runEncode();
  else runDecode();
}

function runEncode(): void {
  const decl = getSelectedDecl();
  if (!decl || !state.unit) return;
  const errors = state.unit.diagnostics.filter((d) => d.severity === "error");
  if (errors.length > 0) return;

  try {
    const rawText = els.jsonInput.value.trim();
    const parsed = rawText ? JSON.parse(rawText) : {};
    const res = serializeAnnotated(decl, parsed, { modeOverride: state.modeOverride });
    state.result = res;
    state.activeDecl = decl;
    state.lastEncodedHex = [...res.wireBytes]
      .map((b) => b.toString(16).toUpperCase().padStart(2, "0"))
      .join(" ");
    setErr(els.payloadErr, null);
    renderVisualizer();
  } catch (err) {
    setErr(els.payloadErr, err instanceof Error ? err.message : String(err));
  }
}

function runDecode(): void {
  const decl = getSelectedDecl();
  if (!decl || !state.unit) return;
  try {
    const bytes = parseHexStringToBytes(els.hexInput.value);
    const res = decodeAnnotated(decl, bytes);
    state.result = res;
    state.activeDecl = decl;
    setErr(els.decodeErr, null);
    els.decodeMeta.textContent = `${res.wireBytes.length} B consumed${res.trailingBytes > 0 ? ` (+${res.trailingBytes} trailing)` : ""}`;
    els.decodedPre.textContent = formatDecodedJson(res.decodedValue);
    renderVisualizer();
  } catch (err) {
    setErr(els.decodeErr, err instanceof Error ? err.message : String(err));
    els.decodedPre.textContent = "";
    els.decodeMeta.textContent = "";
  }
}

function renderVisualizer(): void {
  const res = state.result;
  const decl = state.activeDecl;
  if (!res || !decl) return;

  let modeText = "";
  if (res.modeSummary?.isMessage) {
    const ms = res.modeSummary;
    if (ms.maskBits === 0) modeText = " · inline";
    else if (ms.useMasked) {
      if (ms.forcedMode === "mode1") {
        modeText =
          ms.netSavings >= 0
            ? ` · Mode 1 forced (saved ${ms.netSavings}b)`
            : ` · Mode 1 forced (+${-ms.netSavings}b)`;
      } else {
        modeText = ` · Mode 1 (saved ${ms.netSavings}b)`;
      }
    } else if (ms.forcedMode === "mode0") {
      modeText = ` · Mode 0 forced (+${ms.wouldSave}b)`;
    } else {
      modeText = " · Mode 0";
    }
  } else if (decl.kind === "union") {
    modeText = ` · tag ${decl.tagBits} ${decl.tagBits === 1 ? "bit" : "bits"}`;
  }
  els.streamSummary.textContent = `${formatByteBitRange(res.payloadBits, res.payloadBits)}${modeText}`;
  els.overrideTabs.style.display = state.mode === "encode" ? "inline-flex" : "none";

  // 1. Stream Tape
  els.streamTape.innerHTML = "";
  for (const seg of res.segments) {
    if (seg.bitCount === 0) continue;
    const grp = document.createElement("div");
    grp.className = "seg-group" + (seg.isControl ? " is-ctrl" : "") + (seg.isPad ? " is-pad" : "");
    grp.dataset.segId = String(seg.id);
    if (!seg.isControl && !seg.isPad && seg.color) {
      grp.style.setProperty("--seg-line", fgColor(seg.color));
      grp.style.setProperty("--seg-bg", bgColor(seg.color));
    }

    const head = document.createElement("div");
    head.className = "seg-head";
    const nameEl = document.createElement("span");
    nameEl.className = "seg-name";
    if (!seg.isControl && !seg.isPad && seg.color) nameEl.style.color = fgColor(seg.color);
    nameEl.textContent = seg.shortLabel;
    nameEl.title = seg.path;
    const widthEl = document.createElement("span");
    widthEl.className = "seg-width";
    widthEl.textContent = seg.role === "DATA" ? `${seg.bitCount}b` : `${seg.role} ${seg.bitCount}b`;
    head.append(nameEl, widthEl);

    const bitsWrap = document.createElement("div");
    bitsWrap.className = "seg-bits";
    const maxInline = 32;
    const renderCount = Math.min(seg.bitCount, maxInline);
    for (let k = 0; k < renderCount; k++) {
      const bitObj = res.bits[seg.startBit + k];
      const cell = document.createElement("div");
      cell.className = "bit-cell" + (bitObj.index > 0 && bitObj.index % 8 === 0 ? " byte-start" : "");
      cell.dataset.bitIdx = String(bitObj.index);
      cell.innerHTML = `<span>${bitObj.bit}</span><span class="bit-idx">${bitObj.index}</span>`;
      if (bitObj.subInfo && typeof bitObj.subInfo === "object" && bitObj.subInfo.dotColor) {
        const dot = document.createElement("span");
        dot.className = "mask-dot";
        dot.style.background = bitObj.subInfo.dotColor;
        cell.appendChild(dot);
      }
      cell.addEventListener("mouseenter", (e) => {
        e.stopPropagation();
        setHover(seg.id, bitObj.index);
      });
      cell.addEventListener("click", (e) => {
        e.stopPropagation();
        togglePin(seg.id, bitObj.index);
      });
      bitsWrap.appendChild(cell);
    }
    if (seg.bitCount > maxInline) {
      const more = document.createElement("div");
      more.className = "bit-cell";
      more.style.width = "auto";
      more.style.padding = "0 5px";
      more.textContent = `+${seg.bitCount - maxInline}b`;
      bitsWrap.appendChild(more);
    }

    const valEl = document.createElement("div");
    valEl.className = "seg-val";
    valEl.textContent = seg.valueDesc;
    valEl.title = seg.valueDesc;

    grp.append(head, bitsWrap, valEl);
    grp.addEventListener("mouseenter", () => setHover(seg.id, null));
    grp.addEventListener("mouseleave", () => clearHover());
    grp.addEventListener("click", () => togglePin(seg.id, null));
    els.streamTape.appendChild(grp);
  }

  // 2. Hex Strip & Packed Byte Grid
  els.hexStrip.innerHTML = "";
  els.bytesGrid.innerHTML = "";
  if (res.wireBytes.length === 0) {
    els.hexStrip.innerHTML = `<span class="muted">0 bytes</span>`;
  } else {
    for (let bi = 0; bi < res.wireBytes.length; bi++) {
      const bVal = res.wireBytes[bi];
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "hex-byte-btn";
      btn.dataset.byteIdx = String(bi);
      btn.textContent = "0x" + bVal.toString(16).toUpperCase().padStart(2, "0");
      btn.addEventListener("mouseenter", () => setHoverByte(bi));
      btn.addEventListener("mouseleave", () => clearHover());
      btn.addEventListener("click", () => togglePinByte(bi));
      els.hexStrip.appendChild(btn);

      const block = document.createElement("div");
      block.className = "byte-block";
      block.dataset.byteCard = String(bi);
      const binStr = bVal.toString(2).padStart(8, "0");
      block.innerHTML = `<div class="byte-hdr"><span>Byte ${bi}</span><span>0b${binStr.slice(0, 4)}_${binStr.slice(4)}</span><span>0x${bVal.toString(16).toUpperCase().padStart(2, "0")}</span></div>`;
      const cells = document.createElement("div");
      cells.className = "byte-cells";
      for (let col = 0; col < 8; col++) {
        const inByte = state.byteOrder === "lsb" ? col : 7 - col;
        const globalIdx = bi * 8 + inByte;
        const bitObj = res.bits[globalIdx];
        const pbit = document.createElement("div");
        pbit.className = "pbit" + (bitObj.isControl ? " is-ctrl" : "") + (bitObj.isPad ? " is-pad" : "");
        pbit.dataset.bitIdx = String(globalIdx);
        pbit.dataset.segId = String(bitObj.segId);
        if (!bitObj.isControl && !bitObj.isPad && bitObj.color) {
          pbit.style.background = bgColor(bitObj.color);
          pbit.style.color = fgColor(bitObj.color);
        }
        pbit.innerHTML = `<span>${bitObj.bit}</span><span class="pbit-b">b${inByte}</span>`;
        pbit.addEventListener("mouseenter", () => setHover(bitObj.segId, globalIdx));
        pbit.addEventListener("mouseleave", () => clearHover());
        pbit.addEventListener("click", () => togglePin(bitObj.segId, globalIdx));
        cells.appendChild(pbit);
      }
      block.appendChild(cells);
      els.bytesGrid.appendChild(block);
    }
  }

  // 3. Breakdown Table
  const omitted = res.segments.filter((s) => s.isOmitted).length;
  els.breakdownMeta.textContent = omitted > 0 ? `${res.segments.length} segments · ${omitted} omitted` : `${res.segments.length} segments`;
  els.breakdownBody.innerHTML = "";
  for (const seg of res.segments) {
    const tr = document.createElement("tr");
    tr.dataset.segId = String(seg.id);
    if (seg.isOmitted) tr.classList.add("omitted-row");
    const dotStyle = seg.isControl
      ? "background:var(--ctrl-bg);border:1px dashed var(--ctrl-border);"
      : seg.isPad
        ? "background:var(--border);"
        : `background:${fgColor(seg.color)};`;
    const rangeTxt =
      seg.bitCount === 0
        ? "0b"
        : seg.bitCount === 1
          ? `b${seg.startBit} (1b)`
          : `b${seg.startBit}..${seg.startBit + seg.bitCount - 1} (${seg.bitCount}b)`;
    const preview = seg.bitCount === 0 ? "—" : seg.streamBits.length > 16 ? seg.streamBits.slice(0, 16) + "…" : seg.streamBits;
    tr.innerHTML = `
      <td><span class="field-dot" style="${dotStyle}"></span>${escapeHtml(seg.path)}</td>
      <td>${escapeHtml(seg.role)}</td>
      <td class="muted">${escapeHtml(seg.typeLabel)}</td>
      <td>${rangeTxt}</td>
      <td>${preview}</td>
      <td>${escapeHtml(seg.valueDesc)}</td>
    `;
    tr.addEventListener("mouseenter", () => setHover(seg.id, null));
    tr.addEventListener("mouseleave", () => clearHover());
    tr.addEventListener("click", () => togglePin(seg.id, null));
    els.breakdownBody.appendChild(tr);
  }

  applyHighlightState();
}

function setHover(segId: number, bitIdx: number | null): void {
  state.hoverSegId = segId;
  state.hoverBitIdx = bitIdx;
  state.hoverByteIdx = null;
  applyHighlightState();
}

function setHoverByte(byteIdx: number): void {
  state.hoverByteIdx = byteIdx;
  state.hoverSegId = null;
  state.hoverBitIdx = null;
  applyHighlightState();
}

function clearHover(): void {
  state.hoverSegId = null;
  state.hoverBitIdx = null;
  state.hoverByteIdx = null;
  applyHighlightState();
}

function togglePin(segId: number, bitIdx: number | null): void {
  state.pinnedByteIdx = null;
  if (state.pinnedSegId === segId && state.pinnedBitIdx === bitIdx) {
    state.pinnedSegId = null;
    state.pinnedBitIdx = null;
  } else {
    state.pinnedSegId = segId;
    state.pinnedBitIdx = bitIdx;
  }
  applyHighlightState();
}

function togglePinByte(byteIdx: number): void {
  state.pinnedSegId = null;
  state.pinnedBitIdx = null;
  state.pinnedByteIdx = state.pinnedByteIdx === byteIdx ? null : byteIdx;
  applyHighlightState();
}

function applyHighlightState(): void {
  const res = state.result;
  if (!res) return;
  const activeSegId = state.hoverSegId ?? state.pinnedSegId;
  const activeBitIdx = state.hoverBitIdx ?? state.pinnedBitIdx;
  const activeByteIdx = state.hoverByteIdx ?? state.pinnedByteIdx;

  document.querySelectorAll<HTMLElement>(".hl, .pinned").forEach((el) => el.classList.remove("hl", "pinned"));

  if (activeByteIdx !== null) {
    document.querySelector(`[data-byte-idx="${activeByteIdx}"]`)?.classList.add("hl");
    document.querySelector(`[data-byte-card="${activeByteIdx}"]`)?.classList.add("hl");
    const bVal = res.wireBytes[activeByteIdx];
    els.inspLeft.textContent = `Byte ${activeByteIdx} = 0x${bVal.toString(16).toUpperCase().padStart(2, "0")} (0b${bVal.toString(2).padStart(8, "0")})`;
    els.inspRight.textContent = `bits ${activeByteIdx * 8}..${activeByteIdx * 8 + 7}`;
    return;
  }

  if (activeSegId !== null) {
    const seg = res.segments[activeSegId];
    document.querySelector(`.seg-group[data-seg-id="${activeSegId}"]`)?.classList.add("hl");
    document.querySelector(`tr[data-seg-id="${activeSegId}"]`)?.classList.add("hl");
    if (activeBitIdx !== null) {
      document.querySelectorAll(`[data-bit-idx="${activeBitIdx}"]`).forEach((el) => el.classList.add("hl"));
      const bitObj = res.bits[activeBitIdx];
      const detail =
        bitObj?.subInfo && typeof bitObj.subInfo === "object"
          ? bitObj.subInfo.text
          : typeof bitObj?.subInfo === "string"
            ? bitObj.subInfo
            : `${seg.path} — ${seg.valueDesc}`;
      els.inspLeft.textContent = `Bit #${activeBitIdx} (Byte ${activeBitIdx >>> 3} b${activeBitIdx & 7}) = ${bitObj?.bit}: ${detail}`;
      els.inspRight.textContent = `${seg.role} · ${seg.typeLabel}`;
    } else if (seg) {
      els.inspLeft.textContent = `${seg.path}: ${seg.valueDesc}`;
      els.inspRight.textContent = `${seg.role} · ${seg.bitCount}b (${seg.typeLabel})`;
    }
    return;
  }

  els.inspLeft.textContent = "Hover or click any bit, byte, or segment to inspect.";
  els.inspRight.textContent = `${res.dataBits}b data · ${res.controlBits}b control · ${res.padBits}b pad`;
}

// Wire up UI controls
els.rootTypeSelect.addEventListener("change", () => {
  state.selectedType = els.rootTypeSelect.value;
  clearPins();
  updateHashBadge();
  const decl = getSelectedDecl();
  if (decl) {
    if (!state.jsonByType.has(decl.name)) state.jsonByType.set(decl.name, generateStarterJson(decl));
    els.jsonInput.value = state.jsonByType.get(decl.name) ?? "";
  }
  runPayload();
});

els.hashBadge.addEventListener("click", () => {
  vscode.postMessage({ type: "copy", text: els.hashBadge.textContent, label: "SchemaHash" });
});

els.modeTabs.addEventListener("click", (e) => {
  const btn = (e.target as HTMLElement).closest("button");
  if (!btn?.dataset.mode) return;
  state.mode = btn.dataset.mode as "encode" | "decode";
  els.modeTabs.querySelectorAll("button").forEach((b) => b.classList.toggle("active", b === btn));
  els.encodeCard.style.display = state.mode === "encode" ? "flex" : "none";
  els.decodeCard.style.display = state.mode === "decode" ? "flex" : "none";
  if (state.mode === "decode" && !els.hexInput.value.trim() && state.lastEncodedHex) {
    els.hexInput.value = state.lastEncodedHex;
  }
  clearPins();
  runPayload();
});

els.overrideTabs.addEventListener("click", (e) => {
  const btn = (e.target as HTMLElement).closest("button");
  if (!btn?.dataset.override) return;
  state.modeOverride = btn.dataset.override as ModeOverride;
  els.overrideTabs.querySelectorAll("button").forEach((b) => b.classList.toggle("active", b === btn));
  runEncode();
});

els.viewTabs.addEventListener("click", (e) => {
  const btn = (e.target as HTMLElement).closest("button");
  if (!btn?.dataset.view) return;
  state.activeView = btn.dataset.view as "stream" | "bytes" | "breakdown";
  els.viewTabs.querySelectorAll("button").forEach((b) => b.classList.toggle("active", b === btn));
  els.viewStream.classList.toggle("active", state.activeView === "stream");
  els.viewBytes.classList.toggle("active", state.activeView === "bytes");
  els.viewBreakdown.classList.toggle("active", state.activeView === "breakdown");
});

els.bitOrderTabs.addEventListener("click", (e) => {
  const btn = (e.target as HTMLElement).closest("button");
  if (!btn?.dataset.order) return;
  state.byteOrder = btn.dataset.order as "lsb" | "msb";
  els.bitOrderTabs.querySelectorAll("button").forEach((b) => b.classList.toggle("active", b === btn));
  renderVisualizer();
});

els.sampleBtn.addEventListener("click", () => {
  const decl = getSelectedDecl();
  if (!decl) return;
  const starter = generateStarterJson(decl);
  state.jsonByType.set(decl.name, starter);
  els.jsonInput.value = starter;
  runEncode();
});

els.jsonInput.addEventListener("input", () => {
  if (state.selectedType) state.jsonByType.set(state.selectedType, els.jsonInput.value);
  runEncode();
});

els.hexInput.addEventListener("input", () => runDecode());

els.useEncodedBtn.addEventListener("click", () => {
  if (!state.lastEncodedHex) return;
  els.hexInput.value = state.lastEncodedHex;
  runDecode();
});

els.copyHexBtn.addEventListener("click", () => {
  if (!state.result) return;
  const hex = [...state.result.wireBytes].map((b) => b.toString(16).toUpperCase().padStart(2, "0")).join(" ");
  vscode.postMessage({ type: "copy", text: hex, label: "wire hex" });
});

els.copyCppBtn.addEventListener("click", () => {
  if (!state.result) return;
  const cpp = `{ ${[...state.result.wireBytes].map((b) => "0x" + b.toString(16).toUpperCase().padStart(2, "0")).join(", ")} }`;
  vscode.postMessage({ type: "copy", text: cpp, label: "C++ byte initializer" });
});

window.addEventListener("message", (event) => {
  const msg = event.data;
  if (msg?.type === "schemaUpdate" && msg.payload) {
    loadSchemaBundle(msg.payload as SchemaBundlePayload);
  }
});

vscode.postMessage({ type: "ready" });
