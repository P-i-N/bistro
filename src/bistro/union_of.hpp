#pragma once

#include <array>
#include <concepts>
#include <memory>
#include <span>
#include <stddef.h>
#include <stdint.h>
#include <type_traits>
#include <utility>

#include "./base.hpp"
#include "./repeated.hpp"

namespace bistro {

namespace detail {

template <size_t I, typename... Ts>
struct type_at;

template <typename Head, typename... Tail>
struct type_at<0, Head, Tail...>
{
	using type = Head;
};

template <size_t I, typename Head, typename... Tail>
struct type_at<I, Head, Tail...> : type_at<I - 1, Tail...>
{};

template <typename T, typename... Ts>
inline constexpr size_t type_count_v = ( static_cast<size_t>( std::is_same_v<T, Ts> ) + ... + 0 );

template <typename T, typename... Ts>
[[nodiscard]] consteval size_t find_type_index()
{
	constexpr bool match[]{ std::is_same_v<T, Ts>... };
	for ( size_t i = 0; i < sizeof...( Ts ); ++i )
		if ( match[i] )
			return i;
	return sizeof...( Ts );
}

template <typename U, typename... Ts>
[[nodiscard]] consteval size_t find_convertible_index()
{
	using D = std::decay_t<U>;
	if constexpr ( type_count_v<D, Ts...> == 1 )
		return find_type_index<D, Ts...>();
	else if constexpr ( type_count_v<D, Ts...> == 0 )
	{
		constexpr bool conv[]{ ( !std::is_same_v<std::remove_cv_t<Ts>, bool> && std::is_convertible_v<U, Ts> )... };
		size_t found = sizeof...( Ts );
		for ( size_t i = 0; i < sizeof...( Ts ); ++i )
		{
			if ( conv[i] )
			{
				if ( found != sizeof...( Ts ) )
					return sizeof...( Ts );
				found = i;
			}
		}
		return found;
	}
	else
		return sizeof...( Ts );
}

/// Balanced binary-tree union (`O(log K)` depth instead of `O(K)` recursion for up to 255 variants).
template <size_t Start, size_t Count, typename... Ts>
union union_tree
{
	static constexpr size_t Mid = Count / 2;

	struct
	{} empty;
	union_tree<Start, Mid, Ts...> left;
	union_tree<Start + Mid, Count - Mid, Ts...> right;

	constexpr union_tree() noexcept : empty{} {}
	constexpr union_tree( const union_tree& ) = default;
	constexpr union_tree& operator=( const union_tree& ) = default;
	constexpr ~union_tree() = default;

	template <size_t I, typename... Args>
	constexpr auto& emplace_at( Args&&... args )
	{
		if constexpr ( I < Start + Mid )
		{
			std::construct_at( &left );
			return left.template emplace_at<I>( std::forward<Args>( args )... );
		}
		else
		{
			std::construct_at( &right );
			return right.template emplace_at<I>( std::forward<Args>( args )... );
		}
	}

	template <size_t I>
	[[nodiscard]] constexpr auto& at() noexcept
	{
		if constexpr ( I < Start + Mid )
			return left.template at<I>();
		else
			return right.template at<I>();
	}

	template <size_t I>
	[[nodiscard]] constexpr const auto& at() const noexcept
	{
		if constexpr ( I < Start + Mid )
			return left.template at<I>();
		else
			return right.template at<I>();
	}
};

template <size_t Start, typename... Ts>
union union_tree<Start, 1, Ts...>
{
	using Leaf = typename type_at<Start, Ts...>::type;

	struct
	{} empty;
	Leaf value;

	constexpr union_tree() noexcept : empty{} {}
	constexpr union_tree( const union_tree& ) = default;
	constexpr union_tree& operator=( const union_tree& ) = default;
	constexpr ~union_tree() = default;

	template <size_t I, typename... Args>
	constexpr Leaf& emplace_at( Args&&... args )
	{
		std::construct_at( const_cast<std::remove_const_t<Leaf>*>( &value ), std::forward<Args>( args )... );
		return value;
	}

