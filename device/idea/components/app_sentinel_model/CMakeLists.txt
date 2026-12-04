idf_component_register(SRCS "sentinel_model.c" "sentinel_home.c" "sentinel_setup.c" "sentinel_text.c"
        "sentinel_voice.c" "sentinel_takeover.c" "sentinel_docs.c" "sentinel_pages.c" "sentinel_nav.c"
    INCLUDE_DIRS "include"
    PRIV_INCLUDE_DIRS "private"
    PRIV_REQUIRES espressif__cjson)
