import os
import re
import shutil
import sys
import xml.etree.ElementTree as ET
from contextlib import closing
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from core.client_features import init_client_features_db

PROJECT_ROOT = _PROJECT_ROOT
EXTERA_ROOT = Path(os.environ.get("EXTERAGRAM_ROOT", "/Users/itsv1eds/exteraGram"))
EXTERA_SRC = EXTERA_ROOT / "TMessagesProj" / "src"
EXTERA_RES = EXTERA_SRC / "main" / "res"

PREFERENCE_FILES: list[tuple[str, str, str, str]] = [
    (
        "main/java/com/exteragram/messenger/preferences/MainPreferencesActivity.kt",
        "Настройки exteraGram",
        "exteraGram Preferences",
        "https://t.me/exteraSettings",
    ),
    (
        "main/java/com/exteragram/messenger/preferences/GeneralPreferencesActivity.kt",
        "Общие",
        "General",
        "https://t.me/exteraSettings?s=general",
    ),
    (
        "main/java/com/exteragram/messenger/preferences/appearance/AppearancePreferencesActivity.kt",
        "Внешний вид",
        "Appearance",
        "https://t.me/exteraSettings?s=appearance",
    ),
    (
        "main/java/com/exteragram/messenger/preferences/appearance/AppNavigationPreferencesActivity.kt",
        "Навигация по приложению",
        "App Navigation",
        "https://t.me/exteraSettings?s=appNavigationSettings",
    ),
    (
        "main/java/com/exteragram/messenger/pillstack/ui/PillStackPreferencesActivity.kt",
        "Виджеты поиска (Pill Stack)",
        "Pill Stack",
        "https://t.me/exteraSettings?s=pillStack",
    ),
    (
        "main/java/com/exteragram/messenger/preferences/chats/ChatsPreferencesActivity.kt",
        "Чаты",
        "Chats",
        "https://t.me/exteraSettings?s=chats",
    ),
    (
        "main/java/com/exteragram/messenger/preferences/chats/SwipeActionsPreferencesActivity.kt",
        "Действия при свайпе",
        "Swipe Actions",
        "https://t.me/exteraSettings?s=swipeActions",
    ),
    (
        "main/java/com/exteragram/messenger/preferences/chats/InlineResultsPreferencesActivity.kt",
        "Инлайн-вычисления",
        "Inline Results",
        "https://t.me/exteraSettings?s=inlineMathResult",
    ),
    (
        "main/java/com/exteragram/messenger/ai/ui/activities/AiPreferencesActivity.kt",
        "ИИ-чат",
        "AI Chat",
        "https://t.me/exteraSettings?s=aiChat",
    ),
    (
        "main/java/com/exteragram/messenger/feed/ui/FeedChannelsActivity.kt",
        "Лента каналов",
        "Feed",
        "tg://feed",
    ),
    (
        "full/java/com/exteragram/messenger/plugins/ui/PluginsInfoActivity.kt",
        "Плагины",
        "Plugins Engine",
        "https://t.me/exteraSettings?s=plugins",
    ),
    (
        "main/java/com/exteragram/messenger/preferences/OtherPreferencesActivity.kt",
        "Другое",
        "Other",
        "https://t.me/exteraSettings?s=other",
    ),
]

RU_FALLBACK_STRINGS: dict[str, str] = {
    "AIChat": "ИИ-чат",
    "AppIcon": "Иконка приложения",
    "ArchivedChats": "Архив чатов",
    "ArticleCommandDivider": "Разделитель",
    "AuthAnotherClient": "Подключить устройство",
    "AutoDownloadPhotos": "Автозагрузка фото",
    "AutoDownloadVideos": "Автозагрузка видео",
    "BackgroundColors": "Цвета фона",
    "BlurOff": "Выкл.",
    "BrowserSettingsTitle": "Браузер",
    "Calls": "Звонки",
    "ChannelMuteNoCaps": "Убрать звук",
    "ChannelsTab": "Каналы",
    "ChatSettings": "Настройки чатов",
    "Clear": "Очистить",
    "Contacts": "Контакты",
    "Copy": "Копировать",
    "Default": "По умолчанию",
    "Delete": "Удалить",
    "DoNotTranslate": "Не переводить",
    "EditedMessage": "изменено",
    "Emoji": "Эмодзи",
    "FilterAllChats": "Все чаты",
    "FilterBots": "Боты",
    "FilterChannels": "Каналы",
    "FilterChats": "Чаты",
    "Filters": "Папки с чатами",
    "General": "Общие",
    "Hide": "Скрыть",
    "LocalOther": "Другое",
    "MainTabsChats": "Чаты",
    "MainTabsProfile": "Профиль",
    "MaterialDesign3": "Material Design 3",
    "MessagesChartTitle": "Сообщения",
    "MyProfile": "Мой профиль",
    "NewChannel": "Создать канал",
    "NewGroup": "Создать группу",
    "PluginsPoweredBy": "Работает на базе Плагинов",
    "PremiumPreviewVoiceToText": "Расшифровка голосовых",
    "PrivateChats": "Личные чаты",
    "QualityAuto": "Авто",
    "RepliesTitle": "Ответы",
    "ReportChat": "Пожаловаться",
    "Save": "Сохранить",
    "SaveToGalleryGroups": "Группы",
    "SavedMessages": "Избранное",
    "SearchAllChatsShort": "Чаты",
    "Settings": "Настройки",
    "ShareFile": "Поделиться",
    "SpeedFast": "Быстрое",
    "StickersName": "Стикеры",
    "Topics": "Темы",
    "TranslateMessages": "Перевод сообщений",
    "TranslateMessagesInfo1": "Включает встроенный перевод сообщений и чатов.",
    "ShowTranslateButton": "Показывать кнопку «Перевести»",
    "ShowTranslateChatButton": "Кнопка перевода всего чата",
    "Username": "Имя пользователя",
    "VoipCamera": "Камера",
    "WalletTitle": "Кошелёк",
}

CUSTOM_ALIAS_KEYS: dict[str, tuple[str, str]] = {
    "avatarCorners": ("AvatarCorners", "AvatarCornersInfo"),
    "fabShape": ("NewFabStyle", ""),
    "sectionRadius": ("Sections", ""),
    "predictiveBackAnimation": ("PredictiveBackIntensity", "PredictiveBackInfo"),
    "stickerSize": ("StickerSize", ""),
    "stickerShape": ("StickerShape", ""),
    "downloadSpeedBoost": ("DownloadSpeedBoost", "SpeedBoostInfo"),
    "aiTemperature": ("AITemperature", "AITemperatureInfo"),
    "community": ("exteraAppName", ""),
    "channel": ("exteraAppName", ""),
    "chat": ("exteraAppName", ""),
}

