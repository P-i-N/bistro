using System;
using System.Numerics;
using System.Runtime.CompilerServices;

namespace Bistro;

/// Bit-level sizing, ZigZag, and IEEE-754 binary32 normalized float helpers.
public static class BitCodec
{
    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public static ulong ZigZagEncode(long value, int maxBytes)
    {
        int bits = 8 * maxBytes;
        ulong mask = bits == 64 ? ulong.MaxValue : ((1UL << bits) - 1UL);
        return (unchecked((ulong)value << 1) ^ unchecked((ulong)(value >> 63))) & mask;
    }

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public static long ZigZagDecode(ulong value)
    {
        return unchecked((long)((value >> 1) ^ (0UL - (value & 1UL))));
    }

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public static int VarUIntByteIndex(ulong value)
    {
        return (63 - BitOperations.LeadingZeroCount(value | 1UL)) >> 3;
    }

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public static int MeasureVarUInt(ulong value, int maxBytes)
    {
        int k = VarUIntByteIndex(value);
        if (k >= maxBytes)
            k = maxBytes - 1;
        int prefix = (k + 1 < maxBytes) ? (k + 1) : (maxBytes - 1);
        return prefix + 8 * (k + 1);
    }

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public static int MeasureVarSInt(long value, int maxBytes)
    {
        return MeasureVarUInt(ZigZagEncode(value, maxBytes), maxBytes);
    }

    /// Pure-integer IEEE-754 binary32 quantizer for floor(x * (2^width - 1) + 0.5) where absBits
    /// is in 0x00000000..0x3F800000 ([0.0f, 1.0f]). Returns -1 if out of range or NaN.
    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public static int QuantizeUNormBits(uint absBits, int width)
    {
        if (absBits > 0x3F800000u)
            return -1;
        uint m = (1u << width) - 1u;
        if (absBits == 0x3F800000u)
            return (int)m;
        uint exp = absBits >> 23;
        if (exp <= 101u)
            return 0;
        uint sig = 0x800000u | (absBits & 0x7FFFFFu);
        int shift = 150 - (int)exp; // 24..48
        ulong prod = (ulong)sig * m + (1UL << (shift - 1));
        return (int)(prod >> shift);
    }

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public static bool TryQuantizeUNorm(float value, int width, out uint q)
    {
        uint bits = BitConverter.SingleToUInt32Bits(value);
        if (bits == 0x80000000u)
            bits = 0;
        int res = QuantizeUNormBits(bits, width);
        if (res < 0)
        {
            q = 0;
            return false;
        }
        q = (uint)res;
        return true;
    }

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public static bool TryQuantizeSNorm(float value, int width, out int q)
    {
        uint bits = BitConverter.SingleToUInt32Bits(value);
        int res = QuantizeUNormBits(bits & 0x7FFFFFFFu, width - 1);
        if (res < 0)
        {
            q = 0;
            return false;
        }
        q = (bits >> 31) != 0 ? -res : res;
        return true;
    }

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public static bool IsZeroUNorm(float value, int width)
        => TryQuantizeUNorm(value, width, out uint q) && q == 0;

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public static bool IsZeroSNorm(float value, int width)
        => TryQuantizeSNorm(value, width, out int q) && q == 0;
}
