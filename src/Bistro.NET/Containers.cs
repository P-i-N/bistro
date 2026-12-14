using System;
using System.Buffers;
using System.Diagnostics.CodeAnalysis;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.Unicode;

namespace Bistro;

/// Fixed-capacity repeated sequence backed by an <see cref="InlineArrayAttribute"/> buffer.
/// Does not allocate on the managed heap and compares only active `[0..Count)` items.
public struct BistroRepeated<T, TBuf> : IEquatable<BistroRepeated<T, TBuf>>
    where TBuf : struct
{
    private TBuf _buffer;
    private byte _count;

    public static int Capacity
    {
        get
        {
            int cap = Unsafe.SizeOf<TBuf>() / Unsafe.SizeOf<T>();
            return cap <= byte.MaxValue ? cap : byte.MaxValue;
        }
    }

    public int Count
    {
        readonly get => _count;
        set
        {
            ArgumentOutOfRangeException.ThrowIfGreaterThan((uint)value, (uint)Capacity);
            _count = (byte)value;
        }
    }

    [UnscopedRef]
    public ref T this[int index] => ref AsSpan()[index];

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

    public ref struct Enumerator
    {
        private readonly ReadOnlySpan<T> _span;
        private int _index;

        internal Enumerator(ReadOnlySpan<T> span)
        {
            _span = span;
            _index = -1;
        }

        public bool MoveNext() => ++_index < _span.Length;
        public readonly ref readonly T Current => ref _span[_index];
    }

    [UnscopedRef]
    public readonly Enumerator GetEnumerator() => new(AsReadOnlySpan());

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
        _count = (byte)items.Length;
        return true;
    }

    public void SetTruncated(ReadOnlySpan<T> items)
    {
        int n = items.Length <= Capacity ? items.Length : Capacity;
        items.Slice(0, n).CopyTo(AsWritableSpan());
        _count = (byte)n;
    }

    public void Clear() => _count = 0;

    public readonly bool Equals(BistroRepeated<T, TBuf> other)
    {
        int cap = Capacity;
        if (_count > cap || other._count > cap)
            return _count == other._count;
        return AsReadOnlySpan().SequenceEqual(other.AsReadOnlySpan());
    }

    public override readonly bool Equals(object? obj)
        => obj is BistroRepeated<T, TBuf> other && Equals(other);

    public override readonly int GetHashCode()
    {
        var hc = new HashCode();
        int n = _count <= Capacity ? _count : Capacity;
        var sp = MemoryMarshal.CreateReadOnlySpan(ref Unsafe.As<TBuf, T>(ref Unsafe.AsRef(in _buffer)), n);
        hc.Add(n);
        for (int i = 0; i < sp.Length; i++)
            hc.Add(sp[i]);
        return hc.ToHashCode();
    }

    public static bool operator ==(BistroRepeated<T, TBuf> left, BistroRepeated<T, TBuf> right) => left.Equals(right);
    public static bool operator !=(BistroRepeated<T, TBuf> left, BistroRepeated<T, TBuf> right) => !left.Equals(right);
}

/// Fixed-capacity byte sequence backed by an <see cref="InlineArrayAttribute"/> buffer.
/// Wraps <see cref="BistroRepeated{Byte, TBuf}"/> with zero heap allocations.
public struct BistroBytes<TBuf> : IEquatable<BistroBytes<TBuf>>
    where TBuf : struct
{
    private BistroRepeated<byte, TBuf> _inner;

    public static int Capacity => BistroRepeated<byte, TBuf>.Capacity;

    public int Count
    {
        readonly get => _inner.Count;
        set => _inner.Count = value;
    }

    [UnscopedRef]
    public ref byte this[int index] => ref _inner[index];

    [UnscopedRef]
    public Span<byte> AsSpan() => _inner.AsSpan();

    [UnscopedRef]
    public readonly ReadOnlySpan<byte> AsReadOnlySpan() => _inner.AsReadOnlySpan();

    [UnscopedRef]
    public Span<byte> AsWritableSpan() => _inner.AsWritableSpan();

    [UnscopedRef]
    public readonly BistroRepeated<byte, TBuf>.Enumerator GetEnumerator() => _inner.GetEnumerator();

    public bool TryAdd(byte value) => _inner.TryAdd(value);

    public bool TrySet(ReadOnlySpan<byte> data) => _inner.TrySet(data);

    public void SetTruncated(ReadOnlySpan<byte> data) => _inner.SetTruncated(data);

    public void Clear() => _inner.Clear();

    public readonly bool Equals(BistroBytes<TBuf> other) => _inner.Equals(other._inner);

    public override readonly bool Equals(object? obj) => obj is BistroBytes<TBuf> other && Equals(other);

    public override readonly int GetHashCode() => _inner.GetHashCode();

    public static bool operator ==(BistroBytes<TBuf> left, BistroBytes<TBuf> right) => left.Equals(right);
    public static bool operator !=(BistroBytes<TBuf> left, BistroBytes<TBuf> right) => !left.Equals(right);
}

