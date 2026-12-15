using System;

namespace Bistro;

/// Error codes returned by BISTRO encoders and decoders.
public enum BistroError : byte
{
    Ok = 0,
    BufferTooSmall,
    OutOfRange,
    UnexpectedEof,
    InvalidPadding,
    InvalidEnum,
    InvalidTag,
    InvalidLength,
    InvalidVarint,
    InvalidConstant,
}

/// Codec contract implemented by generated BISTRO structs, messages, and unions.
public interface IBistroCodec<TSelf>
    where TSelf : struct, IBistroCodec<TSelf>
{
    BistroError Encode(Span<byte> dest, out int bytesWritten);
    static abstract BistroError Decode(ReadOnlySpan<byte> src, out TSelf value, out int bytesRead);
}

/// Convenience entry points for encoding and decoding any <see cref="IBistroCodec{TSelf}"/>.
public static class BistroCodec
{
    public static BistroError Encode<T>(T value, Span<byte> dest, out int bytesWritten)
        where T : struct, IBistroCodec<T>
        => value.Encode(dest, out bytesWritten);

    public static BistroError Decode<T>(ReadOnlySpan<byte> src, out T value, out int bytesRead)
        where T : struct, IBistroCodec<T>
        => T.Decode(src, out value, out bytesRead);
}
