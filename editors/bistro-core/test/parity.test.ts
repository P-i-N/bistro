import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import * as fs from "node:fs";
import * as path from "node:path";
import { fileURLToPath } from "node:url";
import { compileBistroProject, hex32 } from "../src/index.ts";
import { createNodeFileLoader } from "../src/node-loader.ts";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "../../..");
const BISTROC_PY = path.join(REPO_ROOT, "tools/bistroc.py");
const SCHEMAS_DIR = path.join(REPO_ROOT, "tests/schemas");

interface PyTypeInfo {
  kind: string;
  fqn: string;
  hash: string;
  maxBits: number;
  maxBytes: number;
  maskBits: number | null;
}

function runBistrocInfo(schemaPath: string, includeDirs: string[] = []): {
  package: string;
  schemaHash: string;
  types: Map<string, PyTypeInfo>;
} {
  const args = [BISTROC_PY, schemaPath, "--print-info"];
  for (const inc of includeDirs) args.push("-I", inc);
  const out = execFileSync("python3", args, { encoding: "utf8" });

  let pkg = "";
  let schemaHash = "";
  const types = new Map<string, PyTypeInfo>();
  for (const line of out.split(/\r?\n/)) {
    const pkgM = /^Package:\s+(\S+)/.exec(line);
    if (pkgM) pkg = pkgM[1];
    const hashM = /^SchemaHash:\s+(0x[0-9A-F]{8})/.exec(line);
    if (hashM) schemaHash = hashM[1];
    const typeM =
      /^\s+(enum|flags|struct|message|union)\s+(\S+)\s+hash=(0x[0-9A-F]{8})\s+max=(\d+)b\s+\((\d+)B(?:,\s*mask=(\d+)b)?\)/.exec(
        line,
      );
    if (typeM) {
      types.set(typeM[2], {
        kind: typeM[1],
        fqn: typeM[2],
        hash: typeM[3],
        maxBits: Number(typeM[4]),
        maxBytes: Number(typeM[5]),
        maskBits: typeM[6] !== undefined ? Number(typeM[6]) : null,
      });
    }
  }
  return { package: pkg, schemaHash, types };
}

