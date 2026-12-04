cmake_minimum_required(VERSION 3.20)
project(sentinel_backend LANGUAGES C)

if(NOT ESP_GSP_COMPONENT_DIR AND DEFINED ENV{ESP_GSP_COMPONENT_DIR})
    set(ESP_GSP_COMPONENT_DIR "$ENV{ESP_GSP_COMPONENT_DIR}")
endif()
if(NOT ESP_GSP_COMPONENT_DIR)
    foreach(candidate IN ITEMS
            "${CMAKE_CURRENT_LIST_DIR}/../../../managed_components/espressif__esp-gsp")
        get_filename_component(candidate "${candidate}" ABSOLUTE)
        if(EXISTS "${candidate}/tools/sim_bridge/CMakeLists.txt")
            set(ESP_GSP_COMPONENT_DIR "${candidate}")
            break()
        endif()
    endforeach()
endif()
if(NOT EXISTS "${ESP_GSP_COMPONENT_DIR}/tools/sim_bridge/CMakeLists.txt")
    message(FATAL_ERROR
        "Install espressif/esp-gsp first, or set ESP_GSP_COMPONENT_DIR")
endif()

get_filename_component(APP_DIR "${CMAKE_CURRENT_LIST_DIR}/../../.." ABSOLUTE)
include("${APP_DIR}/components/app_sentinel_model/host.cmake")
sentinel_model_host_library(sentinel_model "${APP_DIR}")

add_subdirectory("${ESP_GSP_COMPONENT_DIR}/tools/sim_bridge" sim_bridge)
gsp_add_backend(sentinel_backend
    SOURCES ../app_sentinel.c ../home_view.c ../page_view.c platform_pc.c fixture_source.c sim_link.c
    INCLUDE_DIRECTORIES ../include ../private "${APP_DIR}/managed_components/espressif__cjson/cJSON"
    SCENES ../ui/main.json)
target_link_libraries(sentinel_backend PRIVATE sentinel_model)
target_compile_options(sentinel_backend PRIVATE $<$<C_COMPILER_ID:GNU,Clang,AppleClang>:-Wall -Wextra>)
# Default data for `project sim` without SENTINEL_FIXTURES (see platform_pc.c).
target_compile_definitions(sentinel_backend PRIVATE
    "SENTINEL_DEFAULT_FIXTURES=\"${APP_DIR}/fixtures/critical\"")
