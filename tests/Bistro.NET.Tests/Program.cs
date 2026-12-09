using System;
using Bist.Commands;
using Bist.Common;
using Bistro;

internal static class Program
{
    private static int _failures;

    private static void Check(bool condition, string message)
    {
        if (!condition)
        {
            Console.Error.WriteLine($"FAIL: {message}");
            _failures++;
        }
    }

    private static void TestBitStream()
    {
        Span<byte> buf = stackalloc byte[32];

        // LSB packing
        {
            var w = new BitWriter(buf);
            Check(w.WriteBits(0b101, 3) == BistroError.Ok, "write 3b");
            Check(w.WriteBits(0b11001, 5) == BistroError.Ok, "write 5b");
            Check(w.WriteBits(0b1011, 4) == BistroError.Ok, "write 4b");
            Check(w.Finish(out int n) == BistroError.Ok && n == 2, "finish 2B");
            Check(buf[0] == 0xCD && buf[1] == 0x0B, "LSB bytes match");

            var r = new BitReader(buf[..n]);
            Check(r.ReadBits(3, out ulong a) == BistroError.Ok && a == 0b101, "read 3b");
            Check(r.ReadBits(5, out ulong b) == BistroError.Ok && b == 0b11001, "read 5b");
            Check(r.ReadBits(4, out ulong c) == BistroError.Ok && c == 0b1011, "read 4b");
            Check(r.Finish(out int read) == BistroError.Ok && read == 2, "finish read 2B");
        }

        // Unaligned 64-bit
        {
            const ulong pattern = 0xFEDCBA9876543210UL;
            var w = new BitWriter(buf);
            Check(w.WriteBits(0b101, 3) == BistroError.Ok, "64b prefix");
            Check(w.WriteBits(pattern, 64) == BistroError.Ok, "64b write");
            Check(w.WriteBits(0x1FFFFFFFFFFFFFFUL, 57) == BistroError.Ok, "57b write");
            Check(w.Finish(out int n) == BistroError.Ok && n == 16, "64b finish");

            var r = new BitReader(buf[..n]);
            Check(r.ReadBits(3, out ulong p0) == BistroError.Ok && p0 == 0b101, "64b r0");
            Check(r.ReadBits(64, out ulong p1) == BistroError.Ok && p1 == pattern, "64b r1");
            Check(r.ReadBits(57, out ulong p2) == BistroError.Ok && p2 == 0x1FFFFFFFFFFFFFFUL, "64b r2");
            Check(r.Finish(out int read) == BistroError.Ok && read == 16, "64b rfin");
        }

        // Range checks on ubits / sbits / unorm / snorm
        {
            var w = new BitWriter(buf);
            Check(w.WriteUBits(64, 6) == BistroError.OutOfRange, "ubits6 overflow");
            Check(w.WriteSBits(2, 2) == BistroError.OutOfRange, "sbits2 > max");
            Check(w.WriteSBits(-3, 2) == BistroError.OutOfRange, "sbits2 < min");
            Check(w.WriteUNorm(-0.1f, 4) == BistroError.OutOfRange, "unorm < 0");
            Check(w.WriteUNorm(1.1f, 4) == BistroError.OutOfRange, "unorm > 1");
            Check(w.WriteUNorm(float.NaN, 4) == BistroError.OutOfRange, "unorm NaN");
            Check(w.WriteSNorm(-1.1f, 5) == BistroError.OutOfRange, "snorm < -1");
            Check(w.WriteSNorm(1.1f, 5) == BistroError.OutOfRange, "snorm > 1");
            Check(w.WriteSNorm(float.NaN, 5) == BistroError.OutOfRange, "snorm NaN");
        }

        // Forbidden snorm -2^(W-1) on decode
        {
            ReadOnlySpan<byte> bad = stackalloc byte[] { 0x10 }; // -16 in snorm5
            var r = new BitReader(bad);
            Check(r.ReadSNorm(5, out _) == BistroError.OutOfRange, "snorm forbidden");
        }

        // Non-canonical varint
        {
            var w = new BitWriter(buf);
            Check(w.WriteBits(1, 1) == BistroError.Ok && w.WriteBits(0, 16) == BistroError.Ok, "non-canon write");
            Check(w.Finish(out int n) == BistroError.Ok, "non-canon finish");
            var r = new BitReader(buf[..n]);
            Check(r.ReadVarUInt(2, out _) == BistroError.InvalidVarint, "non-canon varint rejected");
        }

        // Non-zero end padding & trailing bytes & EOF & BufferTooSmall
        {
            ReadOnlySpan<byte> badPad = stackalloc byte[] { 0x85 };
            var r = new BitReader(badPad);
            Check(r.ReadBits(3, out ulong v) == BistroError.Ok && v == 5, "badPad read");
            Check(r.Finish(out _) == BistroError.InvalidPadding, "badPad rejected");

            ReadOnlySpan<byte> withTrail = stackalloc byte[] { 0x05, 0xFF, 0xAA };
            var r2 = new BitReader(withTrail);
            Check(r2.ReadBits(3, out ulong v2) == BistroError.Ok && v2 == 5, "trail read");
            Check(r2.Finish(out int read2) == BistroError.Ok && read2 == 1, "trail finish");

            var r3 = new BitReader(badPad);
            Check(r3.ReadBits(9, out _) == BistroError.UnexpectedEof, "eof check");

            Span<byte> small = stackalloc byte[1];
            var wSmall = new BitWriter(small);
            Check(wSmall.WriteBits(0x1FF, 9) == BistroError.BufferTooSmall, "small buf write");
            Check(wSmall.Finish(out _) == BistroError.BufferTooSmall, "small buf finish");
        }
    }

