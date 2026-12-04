# Host unit tests for the link core: plain C11 with fake transport, clock, storage
# and Wi-Fi. No ESP-IDF, GSP, network or device.
cmake_minimum_required(VERSION 3.20)
project(sentinel_link_tests LANGUAGES C)

get_filename_component(APP_DIR "${CMAKE_CURRENT_LIST_DIR}/../../../.." ABSOLUTE)
include("${APP_DIR}/components/app_sentinel_model/host.cmake")
include("${CMAKE_CURRENT_LIST_DIR}/../../host.cmake")
sentinel_model_host_library(sentinel_model "${APP_DIR}")
sentinel_link_host_library(sentinel_link "${APP_DIR}" sentinel_model)

add_executable(test_link_core test_link_core.c)
target_link_libraries(test_link_core PRIVATE sentinel_link)
# cJSON's hooks: the tests count what every reply's tree takes (the device puts it in PSRAM).
target_include_directories(test_link_core PRIVATE "${APP_DIR}/managed_components/espressif__cjson/cJSON")
target_compile_options(test_link_core PRIVATE -Wall -Wextra)
target_compile_definitions(test_link_core PRIVATE "FIXTURES_DIR=\"${APP_DIR}/fixtures\"")

enable_testing()
add_test(NAME sentinel_link COMMAND test_link_core)

# Not a ctest: the link core against a local throwaway Sentinel server (see README).
add_executable(link_e2e link_e2e.c)
target_link_libraries(link_e2e PRIVATE sentinel_link)
target_compile_options(link_e2e PRIVATE -Wall -Wextra)