LITERAL_RU_MAP: dict[str, tuple[str, str]] = {
    "Crashlytics": ("Crashlytics (отчёты о сбоях)", "AnalyticsInfo"),
    "Analytics": ("Analytics (аналитика Google)", "AnalyticsInfo"),
    "Python SDK": ("Python SDK (обновления движка плагинов)", ""),
}


def _clean_xml_text(raw: str) -> str:
    text = raw.replace("\\'", "'").replace('\\"', '"').replace("\\n", " ").replace("\\t", " ")
    text = re.sub(r"\*\*(.*?)\*\*", r"\1", text)
    text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\s+", " ", text).strip()


def load_xml_strings(xml_path: Path) -> dict[str, str]:
    if not xml_path.exists():
        return {}
    tree = ET.parse(xml_path)
    result: dict[str, str] = {}
    for elem in tree.getroot().findall("string"):
        name = elem.attrib.get("name")
        if not name:
            continue
        raw = "".join(elem.itertext())
        result[name] = _clean_xml_text(raw)
    return result


def load_string_tables() -> tuple[dict[str, str], dict[str, str]]:
    en_base = load_xml_strings(EXTERA_RES / "values" / "strings.xml")
    en_ext = load_xml_strings(EXTERA_RES / "values" / "extera.xml")
    en_map = {**en_base, **en_ext}

    ru_base = load_xml_strings(EXTERA_RES / "values-ru" / "strings.xml")
    ru_ext = load_xml_strings(EXTERA_RES / "values-ru" / "extera.xml")
    ru_map = {**RU_FALLBACK_STRINGS, **ru_base, **ru_ext}
    return ru_map, en_map


def resolve_key(key: str, ru_map: dict[str, str], en_map: dict[str, str]) -> tuple[str, str]:
    en_val = en_map.get(key, "")
    ru_val = ru_map.get(key, "") or en_val
    return ru_val, en_val or ru_val


def strip_kotlin_comments(source: str) -> str:
    out: list[str] = []
    i = 0
    n = len(source)
    in_str = False
    in_char = False
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue
        if in_char:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == "'":
                in_char = False
            i += 1
            continue
        if ch == "/" and nxt == "/":
            while i < n and source[i] != "\n":
                i += 1
            continue
        if ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (source[i] == "*" and source[i + 1] == "/"):
                if source[i] == "\n":
                    out.append("\n")
                i += 1
            i += 2
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if ch == "'":
            in_char = True
            out.append(ch)
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def find_matching_delim(text: str, open_idx: int, open_ch: str, close_ch: str) -> int:
    depth = 0
    i = open_idx
    n = len(text)
    in_str = False
    while i < n:
        ch = text[i]
        if in_str:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
        elif ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def split_top_level_args(arg_str: str) -> list[str]:
    args: list[str] = []
    cur: list[str] = []
    paren = 0
    brace = 0
    bracket = 0
    in_str = False
    i = 0
    n = len(arg_str)
    while i < n:
        ch = arg_str[i]
        if in_str:
            cur.append(ch)
            if ch == "\\" and i + 1 < n:
                cur.append(arg_str[i + 1])
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            cur.append(ch)
        elif ch == "(":
            paren += 1
            cur.append(ch)
        elif ch == ")":
            paren -= 1
            cur.append(ch)
        elif ch == "{":
            brace += 1
            cur.append(ch)
        elif ch == "}":
            brace -= 1
            cur.append(ch)
        elif ch == "[":
            bracket += 1
            cur.append(ch)
        elif ch == "]":
            bracket -= 1
            cur.append(ch)
        elif ch == "," and paren == 0 and brace == 0 and bracket == 0:
            part = "".join(cur).strip()
            if part:
                args.append(part)
            cur = []
        else:
            cur.append(ch)
        i += 1
    tail = "".join(cur).strip()
    if tail:
        args.append(tail)
    return args


def resolve_expr_text(expr: str, ru_map: dict[str, str], en_map: dict[str, str]) -> tuple[str, str, list[str]]:
    expr_s = expr.strip()
    keys = re.findall(r"R\.string\.([A-Za-z0-9_]+)", expr_s)
    if "formatString" in expr_s and len(keys) >= 2:
        fmt_ru, fmt_en = resolve_key(keys[0], ru_map, en_map)
        arg_ru, arg_en = resolve_key(keys[1], ru_map, en_map)
        res_ru = re.sub(r"%1\$s|%s", arg_ru, fmt_ru)
        res_en = re.sub(r"%1\$s|%s", arg_en, fmt_en)
        return res_ru, res_en, keys
    if keys:
        ru_val, en_val = resolve_key(keys[0], ru_map, en_map)
        return ru_val, en_val, keys
    lit_match = re.fullmatch(r'"([^"]*)"', expr_s)
    if lit_match:
        val = lit_match.group(1)
        if val in LITERAL_RU_MAP:
            ru_title, _ = LITERAL_RU_MAP[val]
            return ru_title, val, []
        return val, val, []
    return "", "", []


def extract_named_or_positional_arg(args: list[str], name: str, pos: int | None) -> str:
    for arg in args:
        m = re.match(rf"^{re.escape(name)}\s*=\s*(.+)$", arg, re.DOTALL)
        if m:
            return m.group(1).strip()
    if pos is not None and pos < len(args):
        candidate = args[pos]
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*\s*=", candidate):
            return candidate
    return ""


def collect_chain_tail(text: str, close_paren_idx: int) -> tuple[str, int]:
    i = close_paren_idx + 1
    n = len(text)
    end = i
    while i < n:
        while i < n and text[i].isspace():
            i += 1
        if i < n and text[i] == ".":
            m = re.match(r"\.[A-Za-z_][A-Za-z0-9_]*", text[i:])
            if not m:
                break
            i += len(m.group(0))
            while i < n and text[i].isspace():
                i += 1
            if i < n and text[i] == "(":
                c = find_matching_delim(text, i, "(", ")")
                if c == -1:
                    break
                i = c + 1
                end = i
                continue
            if i < n and text[i] == "{":
                c = find_matching_delim(text, i, "{", "}")
                if c == -1:
                    break
                i = c + 1
                end = i
                continue
            end = i
            continue
        break
    return text[close_paren_idx + 1 : end], end


def build_feature_row(
    feature_id: str,
    client: str,
    category_ru: str,
    category_en: str,
    title_ru: str,
    title_en: str,
    description_ru: str,
    description_en: str,
    link: str,
    link_alias: str = "",
    keywords: str = "",
    is_hidden: int = 0,
) -> dict:
    return {
        "id": feature_id,
        "client": client,
        "category_ru": category_ru,
        "category_en": category_en,
        "title_ru": title_ru or title_en,
        "title_en": title_en or title_ru,
        "description_ru": description_ru or description_en,
        "description_en": description_en or description_ru,
        "link": link,
        "link_alias": link_alias,
        "keywords": keywords,
        "is_hidden": int(is_hidden),
    }