	template <size_t I>
	[[nodiscard]] constexpr Leaf& at() noexcept
	{
		return value;
	}

	template <size_t I>
	[[nodiscard]] constexpr const Leaf& at() const noexcept
	{
		return value;
	}
};

template <typename... Ts>
using union_storage = union_tree<0, sizeof...( Ts ), Ts...>;

} // namespace detail

////////////////////////////////////////////////////////////////////////////////

/// Compile-time tag wrapper for a `bistro::union_of` variant enumerator.
template <auto TagVal>
struct union_tag : std::integral_constant<decltype( TagVal ), TagVal>
{};

template <auto TagVal>
inline constexpr union_tag<TagVal> tag_v{};

/// Catch-all parameter tag for `bistro::match` fallback arms (`[]( bistro::otherwise_t ) { ... }`).
struct otherwise_t
{};

inline constexpr otherwise_t otherwise{};

/// Fixed-layout tagged union whose active variant is selected by `Tag`
/// (`0..sizeof...(Ts) - 1` in declaration order). Always holds an active
/// variant (default-initialized to variant 0). Does not allocate.
template <typename Tag, typename... Ts>
struct union_of
{
	static_assert( std::is_enum_v<Tag>, "bistro::union_of Tag must be an enum" );
	static_assert( sizeof...( Ts ) > 0, "bistro::union_of must have at least one variant" );
	static_assert( ( std::is_trivially_destructible_v<Ts> && ... ),
	               "bistro::union_of variants must be trivially destructible" );

	using tag_type = Tag;
	static constexpr size_t variant_count = sizeof...( Ts );

	template <size_t I>
		requires( I < sizeof...( Ts ) )
	using variant_t = typename detail::type_at<I, Ts...>::type;

	template <Tag TVal>
		requires( static_cast<size_t>( TVal ) < sizeof...( Ts ) )
	using variant_for_t = variant_t<static_cast<size_t>( TVal )>;

	constexpr union_of() noexcept( std::is_nothrow_default_constructible_v<variant_t<0>> )
	{
		emplace<0>();
	}

	constexpr union_of( const union_of& ) = default;
	constexpr union_of( union_of&& ) = default;
	constexpr union_of& operator=( const union_of& ) = default;
	constexpr union_of& operator=( union_of&& ) = default;
	constexpr ~union_of() = default;

	template <size_t I, typename... Args>
		requires( I < sizeof...( Ts ) && std::is_constructible_v<variant_t<I>, Args...> )
	constexpr explicit union_of( std::in_place_index_t<I>, Args&&... args )
	{
		emplace<I>( std::forward<Args>( args )... );
	}

	template <Tag TVal, typename... Args>
		requires( static_cast<size_t>( TVal ) < sizeof...( Ts ) && std::is_constructible_v<variant_for_t<TVal>, Args...> )
	constexpr explicit union_of( union_tag<TVal>, Args&&... args )
	{
		emplace<static_cast<size_t>( TVal )>( std::forward<Args>( args )... );
	}

	template <typename U>
		requires( !std::is_base_of_v<union_of, std::decay_t<U>> &&
		          detail::find_convertible_index<U, Ts...>() < sizeof...( Ts ) )
	constexpr union_of( U&& value )
	{
		emplace<detail::find_convertible_index<U, Ts...>()>( std::forward<U>( value ) );
	}

	template <typename U>
		requires( !std::is_base_of_v<union_of, std::decay_t<U>> &&
		          detail::find_convertible_index<U, Ts...>() < sizeof...( Ts ) )
	constexpr union_of& operator=( U&& value )
	{
		emplace<detail::find_convertible_index<U, Ts...>()>( std::forward<U>( value ) );
		return *this;
	}

