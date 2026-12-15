# BISTRO VS Code Extension

Full IDE support for **BISTRO v1** (`.bistro`) schemas — powered by the zero-dependency TypeScript `@bistro/core` engine (`editors/bistro-core/`).

## Features

- **Phase 1 — Language Support:** TextMate syntax highlighting (including `bit` / `byte` wire constant directives, `0b...` binary literals, and parenthesized element modifiers like `optional (optional sparse T) items[..Max]`), bracket/comment configuration, folding, and schema snippets (`bistro`, `message`, `struct`, `union`, `enum`, `flags`, `qnorm`, `fixed`, `intrange`, `optarray`, `bit`, `byte`, `const`).
- **Phase 2 — Multi-File Language Server (LSP):**
  - Live diagnostics across multi-file `import`s (with unsaved-buffer propagation), packet-cap (`<= 254` B / `2032` b) enforcement, and `bistroc.py`-compatible naming warnings.
  - Go to Definition, Find All References, Rename Symbol, Document Links (clickable `import "..."`), Document Outline, Semantic Tokens, and context-aware Autocomplete.
- **Phase 3 — Protocol Engineering Tools:**
  - **CodeLens** above `syntax` (root `SchemaHash`) and above every declaration (`C..D bits (A..B bytes) · M bits mask · 0xHASH` · `Show/Hide field hints` · `Inspect`), letting you expand per-field bit-width hints on demand for any `message`, `struct`, or `union`.
  - **Cursor Status Bar** showing live wire-size, quantization/LEB128 details, and `mask[i]` info for the field or declaration under the text cursor (click to open the Inspector).
  - **Rich Hover Cards** with quantization math (`qnorm`, `fixed`, `int<min, max>`), zero-suppression info, and doc comments.
  - **Embedded Bitstream Inspector Webview** (`BISTRO: Open Bitstream Inspector`) synced live with your active `.bistro` file (including multi-file `import`s!), supporting single-object JSON encoding, `Auto` / `Force Mode 0` / `Force Mode 1` comparison, paged `Bit-Stream` / `Wire Bytes` / `Breakdown` views, and strict hex decoding.
  - **Optional `bistroc.py` Integration:** `BISTRO: Compile Schema` command and `type: "bistro"` VS Code Task Provider.

## Development & Building

```sh
# 1. Run bistro-core unit & bistroc.py parity tests
npm --prefix editors/bistro-core test

# 2. Install & bundle the VS Code extension
npm --prefix editors/vscode install
npm --prefix editors/vscode run typecheck
npm --prefix editors/vscode run build

# 3. Run end-to-end LSP tests
npm --prefix editors/vscode test
```

To launch the extension in VS Code: open `editors/vscode` in VS Code and press **F5** (Run Extension Development Host), or package a `.vsix` with `npx @vscode/vsce package`.
