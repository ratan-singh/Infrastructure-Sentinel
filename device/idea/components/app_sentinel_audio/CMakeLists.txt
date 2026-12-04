idf_component_register(SRCS "sentinel_audio.c"
    INCLUDE_DIRS "include"
    REQUIRES esp_common
    PRIV_REQUIRES esp-mosaico-bsp espressif__esp_audio_codec espressif__esp_codec_dev esp_driver_gpio freertos heap log
        esp_timer)