def extract_extera_preferences(ru_map: dict[str, str], en_map: dict[str, str]) -> list[dict]:
    items: list[dict] = []
    seen_ids: set[str] = set()
    seen_aliases: set[str] = set()

    def add_item(row: dict) -> None:
        if not row["title_en"] and not row["title_ru"]:
            return
        if row["id"] in seen_ids:
            return
        seen_ids.add(row["id"])
        if row["link_alias"]:
            seen_aliases.add(row["link_alias"])
        items.append(row)

    for rel_path, cat_ru, cat_en, fallback_link in PREFERENCE_FILES:
        file_path = EXTERA_SRC / rel_path
        if not file_path.exists():
            continue
        clean = strip_kotlin_comments(file_path.read_text(encoding="utf-8"))
        file_slug = Path(rel_path).stem

        for m in re.finditer(r"\bSwitchGroup\s*\(", clean):
            open_idx = m.end() - 1
            close_idx = find_matching_delim(clean, open_idx, "(", ")")
            if close_idx == -1:
                continue
            args = split_top_level_args(clean[open_idx + 1 : close_idx])
            title_res_expr = extract_named_or_positional_arg(args, "titleRes", 2)
            title_expr = extract_named_or_positional_arg(args, "title", 3)
            alias_expr = extract_named_or_positional_arg(args, "linkAlias", 4)
            alias_m = re.search(r'"([^"]+)"', alias_expr)
            alias = alias_m.group(1) if alias_m else ""
            tr_ru, tr_en, keys = resolve_expr_text(title_res_expr or title_expr, ru_map, en_map)
            tail, _ = collect_chain_tail(clean, close_idx)

            child_titles_ru: list[str] = []
            child_titles_en: list[str] = []
            for cm in re.finditer(r"\b(?:addIf|add)\s*\(", tail):
                c_open = cm.end() - 1
                c_close = find_matching_delim(tail, c_open, "(", ")")
                if c_close == -1:
                    continue
                c_args = split_top_level_args(tail[c_open + 1 : c_close])
                is_add_if = cm.group(0).startswith("addIf")
                res_pos = 2 if is_add_if else 1
                c_res_expr = ""
                for candidate in (
                    extract_named_or_positional_arg(c_args, "textRes", res_pos),
                    extract_named_or_positional_arg(c_args, "text", None),
                ):
                    if "R.string." in candidate or candidate.startswith('"'):
                        c_res_expr = candidate
                        break
                if not c_res_expr:
                    for ca in c_args:
                        if "R.string." in ca:
                            c_res_expr = ca
                            break
                c_ru, c_en, c_keys = resolve_expr_text(c_res_expr, ru_map, en_map)
                if not c_ru and not c_en:
                    continue
                child_titles_ru.append(c_ru)
                child_titles_en.append(c_en)
                c_link = f"https://t.me/exteraSettings?s={alias}" if alias else fallback_link
                c_key_id = c_keys[0] if c_keys else re.sub(r"\W+", "_", c_en.lower())
                add_item(
                    build_feature_row(
                        feature_id=f"extera:switch:{alias or file_slug}:{c_key_id}",
                        client="exteraGram",
                        category_ru=f"{cat_ru} / {tr_ru}" if tr_ru else cat_ru,
                        category_en=f"{cat_en} / {tr_en}" if tr_en else cat_en,
                        title_ru=c_ru,
                        title_en=c_en,
                        description_ru=f"Переключатель в группе «{tr_ru}» ({cat_ru})." if tr_ru else cat_ru,
                        description_en=f"Toggle inside «{tr_en}» ({cat_en})." if tr_en else cat_en,
                        link=c_link,
                        link_alias=alias,
                        keywords=" ".join(filter(None, [alias, c_key_id, tr_ru, tr_en, "exteraSettings", "switchgroup"])),
                        is_hidden=0,
                    )
                )

            if tr_ru or tr_en:
                p_link = f"https://t.me/exteraSettings?s={alias}" if alias else fallback_link
                info_key = f"{keys[0]}Info" if keys else ""
                desc_ru = ru_map.get(info_key, "")
                desc_en = en_map.get(info_key, "")
                if child_titles_ru:
                    list_ru = ", ".join(child_titles_ru)
                    list_en = ", ".join(child_titles_en)
                    desc_ru = f"{desc_ru} Включает: {list_ru}".strip()
                    desc_en = f"{desc_en} Includes: {list_en}".strip()
                add_item(
                    build_feature_row(
                        feature_id=f"extera:alias:{alias}" if alias else f"extera:item:{file_slug}:{keys[0] if keys else tr_en}",
                        client="exteraGram",
                        category_ru=cat_ru,
                        category_en=cat_en,
                        title_ru=tr_ru,
                        title_en=tr_en,
                        description_ru=desc_ru or f"Группа настроек exteraGram в разделе «{cat_ru}».",
                        description_en=desc_en or f"exteraGram settings group in «{cat_en}».",
                        link=p_link,
                        link_alias=alias,
                        keywords=" ".join(filter(None, [alias, *keys, *child_titles_ru, *child_titles_en, "exteraSettings"])),
                        is_hidden=0,
                    )
                )

        call_pattern = re.compile(
            r"\b(uCheck|uButton|UItem\.asCheck|UItem\.asButton|UItem\.asRippleCheck|UItem\.asSlideView|UItem\.asCustom|CommunityCardCell\.Factory\.of)\s*\("
        )
        for m in call_pattern.finditer(clean):
            kind = m.group(1)
            open_idx = m.end() - 1
            close_idx = find_matching_delim(clean, open_idx, "(", ")")
            if close_idx == -1:
                continue
            args = split_top_level_args(clean[open_idx + 1 : close_idx])
            tail, _ = collect_chain_tail(clean, close_idx)

            aliases = re.findall(r'setLinkAlias\s*\(\s*"([^"]+)"', tail)
            if not aliases:
                alias_expr = extract_named_or_positional_arg(args, "linkAlias", None)
                am = re.search(r'"([^"]+)"', alias_expr)
                if am:
                    aliases = [am.group(1)]

            searchable_expr = extract_named_or_positional_arg(args, "searchable", None)
            if searchable_expr == "false" and not aliases:
                continue

            if kind in ("UItem.asCustom", "CommunityCardCell.Factory.of") and not aliases:
                continue

            alias = aliases[0] if aliases else ""
            title_expr = ""
            if kind in ("uCheck", "uButton", "UItem.asCheck", "UItem.asRippleCheck"):
                title_expr = extract_named_or_positional_arg(args, "text", 1)
            elif kind == "UItem.asButton":
                if len(args) >= 3 and ("R.string." in args[2] or args[2].startswith('"')):
                    title_expr = args[2]
                else:
                    title_expr = extract_named_or_positional_arg(args, "text", 1)

            tr_ru, tr_en, keys = resolve_expr_text(title_expr, ru_map, en_map)
            subtext_expr = extract_named_or_positional_arg(args, "subtext", None)
            if not subtext_expr and kind == "uCheck":
                subtext_expr = extract_named_or_positional_arg(args, "subtext", 3)
            if not subtext_expr:
                val_m = re.search(r"\.setValue\s*\((.+?)\)\s*(?:\.|$)", tail, re.DOTALL)
                if val_m and "R.string." in val_m.group(1):
                    subtext_expr = val_m.group(1)

            desc_ru, desc_en, sub_keys = resolve_expr_text(subtext_expr, ru_map, en_map)

            if not tr_ru and not tr_en and alias in CUSTOM_ALIAS_KEYS:
                t_key, info_key = CUSTOM_ALIAS_KEYS[alias]
                tr_ru, tr_en = resolve_key(t_key, ru_map, en_map)
                keys = [t_key]
                if info_key:
                    desc_ru, desc_en = resolve_key(info_key, ru_map, en_map)

            if not tr_ru and not tr_en:
                continue

            if not desc_ru and not desc_en and keys:
                for suffix in ("Info", "Info1", "Info2", "Hint"):
                    cand = f"{keys[0]}{suffix}"
                    if cand in en_map or cand in ru_map:
                        desc_ru, desc_en = resolve_key(cand, ru_map, en_map)
                        break

            if not desc_ru and tr_en in LITERAL_RU_MAP:
                _, info_k = LITERAL_RU_MAP[tr_en]
                if info_k:
                    desc_ru, desc_en = resolve_key(info_k, ru_map, en_map)

            link = f"https://t.me/exteraSettings?s={alias}" if alias else fallback_link
            fid = (
                f"extera:alias:{alias}"
                if alias
                else f"extera:item:{file_slug}:{keys[0] if keys else re.sub(r'\\W+', '_', tr_en.lower())}"
            )
            kw_parts = [alias, *aliases[1:], *keys, *sub_keys, "exteraSettings" if alias else ""]
            add_item(
                build_feature_row(
                    feature_id=fid,
                    client="exteraGram",
                    category_ru=cat_ru,
                    category_en=cat_en,
                    title_ru=tr_ru,
                    title_en=tr_en,
                    description_ru=desc_ru or f"Встроенная настройка exteraGram в разделе «{cat_ru}».",
                    description_en=desc_en or f"Built-in exteraGram setting in «{cat_en}».",
                    link=link,
                    link_alias=alias,
                    keywords=" ".join(filter(None, kw_parts)),
                    is_hidden=0,
                )
            )

        for sm in re.finditer(r'setLinkAlias\s*\(\s*"([^"]+)"', clean):
            alias = sm.group(1)
            if alias in seen_aliases:
                continue
            if alias in CUSTOM_ALIAS_KEYS:
                t_key, info_key = CUSTOM_ALIAS_KEYS[alias]
                tr_ru, tr_en = resolve_key(t_key, ru_map, en_map)
                desc_ru, desc_en = resolve_key(info_key, ru_map, en_map) if info_key else ("", "")
                add_item(
                    build_feature_row(
                        feature_id=f"extera:alias:{alias}",
                        client="exteraGram",
                        category_ru=cat_ru,
                        category_en=cat_en,
                        title_ru=tr_ru,
                        title_en=tr_en,
                        description_ru=desc_ru or f"Настройка exteraGram в разделе «{cat_ru}».",
                        description_en=desc_en or f"exteraGram setting in «{cat_en}».",
                        link=f"https://t.me/exteraSettings?s={alias}",
                        link_alias=alias,
                        keywords=f"{alias} {t_key} exteraSettings",
                        is_hidden=0,
                    )
                )

    return items


