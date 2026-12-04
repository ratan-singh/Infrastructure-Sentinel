idf_component_register(SRCS "app_display.c"
    INCLUDE_DIRS "include"
    REQUIRES esp-gsp
    PRIV_REQUIRES esp-mosaico-bsp esp_lcd esp_display_present log)
if(CONFIG_APP_DISPLAY_PSRAM_DMA_DIRECT)
    # The BSP's call to esp_lcd_new_panel_io_spi() reaches app_display's wrapper first
    # (see Kconfig and README); the BSP and ESP-IDF stay unmodified.
    target_link_libraries(${COMPONENT_LIB} INTERFACE "-Wl,--wrap=esp_lcd_new_panel_io_spi")
endif()