    private static void TestBootloaderAndWeapon()
    {
        Span<byte> wire = stackalloc byte[WeaponStatus.MaxBytes];

        // BootloaderCommand full golden bytes
        var full = new BootloaderCommand
        {
            RequestId = 5,
            Failed = true,
            Cmd = Command.Write,
            Param = 0xA5,
        };
        Check(full.Encode(wire, out int written) == BistroError.Ok && written == 3, "boot full encode");
        Check(wire[0] == 0x8A && wire[1] == 0x2E && wire[2] == 0x05, "boot full golden bytes");
        Check(BootloaderCommand.Decode(wire[..written], out var decFull, out int read) == BistroError.Ok && read == 3, "boot full decode");
        Check(decFull.RequestId == 5 && decFull.Failed && decFull.Cmd == Command.Write && decFull.Param == 0xA5, "boot full fields");

        // Sparse Mode 1
        var sparse = new BootloaderCommand
        {
            RequestId = 5,
            Failed = false,
            Cmd = Command.Version,
            Param = 0,
        };
        Check(BistroCodec.Encode(sparse, wire, out written) == BistroError.Ok && written == 2, "boot sparse encode");
        Check(BistroCodec.Decode(wire[..written], out BootloaderCommand decSparse, out read) == BistroError.Ok && read == 2, "boot sparse decode");
        Check(decSparse.RequestId == 5 && !decSparse.Failed && decSparse.Cmd == Command.Version && decSparse.Param == 0, "boot sparse fields");

        // Invalid enum on encode and decode
        var badEnum = new BootloaderCommand { Cmd = (Command)7 };
        Check(badEnum.Encode(wire, out _) == BistroError.OutOfRange, "invalid enum encode");
        ReadOnlySpan<byte> badEnumWire = stackalloc byte[] { 0x00, 0x07, 0x00 };
        Check(BootloaderCommand.Decode(badEnumWire, out _, out _) == BistroError.InvalidEnum, "invalid enum decode");

        // WeaponStatus with Option A (16 values) and -0.0f suppression
        var ws = new WeaponStatus
        {
            ShotCounter = 12,
            Accel = null,
            Battery = 1.0f,
            Charging = true,
            Ammo = 30,
            Flags = 0,
            LastShotDelta = 255,
        };
        for (byte i = 0; i < 16; i++)
            Check(ws.Values.TryAdd(i), "ws add value");

        Check(ws.Encode(wire, out written) == BistroError.Ok, "ws encode");
        Check(WeaponStatus.Decode(wire[..written], out var wsDec, out read) == BistroError.Ok && read == written, "ws decode");
        Check(wsDec.ShotCounter == 12 && !wsDec.Accel.HasValue && wsDec.Battery == 1.0f && wsDec.Charging &&
              wsDec.Ammo == 30 && wsDec.Flags == 0 && wsDec.LastShotDelta == 255 && wsDec.Values.Count == 16, "ws fields");

        var negZero = new WeaponStatus { Battery = -0.0f };
        Check(negZero.Encode(wire, out written) == BistroError.Ok && written == 2, "ws negZero encode");
        Check(WeaponStatus.Decode(wire[..written], out var nzDec, out read) == BistroError.Ok && read == 2, "ws negZero decode");
        Check(BitConverter.SingleToUInt32Bits(nzDec.Battery) == 0u, "ws negZero -> +0.0f");

        // Near-zero unorm4 (0.01f -> q == 0) suppressed to 2B; out-of-range 1.5f rejected with OutOfRange
        var nearZero = new WeaponStatus { Battery = 0.01f };
        Check(nearZero.Encode(wire, out written) == BistroError.Ok && written == 2, "ws nearZero suppressed");
        var outRange = new WeaponStatus { Battery = 1.5f };
        Check(outRange.Encode(wire, out _) == BistroError.OutOfRange, "ws outRange rejected");

        // Safe bounds check on Count property in BistroRepeated / BistroBytes
        bool threw = false;
        try
        {
            ws.Values.Count = 999;
        }
        catch (ArgumentOutOfRangeException)
        {
            threw = true;
        }
        Check(threw, "Count out-of-range throws ArgumentOutOfRangeException");
        Check(BootloaderCommand.SchemaHash != 0 && BootloaderCommand.SchemaHash != WeaponStatus.SchemaHash, "per-type SchemaHash");
    }

