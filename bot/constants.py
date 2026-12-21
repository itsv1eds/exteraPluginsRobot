BOT_USERNAME = "exteraPluginsRobot"
PAGE_SIZE = 8
RULE_READ_SECONDS = 30

RULES_ITEMS: tuple[tuple[str, str], ...] = (
    ("forbidden_harm", "ban"),
    ("hidden_code", "lock"),
    ("fake_trust", "warning"),
    ("usefulness_duplicates", "catalog"),
    ("quality_ai", "tools"),
    ("forks", "updates"),
    ("tech_moderation", "file"),
)
