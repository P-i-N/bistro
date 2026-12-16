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

  it("supports parenthesized element modifiers and element-level optional arrays", () => {
    const unit = compileBistroProject(`
      syntax = "bistro1";
      package elem.opt;

      union NonZeroUnion {
        Ping;
        uint16 code;
      }

      struct SingleSparseOpt {
        (optional sparse ubits7) items[..8];
      }

      message ElemOptPacket {
        (optional ubits7) b_opt[..8];
        (optional sparse ubits7) b_opt_sparse[..8];
        optional (optional ubits7) opt_b_opt[..8];
        optional (optional sparse clamped ubits7) full_combo[..4];
        (optional NonZeroUnion) fixed_opt_union[3];
        (optional int<10, 20>) fixed_nonzero_int[2];
      }
    `);
    assert.deepEqual(unit.diagnostics, []);

    const sso = unit.types.get("elem.opt.SingleSparseOpt") as MessageDecl;
    const ssoEnc = serializeAnnotated(sso, { items: [null, 0, 42] });
    assert.deepEqual([...ssoEnc.wireBytes], [0xa3, 0x55]);
    assert.deepEqual(decodeAnnotated(sso, ssoEnc.wireBytes).decodedValue, { items: [null, 0, 42] });

    const eop = unit.types.get("elem.opt.ElemOptPacket") as MessageDecl;
    assert.equal(eop.maskBits, 4); // b_opt (4b), b_opt_sparse (4b), fixed_opt_union (3b), fixed_nonzero_int (2b)
    assert.equal(eop.minBits, 7); // Mode 1: 1 hdr + 4 mask + 2 inline optionals

    const zeroEnc = serializeAnnotated(eop, {});
    assert.equal(zeroEnc.modeSummary?.useMasked, true);
    assert.equal(zeroEnc.payloadBits, 7);
    assert.deepEqual(decodeAnnotated(eop, zeroEnc.wireBytes).decodedValue, {
      b_opt: [],
      b_opt_sparse: [],
      opt_b_opt: null,
      full_combo: null,
      fixed_opt_union: [null, null, null],
      fixed_nonzero_int: [null, null],
    });

    const popEnc = serializeAnnotated(eop, {
      b_opt: [null, 0, 127],
      b_opt_sparse: [null, 0, 42],
      opt_b_opt: [],
      full_combo: [null, -5, 0, 200],
      fixed_opt_union: [null, "Ping", { code: 0x1234 }],
      fixed_nonzero_int: [15, null],
    });
    assert.deepEqual(decodeAnnotated(eop, popEnc.wireBytes).decodedValue, {
      b_opt: [null, 0, 127],
      b_opt_sparse: [null, 0, 42],
      opt_b_opt: [],
      full_combo: [null, 0, 0, 127],
      fixed_opt_union: [null, "Ping", { code: 0x1234 }],
      fixed_nonzero_int: [15, null],
    });

    const starter = JSON.parse(generateStarterJson(eop));
    assert.ok(serializeAnnotated(eop, starter).wireBytes.length > 0);

    // Negative diagnostics for invalid modifier combinations
    const badCases: Array<[string, RegExp]> = [
      ['syntax = "bistro1"; package p; struct S { optional optional ubits7 a[..8]; }', /optional \(optional T\)/],
      ['syntax = "bistro1"; package p; struct S { optional sparse (optional ubits7) a[..8]; }', /'sparse' is an element modifier/],
      ['syntax = "bistro1"; package p; struct S { clamped (ubits7) a[..8]; }', /'clamped' is an element modifier/],
      ['syntax = "bistro1"; package p; struct S { ascii a[..8]; }', /Unknown type 'ascii'/],
      ['syntax = "bistro1"; package p; struct S { truncated string s[..8]; }', /Unknown type 'truncated'|Expected/],
      ['syntax = "bistro1"; package p; struct S { (optional optional ubits7) a[..8]; }', /Duplicate element modifier/],
      ['syntax = "bistro1"; package p; struct S { (optional ubits7) scalar; }', /requires an array bound/],
      ['syntax = "bistro1"; package p; struct S { (optional string) s[..8]; }', /not allowed on 'string'/],
      ['syntax = "bistro1"; package p; union U { (optional sparse ubits7) v[..4]; }', /not allowed on union variants/],
    ];
    for (const [src, re] of badCases) {
      const u = compileBistroProject(src, { namingWarnings: false });
      assert.ok(
        u.diagnostics.some((d) => d.severity === "error" && re.test(d.message)),
        `Expected ${re} on: ${src}, got: ${u.diagnostics.map((d) => d.message).join("; ")}`,
      );
    }
  });

  it("compiles, encodes, and validates bit/byte wire constants and 0b binary literals", () => {
    const unit = compileBistroProject(`
      syntax = "bistro1";
      package interop.test;

      const BIT_HI = 0b1;
      const SYNC_A = 0xAA;
      const SYNC_B = 0b0101_0101;

      struct ZeroableConsts {
        bit 0, 0;
        byte 0x00;
        uint16 val;
      }

      struct NonZeroHdr {
        bit BIT_HI;
        reserved 7;
      }

      message CommandHeader {
        ubits6 seq;
        bool ack_required;
        uint8 opcode;
      }

      struct DeviceCommand {
        byte SYNC_A, SYNC_B;
        bit 1;
        reserved 7;
        CommandHeader cmd;
      }

      message OuterFrame {
        ZeroableConsts zc;
        NonZeroHdr hdr;
        uint16 tail;
      }
    `);
    assert.deepEqual(unit.diagnostics, []);

    const zc = unit.types.get("interop.test.ZeroableConsts")!;
    const nzh = unit.types.get("interop.test.NonZeroHdr")!;
    const dc = unit.types.get("interop.test.DeviceCommand")!;
    const ofr = unit.types.get("interop.test.OuterFrame") as MessageDecl;
    assert.equal(zc.kind === "struct" && zc.canBeZero, true);
    assert.equal(nzh.kind === "struct" && nzh.canBeZero, false);
    assert.equal(dc.kind === "struct" && dc.canBeZero, false);
    assert.equal(ofr.canBeZero, false);
    assert.equal(ofr.maskBits, 2); // zc and tail are maskable; hdr is NOT maskable

    const dcEnc = serializeAnnotated(dc as MessageDecl, { cmd: { seq: 5, ack_required: false, opcode: 0 } });
    assert.equal(dcEnc.wireBytes[0], 0xaa);
    assert.equal(dcEnc.wireBytes[1], 0x55);
    assert.equal(dcEnc.wireBytes[2], 0x01);
    assert.ok(dcEnc.segments.some((s) => s.role === "CONST"));
    assert.deepEqual(decodeAnnotated(dc as MessageDecl, dcEnc.wireBytes).decodedValue, {
      cmd: { seq: 5, ack_required: false, opcode: 0 },
    });

    const badByte = new Uint8Array(dcEnc.wireBytes);
    badByte[1] ^= 0x01;
    assert.throws(() => decodeAnnotated(dc as MessageDecl, badByte), /InvalidConstant:/);

    const badBit = new Uint8Array(dcEnc.wireBytes);
    badBit[2] = 0x00;
    assert.throws(() => decodeAnnotated(dc as MessageDecl, badBit), /InvalidConstant:/);

    const badPad = new Uint8Array(dcEnc.wireBytes);
    badPad[2] = 0x03;
    assert.throws(() => decodeAnnotated(dc as MessageDecl, badPad), /InvalidPadding:/);

    // Warning when bit/byte leads a message with M >= 1
    const warnUnit = compileBistroProject(
      'syntax = "bistro1"; package interop.test; message BadHdr { bit 1; reserved 7; uint16 cmd; }',
      { namingWarnings: false },
    );
    assert.ok(warnUnit.diagnostics.some((d) => d.severity === "warning" && d.code === "sem.leading-const-in-message"));

    // Negative cases
    const badConsts: Array<[string, RegExp]> = [
      ['syntax = "bistro1"; package p; struct S { bit 2; }', /must be in 0\.\.1/],
      ['syntax = "bistro1"; package p; struct S { byte 256; }', /must be in 0\.\.255/],
      ['syntax = "bistro1"; package p; const X = 0b102; struct S { uint8 a; }', /Invalid integer literal/],
      ['syntax = "bistro1"; package p; struct S { qnorm8<0b0, 1.0> x; }', /Binary literal/],
      ['syntax = "bistro1"; package p; struct S { uint8 bit; }', /reserved keyword/],
      ['syntax = "bistro1"; package p; struct S { uint8 byte; }', /reserved keyword/],
    ];
    for (const [src, re] of badConsts) {
      const u = compileBistroProject(src, { namingWarnings: false });
      assert.ok(
        u.diagnostics.some((d) => d.severity === "error" && re.test(d.message)),
        `Expected ${re} on: ${src}`,
      );
    }
  });

  it("enforces exact-zero grid alignment for qnorm and fixed zero-ability and sparse", () => {
    const schema = `
      syntax = "bistro1";
      package quant.zero;

      message ExactZeroMix {
        qnorm4<-110.0, 40.0> qn_exact;
        qnorm2<-1.0, 3.0> qn_nozero;
        fixed<-1.5, 1.5, 1.0> fx_nozero;
        fixed<-40.0, 85.0, 0.25> fx_exact;
        sparse qnorm4<-110.0, 40.0> sp_qn;
        sparse fixed<-40.0, 85.0, 0.25> sp_fx;
      }
    `;
    const unit = compileBistroProject(schema, { namingWarnings: false });
    assert.equal(unit.diagnostics.length, 0, JSON.stringify(unit.diagnostics));
    const msg = unit.types.get("quant.zero.ExactZeroMix");
    assert.ok(msg && msg.kind === "message");
    assert.equal(msg.canBeZero, false);
    assert.deepEqual(
      msg.fields.filter((f) => f.kind === "field" && f.maskable).map((f) => f.name),
      ["qn_exact", "fx_exact"],
    );
    const fQnExact = msg.fields.find((f) => f.kind === "field" && f.name === "qn_exact");
    assert.equal(fQnExact?.type?.qnormExactZero, true);
    assert.equal(fQnExact?.type?.qnormQZero, 11);

    // Mode 0 decode of q=11 on qnorm4<-110.0, 40.0> must return exact +0 (not -1.42e-14)
    const m0Bits = (0 << 0) | (11 << 1) | (1 << 5) | (2 << 7) | (160 << 9) | (1 << 18) | (11 << 19) | (0 << 23);
    const m0Bytes = new Uint8Array([m0Bits & 0xff, (m0Bits >>> 8) & 0xff, (m0Bits >>> 16) & 0xff]);
    const dec0 = decodeAnnotated(msg, m0Bytes).decodedValue as Record<string, number>;
    assert.equal(Object.is(dec0.qn_exact, 0), true);
    assert.equal(Object.is(dec0.sp_qn, 0), true);
    assert.equal(Object.is(dec0.fx_exact, 0), true);
    assert.equal(dec0.fx_nozero, 0.5);

    const badSparse: string[] = [
      'syntax = "bistro1"; package p; struct S { sparse qnorm8<1.0, 10.0> x; }',
      'syntax = "bistro1"; package p; struct S { sparse qnorm2<-1.0, 3.0> x; }',
      'syntax = "bistro1"; package p; struct S { sparse fixed<1.0, 10.0, 0.5> x; }',
      'syntax = "bistro1"; package p; struct S { sparse fixed<-1.5, 1.5, 1.0> x; }',
    ];
    for (const src of badSparse) {
      const u = compileBistroProject(src, { namingWarnings: false });
      assert.ok(
        u.diagnostics.some((d) => d.severity === "error" && /zeroable/i.test(d.message)),
        `Expected sparse zeroable error on: ${src}`,
      );
    }
  });
});