    private static void TestUnionsEmptyAndKitchenSink()
    {
        Span<byte> wire = stackalloc byte[KitchenSink.MaxBytes];

        // EmptyStruct / EmptyMessage / SingleVariant
        var es = default(EmptyStruct);
        Check(es.Encode(wire, out int n) == BistroError.Ok && n == 0, "EmptyStruct encode");
        Check(EmptyStruct.Decode(ReadOnlySpan<byte>.Empty, out _, out int r) == BistroError.Ok && r == 0, "EmptyStruct decode");

        var em = default(EmptyMessage);
        Check(em.Encode(wire, out n) == BistroError.Ok && n == 0, "EmptyMessage encode");
        Check(EmptyMessage.Decode(ReadOnlySpan<byte>.Empty, out _, out r) == BistroError.Ok && r == 0, "EmptyMessage decode");

        var sv = SingleVariant.FromOnly();
        Check(sv.Encode(wire, out n) == BistroError.Ok && n == 0, "SingleVariant encode");
        Check(SingleVariant.Decode(ReadOnlySpan<byte>.Empty, out var svDec, out r) == BistroError.Ok && r == 0 && svDec.Kind == SingleVariant.Tag.Only, "SingleVariant decode");

        // Packet union + invalid tag
        var pkt = Packet.FromBoot(new BootloaderCommand { RequestId = 7, Cmd = Command.Run, Param = 42 });
        Check(pkt.Encode(wire, out n) == BistroError.Ok, "Packet encode");
        Check(Packet.Decode(wire[..n], out var pktDec, out r) == BistroError.Ok && r == n, "Packet decode");
        Check(pktDec.Kind == Packet.Tag.Boot && pktDec.Boot.Param == 42, "Packet fields");

        ReadOnlySpan<byte> badTag = stackalloc byte[] { 0x03 };
        Check(Packet.Decode(badTag, out _, out _) == BistroError.InvalidTag, "Packet invalid tag");

        // KitchenSink including optional empty array Some([]), DuplicateTypes
        var ks = new KitchenSink
        {
            S16 = -300,
            S32 = -100000,
            U32 = 0x123456u,
            U64 = 0x0102030405060708UL,
            S64 = -9876543210123L,
            F16 = (Half)(-3.5f),
            F32 = 1.25f,
            F64 = -42.5,
            U5 = 1.0f,
            S5 = -1.0f,
            U24 = 0.5f,
            S24 = -0.5f,
            OptArr = default(BistroRepeated<byte, KitchenSink.OptArrBuf>), // Some([])
            OptPkt = Packet.FromPing(),
            I8 = -128,
            U1 = 1,
            U64Fixed = 0xFEEDFACECAFEBEEFUL,
            S64Fixed = long.MinValue,
            Dup = DuplicateTypes.FromChannel(12),
        };
        Check(ks.Raw.TrySet(new byte[] { 0xDE, 0xAD, 0xBE, 0xEF }), "ks raw");
        ks.FixedArr[0] = 1;
        ks.FixedArr[1] = 2;
        ks.FixedArr[2] = 3;
        ks.FixedArr[3] = 7;
        Check(ks.SingleBounded.TryAdd(9), "ks single_bounded");

        Check(ks.Encode(wire, out n) == BistroError.Ok, "ks encode");
        Check(KitchenSink.Decode(wire[..n], out var ksDec, out r) == BistroError.Ok && r == n, "ks decode");
        Check(ksDec.S16 == ks.S16 && ksDec.S32 == ks.S32 && ksDec.U32 == ks.U32 && ksDec.U64 == ks.U64 && ksDec.S64 == ks.S64, "ks varints");
        Check(ksDec.F16 == ks.F16 && ksDec.F32 == ks.F32 && ksDec.F64 == ks.F64, "ks floats");
        Check(ksDec.Raw.AsSpan().SequenceEqual(ks.Raw.AsSpan()), "ks raw match");
        Check(ksDec.OptArr.HasValue && ksDec.OptArr.Value.Count == 0, "ks Some([]) preserved");
        Check(ksDec.OptPkt.HasValue && ksDec.OptPkt.Value.Kind == Packet.Tag.Ping, "ks OptPkt");
        Check(ksDec.I8 == -128 && ksDec.U1 == 1 && ksDec.U64Fixed == ks.U64Fixed && ksDec.S64Fixed == ks.S64Fixed, "ks fixed");
        Check(ksDec.SingleBounded.Count == 1 && ksDec.SingleBounded[0] == 9, "ks single_bounded");
        Check(ksDec.Dup.HasValue && ksDec.Dup.Value.Kind == DuplicateTypes.Tag.Channel && ksDec.Dup.Value.Channel == 12, "ks dup");

        // Verify zero heap allocations during hot encode + decode loop
        // Warm up JIT first
        _ = ks.Encode(wire, out n);
        _ = KitchenSink.Decode(wire[..n], out ksDec, out r);
        long before = GC.GetAllocatedBytesForCurrentThread();
        for (int i = 0; i < 100; i++)
        {
            _ = ks.Encode(wire, out n);
            _ = KitchenSink.Decode(wire[..n], out ksDec, out r);
        }
        long after = GC.GetAllocatedBytesForCurrentThread();
        Check(after == before, $"zero allocations expected, got {after - before} bytes");
    }

    public static int Main()
    {
        TestBitStream();
        TestBootloaderAndWeapon();
        TestUnionsEmptyAndKitchenSink();
        if (_failures != 0)
        {
            Console.Error.WriteLine($"Bistro.NET.Tests: {_failures} failure(s)");
            return 1;
        }
        Console.WriteLine("Bistro.NET.Tests: ALL PASSED (0 heap bytes allocated in hot path)");
        return 0;
    }
}
