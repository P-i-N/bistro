using System;

namespace Bistro;

/// Zero-allocation LSB-first bitstream reader over a <see cref="ReadOnlySpan{Byte}"/>.
/// Rejects non-zero end padding bits in <see cref="Finish"/>.
public ref struct BitReader
{
    private readonly ReadOnlySpan<byte> _src;
    private int _bytePos;
    private int _bitPos;

    public BitReader(ReadOnlySpan<byte> src)
    {
        _src = src;
        _bytePos = 0;
        _bitPos = 0;
    }

    /// Reads <paramref name="count"/> bits (0..64), LSB-first.
    public BistroError ReadBits(int count, out ulong value)
    {
        value = 0;
        if ((uint)count > 64u)
            return BistroError.OutOfRange;
        if (count == 0)
            return BistroError.Ok;

        int availBytes = _src.Length - _bytePos;
        if (availBytes < 9 && availBytes * 8 - _bitPos < count)
            return BistroError.UnexpectedEof;

        ulong acc = 0;
        int done = 0;
        while (done < count)
        {
            int remain = count - done;
            int inByte = 8 - _bitPos;
            int take = remain < inByte ? remain : inByte;
            int mask = take == 8 ? 0xFF : ((1 << take) - 1);
            ulong chunk = (ulong)((_src[_bytePos] >> _bitPos) & mask);
            acc |= chunk << done;
            done += take;
            _bitPos += take;
            if (_bitPos == 8)
            {
                _bitPos = 0;
                _bytePos++;
            }
        }
        value = acc;
        return BistroError.Ok;
    }

    public BistroError ReadBool(out bool value)
    {
        var err = ReadBits(1, out ulong raw);
        value = raw != 0;
        return err;
    }

    public BistroError ReadUBits(int width, out ulong value) => ReadBits(width, out value);

    public BistroError ReadSBits(int width, out long value)
    {
        var err = ReadBits(width, out ulong raw);
        if (err != BistroError.Ok)
        {
            value = 0;
            return err;
        }
        if (width < 64)
        {
            ulong signBit = 1UL << (width - 1);
            if ((raw & signBit) != 0)
                raw |= ~((1UL << width) - 1UL);
        }
        value = unchecked((long)raw);
        return BistroError.Ok;
    }

    public BistroError ReadVarUInt(int maxBytes, out ulong value)
    {
        value = 0;
        int k = 0;
        while (k + 1 < maxBytes)
        {
            var err = ReadBits(1, out ulong bit);
            if (err != BistroError.Ok)
                return err;
            if (bit == 0)
                break;
            k++;
        }
        var err2 = ReadBits(8 * (k + 1), out ulong u);
        if (err2 != BistroError.Ok)
            return err2;
        if (k > 0 && u < (1UL << (8 * k)))
            return BistroError.InvalidVarint;
        value = u;
        return BistroError.Ok;
    }

    public BistroError ReadVarSInt(int maxBytes, out long value)
    {
        var err = ReadVarUInt(maxBytes, out ulong u);
        if (err != BistroError.Ok)
        {
            value = 0;
            return err;
        }
        value = BitCodec.ZigZagDecode(u);
        return BistroError.Ok;
    }

    public BistroError ReadFloat16(out Half value)
    {
        var err = ReadBits(16, out ulong raw);
        value = err == BistroError.Ok ? BitConverter.UInt16BitsToHalf((ushort)raw) : default;
        return err;
    }

    public BistroError ReadFloat32(out float value)
    {
        var err = ReadBits(32, out ulong raw);
        value = err == BistroError.Ok ? BitConverter.UInt32BitsToSingle((uint)raw) : default;
        return err;
    }

    public BistroError ReadFloat64(out double value)
    {
        var err = ReadBits(64, out ulong raw);
        value = err == BistroError.Ok ? BitConverter.UInt64BitsToDouble(raw) : default;
        return err;
    }

    public BistroError ReadUNorm(int width, out float value)
    {
        var err = ReadBits(width, out ulong raw);
        if (err != BistroError.Ok)
        {
            value = 0;
            return err;
        }
        uint m = (1u << width) - 1u;
        value = (float)raw / (float)m;
        return BistroError.Ok;
    }

    public BistroError ReadSNorm(int width, out float value)
    {
        var err = ReadSBits(width, out long q);
        if (err != BistroError.Ok)
        {
            value = 0;
            return err;
        }
        long forbidden = -(1L << (width - 1));
        if (q == forbidden)
        {
            value = 0;
            return BistroError.OutOfRange;
        }
        uint m = (1u << (width - 1)) - 1u;
        value = (float)q / (float)m;
        return BistroError.Ok;
    }

    public BistroError ReadBytes(scoped Span<byte> dest, int maxLen, int lenBits, int lenOffset, out int count)
    {
        count = 0;
        int n = lenOffset;
        if (lenBits > 0)
        {
            var err = ReadBits(lenBits, out ulong rawLen);
            if (err != BistroError.Ok)
                return err;
            n = (int)rawLen + lenOffset;
        }
        if (n > maxLen || n > dest.Length)
            return BistroError.InvalidLength;
        for (int i = 0; i < n; i++)
        {
            var err = ReadBits(8, out ulong b);
            if (err != BistroError.Ok)
                return err;
            dest[i] = (byte)b;
        }
        count = n;
        return BistroError.Ok;
    }

    /// Validates that unused trailing bits in the final partial byte are zero and reports bytes read.
    public BistroError Finish(out int bytesRead)
    {
        if (_bitPos != 0)
        {
            if ((_src[_bytePos] >> _bitPos) != 0)
            {
                bytesRead = 0;
                return BistroError.InvalidPadding;
            }
            _bytePos++;
            _bitPos = 0;
        }
        bytesRead = _bytePos;
        return BistroError.Ok;
    }
}
