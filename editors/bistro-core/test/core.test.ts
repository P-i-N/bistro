import { describe, it } from "node:test";
import assert from "node:assert/strict";
import {
  compileBistroProject,
  decodeAnnotated,
  generateStarterJson,
  hex32,
  serializeAnnotated,
  type FileLoader,
  type MessageDecl,
  type UnionDecl,
} from "../src/index.ts";

function makeMemLoader(files: Record<string, string>): FileLoader {
  return {
    resolveImport(importPath: string, _fromFile: string): string | null {
      return importPath in files ? importPath : null;
    },
    readFile(file: string): string | null {
      return files[file] ?? null;
    },
  };
}

describe("bistro-core multi-file & error recovery", () => {
  it("resolves multi-file imports, tracks references, and enforces non-transitive visibility", () => {
    const loader = makeMemLoader({
      "a.bistro": `
        syntax = "bistro1";
        package pkg.a;
        const LIMIT = 4;
        // Doc comment on Vec
        struct Vec {
          qnorm10<-1.0, 1.0> x;
          qnorm10<-1.0, 1.0> y;
        }
      `,
      "b.bistro": `
        syntax = "bistro1";
        package pkg.b;
        import "a.bistro";
        struct Wrapper {
          pkg.a.Vec v[pkg.a.LIMIT];
        }
      `,
      "c.bistro": `
        syntax = "bistro1";
        package pkg.c;
        import "b.bistro";
        struct Bad {
          pkg.a.Vec v;
        }
      `,
    });

    const unitB = compileBistroProject(loader.readFile("b.bistro")!, { file: "b.bistro", loader });
    assert.equal(unitB.diagnostics.filter((d) => d.severity === "error").length, 0);
    const vec = unitB.types.get("pkg.a.Vec");
    assert.ok(vec);
    assert.equal(vec.doc, "Doc comment on Vec");
    assert.ok(unitB.references.some((r) => r.kind === "import" && r.targetFile === "a.bistro"));
    assert.ok(unitB.references.some((r) => r.kind === "type" && r.targetFqn === "pkg.a.Vec"));
    assert.ok(unitB.references.some((r) => r.kind === "const" && r.targetFqn === "pkg.a.LIMIT"));

    // Non-transitive import: c.bistro imports b.bistro, NOT a.bistro
    const unitC = compileBistroProject(loader.readFile("c.bistro")!, { file: "c.bistro", loader });
    const errs = unitC.diagnostics.filter((d) => d.severity === "error");
    assert.equal(errs.length, 1);
    assert.match(errs[0].message, /not visible/i);
  });

  it("detects cyclic imports and cyclic type dependencies", () => {
    const cyclicLoader = makeMemLoader({
      "x.bistro": `syntax = "bistro1"; package p.x; import "y.bistro"; struct X { uint8 a; }`,
      "y.bistro": `syntax = "bistro1"; package p.y; import "x.bistro"; struct Y { uint8 b; }`,
    });
    const impCycle = compileBistroProject(cyclicLoader.readFile("x.bistro")!, {
      file: "x.bistro",
      loader: cyclicLoader,
    });
    assert.ok(impCycle.diagnostics.some((d) => d.code === "import.cycle"));

    const typeCycle = compileBistroProject(`
      syntax = "bistro1";
      package p.cyc;
      struct A { B b; }
      struct B { A a; }
    `);
    assert.ok(typeCycle.diagnostics.some((d) => d.code === "sem.cyclic-type"));
  });

  it("recovers from syntax errors and continues analyzing later declarations", () => {
    const unit = compileBistroProject(`
      syntax = "bistro1";
      package test.rec;

      struct Broken {
        uint8 good_field;
        broken syntax here !!!;
        bool after_broken;
      }

      message StillValid {
        ubits6 seq;
        uint8 arg;
      }
    `);
    assert.ok(unit.diagnostics.some((d) => d.severity === "error"));
    const stillValid = unit.types.get("test.rec.StillValid") as MessageDecl | undefined;
    assert.ok(stillValid);
    assert.equal(stillValid.maskBits, 2);
    assert.equal(stillValid.maxBits, 15);
  });

  it("encodes and decodes annotated bitstreams identically to SPEC.md examples", () => {
    const unit = compileBistroProject(`
      syntax = "bistro1";
      package sensor.node;
      enum Mode : ubits3 { IDLE = 0; SAMPLE = 2; }
      message NodeCommand {
        ubits6 seq;
        bool ack_required;
        Mode mode;
        uint8 arg;
      }
      union Packet {
        Heartbeat;
        NodeCommand cmd;
      }
    `);
    assert.equal(unit.diagnostics.length, 0);
    const pkt = unit.types.get("sensor.node.Packet") as UnionDecl;

    // Sparse command: arg = 0 -> Mode 1
    const enc = serializeAnnotated(pkt, {
      cmd: { seq: 5, ack_required: false, mode: "SAMPLE", arg: 0 },
    });
    assert.ok(enc.modeSummary?.useMasked);
    const dec = decodeAnnotated(pkt, enc.wireBytes);
    assert.deepEqual(dec.decodedValue, {
      cmd: { seq: 5, ack_required: false, mode: "SAMPLE", arg: 0 },
    });

    // Heartbeat unit variant: 1-bit tag -> 1 byte [0x00]
    const hb = serializeAnnotated(pkt, "Heartbeat");
    assert.deepEqual([...hb.wireBytes], [0x00]);
    const hbDec = decodeAnnotated(pkt, hb.wireBytes);
    assert.equal(hbDec.decodedValue, "Heartbeat");
    assert.ok(hex32(unit.schemaHash).startsWith("0x"));

    // Verify exact min/max byte & bit ranges
    const cmd = unit.types.get("sensor.node.NodeCommand") as MessageDecl;
    assert.equal(cmd.minBits, 5); // Mode 1: 1 hdr + 3 mask + 1 bool
    assert.equal(cmd.maxBits, 19); // Mode 0: 1 hdr + 6 + 1 + 3 + 8
    assert.equal(pkt.minBits, 1); // 1-bit tag + 0-bit Heartbeat
    assert.equal(pkt.maxBits, 20); // 1-bit tag + 19-bit NodeCommand

    // Force Mode 1 on a full NodeCommand (canonical is Mode 0) still encodes & decodes cleanly
    const fullPayload = { seq: 5, ack_required: true, mode: "SAMPLE", arg: 0xa5 };
    const autoFull = serializeAnnotated(cmd, fullPayload, { modeOverride: "auto" });
    assert.equal(autoFull.modeSummary?.useMasked, false);
    const forcedM1 = serializeAnnotated(cmd, fullPayload, { modeOverride: "mode1" });
    assert.equal(forcedM1.modeSummary?.useMasked, true);
    assert.equal(forcedM1.modeSummary?.forcedMode, "mode1");
    assert.equal(forcedM1.payloadBits, autoFull.payloadBits + 3); // 3-bit mask overhead
    const decM1 = decodeAnnotated(cmd, forcedM1.wireBytes);
    assert.deepEqual(decM1.decodedValue, fullPayload);

    // Starter JSON is valid JSON and encodes cleanly
    const starter = JSON.parse(generateStarterJson(cmd));
    const starterEnc = serializeAnnotated(cmd, starter);
    assert.ok(starterEnc.wireBytes.length > 0);
  });
});