/// Fixed-capacity UTF-8 / ASCII string backed by an <see cref="InlineArrayAttribute"/> byte buffer.
/// Wraps <see cref="BistroRepeated{Byte, TBuf}"/> with zero heap allocations during encode/decode.
public struct BistroString<TBuf> : IEquatable<BistroString<TBuf>>
    where TBuf : struct
{
    private BistroRepeated<byte, TBuf> _inner;

    public static int Capacity => BistroRepeated<byte, TBuf>.Capacity;

    public int Count
    {
        readonly get => _inner.Count;
        set => _inner.Count = value;
    }

    [UnscopedRef]
    public ref byte this[int index] => ref _inner[index];

    [UnscopedRef]
    public Span<byte> AsSpan() => _inner.AsSpan();

    [UnscopedRef]
    public readonly ReadOnlySpan<byte> AsReadOnlySpan() => _inner.AsReadOnlySpan();

    [UnscopedRef]
    public Span<byte> AsWritableSpan() => _inner.AsWritableSpan();

    public bool TrySetUtf8(ReadOnlySpan<byte> utf8) => _inner.TrySet(utf8);

    public bool TrySet(ReadOnlySpan<char> text)
    {
        int cap = Capacity;
        int i = 0;
        int totalBytes = 0;
        while (i < text.Length)
        {
            if (Rune.DecodeFromUtf16(text.Slice(i), out Rune rune, out int consumed) != OperationStatus.Done || consumed <= 0)
                return false;
            totalBytes += rune.Utf8SequenceLength;
            if (totalBytes > cap)
                return false;
            i += consumed;
        }
        var status = Utf8.FromUtf16(text, _inner.AsWritableSpan(), out _, out int written, replaceInvalidSequences: false);
        if (status != OperationStatus.Done)
            return false;
        _inner.Count = written;
        return true;
    }

    public bool TrySetTruncated(ReadOnlySpan<char> text)
    {
        int cap = Capacity;
        int i = 0;
        int totalBytes = 0;
        int truncChars = 0;
        while (i < text.Length)
        {
            if (Rune.DecodeFromUtf16(text.Slice(i), out Rune rune, out int consumed) != OperationStatus.Done || consumed <= 0)
                return false;
            totalBytes += rune.Utf8SequenceLength;
            i += consumed;
            if (totalBytes <= cap)
                truncChars = i;
        }
        var status = Utf8.FromUtf16(text.Slice(0, truncChars), _inner.AsWritableSpan(), out _, out int written, replaceInvalidSequences: false);
        if (status != OperationStatus.Done)
            return false;
        _inner.Count = written;
        return true;
    }

    public void Clear() => _inner.Clear();

    public override readonly string ToString() => Encoding.UTF8.GetString(AsReadOnlySpan());

    public readonly bool Equals(BistroString<TBuf> other) => _inner.Equals(other._inner);

    public override readonly bool Equals(object? obj) => obj is BistroString<TBuf> other && Equals(other);

    public override readonly int GetHashCode() => _inner.GetHashCode();

    public static bool operator ==(BistroString<TBuf> left, BistroString<TBuf> right) => left.Equals(right);
    public static bool operator !=(BistroString<TBuf> left, BistroString<TBuf> right) => !left.Equals(right);
}