	template <Tag TVal, typename... Args>
		requires( static_cast<size_t>( TVal ) < sizeof...( Ts ) && std::is_constructible_v<variant_for_t<TVal>, Args...> )
	[[nodiscard]] static constexpr union_of make( Args&&... args )
	{
		return union_of( union_tag<TVal>{}, std::forward<Args>( args )... );
	}

	[[nodiscard]] constexpr Tag tag() const noexcept { return _tag; }
	[[nodiscard]] constexpr size_t index() const noexcept { return static_cast<size_t>( _tag ); }

	template <size_t I, typename... Args>
		requires( I < sizeof...( Ts ) && std::is_constructible_v<variant_t<I>, Args...> )
	constexpr variant_t<I>& emplace( Args&&... args )
	{
		using V = std::remove_const_t<variant_t<I>>;
		if constexpr ( sizeof...( Args ) > 0 && std::is_move_constructible_v<V> && std::is_constructible_v<V, Args...> )
		{
			V tmp( std::forward<Args>( args )... );
			variant_t<I>& slot = _storage.template emplace_at<I>( std::move( tmp ) );
			_tag = static_cast<Tag>( I );
			return slot;
		}
		else
		{
			variant_t<I>& slot = _storage.template emplace_at<I>( std::forward<Args>( args )... );
			_tag = static_cast<Tag>( I );
			return slot;
		}
	}

	template <Tag TVal, typename... Args>
		requires( static_cast<size_t>( TVal ) < sizeof...( Ts ) && std::is_constructible_v<variant_for_t<TVal>, Args...> )
	constexpr variant_for_t<TVal>& emplace( Args&&... args )
	{
		return emplace<static_cast<size_t>( TVal )>( std::forward<Args>( args )... );
	}

	template <typename T, typename... Args>
		requires( detail::type_count_v<T, Ts...> == 1 && std::is_constructible_v<T, Args...> )
	constexpr T& emplace( Args&&... args )
	{
		return emplace<detail::find_type_index<T, Ts...>()>( std::forward<Args>( args )... );
	}

	template <size_t I>
		requires( I < sizeof...( Ts ) )
	[[nodiscard]] constexpr variant_t<I>* get_if() noexcept
	{
		return index() == I ? &_storage.template at<I>() : nullptr;
	}

	template <size_t I>
		requires( I < sizeof...( Ts ) )
	[[nodiscard]] constexpr const variant_t<I>* get_if() const noexcept
	{
		return index() == I ? &_storage.template at<I>() : nullptr;
	}

	template <Tag TVal>
		requires( static_cast<size_t>( TVal ) < sizeof...( Ts ) )
	[[nodiscard]] constexpr variant_for_t<TVal>* get_if() noexcept
	{
		return get_if<static_cast<size_t>( TVal )>();
	}

	template <Tag TVal>
		requires( static_cast<size_t>( TVal ) < sizeof...( Ts ) )
	[[nodiscard]] constexpr const variant_for_t<TVal>* get_if() const noexcept
	{
		return get_if<static_cast<size_t>( TVal )>();
	}

	template <typename T>
		requires( detail::type_count_v<T, Ts...> == 1 )
	[[nodiscard]] constexpr T* get_if() noexcept
	{
		return get_if<detail::find_type_index<T, Ts...>()>();
	}

	template <typename T>
		requires( detail::type_count_v<T, Ts...> == 1 )
	[[nodiscard]] constexpr const T* get_if() const noexcept
	{
		return get_if<detail::find_type_index<T, Ts...>()>();
	}

	template <size_t I>
		requires( I < sizeof...( Ts ) )
	[[nodiscard]] constexpr bool holds() const noexcept
	{
		return index() == I;
	}

	template <Tag TVal>
		requires( static_cast<size_t>( TVal ) < sizeof...( Ts ) )
	[[nodiscard]] constexpr bool holds() const noexcept
	{
		return _tag == TVal;
	}

	template <typename T>
		requires( detail::type_count_v<T, Ts...> == 1 )
	[[nodiscard]] constexpr bool holds() const noexcept
	{
		return holds<detail::find_type_index<T, Ts...>()>();
	}

