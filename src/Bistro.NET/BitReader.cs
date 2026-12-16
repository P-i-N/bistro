using System;
using System.Numerics;
using System.Runtime.CompilerServices;

namespace Bistro;

/// Zero-allocation LSB-first bitstream reader over a <see cref="ReadOnlySpan{Byte}"/>.
/// Uses a 64-bit accumulator and rejects non-zero end padding bits in <see cref="Finish"/>.
public ref struct BitReader
{
    private readonly ReadOnlySpan<byte> _src;
    private int _bytePos;
    private ulong _acc;
    private int _accBits;

    public BitReader(ReadOnlySpan<byte> src)
    {
        _src = src;
        _bytePos = 0;
        _acc = 0;
        _accBits = 0;
    }

    public readonly int BitPosition => _bytePos * 8 - _accBits;

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    private BistroError ReadBits56(int count, out ulong value)
    {
        while (_accBits < count && _bytePos < _src.Length)
        {
            _acc |= (ulong)_src[_bytePos++] << _accBits;
            _accBits += 8;
        }
        if (_accBits < count)
        {
            value = 0;
            return BistroError.UnexpectedEof;
        }
        ulong mask = (1UL << count) - 1UL;
        value = _acc & mask;
        _acc >>= count;
        _accBits -= count;
        return BistroError.Ok;
    }

    /// Reads <paramref name="count"/> bits (0..64), LSB-first.
    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public BistroError ReadBits(int count, out ulong value)
    {
        if ((uint)count > 64u)
        {
            value = 0;
            return BistroError.OutOfRange;
        }
        if (count == 0)
        {
            value = 0;
            return BistroError.Ok;
        }
        if (count <= 56)
            return ReadBits56(count, out value);

        int remBytes = _src.Length - _bytePos;
        if (remBytes < 8 && _accBits + remBytes * 8 < count)
        {
            value = 0;
            return BistroError.UnexpectedEof;
        }
        var err = ReadBits56(32, out ulong lo);
        if (err != BistroError.Ok)
        {
            value = 0;
            return err;
        }
        err = ReadBits56(count - 32, out ulong hi);
        if (err != BistroError.Ok)
        {
            value = 0;
            return err;
        }
        value = lo | (hi << 32);
        return BistroError.Ok;
    }

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public BistroError ReadBool(out bool value)
    {
        var err = ReadBits56(1, out ulong raw);
        value = raw != 0;
        return err;
    }

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public BistroError ReadUBits(int width, out ulong value)
    {
        if (width < 1 || width > 64)
        {
            value = 0;
            return BistroError.OutOfRange;
        }
        return ReadBits(width, out value);
    }

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public BistroError ReadSBits(int width, out long value)
    {
        if (width < 2 || width > 64)
        {
            value = 0;
            return BistroError.OutOfRange;
        }
        var err = ReadBits(width, out ulong raw);
        if (err != BistroError.Ok)
        {
            value = 0;
            return err;
        }
        if (width < 64 && (raw & (1UL << (width - 1))) != 0)
            raw |= ~((1UL << width) - 1UL);
        value = unchecked((long)raw);
        return BistroError.Ok;
    }

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public BistroError ReadRangeU(ulong min, ulong span, int width, out ulong value)
    {
        var err = ReadBits(width, out ulong raw);
        if (err != BistroError.Ok)
        {
            value = 0;
            return err;
        }
        if (raw > span)
        {
            value = 0;
            return BistroError.OutOfRange;
        }
        value = min + raw;
        return BistroError.Ok;
    }

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public BistroError ReadRangeS(long min, ulong span, int width, out long value)
    {
        var err = ReadBits(width, out ulong raw);
        if (err != BistroError.Ok)
        {
            value = 0;
            return err;
        }
        if (raw > span)
        {
            value = 0;
            return BistroError.OutOfRange;
        }
        value = unchecked((long)((ulong)min + raw));
        return BistroError.Ok;
    }

    public BistroError ReadVarUInt(int maxBytes, out ulong value)
    {
        value = 0;
        if (maxBytes != 2 && maxBytes != 4 && maxBytes != 8)
            return BistroError.OutOfRange;
        int mc = BitCodec.Leb128MaxChunks(maxBytes);
        ulong u = 0;
        int shift = 0;
        for (int c = 0; c + 1 < mc; c++)
        {
            var err = ReadBits56(8, out ulong b);
            if (err != BistroError.Ok)
                return err;
            u |= (b & 0x7FUL) << shift;
            if ((b & 0x80UL) == 0UL)
            {
                if (c > 0 && (b & 0x7FUL) == 0UL)
                    return BistroError.InvalidVarint;
                value = u;
                return BistroError.Ok;
            }
            shift += 7;
        }
        var lastErr = ReadBits56(BitCodec.Leb128RemBits(maxBytes), out ulong last);
        if (lastErr != BistroError.Ok)
            return lastErr;
        if (last == 0UL)
            return BistroError.InvalidVarint;
        u |= last << shift;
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

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public BistroError ReadFloat16(out Half value)
    {
        var err = ReadBits56(16, out ulong raw);
        value = err == BistroError.Ok ? BitConverter.UInt16BitsToHalf((ushort)raw) : default;
        return err;
    }

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public BistroError ReadFloat32(out float value)
    {
        var err = ReadBits56(32, out ulong raw);
        value = err == BistroError.Ok ? BitConverter.UInt32BitsToSingle((uint)raw) : default;
        return err;
    }

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public BistroError ReadFloat64(out double value)
    {
        var err = ReadBits(64, out ulong raw);
        value = err == BistroError.Ok ? BitConverter.UInt64BitsToDouble(raw) : default;
        return err;
    }

    public BistroError ReadQNorm(
        int width, double minD, double spanD, float minF, float maxF, uint maxQ, bool symmetric, out float value)
    {
        return ReadQNorm(width, minD, spanD, minF, maxF, maxQ, symmetric, false, 0u, out value);
    }

    public BistroError ReadQNorm(
        int width, double minD, double spanD, float minF, float maxF, uint maxQ, bool symmetric, bool exactZero, uint qZero, out float value)
    {
        if (width < 2 || width > 24)
        {
            value = 0;
            return BistroError.OutOfRange;
        }
        var err = ReadBits56(width, out ulong raw);
        if (err != BistroError.Ok)
        {
            value = 0;
            return err;
        }
        if (!BitCodec.TryDequantizeQNorm((uint)raw, width, minD, spanD, minF, maxF, maxQ, symmetric, exactZero, qZero, out value))
            return BistroError.OutOfRange;
        return BistroError.Ok;
    }

    public BistroError ReadFixed(
        double minD, double stepD, float minF, float maxF, int width, uint steps, bool exactZero, uint qZero, out float value)
    {
        if (width < 1 || width > 24)
        {
            value = 0;
            return BistroError.OutOfRange;
        }
        var err = ReadBits56(width, out ulong raw);
        if (err != BistroError.Ok)
        {
            value = 0;
            return err;
        }
        if (!BitCodec.TryDequantizeFixed((uint)raw, minD, stepD, minF, maxF, steps, exactZero, qZero, out value))
            return BistroError.OutOfRange;
        return BistroError.Ok;
    }

    public BistroError ReadReserved(int nBits)
    {
        if (nBits < 0 || nBits > 64)
            return BistroError.OutOfRange;
        if (nBits == 0)
            return BistroError.Ok;
        var err = ReadBits(nBits, out ulong pad);
        if (err != BistroError.Ok)
            return err;
        return pad == 0UL ? BistroError.Ok : BistroError.InvalidPadding;
    }

    public BistroError ReadConstBits(int nBits, ulong expected)
    {
        if (nBits < 1 || nBits > 64)
            return BistroError.OutOfRange;
        var err = ReadBits(nBits, out ulong raw);
        if (err != BistroError.Ok)
            return err;
        return raw == expected ? BistroError.Ok : BistroError.InvalidConstant;
    }

    public BistroError ReadAlign(int alignBits)
    {
        if (alignBits < 2 || alignBits > 64 || !BitOperations.IsPow2(alignBits))
            return BistroError.OutOfRange;
        int mask = alignBits - 1;
        int pad = (alignBits - (BitPosition & mask)) & mask;
        return ReadReserved(pad);
    }

    public BistroError ReadBytes(scoped Span<byte> dest, int maxLen, int lenBits, int lenOffset, out int count)
    {
        count = 0;
        if ((uint)lenBits > 56u)
            return BistroError.OutOfRange;
        int n = lenOffset;
        if (lenBits > 0)
        {
            var err = ReadBits56(lenBits, out ulong rawLen);
            if (err != BistroError.Ok)
                return err;
            n = (int)rawLen + lenOffset;
        }
        if (n > maxLen || n > dest.Length)
            return BistroError.InvalidLength;
        if (n == 0)
            return BistroError.Ok;

        int remBytes = _src.Length - _bytePos;
        if (remBytes + (_accBits >> 3) < n)
            return BistroError.UnexpectedEof;

        if ((_accBits & 7) == 0)
        {
            int i = 0;
            while (_accBits > 0 && i < n)
            {
                dest[i++] = (byte)(_acc & 0xFFUL);
                _acc >>= 8;
                _accBits -= 8;
            }
            int tail = n - i;
            if (tail > 0)
            {
                _src.Slice(_bytePos, tail).CopyTo(dest.Slice(i, tail));
                _bytePos += tail;
            }
            count = n;
            return BistroError.Ok;
        }

        for (int i = 0; i < n; i++)
        {
            if (_accBits < 8)
            {
                _acc |= (ulong)_src[_bytePos++] << _accBits;
                _accBits += 8;
            }
            dest[i] = (byte)(_acc & 0xFFUL);
            _acc >>= 8;
            _accBits -= 8;
        }
        count = n;
        return BistroError.Ok;
    }

    public BistroError ReadUtf8String(scoped Span<byte> dest, int maxLen, int lenBits, int lenOffset, out int count)
    {
        var err = ReadBytes(dest, maxLen, lenBits, lenOffset, out count);
        if (err != BistroError.Ok)
            return err;
        if (!BitCodec.IsValidUtf8(dest.Slice(0, count)))
            return BistroError.OutOfRange;
        return BistroError.Ok;
    }

    public BistroError ReadAsciiString(scoped Span<byte> dest, int maxLen, int lenBits, int lenOffset, out int count)
    {
        count = 0;
        if ((uint)lenBits > 56u)
            return BistroError.OutOfRange;
        int n = lenOffset;
        if (lenBits > 0)
        {
            var err = ReadBits56(lenBits, out ulong rawLen);
            if (err != BistroError.Ok)
                return err;
            n = (int)rawLen + lenOffset;
        }
        if (n > maxLen || n > dest.Length)
            return BistroError.InvalidLength;
        for (int i = 0; i < n; i++)
        {
            var err = ReadBits56(7, out ulong ch);
            if (err != BistroError.Ok)
                return err;
            if (ch < 0x20UL || ch > 0x7EUL)
                return BistroError.OutOfRange;
            dest[i] = (byte)ch;
        }
        count = n;
        return BistroError.Ok;
    }

    /// Validates that unused trailing bits in the final partial byte are zero and reports bytes read.
    public BistroError Finish(out int bytesRead)
    {
        int rem = _accBits & 7;
        if (rem != 0)
        {
            if ((_acc & ((1UL << rem) - 1UL)) != 0)
            {
                bytesRead = 0;
                return BistroError.InvalidPadding;
            }
            _acc >>= rem;
            _accBits -= rem;
        }
        _bytePos -= _accBits >> 3;
        _acc = 0;
        _accBits = 0;
        bytesRead = _bytePos;
        return BistroError.Ok;
    }
}
