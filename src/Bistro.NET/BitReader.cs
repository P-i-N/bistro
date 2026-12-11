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
    public BistroError ReadUBits(int width, out ulong value) => ReadBits(width, out value);

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public BistroError ReadSBits(int width, out long value)
    {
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

    public BistroError ReadVarUInt(int maxBytes, out ulong value)
    {
        value = 0;
        int maxP = maxBytes - 1;
        if (_accBits < maxP && _bytePos < _src.Length)
        {
            _acc |= (ulong)_src[_bytePos++] << _accBits;
            _accBits += 8;
        }
        ulong low = _acc & ((1UL << maxP) - 1UL);
        int k = BitOperations.TrailingZeroCount(~low);
        int consume = k < maxP ? (k + 1) : maxP;
        if (_accBits < consume)
            return BistroError.UnexpectedEof;
        _acc >>= consume;
        _accBits -= consume;

        var err = ReadBits(8 * (k + 1), out ulong u);
        if (err != BistroError.Ok)
            return err;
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

    public BistroError ReadUNorm(int width, out float value)
    {
        var err = ReadBits56(width, out ulong raw);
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
