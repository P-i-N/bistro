#pragma once

#include <algorithm>
#include <array>
#include <memory>
#include <span>
#include <stddef.h>
#include <stdint.h>
#include <string_view>
#include <type_traits>
#include <utility>

#include "./base.hpp"

namespace bistro {

/// Fixed-capacity sequence that keeps up to `N` items inline. Does not allocate.
template <typename T, size_t N>
struct repeated
{
	static_assert( N >= 1 && N <= detail::kMaxArrayBound, "bistro::repeated capacity must be in 1..254" );
	static constexpr size_t max_size = N;

	constexpr repeated() noexcept( std::is_nothrow_default_constructible_v<T> ) = default;

	template <size_t M>
		requires( M <= N )
	constexpr repeated( const T ( &items )[M] ) : _count( static_cast<count_type>( M ) )
	{
		std::copy_n( items, M, _items.data() );
	}

	template <size_t M>
		requires( M <= N )
	constexpr repeated( const std::array<T, M>& items ) : _count( static_cast<count_type>( M ) )
	{
		std::copy_n( items.data(), M, _items.data() );
	}

	[[nodiscard]] constexpr size_t size() const noexcept { return _count; }
	[[nodiscard]] constexpr size_t capacity() const noexcept { return N; }
	[[nodiscard]] constexpr bool empty() const noexcept { return _count == 0; }

	[[nodiscard]] constexpr T* data() noexcept { return _items.data(); }
	[[nodiscard]] constexpr const T* data() const noexcept { return _items.data(); }

	[[nodiscard]] constexpr T* begin() noexcept { return _items.data(); }
	[[nodiscard]] constexpr T* end() noexcept { return _items.data() + _count; }
	[[nodiscard]] constexpr const T* begin() const noexcept { return _items.data(); }
	[[nodiscard]] constexpr const T* end() const noexcept { return _items.data() + _count; }

	/// `index` must be less than `size()`.
	[[nodiscard]] constexpr T& operator[]( size_t index ) noexcept { return _items[index]; }
	[[nodiscard]] constexpr const T& operator[]( size_t index ) const noexcept { return _items[index]; }

	/// Sequence must not be `empty()`.
	[[nodiscard]] constexpr T& front() noexcept { return _items[0]; }
	[[nodiscard]] constexpr const T& front() const noexcept { return _items[0]; }
	[[nodiscard]] constexpr T& back() noexcept { return _items[_count - 1u]; }
	[[nodiscard]] constexpr const T& back() const noexcept { return _items[_count - 1u]; }

	[[nodiscard]] constexpr std::span<T> span() noexcept { return { _items.data(), _count }; }
	[[nodiscard]] constexpr std::span<const T> span() const noexcept { return { _items.data(), _count }; }
	[[nodiscard]] constexpr operator std::span<const T>() const noexcept { return span(); }

	/// Appends `item`; returns `false` without modifying the sequence when full.
	[[nodiscard]] constexpr bool push_back( const T& item )
	{
		if ( _count == N )
			return false;

		_items[_count++] = item;
		return true;
	}

	/// Constructs an element directly in-place at the end; returns `nullptr` when full.
	template <typename... Args>
		requires std::is_constructible_v<T, Args...>
	[[nodiscard]] constexpr T* emplace_back( Args&&... args )
	{
		if ( _count == N )
			return nullptr;

		T* slot = std::construct_at( &_items[_count], std::forward<Args>( args )... );
		++_count;
		return slot;
	}

	/// Removes the last element when non-empty.
	constexpr void pop_back() noexcept
	{
		if ( _count > 0 )
			--_count;
	}

	/// Resizes to `new_size` (`<= N`), value-initializing any newly exposed elements.
	[[nodiscard]] constexpr bool resize( size_t new_size )
		requires std::is_default_constructible_v<T>
	{
		if ( new_size > N )
			return false;
		for ( size_t i = _count; i < new_size; ++i )
			std::construct_at( &_items[i] );
		_count = static_cast<count_type>( new_size );
		return true;
	}