	[[nodiscard]] constexpr bool operator==( const union_of& other ) const
	{
		if ( _tag != other._tag )
			return false;
		return equal_switch<0>( index(), other );
	}

private:
	friend struct detail::union_access;
	friend struct detail::match_access;

	template <size_t Base>
	[[nodiscard]] constexpr bool equal_switch( size_t idx, const union_of& other ) const
	{
		constexpr size_t N = sizeof...( Ts );
		switch ( idx )
		{
			case Base + 0:
				if constexpr ( Base + 0 < N )
					return _storage.template at<Base + 0>() == other._storage.template at<Base + 0>();
				[[fallthrough]];
			case Base + 1:
				if constexpr ( Base + 1 < N )
					return _storage.template at<Base + 1>() == other._storage.template at<Base + 1>();
				[[fallthrough]];
			case Base + 2:
				if constexpr ( Base + 2 < N )
					return _storage.template at<Base + 2>() == other._storage.template at<Base + 2>();
				[[fallthrough]];
			case Base + 3:
				if constexpr ( Base + 3 < N )
					return _storage.template at<Base + 3>() == other._storage.template at<Base + 3>();
				[[fallthrough]];
			case Base + 4:
				if constexpr ( Base + 4 < N )
					return _storage.template at<Base + 4>() == other._storage.template at<Base + 4>();
				[[fallthrough]];
			case Base + 5:
				if constexpr ( Base + 5 < N )
					return _storage.template at<Base + 5>() == other._storage.template at<Base + 5>();
				[[fallthrough]];
			case Base + 6:
				if constexpr ( Base + 6 < N )
					return _storage.template at<Base + 6>() == other._storage.template at<Base + 6>();
				[[fallthrough]];
			case Base + 7:
				if constexpr ( Base + 7 < N )
					return _storage.template at<Base + 7>() == other._storage.template at<Base + 7>();
				[[fallthrough]];
			default:
				if constexpr ( Base + 8 < N )
					return equal_switch<Base + 8>( idx, other );
				else
					return false;
		}
	}