def curated_hidden_extera_features() -> list[dict]:
    specs = [
        (
            "extera:hidden:extera_debug_menu",
            "Отладка и скрытые возможности",
            "Debug & Hidden Features",
            "Меню отладки exteraGram (Debug Menu)",
            "exteraGram Debug Menu",
            "Открывается долгим нажатием на заголовок «Настройки exteraGram»: Heap/CPU/UI Freeze Monitor, Remote Config, Compact Saved Music, Camera Metrics, Clear exteraDatabase.",
            "Opened by long-pressing «exteraGram Preferences» header: Heap/CPU/UI Freeze Monitor, Remote Config, Compact Saved Music, Camera Metrics, Clear exteraDatabase.",
            "tg://extera",
            "exteraDebugMenu",
            "debug отладка heap cpu ui freeze monitor remote config compact saved music camera metrics clear exteradatabase скрытое меню долгое нажатие",
        ),
        (
            "extera:hidden:telegram_debug_menu",
            "Отладка и скрытые возможности",
            "Debug & Hidden Features",
            "Меню отладки Telegram (Debug Menu)",
            "Telegram Debug Menu",
            "Открывается двойным нажатием на версию приложения внизу настроек. Содержит логи, импорт контактов, перезагрузку диалогов, сброс кэша и инженерные переключатели.",
            "Opened by double-tapping the app version at the bottom of Settings. Contains logs, cache reset, dialog reload, and engineering toggles.",
            "tg://settings",
            "telegramDebugMenu",
            "debug telegram дебаг отладка версия settings инженерное меню логи кэш",
        ),
        (
            "extera:hidden:system_icon_shape",
            "Внешний вид",
            "Appearance",
            "Системная форма иконок",
            "System Icon Shape",
            "Скрытый переключатель: долгое нажатие на логотип exteraGram на главном экране «Настройки exteraGram» включает системную маску формы иконок.",
            "Hidden toggle: long-pressing the exteraGram logo in Preferences header toggles system icon shape mask.",
            "tg://extera",
            "systemIconShape",
            "иконка форма логотип adaptive icon shape mask долгое нажатие",
        ),
        (
            "extera:hidden:markdown_input_toggle",
            "Чаты",
            "Chats",
            "Переключение Markdown-разметки в поле ввода",
            "Markdown Formatting Toggle in Chat Input",
            "Встроенная поддержка Markdown (**жирный**, __курсив__, `код`, ```блок```, ~~зачёркнутый~~, ||спойлер||, [ссылка](url)) прямо при наборе сообщения и переключение режима.",
            "Built-in Markdown toggle and live parsing in chat input (**bold**, __italic__, `code`, ```block```, ~~strike~~, ||spoiler||, [link](url)).",
            "tg://extera",
            "markdownToggle",
            "markdown разметка форматирование текст поле ввода bold italic code spoiler ссылка",
        ),
        (
            "extera:hidden:browser_adblock",
            "Браузер и сеть",
            "Browser & Network",
            "Встроенный AdBlock во внутреннем браузере",
            "Built-in Browser AdBlock",
            "Блокировка рекламы, трекеров и нежелательных доменов во встроенном браузере exteraGram/Telegram с поддержкой пользовательских списков.",
            "Blocks ads and trackers inside the in-app browser with filter list support.",
            "tg://settings/chat/browser",
            "browserAdblock",
            "adblock реклама блокировщик браузер трекеры ads block internal browser",
        ),
        (
            "extera:hidden:smart_proxy",
            "Браузер и сеть",
            "Browser & Network",
            "Умное автоотключение прокси, закрепление и IP/ISP инфо",
            "Smart Proxy Auto-Disable, Pinning & IP/ISP Info",
            "Автоотключение прокси при активном VPN, Wi-Fi или мобильной сети, закрепление важных прокси вверху списка и отображение IP/ISP/страны сервера.",
            "Automatically disables proxy on VPN, Wi-Fi or mobile data, supports proxy pinning, and shows IP/ISP/country info.",
            "tg://settings/data/proxy/use-proxy",
            "smartProxy",
            "proxy прокси vpn wifi мобильные автоотключение закрепление ip isp ping",
        ),
        (
            "extera:hidden:folder_roles_counters",
            "Папки и навигация",
            "Folders & Navigation",
            "Роли в папках (Владелец / Админ) и счётчики папок",
            "Folder Roles (Owner / Admin) & Folder Counters",
            "Автоматическая фильтрация по ролям (где вы владелец или администратор) и гибкие счётчики непрочитанных на вкладках папок.",
            "Filter chats by Owner/Admin role in folders and customize unread counters on folder tabs.",
            "tg://settings/folders",
            "folderRoles",
            "папки фильтры владелец админ счетчик непрочитанные owner admin folders counters",
        ),
        (
            "extera:hidden:per_account_notifications",
            "Уведомления и аккаунты",
            "Notifications & Accounts",
            "Уведомления по отдельным аккаунтам",
            "Per-Account Notifications",
            "Раздельная настройка уведомлений, звуков и фонового пуш-сервиса для каждого авторизованного аккаунта.",
            "Separate notification settings, sounds, and push rules for each logged-in account.",
            "tg://settings/notifications/accounts",
            "accountNotifications",
            "уведомления аккаунты мультиаккаунт звук push notifications accounts",
        ),
        (
            "extera:hidden:chat_search_media_filter",
            "Чаты",
            "Chats",
            "Фильтр поиска по типу медиа в чате",
            "Chat Search Media Type Filter",
            "Быстрая фильтрация результатов поиска внутри чата по фото, видео, файлам, ссылкам, голосовым сообщениям и музыке.",
            "Filter in-chat search results by photos, videos, files, links, voice messages, and audio.",
            "tg://settings/chats/search",
            "searchMediaFilter",
            "поиск фильтр медиа фото видео файлы ссылки голосовые в чате search media filter",
        ),
        (
            "extera:hidden:export_message_image",
            "Сообщения и экспорт",
            "Messages & Export",
            "Экспорт сообщений в картинку / редактор скриншотов",
            "Export Messages to Image / Screenshot Editor",
            "Встроенный редактор скриншотов сообщений: скрытие текста, даты, авторов, пересылок, водяного знака и настройка фона для сохранения в PNG.",
            "Built-in message screenshot generator: hide text, date, sender, watermark, and customize background to save as image.",
            "tg://extera",
            "screenshotEditor",
            "скриншот картинка экспорт сообщения скрыть автора дату водяной знак png screenshot image",
        ),
        (
            "extera:hidden:full_data_export",
            "Сообщения и экспорт",
            "Messages & Export",
            "Полный экспорт данных аккаунта/чатов/топиков в HTML/JSON",
            "Full Account, Chat & Topic Export (HTML / JSON)",
            "Экспорт истории переписок, топиков, медиафайлов, контактов и данных аккаунта в автономный HTML или структурированный JSON.",
            "Export account data, chats, forum topics, and media into offline HTML or structured JSON.",
            "https://t.me/exteraSettings?s=exportData",
            "exportData",
            "экспорт данных история чат топик html json бэкап exportData archive",
        ),
        (
            "extera:hidden:bot_button_context_menu",
            "Сообщения и боты",
            "Messages & Bots",
            "Контекстное меню кнопок ботов (Callback, Inline, ID, заголовок)",
            "Bot Button Context Menu (Callback, Inline Query, ID, Label)",
            "Долгое нажатие на inline-кнопку бота открывает меню с просмотром и копированием callback_data, URL, switch_inline_query, ID бота и текста кнопки.",
            "Long-pressing an inline bot button lets you inspect and copy callback_data, URL, inline query, bot ID, and button label.",
            "tg://extera",
            "botButtonMenu",
            "кнопки бот callback data inline query id заголовок копирование bot button menu",
        ),
        (
            "extera:hidden:registration_date_profile",
            "Профиль",
            "Profile",
            "Дата регистрации аккаунта в профиле",
            "Account Registration Date in Profile",
            "Отображение примерной или точной даты регистрации Telegram-аккаунта в карточке профиля пользователя.",
            "Displays estimated or known Telegram account creation/registration date in user profile.",
            "tg://extera",
            "registrationDate",
            "дата регистрации возраст аккаунта профиль creation date regdate profile id",
        ),
        (
            "extera:hidden:music_scrobbling",
            "Музыка и плеер",
            "Music & Player",
            "Скробблинг «Сейчас играет» (Last.fm / stats.fm)",
            "Now Playing Scrobbling (Last.fm / stats.fm)",
            "Автоматическая отправка прослушиваемых в плеере треков (скробблинг) в Last.fm и stats.fm с поддержкой Now Playing.",
            "Automatic music scrobbling of currently playing tracks to Last.fm and stats.fm.",
            "tg://extera",
            "scrobbling",
            "скробблинг музыка сейчас играет lastfm last.fm stats.fm scrobble audio player",
        ),
        (
            "extera:hidden:enhanced_music_player",
            "Музыка и плеер",
            "Music & Player",
            "Расширенный музыкальный плеер (LRCLIB, обложки, Canvas, питч, битрейт)",
            "Enhanced Music Player (LRCLIB Lyrics, Animated Covers, Spotify Canvas, Pitch, Bitrate)",
            "Встроенные тексты песен из LRCLIB с переводом, анимированные обложки, Spotify Canvas, регулировка скорости и питча, отображение кодека и битрейта.",
            "Synchronized lyrics via LRCLIB with translation, animated album art, Spotify Canvas, speed/pitch control, and bitrate/codec info.",
            "tg://extera",
            "musicPlayer",
            "плеер музыка тексты песен lyrics lrclib перевод обложки spotify canvas питч pitch битрейт эквалайзер",
        ),
        (
            "extera:hidden:feed",
            "Лента каналов",
            "Feed",
            "Лента каналов (Feed)",
            "Channel Feed",
            "Единая лента постов из выбранных Telegram-каналов с категориями, широкими постами, счётчиком непрочитанного и вкладкой на нижней панели.",
            "Unified feed aggregating posts from selected channels with categories, wide posts, unread counter, and bottom tab.",
            "tg://feed",
            "feed",
            "лента каналов feed новости посты агрегатор категории вкладка",
        ),
        (
            "extera:hidden:export_import_settings",
            "Резервное копирование",
            "Backup",
            "Экспорт и импорт настроек .extera",
            "Export & Import .extera Settings",
            "Сохранение всех настроек exteraGram в файл .extera и быстрое восстановление конфигурации при отправке или открытии файла.",
            "Back up all exteraGram settings into a .extera file and restore them by opening the file.",
            "tg://export",
            "exportSettings",
            "экспорт импорт настроек файл .extera конфиг backup restore settings",
        ),
        (
            "extera:hidden:offline_voice_recognition",
            "Голосовые и ИИ",
            "Voice & AI",
            "Офлайн-распознавание голосовых сообщений (Vosk + ИИ-постобработка)",
            "Offline Voice Recognition (Vosk + AI Post-Processing)",
            "Локальная расшифровка голосовых и видеосообщений (кружков) без Telegram Premium с помощью моделей Vosk и опциональной пунктуацией через ИИ.",
            "Local speech-to-text transcription for voice and video messages without Telegram Premium using Vosk models and optional AI punctuation.",
            "https://t.me/exteraSettings?s=recognitionLanguage",
            "recognitionLanguage",
            "vosk stt транскрибация распознавание расшифровка голосовые кружки голос в текст без премиума ai",
        ),
        (
            "extera:hidden:builtin_ai_chat",
            "ИИ-чат",
            "AI Chat",
            "Встроенный ИИ-чат, редактор и саммари (OpenAI / Gemini / OpenRouter / Gemini Nano)",
            "Built-in AI Chat, Editor & Summaries (OpenAI / Gemini / OpenRouter / Gemini Nano)",
            "Встроенный AI-ассистент с кастомными ролями, историей, стримингом ответов, пересказом постов и заменой штатного ИИ-редактора/саммари Telegram.",
            "Built-in AI assistant with custom roles, message history, streaming, post summarization, and Telegram AI editor/summary replacement.",
            "https://t.me/exteraSettings?s=aiChat",
            "aiChat",
            "ии ai нейросеть gpt openai gemini openrouter nano саммари пересказ редактор текста ассистент",
        ),
        (
            "extera:hidden:inline_calculator",
            "Инлайн-вычисления",
            "Inline Results",
            "Инлайн-вычисления (= калькулятор, валюты, единицы измерения, часовые пояса)",
            "Inline Calculations (= Calculator, Currencies, Units, Time Zones)",
            "Быстрые расчёты прямо в поле ввода через префикс `=` или без него: математика, курсы валют и крипты, конвертер величин и времени.",
            "Instant calculations directly in chat input: math expressions, fiat/crypto currency rates, unit conversion, and time zones.",
            "https://t.me/exteraSettings?s=inlineMathResult",
            "inlineMathResult",
            "калькулятор math валюты конвертер единицы часовые пояса время инлайн вычисления =",
        ),
        (
            "extera:hidden:extended_message_menu",
            "Сообщения",
            "Messages",
            "Расширенное меню сообщения (Копировать фото, Сохранить, Повторить, История, Детали, Очистить)",
            "Extended Message Menu (Copy Photo, Save, Repeat, History, Details, Clear)",
            "Дополнительные пункты в контекстном меню сообщения: копировать фото в буфер, сохранить в Избранное, повторить сообщение, история правок, технические детали, очистить отформатированный текст.",
            "Extra items in message context menu: copy photo to clipboard, save, repeat message, edit history, message details, clear formatting.",
            "https://t.me/exteraSettings?s=messageMenu",
            "messageMenu",
            "меню сообщения копировать фото сохранить повторить repeat история детали очистить форматирование",
        ),
        (
            "extera:hidden:direct_id_links",
            "Ссылки и профиль",
            "Links & Profile",
            "Прямые ссылки на пользователя и чат по ID (tg://user?id=..., tg://chat?id=...)",
            "Direct User & Chat Links by ID (tg://user?id=..., tg://chat?id=...)",
            "Открытие профиля пользователя, группы или канала напрямую по числовому ID через ссылки tg://user?id= и tg://chat?id=.",
            "Open user profiles, groups, or channels directly by numeric ID using tg://user?id= and tg://chat?id= links.",
            "tg://extera",
            "directIdLinks",
            "id ссылка пользователь чат открыть по id tg://user tg://chat user_id chat_id",
        ),
        (
            "extera:hidden:emoji_pack_preview",
            "Стикеры и эмодзи",
            "Stickers & Emoji",
            "Предпросмотр эмодзи-пака (tg://emoji?id=...)",
            "Emoji Pack Preview (tg://emoji?id=...)",
            "Открытие набора кастомных эмодзи и предпросмотра пака по идентификатору кастомного эмодзи.",
            "Open and preview custom emoji packs directly by custom emoji ID via tg://emoji?id= links.",
            "tg://extera",
            "emojiPackPreview",
            "эмодзи пак предпросмотр custom emoji id tg://emoji",
        ),
    ]
    return [
        build_feature_row(
            feature_id=fid,
            client="exteraGram",
            category_ru=cat_ru,
            category_en=cat_en,
            title_ru=t_ru,
            title_en=t_en,
            description_ru=d_ru,
            description_en=d_en,
            link=link,
            link_alias=alias,
            keywords=kw,
            is_hidden=1,
        )
        for fid, cat_ru, cat_en, t_ru, t_en, d_ru, d_en, link, alias, kw in specs
    ]


