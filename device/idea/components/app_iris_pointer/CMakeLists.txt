idf_component_register(SRCS "iris_pointer.c"
    INCLUDE_DIRS "include"
    REQUIRES esp-gsp
    PRIV_REQUIRES esp_iris freertos)