	detail::union_storage<Ts...> _storage;
	Tag _tag = static_cast<Tag>( 0 );
};

////////////////////////////////////////////////////////////////////////////////

template <auto TagOrIndex, typename Tag, typename... Ts>
	requires( std::is_same_v<decltype( TagOrIndex ), Tag> || std::is_convertible_v<decltype( TagOrIndex ), size_t> )
[[nodiscard]] constexpr auto* get_if( union_of<Tag, Ts...>* value ) noexcept
{
	return value != nullptr ? value->template get_if<static_cast<size_t>( TagOrIndex )>() : nullptr;
}

template <auto TagOrIndex, typename Tag, typename... Ts>
	requires( std::is_same_v<decltype( TagOrIndex ), Tag> || std::is_convertible_v<decltype( TagOrIndex ), size_t> )
[[nodiscard]] constexpr auto* get_if( const union_of<Tag, Ts...>* value ) noexcept
{
	return value != nullptr ? value->template get_if<static_cast<size_t>( TagOrIndex )>() : nullptr;
}

template <typename T, typename Tag, typename... Ts>
[[nodiscard]] constexpr T* get_if( union_of<Tag, Ts...>* value ) noexcept
{
	return value != nullptr ? value->template get_if<T>() : nullptr;
}

template <typename T, typename Tag, typename... Ts>
[[nodiscard]] constexpr const T* get_if( const union_of<Tag, Ts...>* value ) noexcept
{
	return value != nullptr ? value->template get_if<T>() : nullptr;
}

template <auto TagOrIndex, typename Tag, typename... Ts>
	requires( std::is_same_v<decltype( TagOrIndex ), Tag> || std::is_convertible_v<decltype( TagOrIndex ), size_t> )
[[nodiscard]] constexpr bool holds_alternative( const union_of<Tag, Ts...>& value ) noexcept
{
	return value.template holds<static_cast<size_t>( TagOrIndex )>();
}

template <typename T, typename Tag, typename... Ts>
[[nodiscard]] constexpr bool holds_alternative( const union_of<Tag, Ts...>& value ) noexcept
{
	return value.template holds<T>();
}

////////////////////////////////////////////////////////////////////////////////

namespace detail {

struct union_access
{
	template <typename U>
	[[nodiscard]] static consteval uint16_t tag_offset() noexcept
	{
		static_assert( sizeof( decltype( U::_storage ) ) <= UINT16_MAX,
		               "bistro: union payload exceeds 65535-byte compact descriptor limit" );
		return static_cast<uint16_t>( sizeof( decltype( U::_storage ) ) );
	}
};

template <typename Tag, typename... Ts>
union_of<Tag, Ts...> deduce_union_base( const union_of<Tag, Ts...>& );

template <typename T>
inline constexpr bool is_union_of = false;
template <typename Tag, typename... Ts>
inline constexpr bool is_union_of<union_of<Tag, Ts...>> = true;

template <typename T>
concept union_derived = !is_union_of<std::remove_cvref_t<T>> && requires( const std::remove_cvref_t<T>& u ) {
	deduce_union_base( u );
};

struct match_access
{
	template <size_t I, typename Union>
	[[nodiscard]] static constexpr decltype( auto ) slot( Union&& value ) noexcept
	{
		return std::forward_like<Union>( value._storage.template at<I>() );
	}
};

template <typename Union, size_t I>
using match_arg_t = decltype( match_access::slot<I>( std::declval<Union>() ) );

template <typename Union, size_t I>
using match_tag_t = union_tag<static_cast<typename std::remove_cvref_t<Union>::tag_type>( I )>;

template <typename T, typename U>
inline constexpr bool is_view_of = false;
template <size_t N>
inline constexpr bool is_view_of<bytes<N>, std::span<const uint8_t>> = true;
template <size_t N>
inline constexpr bool is_view_of<string<N>, std::string_view> = true;
template <typename T, size_t N>
inline constexpr bool is_view_of<repeated<T, N>, std::span<const T>> = true;
template <typename T, size_t N>
inline constexpr bool is_view_of<std::array<T, N>, std::span<const T>> = true;

template <typename T, typename U>
[[nodiscard]] consteval bool same_or_view()
{
	if constexpr ( std::same_as<T, U> )
		return true;
	else if constexpr ( is_standard_integer<T>() && is_standard_integer<U>() )
		return std::is_signed_v<T> == std::is_signed_v<U> &&
		       ( sizeof( T ) == sizeof( U ) || ( sizeof( T ) < 4 && sizeof( U ) == 4 ) );
	else
		return is_view_of<T, U>;
}

template <typename Ref>
struct strict_arg
{
	using value_type = std::remove_cvref_t<Ref>;

	template <typename U>
		requires( ( std::is_const_v<std::remove_reference_t<Ref>> || !std::same_as<std::remove_cvref_t<U>, value_type> ) &&
		          same_or_view<value_type, std::remove_cvref_t<U>>() && std::convertible_to<Ref, U> )
	operator U() const noexcept;

	template <typename U>
		requires( std::same_as<std::remove_cvref_t<U>, value_type> && std::convertible_to<Ref, U&> )
	operator U&() const noexcept;