def curated_ayugram_features() -> list[dict]:
    specs = [
        (
            "ayugram:ghost_mode",
            "Приватность",
            "Privacy",
            "Режим призрака (Ghost Mode)",
            "Ghost Mode",
            "Не отправлять статус прочтения сообщений и историй, скрывать статус «в сети» и индикатор «печатает» / «записывает».",
            "Read messages and stories without sending read receipts, hide online status and typing/recording indicators.",
            "https://docs.ayugram.one/features/ghost-mode/",
            "ghostMode",
            "призрак ghost mode невидимка не читать нечиталка скрыть онлайн печатает статус истории",
        ),
        (
            "ayugram:deleted_messages",
            "Сообщения",
            "Messages",
            "Сохранение удалённых сообщений (Deleted Messages)",
            "Save Deleted Messages",
            "Локальное сохранение и отображение удалённых собеседником или администраторами сообщений и медиа с пометкой удаления.",
            "Locally stores and displays messages deleted by other users or admins with a deleted marker.",
            "https://docs.ayugram.one/features/message-history/",
            "saveDeletedMessages",
            "удаленные сообщения антиудаление deleted messages сохранение логи переписки",
        ),
        (
            "ayugram:edit_history",
            "Сообщения",
            "Messages",
            "История редактирования сообщений (Message Edit History)",
            "Message Edit History",
            "Запись всех предыдущих версий отредактированных сообщений с временем каждого изменения.",
            "Records all previous revisions of edited messages along with timestamps.",
            "https://docs.ayugram.one/features/message-history/",
            "editHistory",
            "история редактирования правок измененные сообщения edit history",
        ),
        (
            "ayugram:message_filters",
            "Фильтры",
            "Filters",
            "Фильтры сообщений / Regex-фильтры (Message Filters)",
            "Message Filters / Regex Filters",
            "Скрытие и фильтрация нежелательных сообщений в чатах и каналах по ключевым словам, регулярным выражениям (regex) и пользователям.",
            "Hide and filter unwanted messages in chats and channels by keywords, regular expressions (regex), or sender.",
            "https://docs.ayugram.one/features/filters/",
            "messageFilters",
            "фильтры сообщений regex регулярные выражения банворды спам скрыть слова filters",
        ),
        (
            "ayugram:hide_sponsored",
            "Интерфейс и реклама",
            "Interface & Ads",
            "Скрытие рекламы и спонсированных сообщений (Hide Sponsored)",
            "Hide Sponsored Messages",
            "Автоматическое скрытие рекламных постов и спонсируемых объявлений Telegram в каналах без подписки Premium.",
            "Automatically hides Telegram sponsored ads and promoted messages in channels.",
            "https://docs.ayugram.one/",
            "hideSponsored",
            "реклама спонсируемые сообщения adblock hide sponsored ads убрать рекламу",
        ),
        (
            "ayugram:local_premium",
            "Премиум и визуал",
            "Premium & Visual",
            "Локальный Telegram Premium (Local Telegram Premium)",
            "Local Telegram Premium",
            "Локальная разблокировка клиентских функций Premium: иконки приложения, цветовые схемы профиля, кастомные реакции (видимые локально) и статус.",
            "Locally unlocks client-side Telegram Premium features such as app icons, profile colors, and status badges.",
            "https://docs.ayugram.one/",
            "localPremium",
            "локальный премиум local telegram premium бесплатный премиум",
        ),
        (
            "ayugram:streamer_mode",
            "Приватность",
            "Privacy",
            "Стример-режим (Streamer Mode)",
            "Streamer Mode",
            "Скрытие номеров телефонов, конфиденциальных уведомлений, скрытых чатов и личных данных во время демонстрации экрана или стрима.",
            "Hides phone numbers, sensitive notifications, and private data while screen-sharing or streaming.",
            "https://docs.ayugram.one/",
            "streamerMode",
            "стример режим streamer mode скрыть номер приватность стрим запись экрана",
        ),
        (
            "ayugram:save_restricted",
            "Сообщения",
            "Messages",
            "Сохранение защищённого контента (Save Restricted Content)",
            "Save Restricted Content",
            "Возможность копировать, пересылать и сохранять медиа и текст из каналов и чатов с запретом копирования.",
            "Allows copying, forwarding, and saving media or text from channels and chats with content protection enabled.",
            "https://docs.ayugram.one/",
            "saveRestricted",
            "защищенный контент запрет копирования пересылки save restricted content скачать сохранить",
        ),
        (
            "ayugram:translator",
            "Перевод",
            "Translation",
            "Встроенный переводчик AyuGram и выбор провайдера",
            "Built-in AyuGram Translator & Provider Selection",
            "Перевод сообщений и целых чатов через выбранный провайдер (Google, Yandex, DeepL, Telegram) без ограничений Premium.",
            "Translate individual messages or entire chats using selectable providers (Google, Yandex, DeepL, Telegram).",
            "https://docs.ayugram.one/",
            "ayuTranslator",
            "перевод переводчик провайдер deepl google yandex translate ayugram",
        ),
        (
            "ayugram:time_seconds",
            "Интерфейс",
            "Interface",
            "Формат времени с секундами (Format Time with Seconds)",
            "Format Time with Seconds",
            "Отображение секунд в метках времени сообщений (ЧЧ:ММ:СС) в чатах и истории правок.",
            "Displays seconds in message timestamps (HH:MM:SS) across chats and edit history.",
            "https://docs.ayugram.one/",
            "formatTimeSeconds",
            "время секунды формат времени часы timestamp seconds",
        ),
        (
            "ayugram:show_id_dc",
            "Профиль",
            "Profile",
            "ID и DC в профиле (Show ID & DC)",
            "Show ID and DC in Profile",
            "Отображение числового Telegram ID и номера дата-центра (DC) в профилях пользователей, групп и каналов.",
            "Shows numeric Telegram ID and Data Center (DC) number in user, group, and channel profiles.",
            "https://docs.ayugram.one/",
            "showIdDc",
            "id dc датацентр профиль айди show id and dc",
        ),
        (
            "ayugram:hide_stories_reactions",
            "Интерфейс",
            "Interface",
            "Скрытие историй и реакций (Hide Stories & Reactions)",
            "Hide Stories & Reactions",
            "Отключение панели историй (Stories) в списке чатов и скрытие блока реакций под сообщениями.",
            "Hides the Stories bar in chat list and disables reaction chips under messages.",
            "https://docs.ayugram.one/",
            "hideStoriesReactions",
            "скрыть истории сторис реакции hide stories reactions",
        ),
    ]
    return [
        build_feature_row(
            feature_id=fid,
            client="AyuGram",
            category_ru=cat_ru,
            category_en=cat_en,
            title_ru=t_ru,
            title_en=t_en,
            description_ru=d_ru,
            description_en=d_en,
            link=link,
            link_alias=alias,
            keywords=kw,
            is_hidden=0,
        )
        for fid, cat_ru, cat_en, t_ru, t_en, d_ru, d_en, link, alias, kw in specs
    ]


