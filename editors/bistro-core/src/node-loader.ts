import * as fs from "node:fs";
import * as path from "node:path";
import type { FileLoader } from "./types.ts";

export interface NodeFileLoaderOptions {
  includeDirs?: string[];
  /** Optional in-memory overlays (canonical absolute file path -> text) for unsaved editor buffers. */
  overlays?: Map<string, string>;
}

export function createNodeFileLoader(options: NodeFileLoaderOptions = {}): FileLoader {
  const includeDirs = (options.includeDirs ?? []).map((d) => path.resolve(d));
  const overlays = options.overlays;

  return {
    resolveImport(importPath: string, fromFile: string): string | null {
      const fromDir = path.dirname(path.resolve(fromFile));
      const candidates = [path.resolve(fromDir, importPath), ...includeDirs.map((d) => path.resolve(d, importPath))];
      for (const candidate of candidates) {
        if (overlays?.has(candidate)) return candidate;
        try {
          if (fs.statSync(candidate).isFile()) {
            return fs.realpathSync(candidate);
          }
        } catch {
          // try next candidate
        }
      }
      return null;
    },
    readFile(file: string): string | null {
      const abs = path.resolve(file);
      if (overlays?.has(abs)) return overlays.get(abs)!;
      try {
        return fs.readFileSync(abs, "utf8");
      } catch {
        return null;
      }
    },
  };
}
