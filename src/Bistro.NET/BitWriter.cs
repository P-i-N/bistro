using System;
using System.Runtime.CompilerServices;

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
    public BistroError WriteUBits(ulong value, int width)
    {
        if (width < 1 || width > 64 || (width < 64 && (value >> width) != 0))
            return BistroError.OutOfRange;
        return WriteBits(value, width);
    }

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public BistroError WriteSBits(long value, int width)
    {
        if (width < 2 || width > 64)
            return BistroError.OutOfRange;
        if (width < 64)
        {
            long half = 1L << (width - 1);
            if (value < -half || value > half - 1)
                return BistroError.OutOfRange;
        }
        return WriteBits(unchecked((ulong)value), width);
    }

    public BistroError WriteVarUInt(ulong value, int maxBytes)
    {
        if (maxBytes < 8 && (value >> (8 * maxBytes)) != 0)
            return BistroError.OutOfRange;

        int k = BitCodec.VarUIntByteIndex(value);
        int pbits = (k + 1 < maxBytes) ? (k + 1) : (maxBytes - 1);
        var err = WriteBits56((1UL << k) - 1UL, pbits);
        if (err != BistroError.Ok)
            return err;
        return WriteBits(value, 8 * (k + 1));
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

    public BistroError WriteUNorm(float value, int width)
    {
        if (width < 2 || width > 24 || !BitCodec.TryQuantizeUNorm(value, width, out uint q))
            return BistroError.OutOfRange;
        return WriteBits56(q, width);
    }

    public BistroError WriteSNorm(float value, int width)
    {
        if (width < 2 || width > 24 || !BitCodec.TryQuantizeSNorm(value, width, out int q))
            return BistroError.OutOfRange;
        return WriteBits56(unchecked((ulong)(long)q), width);
    }

    public BistroError WriteBytes(scoped ReadOnlySpan<byte> data, int maxLen, int lenBits, int lenOffset)
    {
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
