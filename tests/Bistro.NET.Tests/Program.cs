using System;
using System.Runtime.CompilerServices;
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

        // Range checks on ubits / sbits / QNorm / Fixed
        {
            var w = new BitWriter(buf);
            Check(w.WriteUBits(64, 6) == BistroError.OutOfRange, "ubits6 overflow");
            Check(w.WriteSBits(2, 2) == BistroError.OutOfRange, "sbits2 > max");
            Check(w.WriteSBits(-3, 2) == BistroError.OutOfRange, "sbits2 < min");
            Check(w.WriteQNorm(-0.1f, 4, 0.0, 1.0, 0.0f, 1.0f, 15u, false, false) == BistroError.OutOfRange, "qnorm < 0");
            Check(w.WriteQNorm(1.1f, 4, 0.0, 1.0, 0.0f, 1.0f, 15u, false, false) == BistroError.OutOfRange, "qnorm > 1");
            Check(w.WriteQNorm(float.NaN, 4, 0.0, 1.0, 0.0f, 1.0f, 15u, false, false) == BistroError.OutOfRange, "qnorm NaN");
            Check(w.WriteQNorm(-1.1f, 5, -1.0, 2.0, -1.0f, 1.0f, 15u, true, false) == BistroError.OutOfRange, "sym qnorm < -1");
            Check(w.WriteQNorm(1.1f, 5, -1.0, 2.0, -1.0f, 1.0f, 15u, true, false) == BistroError.OutOfRange, "sym qnorm > 1");
            Check(w.WriteQNorm(float.NaN, 5, -1.0, 2.0, -1.0f, 1.0f, 15u, true, false) == BistroError.OutOfRange, "sym qnorm NaN");
            Check(w.WriteFixed(float.NaN, 6, 0.0, 0.5, 0.0f, 10.0f, 20u, false) == BistroError.OutOfRange, "fixed NaN");
            Check(w.WriteFixed(10.5f, 6, 0.0, 0.5, 0.0f, 10.0f, 20u, false) == BistroError.OutOfRange, "fixed > max");
            Check(w.WriteUBits(0, 0) == BistroError.OutOfRange && w.WriteUBits(0, 65) == BistroError.OutOfRange, "write ubits width bounds");
            Check(w.WriteSBits(0, 0) == BistroError.OutOfRange && w.WriteSBits(0, 1) == BistroError.OutOfRange && w.WriteSBits(0, 65) == BistroError.OutOfRange, "write sbits width bounds");
        }

        // Invalid bit widths on BitReader
        {
            ReadOnlySpan<byte> sample = stackalloc byte[] { 0xFF, 0xFF };
            var r = new BitReader(sample);
            Check(r.ReadUBits(0, out _) == BistroError.OutOfRange && r.ReadUBits(65, out _) == BistroError.OutOfRange, "read ubits width bounds");
            Check(r.ReadSBits(0, out _) == BistroError.OutOfRange && r.ReadSBits(1, out _) == BistroError.OutOfRange && r.ReadSBits(65, out _) == BistroError.OutOfRange, "read sbits width bounds");
        }

        // Forbidden sym qnorm -2^(W-1) on decode
        {
            ReadOnlySpan<byte> bad = stackalloc byte[] { 0x10 }; // -16 in sym qnorm5
            var r = new BitReader(bad);
            Check(r.ReadQNorm(5, -1.0, 2.0, -1.0f, 1.0f, 15u, true, out _) == BistroError.OutOfRange, "sym qnorm forbidden");
        }

        // Overlong Bounded LEB128 varint rejected
        {
            ReadOnlySpan<byte> overlong = stackalloc byte[] { 0x80, 0x00 };
            var r = new BitReader(overlong);
            Check(r.ReadVarUInt(4, out _) == BistroError.InvalidVarint, "overlong LEB128 rejected");

            ReadOnlySpan<byte> overlong3 = stackalloc byte[] { 0x80, 0x80, 0x00 };
            var r2 = new BitReader(overlong3);
            Check(r2.ReadVarUInt(2, out _) == BistroError.InvalidVarint, "overlong 3-chunk LEB128 rejected");
        }

        // Reserved & Align bits
        {
            var w = new BitWriter(buf);
            Check(w.WriteUBits(5, 3) == BistroError.Ok && w.WriteReserved(2) == BistroError.Ok && w.WriteAlign(8) == BistroError.Ok, "res+align write");
            int wn = 0;
            Check(w.BitPosition == 8 && w.WriteUBits(0xAB, 8) == BistroError.Ok && w.Finish(out wn) == BistroError.Ok && wn == 2, "res+align finish");
            Check(buf[0] == 0x05 && buf[1] == 0xAB, "res+align bytes");

            var r = new BitReader(buf[..wn]);
            Check(r.ReadUBits(3, out ulong h) == BistroError.Ok && h == 5 && r.ReadReserved(2) == BistroError.Ok && r.ReadAlign(8) == BistroError.Ok, "res+align read");
            Check(r.BitPosition == 8 && r.ReadUBits(8, out ulong ab) == BistroError.Ok && ab == 0xAB && r.Finish(out _) == BistroError.Ok, "res+align read finish");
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

    private static void TestBootloaderAndDeviceStatus()
    {
        Span<byte> wire = stackalloc byte[DeviceStatus.MaxBytes];

        Check(Bist.Commands.BistroSchema.MaxValues == 16 && Bist.Common.BistroSchema.MacLen == 4, "const generation");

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
        Check(decFull == full, "boot full == equality");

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
        Check(decSparse == sparse, "boot sparse == equality");

        // Invalid enum on encode and decode
        var badEnum = new BootloaderCommand { Cmd = (Command)7 };
        Check(badEnum.Encode(wire, out _) == BistroError.OutOfRange, "invalid enum encode");
        ReadOnlySpan<byte> badEnumWire = stackalloc byte[] { 0x00, 0x07, 0x00 };
        Check(BootloaderCommand.Decode(badEnumWire, out _, out _) == BistroError.InvalidEnum, "invalid enum decode");

        // DeviceStatus with 16 values, foreach enumeration, and 1-byte -0.0f / near-zero suppression
        var ds = new DeviceStatus
        {
            EventCounter = 12,
            Accel = null,
            Battery = 1.0f,
            LoadPct = 30,
            StatusFlags = 1,
            LastEventDelta = 255,
        };
        for (byte i = 0; i < 16; i++)
            Check(ds.Values.TryAdd(i), "ds add value");

        int sum = 0;
        foreach (byte v in ds.Values)
            sum += v;
        Check(sum == 120, "foreach on BistroRepeated");

        Check(ds.Encode(wire, out written) == BistroError.Ok, "ds encode");
        Check(DeviceStatus.Decode(wire[..written], out var dsDec, out read) == BistroError.Ok && read == written, "ds decode");
        Check(dsDec == ds, "ds == equality");

        // Dirty buffer after Clear() + TryAdd() must compare equal to fresh buffer
        DeviceStatus dirtyA = ds;
        dirtyA.Values.Clear();
        dirtyA.Values.TryAdd(7);
        var cleanB = ds;
        cleanB.Values = default;
        cleanB.Values.TryAdd(7);
        Check(dirtyA == cleanB && dirtyA.Equals(cleanB), "dirty BistroRepeated value equality");

        var negZero = new DeviceStatus { Battery = -0.0f };
        Check(negZero.Encode(wire, out written) == BistroError.Ok && written == 1, "ds negZero 1B encode");
        Check(DeviceStatus.Decode(wire[..written], out var nzDec, out read) == BistroError.Ok && read == 1, "ds negZero decode");
        Check(BitConverter.SingleToUInt32Bits(nzDec.Battery) == 0u, "ds negZero -> +0.0f");

        // Near-zero unorm4 (0.01f -> q == 0) suppressed to 1B; out-of-range 1.5f rejected with OutOfRange
        var nearZero = new DeviceStatus { Battery = 0.01f };
        Check(nearZero.Encode(wire, out written) == BistroError.Ok && written == 1, "ds nearZero suppressed to 1B");
        var outRange = new DeviceStatus { Battery = 1.5f };
        Check(outRange.Encode(wire, out _) == BistroError.OutOfRange, "ds outRange rejected");

        // Safe bounds check on Count property in BistroRepeated / BistroBytes
        bool threw = false;
        try
        {
            ds.Values.Count = 999;
        }
        catch (ArgumentOutOfRangeException)
        {
            threw = true;
        }
        Check(threw, "Count out-of-range throws ArgumentOutOfRangeException");
        Check(BootloaderCommand.SchemaHash != 0 && BootloaderCommand.SchemaHash != DeviceStatus.SchemaHash, "per-type SchemaHash");
    }

    private static void TestUnionsEmptyAndKitchenSink()
    {
        Span<byte> wire = stackalloc byte[KitchenSink.MaxBytes];

        // Overlapped C# union storage verification + active-variant equality + safe Kind mutation
        Check(Unsafe.SizeOf<Packet>() < Unsafe.SizeOf<DeviceStatus>() + Unsafe.SizeOf<BootloaderCommand>() + 4,
              "Packet union uses overlapped storage");
        var bigDs = new DeviceStatus { EventCounter = 99, LoadPct = 45 };
        for (byte i = 0; i < 16; i++)
            bigDs.Values.TryAdd(i);
        Packet dirtyUnion = Packet.FromStatus(bigDs);
        dirtyUnion.Kind = Packet.Tag.Ping;
        Check(dirtyUnion == Packet.FromPing() && dirtyUnion.Equals(Packet.FromPing()),
              "union equality ignores inactive variant bytes");

        // Mutating Kind directly to another payload variant clears overlapped storage (never throws on stale Count)
        Packet mutatedUnion = Packet.FromStatus(bigDs);
        mutatedUnion.Kind = Packet.Tag.Boot;
        Check(mutatedUnion == Packet.FromBoot(default) && mutatedUnion.Encode(wire, out int mutBytes) == BistroError.Ok && mutBytes > 0,
              "mutating Kind clears overlapped storage safely");

        // UnmaskedMessage (M == 0) & NonZeroMessage (M == 1, 0-bit mask -> 3 bits = 1B when tag_id == 0)
        var um = default(UnmaskedMessage);
        Check(um.Encode(wire, out int n) == BistroError.Ok && n == 1, "UnmaskedMessage 4b -> 1B");
        Check(UnmaskedMessage.Decode(wire[..n], out var umDec, out int r) == BistroError.Ok && r == 1 && umDec == um, "UnmaskedMessage decode");

        var nzm = new NonZeroMessage { RequiredPkt = Packet.FromPing(), TagId = 0 };
        Check(nzm.Encode(wire, out n) == BistroError.Ok && n == 1, "NonZeroMessage M==1 3b -> 1B");
        Check(NonZeroMessage.Decode(wire[..n], out var nzmDec, out r) == BistroError.Ok && r == 1 && nzmDec == nzm, "NonZeroMessage decode");

        // EmptyStruct / EmptyMessage / SingleVariant
        var es = default(EmptyStruct);
        Check(es.Encode(wire, out n) == BistroError.Ok && n == 0, "EmptyStruct encode");
        Check(EmptyStruct.Decode(ReadOnlySpan<byte>.Empty, out _, out r) == BistroError.Ok && r == 0, "EmptyStruct decode");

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
        Check(pktDec == pkt && pktDec.Kind == Packet.Tag.Boot && pktDec.Boot.Param == 42, "Packet fields");

        ReadOnlySpan<byte> badTag = stackalloc byte[] { 0x03 };
        Check(Packet.Decode(badTag, out _, out _) == BistroError.InvalidTag, "Packet invalid tag");

        // KitchenSink including fixed bytes[4] Mac, optional empty array Some([]), DuplicateTypes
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
            U24 = 5.0f,
            S24 = -2.5f,
            OptArr = default(BistroRepeated<byte, KitchenSink.OptArrBuf>), // Some([])
            OptPkt = Packet.FromPing(),
            I8 = -128,
            U1 = 1,
            U64Fixed = 0xFEEDFACECAFEBEEFUL,
            S64Fixed = long.MinValue,
            Dup = DuplicateTypes.FromChannel(12),
        };
        Check(ks.Raw.TrySet(new byte[] { 0xDE, 0xAD, 0xBE, 0xEF }), "ks raw");
        (stackalloc byte[] { 0x11, 0x22, 0x33, 0x44 }).CopyTo(ks.Mac.AsSpan());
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
        Check(ksDec.Mac.AsReadOnlySpan().SequenceEqual(stackalloc byte[] { 0x11, 0x22, 0x33, 0x44 }), "ks fixed bytes[4] match");
        Check(ksDec.OptArr.HasValue && ksDec.OptArr.Value.Count == 0, "ks Some([]) preserved");
        Check(ksDec.OptPkt.HasValue && ksDec.OptPkt.Value.Kind == Packet.Tag.Ping, "ks OptPkt");
        Check(ksDec.I8 == -128 && ksDec.U1 == 1 && ksDec.U64Fixed == ks.U64Fixed && ksDec.S64Fixed == ks.S64Fixed, "ks fixed");
        Check(ksDec.SingleBounded.Count == 1 && ksDec.SingleBounded[0] == 9, "ks single_bounded");
        Check(ksDec.Dup.HasValue && ksDec.Dup.Value.Kind == DuplicateTypes.Tag.Channel && ksDec.Dup.Value.Channel == 12, "ks dup");

        // Verify zero heap allocations during hot encode + decode + Equals + GetHashCode loop
        _ = ks.Encode(wire, out n);
        _ = KitchenSink.Decode(wire[..n], out ksDec, out r);
        _ = ksDec.Equals(ks);
        _ = ksDec.GetHashCode();
        long before = GC.GetAllocatedBytesForCurrentThread();
        for (int i = 0; i < 100; i++)
        {
            _ = ks.Encode(wire, out n);
            _ = KitchenSink.Decode(wire[..n], out ksDec, out r);
            _ = ksDec == ks;
            _ = ksDec.GetHashCode();
        }
        long after = GC.GetAllocatedBytesForCurrentThread();
        Check(after == before, $"zero allocations expected, got {after - before} bytes");

        // NaN reflexivity on IEquatable<T>.Equals and == across Half, float, double
        var ksNanA = ks;
        ksNanA.F16 = Half.NaN;
        ksNanA.F32 = float.NaN;
        ksNanA.F64 = double.NaN;
        var ksNanB = ksNanA;
        Check(ksNanA.Equals(ksNanB) && ksNanA == ksNanB && ksNanA.GetHashCode() == ksNanB.GetHashCode(),
              "NaN reflexivity in IEquatable<T>.Equals and GetHashCode");

        // Non-degenerate GetHashCode distribution
        var c1 = new BootloaderCommand { RequestId = 1, Cmd = Command.Run, Param = 10 };
        var c2 = new BootloaderCommand { RequestId = 2, Cmd = Command.Halt, Param = 20 };
        Check(c1.GetHashCode() != c2.GetHashCode(), "distinct BootloaderCommand hashes");
        Check(Packet.FromBoot(c1).GetHashCode() != Packet.FromBoot(c2).GetHashCode(), "distinct Packet union hashes");

        // BistroRepeated indexer bounds-checks against Count (not Capacity)
        var emptyRep = default(BistroRepeated<byte, DeviceStatus.ValuesBuf>);
        bool idxThrew = false;
        try
        {
            _ = emptyRep[0];
        }
        catch (IndexOutOfRangeException)
        {
            idxThrew = true;
        }
        Check(idxThrew, "BistroRepeated[0] on empty container throws IndexOutOfRangeException");
    }

    private static void TestV1Features()
    {
        Span<byte> wire = stackalloc byte[TextAndClamped.MaxBytes + 16];

        // RangeFixedStruct
        var rf = new RangeFixedStruct
        {
            OffsetU = 17,
            OffsetS = -3,
            NegOnly = -42,
            TempC = 23.5f,
            Level = 15.5f,
            Ratio = 0.5f,
            Sym = -0.0f,
        };
        Check(rf.Encode(wire, out int wn) == BistroError.Ok, "RangeFixed encode");
        Check(RangeFixedStruct.Decode(wire[..wn], out var rfDec, out int rn) == BistroError.Ok && rn == wn, "RangeFixed decode");
        Check(rfDec.OffsetU == 17 && rfDec.OffsetS == -3 && rfDec.NegOnly == -42 && rfDec.TempC == 23.5f &&
              rfDec.Level == 15.5f && BitConverter.SingleToUInt32Bits(rfDec.Sym) == 0u, "RangeFixed fields");

        // TextAndClamped
        var tc = new TextAndClamped
        {
            SensorFlags = SensorFlags.Active | SensorFlags.Error,
            CU4 = 99,
            CS4 = -99,
            CRange = 3,
            CQnorm = 2.0f,
            CFixed = 15.0f,
            SparseU32 = 0x123456u,
            SparseStruct = new AccelVec { X = -0.5f, Y = 0.0f, Z = 0.5f },
        };
        "ABCD"u8.CopyTo(tc.TagFixed.AsSpan());
        Check(tc.Label.TrySet("café"), "tc Label");
        Check(tc.TruncStr.TrySetTruncated("abcd€"), "tc TruncStr");
        "NOD1"u8.CopyTo(tc.CodeFixed.AsSpan());
        Check(tc.ShortAsc.TrySet("ok!"), "tc ShortAsc");
        // Failed TrySet (overflow or lone surrogate) and TrySetTruncated (lone surrogate) must NOT corrupt existing contents
        Check(!tc.ShortAsc.TrySet("this-string-is-way-too-long-for-short-asc") && tc.ShortAsc.ToString() == "ok!",
              "failed TrySet overflow preserves existing BistroString");
        Check(!tc.ShortAsc.TrySet("a\uD800") && tc.ShortAsc.ToString() == "ok!",
              "failed TrySet lone surrogate preserves existing BistroString");
        Check(!tc.TruncStr.TrySetTruncated("abcd\uD800") && tc.TruncStr.ToString() == "abcd",
              "failed TrySetTruncated lone surrogate preserves existing BistroString");
        Check(tc.SafeAsc.TrySet("café\n"), "tc SafeAsc");
        Check(tc.SafeTruncAsc.TrySet("a\nb\tc"), "tc SafeTruncAsc set");
        Check(tc.TruncArr.TryAdd(1) && tc.TruncArr.TryAdd(2) && tc.TruncArr.TryAdd(3), "tc TruncArr");
        Check(tc.TruncBytes.TrySet(new byte[] { 0xAA, 0xBB, 0xCC }), "tc TruncBytes");
        Check(tc.SparseArr.TryAdd(1) && tc.SparseArr.TryAdd(2), "tc SparseArr");

        Check(tc.Encode(wire, out wn) == BistroError.Ok, "tc encode");
        Check(TextAndClamped.Decode(wire[..wn], out var tcDec, out rn) == BistroError.Ok && rn == wn, "tc decode");
        Check(tcDec.SensorFlags == (SensorFlags.Active | SensorFlags.Error), "tc flags");
        Check(tcDec.Label.ToString() == "café" && tcDec.TruncStr.ToString() == "abcd", "tc utf8 strings");
        Check(tcDec.SafeAsc.ToString() == "caf??" && tcDec.SafeTruncAsc.ToString() == "a?b?c", "tc ascii clamped/truncated");
        Check(tcDec.CU4 == 15 && tcDec.CS4 == -8 && tcDec.CRange == 10 && tcDec.CQnorm == 1.0f && tcDec.CFixed == 10.0f, "tc clamped nums");
        Check(tcDec.SparseU32 == 0x123456u && tcDec.SparseArr.Count == 2 && tcDec.SparseStruct.X < 0.0f && tcDec.SparseStruct.Z > 0.0f, "tc sparse");

        // AlignMessage bit_pos-aware mode selection
        var am0 = new AlignMessage { B = true, A = 0, AlignedVal = 0x1234, Tail = 17 };
        Check(am0.Encode(wire, out wn) == BistroError.Ok && wn == 5 && (wire[0] & 1) == 0, "AlignMessage Mode 0 tiebreak");
        Check(AlignMessage.Decode(wire[..wn], out var amDec, out rn) == BistroError.Ok && rn == 5 && amDec == am0, "AlignMessage Mode 0 decode");

        var am1 = new AlignMessage { B = true };
        Check(am1.Encode(wire, out wn) == BistroError.Ok && wn == 3 && (wire[0] & 1) == 1, "AlignMessage Mode 1 smaller");
        Check(AlignMessage.Decode(wire[..wn], out amDec, out rn) == BistroError.Ok && rn == 3 && amDec == am1, "AlignMessage Mode 1 decode");

        // Element-level sparse arrays + optional sparse
        var ss = new SparseStruct();
        ss.RssiHist.TrySet(new byte[] { 0, 0, 0, 0, 0, 5, 8, 11 });
        Check(ss.Encode(wire, out wn) == BistroError.Ok && wn == 5, "SparseStruct 34b -> 5B");
        Check(SparseStruct.Decode(wire[..wn], out var ssDec, out rn) == BistroError.Ok && rn == 5 && ssDec == ss, "SparseStruct decode");

        var sm = new SparseShowcase { ScalarSparse = 300 };
        sm.RssiHist.TrySet(new byte[] { 0, 0, 0, 0, 0, 5, 8, 11 });
        sm.FixedSparse[1] = 5;
        var optS = default(BistroRepeated<byte, SparseShowcase.OptSparseBuf>);
        optS.TrySet(new byte[] { 0, 7 });
        sm.OptSparse = optS;
        sm.SparseBytesArr.TrySet(new byte[] { 0, 0x42, 0 });
        Check(sm.Encode(wire, out wn) == BistroError.Ok, "SparseShowcase encode");
        Check(SparseShowcase.Decode(wire[..wn], out var smDec, out rn) == BistroError.Ok && rn == wn && smDec == sm, "SparseShowcase decode");
    }

    public static int Main()
    {
        TestBitStream();
        TestBootloaderAndDeviceStatus();
        TestUnionsEmptyAndKitchenSink();
        TestV1Features();
        if (_failures != 0)
        {
            Console.Error.WriteLine($"Bistro.NET.Tests: {_failures} failure(s)");
            return 1;
        }
        Console.WriteLine("Bistro.NET.Tests: ALL PASSED (0 heap bytes allocated in hot path)");
        return 0;
    }
}
