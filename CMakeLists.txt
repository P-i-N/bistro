cmake_minimum_required(VERSION 3.25)
project(bistro VERSION 1.0.0 LANGUAGES CXX)

set(CMAKE_CXX_EXTENSIONS OFF)

option(BISTRO_TESTS "Build the BISTRO tests" ${PROJECT_IS_TOP_LEVEL})
option(BISTRO_INSTALL "Generate install targets for BISTRO" ${PROJECT_IS_TOP_LEVEL})

add_library(bistro INTERFACE)
add_library(bistro::bistro ALIAS bistro)
target_include_directories(bistro INTERFACE
    $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/src>
    $<INSTALL_INTERFACE:include>
)
target_compile_features(bistro INTERFACE cxx_std_23)

include(${CMAKE_CURRENT_SOURCE_DIR}/cmake/bistroHelpers.cmake)

if(BISTRO_INSTALL)
    include(GNUInstallDirs)
    include(CMakePackageConfigHelpers)

    install(TARGETS bistro EXPORT bistroTargets)
    install(DIRECTORY src/bistro DESTINATION ${CMAKE_INSTALL_INCLUDEDIR})
    install(PROGRAMS tools/bistroc.py
            DESTINATION ${CMAKE_INSTALL_DATADIR}/bistro)
    install(FILES tools/bistroc_generator_cpp.py
                  tools/bistroc_generator_csharp.py
                  tools/bistroc_generator_js.py
                  tools/bistroc_generator_markdown.py
                  tools/bistroc_generator_python.py
            DESTINATION ${CMAKE_INSTALL_DATADIR}/bistro)
    install(FILES cmake/bistroHelpers.cmake
            DESTINATION ${CMAKE_INSTALL_LIBDIR}/cmake/bistro)
    install(EXPORT bistroTargets
            FILE bistroTargets.cmake
            NAMESPACE bistro::
            DESTINATION ${CMAKE_INSTALL_LIBDIR}/cmake/bistro)

    write_basic_package_version_file(
        ${CMAKE_CURRENT_BINARY_DIR}/bistroConfigVersion.cmake
        VERSION ${PROJECT_VERSION}
        COMPATIBILITY SameMajorVersion
    )
    file(WRITE ${CMAKE_CURRENT_BINARY_DIR}/bistroConfig.cmake
        "include(\"\${CMAKE_CURRENT_LIST_DIR}/bistroTargets.cmake\")\n"
        "include(\"\${CMAKE_CURRENT_LIST_DIR}/bistroHelpers.cmake\")\n"
    )
    install(FILES
        ${CMAKE_CURRENT_BINARY_DIR}/bistroConfig.cmake
        ${CMAKE_CURRENT_BINARY_DIR}/bistroConfigVersion.cmake
        DESTINATION ${CMAKE_INSTALL_LIBDIR}/cmake/bistro
    )
endif()

