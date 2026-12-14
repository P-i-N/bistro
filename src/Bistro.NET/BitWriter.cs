using System;
using System.Buffers;
using System.Numerics;
using System.Runtime.CompilerServices;
using System.Text;

namespace Bistro;

/// Zero-allocation LSB-first bitstream writer into a caller-owned <see cref="Span{Byte}"/>.
/// Pads the final partial byte with zero bits in <see cref="Finish"/>.
public ref struct BitWriter
{
    private readonly Span<byte> _dest;
    private int _pos;
    private ulong _acc;
    private int _accBits;
    private bool _overflow;

    public BitWriter(Span<byte> dest)
    {
        _dest = dest;
        _pos = 0;
        _acc = 0;
        _accBits = 0;
        _overflow = false;
    }

    public readonly int BitPosition => _pos * 8 + _accBits;

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    private BistroError WriteBits56(ulong value, int count)
    {
        if (_overflow)
            return BistroError.BufferTooSmall;
        ulong mask = (1UL << count) - 1UL;
        _acc |= (value & mask) << _accBits;
        _accBits += count;
        while (_accBits >= 8)
        {
            if (_pos >= _dest.Length)
            {
                _overflow = true;
                return BistroError.BufferTooSmall;
            }
            _dest[_pos++] = (byte)(_acc & 0xFFUL);
            _acc >>= 8;
            _accBits -= 8;
        }
        if (_accBits > 0 && _pos >= _dest.Length)
        {
            _overflow = true;
            return BistroError.BufferTooSmall;
        }
        return BistroError.Ok;
    }

    /// Writes the lowest <paramref name="count"/> bits (0..64) of <paramref name="value"/>, LSB-first.
    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public BistroError WriteBits(ulong value, int count)
    {
        if ((uint)count > 64u)
            return BistroError.OutOfRange;
        if (_overflow)
            return BistroError.BufferTooSmall;
        if (count == 0)
            return BistroError.Ok;
        if (count > 56)
        {
            var err = WriteBits56(value & 0xFFFFFFFFUL, 32);
            if (err != BistroError.Ok)
                return err;
            return WriteBits56(value >> 32, count - 32);
        }
        return WriteBits56(value, count);
    }

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public BistroError WriteBool(bool value) => WriteBits56(value ? 1UL : 0UL, 1);

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public BistroError WriteUBits(ulong value, int width, bool clamped = false)
    {
        if (width < 1 || width > 64)
            return BistroError.OutOfRange;
        if (width < 64 && (value >> width) != 0)
        {
            if (!clamped)
                return BistroError.OutOfRange;
            value = (1UL << width) - 1UL;
        }
        return WriteBits(value, width);
    }

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public BistroError WriteSBits(long value, int width, bool clamped = false)
    {
        if (width < 2 || width > 64)
            return BistroError.OutOfRange;
        if (width < 64)
        {
            long half = 1L << (width - 1);
            if (value < -half)
            {
                if (!clamped)
                    return BistroError.OutOfRange;
                value = -half;
            }
            else if (value > half - 1)
            {
                if (!clamped)
                    return BistroError.OutOfRange;
                value = half - 1;
            }
        }
        return WriteBits(unchecked((ulong)value), width);
    }

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public BistroError WriteRangeU(ulong value, ulong min, ulong max, int width, bool clamped = false)
    {
        if (value < min)
        {
            if (!clamped)
                return BistroError.OutOfRange;
            value = min;
        }
        else if (value > max)
        {
            if (!clamped)
                return BistroError.OutOfRange;
            value = max;
        }
        return WriteBits(value - min, width);
    }

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public BistroError WriteRangeS(long value, long min, long max, int width, bool clamped = false)
    {
        if (value < min)
        {
            if (!clamped)
                return BistroError.OutOfRange;
            value = min;
        }
        else if (value > max)
        {
            if (!clamped)
                return BistroError.OutOfRange;
            value = max;
        }
        ulong raw = unchecked((ulong)value - (ulong)min);
        return WriteBits(raw, width);
    }

    public BistroError WriteVarUInt(ulong value, int maxBytes)
    {
        if (maxBytes != 2 && maxBytes != 4 && maxBytes != 8)
            return BistroError.OutOfRange;
        if (maxBytes < 8 && (value >> (8 * maxBytes)) != 0)
            return BistroError.OutOfRange;

        int mc = BitCodec.Leb128MaxChunks(maxBytes);
        for (int c = 0; c + 1 < mc; c++)
        {
            if (value < 0x80UL)
                return WriteBits56(value, 8);
            var err = WriteBits56((value & 0x7FUL) | 0x80UL, 8);
            if (err != BistroError.Ok)
                return err;
            value >>= 7;
        }
        return WriteBits56(value, BitCodec.Leb128RemBits(maxBytes));
    }

    public BistroError WriteVarSInt(long value, int maxBytes)
    {
        int bits = 8 * maxBytes;
        if (bits < 64)
        {
            long half = 1L << (bits - 1);
            if (value < -half || value > half - 1)
                return BistroError.OutOfRange;
        }
        return WriteVarUInt(BitCodec.ZigZagEncode(value, maxBytes), maxBytes);
    }

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public BistroError WriteFloat16(Half value) => WriteBits56(BitConverter.HalfToUInt16Bits(value), 16);

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public BistroError WriteFloat32(float value) => WriteBits56(BitConverter.SingleToUInt32Bits(value), 32);

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public BistroError WriteFloat64(double value) => WriteBits(BitConverter.DoubleToUInt64Bits(value), 64);

    public BistroError WriteQNorm(
        float value, int width, double minD, double spanD, float minF, float maxF, uint maxQ, bool symmetric, bool clamped)
    {
        if (width < 2 || width > 24)
            return BistroError.OutOfRange;
        if (!BitCodec.TryQuantizeQNorm(value, width, minD, spanD, minF, maxF, maxQ, symmetric, clamped, out uint q))
            return BistroError.OutOfRange;
        return WriteBits56(q, width);
    }

    public BistroError WriteFixed(
        float value, int width, double minD, double stepD, float minF, float maxF, uint steps, bool clamped)
    {
        if (width < 1 || width > 24)
            return BistroError.OutOfRange;
        if (!BitCodec.TryQuantizeFixed(value, minD, stepD, minF, maxF, steps, clamped, out uint q))
            return BistroError.OutOfRange;
        return WriteBits56(q, width);
    }

    public BistroError WriteReserved(int nBits)
    {
        if (nBits < 0 || nBits > 64)
            return BistroError.OutOfRange;
        return nBits == 0 ? BistroError.Ok : WriteBits(0UL, nBits);
    }

    public BistroError WriteAlign(int alignBits)
    {
        if (alignBits < 2 || alignBits > 64 || !BitOperations.IsPow2(alignBits))
            return BistroError.OutOfRange;
        int mask = alignBits - 1;
        int pad = (alignBits - (BitPosition & mask)) & mask;
        return WriteReserved(pad);
    }

    public BistroError WriteBytes(scoped ReadOnlySpan<byte> data, int maxLen, int lenBits, int lenOffset)
    {
        if ((uint)lenBits > 56u)
            return BistroError.OutOfRange;
        int n = data.Length;
        if (n < lenOffset || n > maxLen)
            return BistroError.OutOfRange;
        if (lenBits > 0)
        {
            var err = WriteBits56((ulong)(n - lenOffset), lenBits);
            if (err != BistroError.Ok)
                return err;
        }
        if (_overflow)
            return BistroError.BufferTooSmall;
        if (n == 0)
            return BistroError.Ok;

        int avail = _dest.Length - _pos;
        if (_accBits == 0)
        {
            if (avail < n)
            {
                _overflow = true;
                return BistroError.BufferTooSmall;
            }
            data.CopyTo(_dest.Slice(_pos, n));
            _pos += n;
            return BistroError.Ok;
        }

        if (avail <= n)
        {
            _overflow = true;
            return BistroError.BufferTooSmall;
        }
        for (int i = 0; i < n; i++)
        {
            _acc |= (ulong)data[i] << _accBits;
            _dest[_pos++] = (byte)(_acc & 0xFFUL);
            _acc >>= 8;
        }
        return BistroError.Ok;
    }

    public BistroError WriteUtf8String(
        scoped ReadOnlySpan<byte> utf8, int maxLen, int lenBits, int lenOffset, bool truncated = false)
    {
        if (!BitCodec.IsValidUtf8(utf8))
            return BistroError.OutOfRange;
        if (truncated && utf8.Length > maxLen)
        {
            int cut = maxLen;
            while (cut > 0 && (utf8[cut] & 0xC0) == 0x80)
                cut--;
            utf8 = utf8.Slice(0, cut);
        }
        return WriteBytes(utf8, maxLen, lenBits, lenOffset);
    }

    public BistroError WriteAsciiString(
        scoped ReadOnlySpan<byte> utf8,
        int maxLen,
        int lenBits,
        int lenOffset,
        bool isFixed,
        bool clamped,
        bool truncated)
    {
        if ((uint)lenBits > 56u)
            return BistroError.OutOfRange;
        if (!BitCodec.IsValidUtf8(utf8))
            return BistroError.OutOfRange;
        if (isFixed)
        {
            if (utf8.Length != maxLen)
                return BistroError.OutOfRange;
        }
        else if (utf8.Length > maxLen)
        {
            if (!truncated)
                return BistroError.OutOfRange;
            int cut = maxLen;
            while (cut > 0 && (utf8[cut] & 0xC0) == 0x80)
                cut--;
            utf8 = utf8.Slice(0, cut);
        }
        if (!BitCodec.TryCountUtf8Codepoints(utf8, out int cps))
            return BistroError.OutOfRange;
        if (isFixed)
        {
            if (cps != maxLen)
                return BistroError.OutOfRange;
        }
        else
        {
            if (cps < lenOffset || cps > maxLen)
                return BistroError.OutOfRange;
            if (lenBits > 0)
            {
                var err = WriteBits56((ulong)(cps - lenOffset), lenBits);
                if (err != BistroError.Ok)
                    return err;
            }
        }
        int i = 0;
        for (int k = 0; k < cps; k++)
        {
            Rune.DecodeFromUtf8(utf8.Slice(i), out Rune rune, out int consumed);
            i += consumed;
            uint cp = (uint)rune.Value;
            if (cp < 0x20u || cp > 0x7Eu)
            {
                if (!clamped)
                    return BistroError.OutOfRange;
                cp = 0x3Fu;
            }
            var err = WriteBits56(cp, 7);
            if (err != BistroError.Ok)
                return err;
        }
        return BistroError.Ok;
    }

    /// Flushes any trailing partial byte with zero padding and reports bytes written.
    public BistroError Finish(out int bytesWritten)
    {
        if (_overflow)
        {
            bytesWritten = 0;
            return BistroError.BufferTooSmall;
        }
        if (_accBits > 0)
        {
            if (_pos >= _dest.Length)
            {
                _overflow = true;
                bytesWritten = 0;
                return BistroError.BufferTooSmall;
            }
            _dest[_pos++] = (byte)(_acc & 0xFFUL);
            _acc = 0;
            _accBits = 0;
        }
        bytesWritten = _pos;
        return BistroError.Ok;
    }
}
