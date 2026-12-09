using System;
using System.Diagnostics.CodeAnalysis;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;

namespace Bistro;

/// Fixed-capacity repeated sequence backed by an <see cref="InlineArrayAttribute"/> buffer.
/// Does not allocate on the managed heap.
public struct BistroRepeated<T, TBuf>
    where TBuf : struct
{
    private TBuf _buffer;
    private int _count;

    public static int Capacity => Unsafe.SizeOf<TBuf>() / Unsafe.SizeOf<T>();

    public int Count
    {
        readonly get => _count;
        set
        {
            ArgumentOutOfRangeException.ThrowIfGreaterThan((uint)value, (uint)Capacity);
            _count = value;
        }
    }

    [UnscopedRef]
    public ref T this[int index] => ref AsWritableSpan()[index];

    [UnscopedRef]
    public Span<T> AsSpan()
    {
        int n = _count;
        ArgumentOutOfRangeException.ThrowIfGreaterThan((uint)n, (uint)Capacity);
        return MemoryMarshal.CreateSpan(ref Unsafe.As<TBuf, T>(ref _buffer), n);
    }

    [UnscopedRef]
    public readonly ReadOnlySpan<T> AsReadOnlySpan()
    {
        int n = _count;
        ArgumentOutOfRangeException.ThrowIfGreaterThan((uint)n, (uint)Capacity);
        return MemoryMarshal.CreateReadOnlySpan(ref Unsafe.As<TBuf, T>(ref Unsafe.AsRef(in _buffer)), n);
    }

    [UnscopedRef]
    public Span<T> AsWritableSpan() => MemoryMarshal.CreateSpan(ref Unsafe.As<TBuf, T>(ref _buffer), Capacity);

    public bool TryAdd(T item)
    {
        if ((uint)_count >= (uint)Capacity)
            return false;
        AsWritableSpan()[_count++] = item;
        return true;
    }

    public bool TrySet(ReadOnlySpan<T> items)
    {
        if (items.Length > Capacity)
            return false;
        items.CopyTo(AsWritableSpan());
        _count = items.Length;
        return true;
    }

    public void Clear() => _count = 0;
}

/// Fixed-capacity byte sequence backed by an <see cref="InlineArrayAttribute"/> buffer.
/// Does not allocate on the managed heap.
public struct BistroBytes<TBuf>
    where TBuf : struct
{
    private TBuf _buffer;
    private int _count;

    public static int Capacity => Unsafe.SizeOf<TBuf>();

    public int Count
    {
        readonly get => _count;
        set
        {
            ArgumentOutOfRangeException.ThrowIfGreaterThan((uint)value, (uint)Capacity);
            _count = value;
        }
    }

    [UnscopedRef]
    public ref byte this[int index] => ref AsWritableSpan()[index];

    [UnscopedRef]
    public Span<byte> AsSpan()
    {
        int n = _count;
        ArgumentOutOfRangeException.ThrowIfGreaterThan((uint)n, (uint)Capacity);
        return MemoryMarshal.CreateSpan(ref Unsafe.As<TBuf, byte>(ref _buffer), n);
    }

    [UnscopedRef]
    public readonly ReadOnlySpan<byte> AsReadOnlySpan()
    {
        int n = _count;
        ArgumentOutOfRangeException.ThrowIfGreaterThan((uint)n, (uint)Capacity);
        return MemoryMarshal.CreateReadOnlySpan(ref Unsafe.As<TBuf, byte>(ref Unsafe.AsRef(in _buffer)), n);
    }

    [UnscopedRef]
    public Span<byte> AsWritableSpan() => MemoryMarshal.CreateSpan(ref Unsafe.As<TBuf, byte>(ref _buffer), Capacity);

    public bool TryAdd(byte value)
    {
        if ((uint)_count >= (uint)Capacity)
            return false;
        AsWritableSpan()[_count++] = value;
        return true;
    }

    public bool TrySet(ReadOnlySpan<byte> data)
    {
        if (data.Length > Capacity)
            return false;
        data.CopyTo(AsWritableSpan());
        _count = data.Length;
        return true;
    }

    public void Clear() => _count = 0;
}