if(BISTRO_TESTS)
    enable_testing()

    set(bistro_compile_options -fno-exceptions -fno-rtti -Wall -Wextra -Werror)

    option(BISTRO_SANITIZE "Build the tests with sanitizers" OFF)
    set(bistro_sanitize_options)
    set(bistro_sanitize_link_options)
    if(BISTRO_SANITIZE)
        if(MINGW)
            set(bistro_sanitize_options -fsanitize=undefined -fsanitize-undefined-trap-on-error)
        else()
            set(bistro_sanitize_options -fsanitize=address,undefined -fno-sanitize-recover=all)
            set(bistro_sanitize_link_options -fsanitize=address,undefined)
        endif()
    endif()

    find_package(Python3 REQUIRED COMPONENTS Interpreter)

    # Generate C++ headers for test schemas at build time into the build directory.
    set(bistro_gen_dir ${CMAKE_CURRENT_BINARY_DIR}/generated)
    file(MAKE_DIRECTORY ${bistro_gen_dir})
    set(bistro_gen_headers
        ${bistro_gen_dir}/common.bistro.hpp
        ${bistro_gen_dir}/commands.bistro.hpp
    )
    add_custom_command(
        OUTPUT ${bistro_gen_headers}
        COMMAND ${Python3_EXECUTABLE} ${CMAKE_CURRENT_SOURCE_DIR}/tools/bistroc.py
            ${CMAKE_CURRENT_SOURCE_DIR}/tests/schemas/commands.bistro
            -I ${CMAKE_CURRENT_SOURCE_DIR}/tests/schemas
            --cpp-out ${bistro_gen_dir}
        DEPENDS
            ${CMAKE_CURRENT_SOURCE_DIR}/tools/bistroc.py
            ${CMAKE_CURRENT_SOURCE_DIR}/tools/bistroc_generator_cpp.py
            ${CMAKE_CURRENT_SOURCE_DIR}/tests/schemas/common.bistro
            ${CMAKE_CURRENT_SOURCE_DIR}/tests/schemas/commands.bistro
        COMMENT "Generating BISTRO C++ test headers"
    )
    add_custom_target(bistro_test_schemas DEPENDS ${bistro_gen_headers})

    function(bistro_add_test name)
        add_executable(${name} tests/${name}.cpp)
        target_link_libraries(${name} PRIVATE bistro)
        target_include_directories(${name} PRIVATE ${bistro_gen_dir})
        target_compile_options(${name} PRIVATE ${bistro_compile_options} ${bistro_sanitize_options})
        target_link_options(${name} PRIVATE ${bistro_sanitize_link_options})
        add_dependencies(${name} bistro_test_schemas)
        add_test(NAME ${name} COMMAND ${name})
    endfunction()

    function(bistro_add_compile_fail_test name rule)
        add_library(${name} OBJECT EXCLUDE_FROM_ALL tests/compile_fail/${name}.cpp)
        target_link_libraries(${name} PRIVATE bistro)
        target_compile_options(${name} PRIVATE ${bistro_compile_options})
        add_test(NAME compile_fail.${name} COMMAND ${CMAKE_COMMAND} --build ${CMAKE_BINARY_DIR} --target ${name})
        set_tests_properties(compile_fail.${name} PROPERTIES
            PASS_REGULAR_EXPRESSION "static assertion failed: bistro: ${rule}:"
            RESOURCE_LOCK bistro_build_dir)
    endfunction()

    bistro_add_test(test_bitstream)
    bistro_add_test(test_types)
    bistro_add_test(test_codec)
    bistro_add_test(test_generated)

    # Headers must stay clean under -Wsign-conversion.
    add_library(bistro_strict_warnings OBJECT tests/test_generated.cpp)
    target_link_libraries(bistro_strict_warnings PRIVATE bistro)
    target_include_directories(bistro_strict_warnings PRIVATE ${bistro_gen_dir})
    target_compile_options(bistro_strict_warnings PRIVATE ${bistro_compile_options} -Wsign-conversion)
    add_dependencies(bistro_strict_warnings bistro_test_schemas)

    # Zero static constructors before main().
    if(NOT BISTRO_SANITIZE)
        add_test(NAME no_startup_code COMMAND ${CMAKE_NM} $<TARGET_FILE:test_generated>)
        set_tests_properties(no_startup_code PROPERTIES FAIL_REGULAR_EXPRESSION "_GLOBAL__sub_I")
    endif()

    # Cross-language Python <-> C++23 (<-> C# <-> JavaScript) wire compatibility test.
    find_program(BISTRO_DOTNET dotnet)
    find_program(BISTRO_NODE node)
    set(bistro_wire_compat_args
        ${Python3_EXECUTABLE} ${CMAKE_CURRENT_SOURCE_DIR}/tests/test_wire_compat.py
        --cxx ${CMAKE_CXX_COMPILER}
        --repo ${CMAKE_CURRENT_SOURCE_DIR})
    if(BISTRO_DOTNET)
        list(APPEND bistro_wire_compat_args --dotnet ${BISTRO_DOTNET})
    endif()
    if(BISTRO_NODE)
        list(APPEND bistro_wire_compat_args --node ${BISTRO_NODE})
    endif()
    add_test(NAME wire_compat COMMAND ${bistro_wire_compat_args})

    foreach(rule
            no_traits no_enum_traits
            match_ambiguous match_unused match_unhandled match_return_type)
        bistro_add_compile_fail_test(${rule} ${rule})
    endforeach()

    # Arm Cortex-M4 compile tests (optional, enabled when arm-none-eabi-g++ is present).
    find_program(BISTRO_ARM_GXX arm-none-eabi-g++)
    if(BISTRO_ARM_GXX)
        set(BISTRO_ARM_CPU cortex-m4 CACHE STRING "Value of -mcpu for Arm tests")
        set(bistro_arm_flags -std=c++23 -fno-exceptions -fno-rtti -Wall -Wextra -Werror -Wsign-conversion -Os
            -mcpu=${BISTRO_ARM_CPU} -mthumb)
        file(MAKE_DIRECTORY ${CMAKE_CURRENT_BINARY_DIR}/arm)
        message(STATUS "bistro: Arm compiler found (${BISTRO_ARM_GXX})")

        foreach(name test_bitstream test_types test_codec test_generated)
            add_test(NAME arm.${name}
                COMMAND "${BISTRO_ARM_GXX}" ${bistro_arm_flags}
                    -I${CMAKE_CURRENT_SOURCE_DIR}/src -I${bistro_gen_dir}
                    -c ${CMAKE_CURRENT_SOURCE_DIR}/tests/${name}.cpp
                    -o ${CMAKE_CURRENT_BINARY_DIR}/arm/${name}.o)
        endforeach()

        find_program(BISTRO_ARM_NM arm-none-eabi-nm)
        if(BISTRO_ARM_NM)
            set_tests_properties(arm.test_generated PROPERTIES FIXTURES_SETUP arm_generated)
            add_test(NAME arm.no_startup_code
                COMMAND "${BISTRO_ARM_NM}" ${CMAKE_CURRENT_BINARY_DIR}/arm/test_generated.o)
            set_tests_properties(arm.no_startup_code PROPERTIES
                FIXTURES_REQUIRED arm_generated
                FAIL_REGULAR_EXPRESSION "_GLOBAL__sub_I")
        endif()
    else()
        message(STATUS "bistro: no arm-none-eabi-g++ found, Arm tests are off")
    endif()
endif()
