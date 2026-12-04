# Host unit tests for app_sentinel_model: plain C11, no ESP-IDF, GSP or device.
cmake_minimum_required(VERSION 3.20)
project(sentinel_model_tests LANGUAGES C)

get_filename_component(APP_DIR "${CMAKE_CURRENT_LIST_DIR}/../../../.." ABSOLUTE)
include("${CMAKE_CURRENT_LIST_DIR}/../../host.cmake")
sentinel_model_host_library(sentinel_model "${APP_DIR}")

add_executable(test_sentinel_model test_sentinel_model.c)
target_link_libraries(test_sentinel_model PRIVATE sentinel_model)
target_compile_options(test_sentinel_model PRIVATE -Wall -Wextra)
target_compile_definitions(test_sentinel_model PRIVATE "FIXTURES_DIR=\"${APP_DIR}/fixtures\"")

add_executable(test_sentinel_voice test_sentinel_voice.c)
target_link_libraries(test_sentinel_voice PRIVATE sentinel_model)
target_compile_options(test_sentinel_voice PRIVATE -Wall -Wextra)

add_executable(test_sentinel_pages test_sentinel_pages.c)
target_link_libraries(test_sentinel_pages PRIVATE sentinel_model)
target_compile_options(test_sentinel_pages PRIVATE -Wall -Wextra)
target_compile_definitions(test_sentinel_pages PRIVATE "FIXTURES_DIR=\"${APP_DIR}/fixtures\"")

enable_testing()
add_test(NAME sentinel_model COMMAND test_sentinel_model)
add_test(NAME sentinel_voice COMMAND test_sentinel_voice)
add_test(NAME sentinel_pages COMMAND test_sentinel_pages)