describe("parity with tools/bistroc.py", () => {
  for (const schemaName of ["common.bistro", "commands.bistro"]) {
    it(`matches bistroc.py bit-for-bit on tests/schemas/${schemaName}`, () => {
      const schemaPath = path.join(SCHEMAS_DIR, schemaName);
      const py = runBistrocInfo(schemaPath, [SCHEMAS_DIR]);

      const text = fs.readFileSync(schemaPath, "utf8");
      const loader = createNodeFileLoader({ includeDirs: [SCHEMAS_DIR] });
      const ts = compileBistroProject(text, { file: schemaPath, loader });

      const errors = ts.diagnostics.filter((d) => d.severity === "error");
      assert.deepEqual(errors, [], `Unexpected TS compile errors: ${errors.map((e) => e.message).join("; ")}`);

      assert.equal(ts.root.package, py.package);
      assert.equal(hex32(ts.schemaHash), py.schemaHash, `Unit SchemaHash mismatch for ${schemaName}`);
      assert.equal(ts.types.size, py.types.size, `Type count mismatch for ${schemaName}`);

      for (const [fqn, pyType] of py.types) {
        const tsType = ts.types.get(fqn);
        assert.ok(tsType, `Missing type ${fqn} in bistro-core`);
        assert.equal(tsType.kind, pyType.kind, `Kind mismatch for ${fqn}`);
        assert.equal(hex32(tsType.schemaHash), pyType.hash, `SchemaHash mismatch for ${fqn}`);
        assert.equal(tsType.maxBits, pyType.maxBits, `maxBits mismatch for ${fqn}`);
        assert.equal(tsType.maxBytes, pyType.maxBytes, `maxBytes mismatch for ${fqn}`);
        if (tsType.kind === "message") {
          assert.equal(tsType.maskBits, pyType.maskBits, `maskBits mismatch for ${fqn}`);
        }
      }
    });
  }

  it("emits the same naming warnings as bistroc.py", () => {
    const src = `
      syntax = "bistro1";
      package BadPkg;
      const bad_const = 4;
      enum bad_enum : ubits2 { badItem = 0; }
      flags bad_flags : ubits4 { badFlag = 0; }
      struct bad_struct { uint8 BadField; }
      union bad_union { bad_unit; uint8 BadVar; }
    `;
    const tmpFile = path.join("/tmp", `bistro_naming_parity_${process.pid}.bistro`);
    fs.writeFileSync(tmpFile, src, "utf8");
    const pyRes = spawnSync("python3", [BISTROC_PY, tmpFile], { encoding: "utf8" });
    fs.unlinkSync(tmpFile);
    const pyWarnings = (pyRes.stderr || "")
      .split(/\r?\n/)
      .filter((l) => l.includes("bistroc: warning:")).length;

    const unit = compileBistroProject(src);
    const warnings = unit.diagnostics.filter((d) => d.severity === "warning");
    assert.equal(warnings.length, 11);
    assert.equal(warnings.length, pyWarnings);
  });

  it("rejects schemas exceeding the 254-byte / 2032-bit packet cap", () => {
    const unit = compileBistroProject(`
      syntax = "bistro1";
      package test.cap;
      struct TooBig {
        bytes a[254];
        bool extra;
      }
    `);
    assert.ok(unit.diagnostics.some((d) => d.code === "sem.packet-limit"));
  });

  it("matches bistroc.py SchemaHash, maxBits, and maskBits on parenthesized element modifiers", () => {
    const src = `
      syntax = "bistro1";
      package elem.parity;

      union NonZeroUnion {
        Ping;
        uint16 code;
      }

      union ArrayVariantUnion {
        Idle;
        (optional ubits7) opt_elems[..4];
        optional (optional uint16) opt_arr_opt_elems[..4];
        (optional NonZeroUnion) fixed_opt_u[2];
      }

      struct FlatEquivA {
        optional sparse clamped ubits7 items[..8];
      }

      struct FlatEquivB {
        optional (sparse clamped ubits7) items[..8];
      }

      message ElemOptPacket {
        (optional ubits7) b_opt[..8];
        (optional sparse ubits7) b_opt_sparse[..8];
        optional (optional ubits7) opt_b_opt[..8];
        optional truncated (optional sparse clamped ubits7) full_combo[..4];
        (optional NonZeroUnion) fixed_opt_union[3];
        optional (optional double) opt_fixed_f64[2];
        (optional int<10, 20>) fixed_nonzero_int[2];
        ArrayVariantUnion avu;
      }
    `;
    const tmpFile = path.join("/tmp", `bistro_elem_opt_parity_${process.pid}.bistro`);
    fs.writeFileSync(tmpFile, src, "utf8");
    let py: ReturnType<typeof runBistrocInfo>;
    try {
      py = runBistrocInfo(tmpFile);
    } finally {
      fs.unlinkSync(tmpFile);
    }

    const ts = compileBistroProject(src, { file: tmpFile });
    assert.deepEqual(ts.diagnostics.filter((d) => d.severity === "error"), []);
    assert.equal(hex32(ts.schemaHash), py.schemaHash);

    for (const [fqn, pyType] of py.types) {
      const tsType = ts.types.get(fqn);
      assert.ok(tsType, `Missing ${fqn}`);
      assert.equal(hex32(tsType.schemaHash), pyType.hash, `SchemaHash mismatch for ${fqn}`);
      assert.equal(tsType.maxBits, pyType.maxBits, `maxBits mismatch for ${fqn}`);
      assert.equal(tsType.maxBytes, pyType.maxBytes, `maxBytes mismatch for ${fqn}`);
      if (tsType.kind === "message") {
        assert.equal(tsType.maskBits, pyType.maskBits, `maskBits mismatch for ${fqn}`);
      }
    }
  });

  it("matches bistroc.py SchemaHash, maxBits, and maskBits on bit/byte wire constants and 0b literals", () => {
    const src = `
      syntax = "bistro1";
      package interop.parity;

      const BIT_HI = 0b1;
      const SYNC_A = 0xAA;
      const SYNC_B = 0b0101_0101;

      struct ZeroableConsts {
        bit 0, 0;
        byte 0x00, 0b0000_0000;
        uint16 val;
      }

      struct NonZeroHeader {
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

      message InteropFrame {
        ZeroableConsts zc;
        NonZeroHeader hdr;
        ubits3 tag;
        bit 1, 0, 1, 1, 0;
        byte SYNC_A, SYNC_B, 0x12, 0x34, 0x56, 0x78;
        align 8;
        optional DeviceCommand sub;
        uint32 tail;
      }
    `;
    const tmpFile = path.join("/tmp", `bistro_const_dir_parity_${process.pid}.bistro`);
    fs.writeFileSync(tmpFile, src, "utf8");
    let py: ReturnType<typeof runBistrocInfo>;
    try {
      py = runBistrocInfo(tmpFile);
    } finally {
      fs.unlinkSync(tmpFile);
    }

    const ts = compileBistroProject(src, { file: tmpFile });
    assert.deepEqual(ts.diagnostics.filter((d) => d.severity === "error"), []);
    assert.equal(hex32(ts.schemaHash), py.schemaHash);

    for (const [fqn, pyType] of py.types) {
      const tsType = ts.types.get(fqn);
      assert.ok(tsType, `Missing ${fqn}`);
      assert.equal(hex32(tsType.schemaHash), pyType.hash, `SchemaHash mismatch for ${fqn}`);
      assert.equal(tsType.maxBits, pyType.maxBits, `maxBits mismatch for ${fqn}`);
      assert.equal(tsType.maxBytes, pyType.maxBytes, `maxBytes mismatch for ${fqn}`);
      if (tsType.kind === "message") {
        assert.equal(tsType.maskBits, pyType.maskBits, `maskBits mismatch for ${fqn}`);
      }
    }
  });
});