	/// Copies `items` into the buffer. Returns `false` without changing the buffer when `items.size() > N`.
	[[nodiscard]] constexpr bool assign( std::span<const T> items )
	{
		if ( items.size() > N )
			return false;

		std::copy_n( items.data(), items.size(), _items.data() );
		_count = static_cast<count_type>( items.size() );
		return true;
	}

	/// Copies up to `N` items from `items`, truncating any excess.
	constexpr void assign_truncated( std::span<const T> items )
	{
		const size_t n = items.size() < N ? items.size() : N;
		std::copy_n( items.data(), n, _items.data() );
		_count = static_cast<count_type>( n );
	}

	constexpr void clear() noexcept { _count = 0; }

	template <size_t M>
	[[nodiscard]] constexpr bool operator==( const repeated<T, M>& other ) const
	{
		return _count == other.size() && std::equal( begin(), end(), other.begin() );
	}

	[[nodiscard]] friend constexpr bool operator==( const repeated& a, std::span<const T> b )
	{
		return a.size() == b.size() && std::equal( a.begin(), a.end(), b.begin() );
	}

protected:
	using count_type = uint8_t;

	std::array<T, N> _items{};
	count_type _count = 0;
};

/// Fixed-capacity byte sequence that keeps up to `N` bytes inline. Does not allocate.
template <size_t N>
struct bytes : repeated<uint8_t, N>
{
	using base_type = repeated<uint8_t, N>;
	using base_type::base_type;

	template <size_t M>
	[[nodiscard]] constexpr bool operator==( const bytes<M>& other ) const noexcept
	{
		return this->size() == other.size() && std::equal( this->begin(), this->end(), other.begin() );
	}

	[[nodiscard]] friend constexpr bool operator==( const bytes& a, std::span<const uint8_t> b ) noexcept
	{
		return a.size() == b.size() && std::equal( a.begin(), a.end(), b.begin() );
	}
};

/// Fixed-capacity UTF-8 / ASCII string that keeps up to `N` bytes inline. Does not allocate.
template <size_t N>
struct string : repeated<char, N>
{
	using base_type = repeated<char, N>;
	using base_type::base_type;

	constexpr string() noexcept = default;

	template <size_t M>
		requires( M >= 1 && M - 1 <= N )
	constexpr string( const char ( &lit )[M] ) noexcept
	{
		size_t n = 0;
		while ( n + 1u < M && lit[n] != '\0' )
			++n;
		std::copy_n( lit, n, this->_items.data() );
		this->_count = static_cast<typename base_type::count_type>( n );
	}

	[[nodiscard]] constexpr std::string_view view() const noexcept { return { this->data(), this->size() }; }
	[[nodiscard]] constexpr operator std::string_view() const noexcept { return view(); }

	[[nodiscard]] constexpr bool assign( std::string_view sv ) noexcept
	{
		if ( sv.size() > N )
			return false;
		std::copy_n( sv.data(), sv.size(), this->_items.data() );
		this->_count = static_cast<typename base_type::count_type>( sv.size() );
		return true;
	}

	/// Copies `sv` into the buffer, truncating to `<= N` bytes on a UTF-8 codepoint boundary.
	/// Returns `false` without modifying the string if `sv` is not valid UTF-8.
	constexpr bool assign_truncated( std::string_view sv ) noexcept
	{
		size_t i = 0;
		size_t cut = 0;
		uint32_t cp = 0;
		while ( i < sv.size() )
		{
			if ( !detail::utf8_next_cp( sv.data(), sv.size(), i, cp ) )
				return false;
			if ( i <= N )
				cut = i;
		}
		std::copy_n( sv.data(), cut, this->_items.data() );
		this->_count = static_cast<typename base_type::count_type>( cut );
		return true;
	}

	template <size_t M>
	[[nodiscard]] constexpr bool operator==( const string<M>& other ) const noexcept
	{
		return view() == other.view();
	}

	[[nodiscard]] friend constexpr bool operator==( const string& a, std::string_view b ) noexcept
	{
		return a.view() == b;
	}
};

} // namespace bistro
