# Host (PC) build of the portable link core (link_core.c, link_parse.c) for its unit
# tests. ESP-IDF builds use CMakeLists.txt instead and never include this file.
# Needs the model's host library (for its types and the cJSON it bundles).
include_guard(GLOBAL)

function(sentinel_link_host_library target app_dir model_target)
    set(link_dir "${CMAKE_CURRENT_FUNCTION_LIST_DIR}")
    add_library(${target} STATIC "${link_dir}/link_core.c" "${link_dir}/link_parse.c")
    target_include_directories(${target} PUBLIC "${link_dir}/private"
        PRIVATE "${app_dir}/managed_components/espressif__cjson/cJSON")
    target_link_libraries(${target} PUBLIC ${model_target})
    target_compile_options(${target} PRIVATE $<$<C_COMPILER_ID:GNU,Clang,AppleClang>:-Wall -Wextra>)
endfunction()
