using System;
using System.Buffers;
using System.Numerics;
using System.Runtime.CompilerServices;
using System.Text;
using System.Text.Unicode;

namespace Bistro;

/// Bit-level sizing, ZigZag, quantized float, and UTF-8/ASCII helpers.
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
    public static int Leb128MaxChunks(int maxBytes) => maxBytes + 1;

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public static int Leb128RemBits(int maxBytes) => maxBytes;

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public static int MeasureVarUInt(ulong value, int maxBytes)
    {
        int mc = Leb128MaxChunks(maxBytes);
        for (int c = 0; c + 1 < mc; c++)
        {
            if (value < 0x80UL)
                return (c + 1) * 8;
            value >>= 7;
        }
        return (mc - 1) * 8 + Leb128RemBits(maxBytes);
    }

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public static int MeasureVarSInt(long value, int maxBytes)
    {
        return MeasureVarUInt(ZigZagEncode(value, maxBytes), maxBytes);
    }

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public static bool TryQuantizeQNorm(
        float value,
        int width,
        double minD,
        double spanD,
        float minF,
        float maxF,
        uint maxQ,
        bool symmetric,
        bool clamped,
        out uint q)
    {
        if (float.IsNaN(value))
        {
            q = 0;
            return false;
        }
        if (value < minF || value > maxF)
        {
            if (!clamped)
            {
                q = 0;
                return false;
            }
            value = value < minF ? minF : maxF;
        }
        if (symmetric)
        {
            if (value == 0.0f)
            {
                q = 0;
                return true;
            }
            double ax = value < 0.0f ? -(double)value : (double)value;
            double maxSymD = maxQ;
            double rawQa = (ax / spanD) * maxSymD + 0.5;
            uint qa = rawQa >= maxSymD ? maxQ : (uint)rawQa;
            int qs = value < 0.0f ? -(int)qa : (int)qa;
            q = unchecked((uint)qs);
            return true;
        }
        double maxD = maxQ;
        double rawQ = (((double)value - minD) / spanD) * maxD + 0.5;
        q = rawQ <= 0.0 ? 0u : (rawQ >= maxD ? maxQ : (uint)rawQ);
        return true;
    }

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public static bool TryDequantizeQNorm(
        uint raw,
        int width,
        double minD,
        double spanD,
        float minF,
        float maxF,
        uint maxQ,
        bool symmetric,
        out float value)
    {
        return TryDequantizeQNorm(raw, width, minD, spanD, minF, maxF, maxQ, symmetric, false, 0u, out value);
    }

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public static bool TryDequantizeQNorm(
        uint raw,
        int width,
        double minD,
        double spanD,
        float minF,
        float maxF,
        uint maxQ,
        bool symmetric,
        bool exactZero,
        uint qZero,
        out float value)
    {
        if (symmetric)
        {
            if ((raw & (1u << (width - 1))) != 0u)
                raw |= ~((1u << width) - 1u);
            int q = unchecked((int)raw);
            if (q == -(1 << (width - 1)))
            {
                value = 0;
                return false;
            }
            if (q == 0)
            {
                value = 0.0f;
                return true;
            }
            if (q == (int)maxQ)
            {
                value = maxF;
                return true;
            }
            if (q == -(int)maxQ)
            {
                value = minF;
                return true;
            }
            value = (float)(((double)q / (double)maxQ) * spanD);
            return true;
        }
        if (raw == 0u)
        {
            value = minF;
            return true;
        }
        if (raw == maxQ)
        {
            value = maxF;
            return true;
        }
        if (exactZero && raw == qZero)
        {
            value = 0.0f;
            return true;
        }
        value = (float)(minD + ((double)raw / (double)maxQ) * spanD);
        return true;
    }

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public static bool IsZeroQNorm(
        float value,
        int width,
        double minD,
        double spanD,
        float minF,
        float maxF,
        uint maxQ,
        bool symmetric,
        uint qZero,
        bool canBeZero,
        bool clamped)
    {
        if (!canBeZero)
            return false;
        return TryQuantizeQNorm(value, width, minD, spanD, minF, maxF, maxQ, symmetric, clamped, out uint q) && q == qZero;
    }

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public static bool TryQuantizeFixed(
        float value,
        double minD,
        double stepD,
        float minF,
        float maxF,
        uint steps,
        bool clamped,
        out uint q)
    {
        if (float.IsNaN(value))
        {
            q = 0;
            return false;
        }
        if (value < minF || value > maxF)
        {
            if (!clamped)
            {
                q = 0;
                return false;
            }
            value = value < minF ? minF : maxF;
        }
        double maxD = steps;
        double rawQ = ((double)value - minD) / stepD + 0.5;
        q = rawQ <= 0.0 ? 0u : (rawQ >= maxD ? steps : (uint)rawQ);
        return true;
    }

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public static bool TryDequantizeFixed(
        uint raw,
        double minD,
        double stepD,
        float minF,
        float maxF,
        uint steps,
        bool exactZero,
        uint qZero,
        out float value)
    {
        if (raw > steps)
        {
            value = 0;
            return false;
        }
        if (raw == 0u)
        {
            value = minF;
            return true;
        }
        if (raw == steps)
        {
            value = maxF;
            return true;
        }
        if (exactZero && raw == qZero)
        {
            value = 0.0f;
            return true;
        }
        value = (float)(minD + (double)raw * stepD);
        return true;
    }

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public static bool IsZeroFixed(
        float value,
        double minD,
        double stepD,
        float minF,
        float maxF,
        uint steps,
        uint qZero,
        bool canBeZero,
        bool clamped)
    {
        if (!canBeZero)
            return false;
        return TryQuantizeFixed(value, minD, stepD, minF, maxF, steps, clamped, out uint q) && q == qZero;
    }

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public static bool IsValidUtf8(ReadOnlySpan<byte> utf8) => Utf8.IsValid(utf8);

    public static bool TryCountUtf8Codepoints(ReadOnlySpan<byte> utf8, out int count)
    {
        count = 0;
        int i = 0;
        while (i < utf8.Length)
        {
            if (Rune.DecodeFromUtf8(utf8.Slice(i), out _, out int consumed) != OperationStatus.Done || consumed <= 0)
            {
                count = 0;
                return false;
            }
            i += consumed;
            count++;
        }
        return true;
    }
}
