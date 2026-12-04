idf_component_register(SRCS "app_memory.c"
    INCLUDE_DIRS "include"
    REQUIRES esp_common
    PRIV_REQUIRES heap freertos log espressif__cjson)
