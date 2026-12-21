BOT_USERNAME = "exteraPluginsRobot"
PAGE_SIZE = 8
RULE_READ_SECONDS = 30
INFO_POST_URL = "https://t.me/exteraPluginsSup/90"
SECURITY_POST_URL = "https://t.me/exteraPluginsSup/91"

RULES_ITEMS: tuple[tuple[str, str], ...] = (
    ("forbidden_harm", "ban"),
    ("hidden_code", "lock"),
    ("fake_trust", "warning"),
    ("usefulness_duplicates", "catalog"),
    ("quality_ai", "tools"),
    ("forks", "updates"),
    ("tech_moderation", "file"),
)

INFO_INLINE_ITEMS: tuple[tuple[str, str], ...] = (
    ("info_where", INFO_POST_URL),
    ("info_install", INFO_POST_URL),
    ("info_update", INFO_POST_URL),
    ("info_crash", INFO_POST_URL),
    ("info_missing", INFO_POST_URL),
    ("info_connection", INFO_POST_URL),
    ("info_chat", INFO_POST_URL),
    ("info_author", INFO_POST_URL),
    ("info_security", SECURITY_POST_URL),
)

SECURITY_INLINE_ITEMS: tuple[tuple[str, str], ...] = (
    ("sec_signs", SECURITY_POST_URL),
    ("sec_myths", SECURITY_POST_URL),
    ("sec_protect", SECURITY_POST_URL),
    ("sec_cleanup", SECURITY_POST_URL),
)
