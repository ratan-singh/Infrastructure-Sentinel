idf_component_register(SRCS "link_core.c" "link_parse.c" "link_device.c" "link_http.c" "link_store.c"
    INCLUDE_DIRS "include"
    PRIV_INCLUDE_DIRS "private"
    REQUIRES esp_common app_sentinel_model
    PRIV_REQUIRES app_config esp_mosaico_app_recovery esp_wifi esp_netif esp_event esp_http_client esp_timer
        nvs_flash mbedtls freertos log espressif__cjson)