def curated_telegram_features() -> list[dict]:
    specs = [
        (
            "telegram:folders",
            "Чаты и навигация",
            "Chats & Navigation",
            "Папки чатов",
            "Chat Folders",
            "Организация чатов, каналов, групп и ботов по отдельным вкладкам-папкам и настройка общих папок по ссылке.",
            "Organize chats, channels, groups, and bots into custom folder tabs and shareable folder links.",
            "tg://settings/folders",
            "folders",
            "папки чаты вкладки фильтры folders tabs",
        ),
        (
            "telegram:translation",
            "Язык и перевод",
            "Language & Translation",
            "Перевод сообщений и чатов",
            "Message & Chat Translation",
            "Встроенная кнопка перевода отдельных сообщений и автоматический перевод всего чата на выбранный язык.",
            "Built-in button to translate individual messages and real-time full-chat translation.",
            "tg://settings/language",
            "languageTranslation",
            "перевод сообщений чатов язык translate language",
        ),
        (
            "telegram:browser",
            "Браузер и ссылки",
            "Browser & Links",
            "Встроенный браузер",
            "In-App Browser",
            "Встроенный браузер с вкладками, закладками, очисткой кэша/cookies и поддержкой Instant View.",
            "Built-in browser with tabs, bookmarks, cache/cookie clearing, and Instant View support.",
            "tg://settings/chat/browser",
            "inAppBrowser",
            "встроенный браузер ссылки вкладки cookies instant view browser",
        ),
        (
            "telegram:power_saving",
            "Производительность",
            "Performance",
            "Энергосбережение",
            "Power Saving Mode",
            "Отключение тяжёлых анимаций, автовоспроизведения GIF/видео, стикеров и эффектов для экономии заряда батареи.",
            "Disable heavy animations, autoplay media, animated stickers, and visual effects to save battery.",
            "tg://settings/power-saving",
            "powerSaving",
            "энергосбережение батарея анимации производительность power saving battery",
        ),
        (
            "telegram:auto_delete",
            "Конфиденциальность",
            "Privacy & Security",
            "Автоудаление сообщений",
            "Auto-Delete Messages",
            "Глобальный таймер автоматического удаления сообщений во всех новых личных и групповых чатах.",
            "Global timer to automatically delete messages in all new private and group chats.",
            "tg://settings/privacy/auto-delete",
            "autoDelete",
            "автоудаление таймер удаление сообщений приватность auto delete timer",
        ),
        (
            "telegram:themes",
            "Оформление",
            "Appearance",
            "Оформление и темы",
            "Appearance & Themes",
            "Настройка светлой и тёмной темы, акцентных цветов, обоев чата, размера текста и скругления углов сообщений.",
            "Customize light/dark themes, accent colors, chat wallpapers, text size, and message bubble corners.",
            "tg://settings/appearance/themes",
            "themes",
            "оформление темы цвета обои шрифт темная тема appearance themes",
        ),
        (
            "telegram:quick_reaction",
            "Эмодзи и реакции",
            "Emoji & Reactions",
            "Быстрая реакция",
            "Quick Reaction",
            "Выбор эмодзи для быстрой реакции по двойному нажатию на сообщение.",
            "Choose the default emoji reaction sent when double-tapping a message.",
            "tg://settings/appearance/stickers-and-emoji/emoji/quick-reaction",
            "quickReaction",
            "быстрая реакция двойной тап эмодзи quick reaction double tap",
        ),
        (
            "telegram:devices",
            "Устройства и сессии",
            "Devices & Sessions",
            "Активные устройства",
            "Active Devices",
            "Просмотр активных сессий, привязка новых устройств по QR-коду и автоматическое завершение неактивных сессий.",
            "Manage active sessions, link desktop/web devices via QR code, and auto-terminate inactive sessions.",
            "tg://settings/devices",
            "devices",
            "устройства сессии qr код безопасность devices sessions",
        ),
        (
            "telegram:privacy",
            "Конфиденциальность",
            "Privacy & Security",
            "Конфиденциальность и код-пароль",
            "Privacy & Passcode Lock",
            "Настройка видимости номера, последнего визита, фото профиля, пересылки, двухэтапной аутентификации и код-пароля.",
            "Control visibility of phone number, last seen, profile photo, forwarding, 2FA, and passcode lock.",
            "tg://settings/privacy",
            "privacy",
            "конфиденциальность приватность код пароль 2fa безопасность privacy passcode",
        ),
    ]
    return [
        build_feature_row(
            feature_id=fid,
            client="Telegram",
            category_ru=cat_ru,
            category_en=cat_en,
            title_ru=t_ru,
            title_en=t_en,
            description_ru=d_ru,
            description_en=d_en,
            link=link,
            link_alias=alias,
            keywords=kw,
            is_hidden=0,
        )
        for fid, cat_ru, cat_en, t_ru, t_en, d_ru, d_en, link, alias, kw in specs
    ]