	template <typename U>
		requires( std::same_as<std::remove_cvref_t<U>, value_type> && !std::is_lvalue_reference_v<Ref> &&
		          std::convertible_to<Ref, U&&> )
	operator U&&() const noexcept;
};

template <typename F>
[[nodiscard]] consteval bool is_otherwise_arm()
{
	return std::invocable<F, otherwise_t> && std::invocable<F, strict_arg<otherwise_t&&>>;
}

template <typename F, typename Union, size_t I>
[[nodiscard]] consteval bool tag_only_accepts()
{
	using slot_t = std::remove_cvref_t<match_arg_t<Union, I>>;
	using tag_t = match_tag_t<Union, I>;
	if constexpr ( !std::same_as<slot_t, unit> )
		return false;
	else
		return std::invocable<F, tag_t> && std::invocable<F, strict_arg<tag_t&&>>;
}

template <typename F, typename Union, size_t I>
[[nodiscard]] consteval bool tagged_accepts()
{
	using tag_t = match_tag_t<Union, I>;
	using arg_t = match_arg_t<Union, I>;
	return std::invocable<F, tag_t, arg_t> &&
	       std::invocable<F, strict_arg<tag_t&&>, strict_arg<arg_t>>;
}

template <typename F, typename Union, size_t I>
[[nodiscard]] consteval bool plain_accepts()
{
	using arg_t = match_arg_t<Union, I>;
	return std::invocable<F, arg_t> && std::invocable<F, strict_arg<arg_t>>;
}

template <typename F, typename Union, size_t I>
[[nodiscard]] consteval bool accepts_variant()
{
	if constexpr ( is_otherwise_arm<F>() )
		return false;
	else
		return tag_only_accepts<F, Union, I>() || tagged_accepts<F, Union, I>() || plain_accepts<F, Union, I>();
}

enum class match_check : uint8_t
{
	OK,
	AMBIGUOUS,
	UNUSED,
	UNHANDLED,
};

template <size_t I, typename Union, typename... Fs>
inline constexpr std::array<bool, sizeof...( Fs )> variant_row_v{ accepts_variant<Fs, Union, I>()... };

template <typename Union, typename... Fs, size_t... Is>
[[nodiscard]] consteval match_check check_match_impl( std::index_sequence<Is...> )
{
	constexpr size_t state_n = sizeof...( Is );
	constexpr size_t fn_n = sizeof...( Fs );
	if constexpr ( fn_n == 0 )
	{
		return match_check::UNHANDLED;
	}
	else
	{
		constexpr bool is_fallback[]{ is_otherwise_arm<Fs>()... };
		constexpr std::array<bool, fn_n> matrix[state_n]{ variant_row_v<Is, Union, Fs...>... };

		size_t fallback_count = 0;
		for ( size_t j = 0; j < fn_n; ++j )
		{
			if ( is_fallback[j] )
			{
				++fallback_count;
				continue;
			}
			size_t matches = 0;
			for ( size_t i = 0; i < state_n; ++i )
				matches += matrix[i][j] ? 1u : 0u;
			if ( matches > 1 )
				return match_check::AMBIGUOUS;
			if ( matches == 0 )
				return match_check::UNUSED;
		}
		if ( fallback_count > 1 )
			return match_check::AMBIGUOUS;

		size_t unhandled = 0;
		for ( size_t i = 0; i < state_n; ++i )
		{
			size_t matches = 0;
			for ( size_t j = 0; j < fn_n; ++j )
				matches += matrix[i][j] ? 1u : 0u;
			if ( matches > 1 )
				return match_check::AMBIGUOUS;
			if ( matches == 0 )
				++unhandled;
		}

		if ( fallback_count == 1 )
			return unhandled == 0 ? match_check::UNUSED : match_check::OK;
		return unhandled > 0 ? match_check::UNHANDLED : match_check::OK;
	}
}

template <typename Union, typename... Fs>
[[nodiscard]] consteval match_check check_match()
{
	return check_match_impl<Union, Fs...>( std::make_index_sequence<std::remove_cvref_t<Union>::variant_count>{} );
}

template <size_t I, typename Union, typename... Fs>
[[nodiscard]] consteval size_t matched_fn_index()
{
	constexpr bool ok[]{ accepts_variant<Fs, Union, I>()... };
	for ( size_t j = 0; j < sizeof...( Fs ); ++j )
		if ( ok[j] )
			return j;
	constexpr bool fb[]{ is_otherwise_arm<Fs>()... };
	for ( size_t j = 0; j < sizeof...( Fs ); ++j )
		if ( fb[j] )
			return j;
	return 0;
}

template <size_t J, typename Head, typename... Tail>
[[nodiscard]] constexpr decltype( auto ) pack_at( Head&& head, Tail&&... tail ) noexcept
{
	if constexpr ( J == 0 )
	{
		( static_cast<void>( tail ), ... );
		return std::forward<Head>( head );
	}
	else
	{
		static_cast<void>( head );
		return pack_at<J - 1>( std::forward<Tail>( tail )... );
	}
}

template <size_t I, typename Union, typename F>
constexpr decltype( auto ) invoke_match_variant( Union&& value, F&& fn )
{
	if constexpr ( is_otherwise_arm<F>() )
	{
		static_cast<void>( value );
		return std::forward<F>( fn )( otherwise_t{} );
	}
	else if constexpr ( tag_only_accepts<F, Union, I>() )
	{
		static_cast<void>( value );
		return std::forward<F>( fn )( match_tag_t<Union, I>{} );
	}
	else if constexpr ( tagged_accepts<F, Union, I>() )
	{
		return std::forward<F>( fn )( match_tag_t<Union, I>{}, match_access::slot<I>( std::forward<Union>( value ) ) );
	}
	else
	{
		return std::forward<F>( fn )( match_access::slot<I>( std::forward<Union>( value ) ) );
	}
}

template <size_t I, typename Union, typename... Fs>
constexpr decltype( auto ) dispatch_variant( Union&& value, Fs&&... fns )
{
	constexpr size_t j = matched_fn_index<I, Union, Fs...>();
	return invoke_match_variant<I>( std::forward<Union>( value ), pack_at<j>( std::forward<Fs>( fns )... ) );
}

template <size_t I, typename Union, typename... Fs>
using variant_return_t = decltype( dispatch_variant<I>( std::declval<Union>(), std::declval<Fs>()... ) );

template <typename A, typename B>
[[nodiscard]] consteval bool same_return_type()
{
	if constexpr ( std::same_as<A, B> )
		return true;
	else if constexpr ( is_standard_integer<A>() && is_standard_integer<B>() && !std::is_const_v<A> &&
	                    !std::is_const_v<B> )
		return std::is_signed_v<A> == std::is_signed_v<B> && sizeof( A ) == sizeof( B );
	else
		return false;
}

template <typename Union, typename... Fs, size_t... Is>
[[nodiscard]] consteval bool check_match_return_impl( std::index_sequence<Is...> )
{
	using R0 = variant_return_t<0, Union, Fs...>;
	return ( same_return_type<R0, variant_return_t<Is, Union, Fs...>>() && ... );
}

template <typename Union, typename... Fs>
[[nodiscard]] consteval bool check_match_return()
{
	return check_match_return_impl<Union, Fs...>(
	  std::make_index_sequence<std::remove_cvref_t<Union>::variant_count>{} );
}

template <typename Union, typename... Fs, size_t... Is>
consteval auto deduce_match_return( std::index_sequence<Is...> ) -> typename std::conditional_t<
  ( std::same_as<variant_return_t<0, Union, Fs...>, variant_return_t<Is, Union, Fs...>> && ... ),
  std::type_identity<variant_return_t<0, Union, Fs...>>,
  std::common_type<variant_return_t<Is, Union, Fs...>...>>::type;

template <typename Union, typename... Fs>
using match_return_t =
  decltype( deduce_match_return<Union, Fs...>( std::make_index_sequence<std::remove_cvref_t<Union>::variant_count>{} ) );

template <size_t Base, typename Union, typename... Fs>
constexpr match_return_t<Union, Fs...> dispatch_match_switch( size_t idx, Union&& value, Fs&&... fns )
{
	constexpr size_t N = std::remove_cvref_t<Union>::variant_count;
	switch ( idx )
	{
		case Base + 0:
			if constexpr ( Base + 0 < N )
				return dispatch_variant<Base + 0>( std::forward<Union>( value ), std::forward<Fs>( fns )... );
			[[fallthrough]];
		case Base + 1:
			if constexpr ( Base + 1 < N )
				return dispatch_variant<Base + 1>( std::forward<Union>( value ), std::forward<Fs>( fns )... );
			[[fallthrough]];
		case Base + 2:
			if constexpr ( Base + 2 < N )
				return dispatch_variant<Base + 2>( std::forward<Union>( value ), std::forward<Fs>( fns )... );
			[[fallthrough]];
		case Base + 3:
			if constexpr ( Base + 3 < N )
				return dispatch_variant<Base + 3>( std::forward<Union>( value ), std::forward<Fs>( fns )... );
			[[fallthrough]];
		case Base + 4:
			if constexpr ( Base + 4 < N )
				return dispatch_variant<Base + 4>( std::forward<Union>( value ), std::forward<Fs>( fns )... );
			[[fallthrough]];
		case Base + 5:
			if constexpr ( Base + 5 < N )
				return dispatch_variant<Base + 5>( std::forward<Union>( value ), std::forward<Fs>( fns )... );
			[[fallthrough]];
		case Base + 6:
			if constexpr ( Base + 6 < N )
				return dispatch_variant<Base + 6>( std::forward<Union>( value ), std::forward<Fs>( fns )... );
			[[fallthrough]];
		case Base + 7:
			if constexpr ( Base + 7 < N )
				return dispatch_variant<Base + 7>( std::forward<Union>( value ), std::forward<Fs>( fns )... );
			[[fallthrough]];
		default:
			if constexpr ( Base + 8 < N )
				return dispatch_match_switch<Base + 8>( idx, std::forward<Union>( value ), std::forward<Fs>( fns )... );
			else
				std::unreachable();
	}
}

} // namespace detail

////////////////////////////////////////////////////////////////////////////////

/// Calls the callable in `fns` that matches the active variant of `value` and
/// returns its result. All callables must return the same type. Use
/// `(bistro::union_tag<Tag::X>, value)` to disambiguate duplicate types,
/// `(bistro::union_tag<Tag::X>)` for `bistro::unit` variants, or
/// `(bistro::otherwise_t)` for an explicit fallback arm.
template <typename Union, typename... Fs>
	requires detail::is_union_of<std::remove_cvref_t<Union>>
constexpr decltype( auto ) match( Union&& value, Fs&&... fns )
{
	constexpr detail::match_check status = detail::check_match<Union, Fs...>();
	if constexpr ( status == detail::match_check::AMBIGUOUS )
		static_assert( status == detail::match_check::OK,
		               "bistro: match_ambiguous: each variant must match a single callable" );
	else if constexpr ( status == detail::match_check::UNUSED )
		static_assert( status == detail::match_check::OK,
		               "bistro: match_unused: a callable in bistro::match matches no variant" );
	else if constexpr ( status == detail::match_check::UNHANDLED )
		static_assert( status == detail::match_check::OK,
		               "bistro: match_unhandled: bistro::match requires a callable for each variant" );
	else if constexpr ( !detail::check_match_return<Union, Fs...>() )
		static_assert( detail::check_match_return<Union, Fs...>(),
		               "bistro: match_return_type: all callables in bistro::match must return the same type" );
	else
		return detail::dispatch_match_switch<0>( value.index(), std::forward<Union>( value ), std::forward<Fs>( fns )... );
}

/// Overload that accepts a generated union type inheriting from `bistro::union_of`.
template <typename Derived, typename... Fs>
	requires detail::union_derived<Derived>
constexpr decltype( auto ) match( Derived&& value, Fs&&... fns )
{
	using base_t = decltype( detail::deduce_union_base( value ) );
	using base_ref_t = decltype( std::forward_like<Derived>( std::declval<base_t>() ) );
	return match( static_cast<base_ref_t>( value ), std::forward<Fs>( fns )... );
}

} // namespace bistro
