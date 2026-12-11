include_guard(GLOBAL)

# bistro_generate_cpp(
#     TARGET <target>
#     SCHEMAS <schema1.bistro> [<schema2.bistro> ...]
#     [INCLUDE_DIRS <dir1> ...]
#     [OUT_DIR <output_dir>]
#     [STRICT_ORDER]
# )
#
# Compiles `.bistro` schemas into C++23 `.bistro.hpp` headers at build time and
# attaches the generated include directory and build dependency to `<target>`.
function(bistro_generate_cpp)
    cmake_parse_arguments(ARG "STRICT_ORDER" "TARGET;OUT_DIR" "SCHEMAS;INCLUDE_DIRS" ${ARGN})
    if(NOT ARG_TARGET)
        message(FATAL_ERROR "bistro_generate_cpp: TARGET is required")
    endif()
    if(NOT ARG_SCHEMAS)
        message(FATAL_ERROR "bistro_generate_cpp: SCHEMAS is required")
    endif()

    find_package(Python3 REQUIRED COMPONENTS Interpreter)

    if(NOT DEFINED BISTRO_COMPILER)
        set(_bistro_candidates
            "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/../tools/bistroc.py"
            "${CMAKE_CURRENT_FUNCTION_LIST_DIR}/../../../share/bistro/bistroc.py"
        )
        foreach(_cand IN LISTS _bistro_candidates)
            if(EXISTS "${_cand}")
                get_filename_component(BISTRO_COMPILER "${_cand}" REALPATH)
                break()
            endif()
        endforeach()
    endif()
    if(NOT BISTRO_COMPILER OR NOT EXISTS "${BISTRO_COMPILER}")
        message(FATAL_ERROR "bistro_generate_cpp: could not locate bistroc.py")
    endif()
    get_filename_component(_bistro_tools_dir "${BISTRO_COMPILER}" DIRECTORY)

    if(NOT ARG_OUT_DIR)
        set(ARG_OUT_DIR "${CMAKE_CURRENT_BINARY_DIR}/bistro_gen/${ARG_TARGET}")
    endif()
    file(MAKE_DIRECTORY "${ARG_OUT_DIR}")

    set(_inc_args)
    set(_norm_incs)
    foreach(_inc IN LISTS ARG_INCLUDE_DIRS)
        get_filename_component(_inc_abs "${_inc}" ABSOLUTE)
        list(APPEND _inc_args -I "${_inc_abs}")
        list(APPEND _norm_incs "${_inc_abs}")
    endforeach()

    set(_extra_flags)
    if(ARG_STRICT_ORDER)
        list(APPEND _extra_flags --strict-order)
    endif()

    set(_all_outputs)
    foreach(_schema IN LISTS ARG_SCHEMAS)
        get_filename_component(_schema_abs "${_schema}" ABSOLUTE)
        get_filename_component(_schema_dir "${_schema_abs}" DIRECTORY)
        get_filename_component(_schema_we "${_schema_abs}" NAME_WE)

        set(_rel_hdr "${_schema_we}.bistro.hpp")
        foreach(_base IN LISTS _norm_incs)
            file(RELATIVE_PATH _cand_rel "${_base}" "${_schema_abs}")
            if(NOT _cand_rel MATCHES "^\\.\\.")
                get_filename_component(_cand_dir "${_cand_rel}" DIRECTORY)
                if(_cand_dir STREQUAL "")
                    set(_rel_hdr "${_schema_we}.bistro.hpp")
                else()
                    set(_rel_hdr "${_cand_dir}/${_schema_we}.bistro.hpp")
                endif()
                break()
            endif()
        endforeach()

        set(_out_hdr "${ARG_OUT_DIR}/${_rel_hdr}")
        list(APPEND _all_outputs "${_out_hdr}")

        add_custom_command(
            OUTPUT "${_out_hdr}"
            COMMAND "${Python3_EXECUTABLE}" "${BISTRO_COMPILER}"
                "${_schema_abs}"
                ${_inc_args}
                ${_extra_flags}
                --cpp-out "${ARG_OUT_DIR}"
            DEPENDS
                "${BISTRO_COMPILER}"
                "${_bistro_tools_dir}/bistroc_generator_cpp.py"
                "${_schema_abs}"
            COMMENT "Generating BISTRO C++23 header ${_rel_hdr}"
            VERBATIM
        )
    endforeach()

    set(_gen_tgt "${ARG_TARGET}_bistro_gen")
    add_custom_target(${_gen_tgt} DEPENDS ${_all_outputs})
    add_dependencies(${ARG_TARGET} ${_gen_tgt})

    get_target_property(_tgt_type ${ARG_TARGET} TYPE)
    if(_tgt_type STREQUAL "INTERFACE_LIBRARY")
        target_include_directories(${ARG_TARGET} INTERFACE "${ARG_OUT_DIR}")
    elseif(NOT _tgt_type STREQUAL "UTILITY")
        target_include_directories(${ARG_TARGET} PRIVATE "${ARG_OUT_DIR}")
    endif()
endfunction()
