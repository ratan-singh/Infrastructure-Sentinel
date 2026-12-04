# Host (PC) build of app_sentinel_model for its unit tests and the GSP simulator
# backend. ESP-IDF builds use CMakeLists.txt instead and never include this file.
# The registry cJSON comes from the application's managed_components, which
# `idf.py reconfigure` installs.
include_guard(GLOBAL)

function(sentinel_model_host_library target app_dir)
    set(model_dir "${CMAKE_CURRENT_FUNCTION_LIST_DIR}")
    set(cjson_dir "${app_dir}/managed_components/espressif__cjson/cJSON")
    if(NOT EXISTS "${cjson_dir}/cJSON.c")
        message(FATAL_ERROR "espressif/cjson is not installed: run idf.py reconfigure for ${app_dir}")
    endif()
    add_library(${target} STATIC
        "${model_dir}/sentinel_model.c" "${model_dir}/sentinel_home.c" "${model_dir}/sentinel_setup.c"
        "${model_dir}/sentinel_text.c" "${model_dir}/sentinel_voice.c" "${model_dir}/sentinel_takeover.c"
        "${model_dir}/sentinel_docs.c" "${model_dir}/sentinel_pages.c" "${model_dir}/sentinel_nav.c"
        "${cjson_dir}/cJSON.c")
    target_include_directories(${target} PUBLIC "${model_dir}/include"
        PRIVATE "${model_dir}/private" "${cjson_dir}")
    # Same bound as the device (sdkconfig.application.defaults): replies are at
    # most a few levels deep, and deep nesting would only cost stack.
    target_compile_definitions(${target} PRIVATE CJSON_NESTING_LIMIT=32)
    target_compile_options(${target} PRIVATE $<$<C_COMPILER_ID:GNU,Clang,AppleClang>:-Wall -Wextra>)
    # Third-party source: its warnings are upstream's.
    set_source_files_properties("${cjson_dir}/cJSON.c" PROPERTIES COMPILE_OPTIONS "-w")
    if(NOT WIN32)
        target_link_libraries(${target} PUBLIC m)
    endif()
endfunction()