def collect_all_features() -> list[dict]:
    ru_map, en_map = load_string_tables()
    rows: list[dict] = []
    rows.extend(extract_extera_preferences(ru_map, en_map))
    rows.extend(curated_hidden_extera_features())
    rows.extend(curated_ayugram_features())
    rows.extend(curated_telegram_features())
    return rows


def build_database(target_path: Path | None = None, mirror_testbot: bool = True) -> dict[str, int]:
    db_path = target_path or (PROJECT_ROOT / "data" / "client_features.sqlite3")
    if db_path.exists():
        db_path.unlink()
    rows = collect_all_features()
    conn = init_client_features_db(db_path)
    with closing(conn):
        conn.executemany(
            """
            INSERT OR REPLACE INTO client_features (
                id, client, category_ru, category_en,
                title_ru, title_en, description_ru, description_en,
                link, link_alias, keywords, is_hidden
            ) VALUES (
                :id, :client, :category_ru, :category_en,
                :title_ru, :title_en, :description_ru, :description_en,
                :link, :link_alias, :keywords, :is_hidden
            )
            """,
            rows,
        )
        conn.commit()
    if mirror_testbot:
        testbot_dir = PROJECT_ROOT / "data" / "testbot-local"
        if testbot_dir.is_dir():
            shutil.copy2(db_path, testbot_dir / "client_features.sqlite3")
    counts: dict[str, int] = {"total": len(rows), "hidden": sum(r["is_hidden"] for r in rows)}
    for row in rows:
        counts[row["client"]] = counts.get(row["client"], 0) + 1
    return counts


def main() -> None:
    counts = build_database()
    print(f"Built client_features.sqlite3: {counts}")


if __name__ == "__main__":
    main()
