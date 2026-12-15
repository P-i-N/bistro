import * as esbuild from "esbuild";

const watch = process.argv.includes("--watch");

/** @type {esbuild.BuildOptions[]} */
const configs = [
  // VS Code Extension Host (CommonJS)
  {
    entryPoints: ["src/extension.ts"],
    bundle: true,
    platform: "node",
    format: "cjs",
    target: "node20",
    outfile: "dist/extension.js",
    external: ["vscode"],
    sourcemap: true,
  },
  // Language Server (CommonJS, runs in Node IPC / stdio)
  {
    entryPoints: ["src/server.ts"],
    bundle: true,
    platform: "node",
    format: "cjs",
    target: "node20",
    outfile: "dist/server.js",
    sourcemap: true,
  },
  // Bitstream Inspector Webview (Browser IIFE)
  {
    entryPoints: ["src/webview/inspector.ts"],
    bundle: true,
    platform: "browser",
    format: "iife",
    target: "es2022",
    outfile: "dist/webview.js",
    sourcemap: true,
  },
];

if (watch) {
  const contexts = await Promise.all(configs.map((c) => esbuild.context(c)));
  await Promise.all(contexts.map((ctx) => ctx.watch()));
  console.log("Watching BISTRO VS Code extension bundles...");
} else {
  await Promise.all(configs.map((c) => esbuild.build(c)));
  console.log("Built dist/extension.js, dist/server.js, and dist/webview.js");
}
