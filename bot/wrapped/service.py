from collections import Counter
from functools import lru_cache
import html
from io import BytesIO
import json
from pathlib import Path
import random
import re
from typing import Any, Dict, List, Optional, Tuple

from .texts import wt as t
from core.storage import load_plugins, load_stats, load_subscriptions, load_users

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    Image = None
    ImageDraw = None
    ImageFont = None

CHANNEL_SNAPSHOT_PATH = Path(__file__).resolve().parent / "data" / "wrapped_2026_channel.json"
HEADER_LOGO_PATH = Path(__file__).resolve().parent / "data" / "wrapped_header_logo.png"
BUNDLED_FONTS_DIR = Path(__file__).resolve().parent / "data" / "fonts"

FONT_CANDIDATES_REGULAR = (
    str(BUNDLED_FONTS_DIR / "JetBrainsMono-Regular.ttf"),
    "/usr/share/fonts/truetype/jetbrains-mono/JetBrainsMono-Regular.ttf",
    "/System/Library/Fonts/SFNSMono.ttf",
    "/System/Library/Fonts/Menlo.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
)

FONT_CANDIDATES_BOLD = (
    str(BUNDLED_FONTS_DIR / "JetBrainsMono-Bold.ttf"),
    "/usr/share/fonts/truetype/jetbrains-mono/JetBrainsMono-Bold.ttf",
    "/System/Library/Fonts/SFNSMono.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationMono-Bold.ttf",
    "/System/Library/Fonts/Menlo.ttc",
)

FONT_CANDIDATES_SANS_BOLD = (
    ("/System/Library/Fonts/HelveticaNeue.ttc", 1),
    ("/System/Library/Fonts/SFNS.ttf", 0),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 0),
    ("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf", 0),
)

FONT_CANDIDATES_CJK = (
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
)

CATEGORY_ARCHETYPES = {
    "appearance": "wrapped_arch_appearance",
    "privacy": "wrapped_arch_privacy",
    "tools": "wrapped_arch_tools",
    "media": "wrapped_arch_media",
    "chats": "wrapped_arch_chats",
    "fun": "wrapped_arch_fun",
    "integrations": "wrapped_arch_integrations",
    "libraries": "wrapped_arch_libraries",
}


@lru_cache(maxsize=1)
def load_channel_snapshot() -> Dict[str, Any]:
    if not CHANNEL_SNAPSHOT_PATH.is_file():
        return {"channel_subscribers": 0, "totals": {}, "plugins": {}}
    try:
        return json.loads(CHANNEL_SNAPSHOT_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {"channel_subscribers": 0, "totals": {}, "plugins": {}}


def _fmt_compact(value: int) -> str:
    if value >= 1_000_000:
        return f"{value / 1_000_000:.1f}M"
    if value >= 1_000:
        return f"{value / 1_000:.1f}K"
    return str(value)


def _plugin_name(plugin: Dict[str, Any], lang: str) -> str:
    loc = plugin.get("en") if lang == "en" else plugin.get("ru")
    fallback = plugin.get("ru") or plugin.get("en") or {}
    if isinstance(loc, dict) and loc.get("name"):
        return str(loc["name"]).strip()
    if isinstance(fallback, dict) and fallback.get("name"):
        return str(fallback["name"]).strip()
    return str(plugin.get("slug") or "plugin")


def _plugin_year(plugin: Dict[str, Any]) -> Optional[int]:
    raw = plugin.get("published_at") or (plugin.get("channel_message") or {}).get("date") or ""
    text = str(raw)[:4]
    return int(text) if text.isdigit() else None


def _normalize_handle(handle: Optional[str]) -> str:
    if not handle:
        return ""
    cleaned = str(handle).strip().lstrip("@").lower()
    if not re.fullmatch(r"[A-Za-z0-9_]{3,64}", cleaned):
        return ""
    return cleaned


def _plugin_matches_user(plugin: Dict[str, Any], user_id: int, handle_norm: str) -> bool:
    if handle_norm:
        handles = (plugin.get("authors") or {}).get("handles") or []
        for raw in handles:
            if _normalize_handle(raw) == handle_norm:
                return True
    submitters = plugin.get("submitters") or []
    for sub in submitters:
        if isinstance(sub, dict):
            if str(sub.get("user_id") or "") == str(user_id):
                return True
            if handle_norm and _normalize_handle(sub.get("username")) == handle_norm:
                return True
        elif str(sub) == str(user_id):
            return True
    return False


def _choose_archetype_key(
    mod_block: Optional[Dict[str, Any]],
    authored: List[Dict[str, Any]],
    authored_views: int,
    authored_subs: int,
    authored_updates: int,
    authored_categories: int,
    has_all: bool,
    sub_count: int,
    caught_updates: int,
    quiz_passed: bool,
    top_category: Optional[str],
) -> str:
    if mod_block:
        if mod_block["rank"] == 1:
            return "wrapped_arch_architect"
        if mod_block["votes"] >= 50 and 45.0 <= mod_block["yes_pct"] <= 55.0:
            return "wrapped_arch_balance"
        if mod_block["votes"] >= 30 and mod_block["yes_pct"] < 30.0:
            return "wrapped_arch_shield"
        if mod_block["votes"] >= 30 and mod_block["yes_pct"] >= 55.0:
            return "wrapped_arch_kind_heart"
        if mod_block["total"] >= 20:
            return "wrapped_arch_guardian"

    if authored:
        if authored_categories >= 6:
            return "wrapped_arch_grand_slam"
        if authored_views >= 200_000:
            return "wrapped_arch_viral_hit"
        if len(authored) >= 10:
            return "wrapped_arch_legend"
        if len(authored) == 1 and (authored_views >= 30_000 or authored_subs >= 50):
            return "wrapped_arch_one_hit"
        if authored_updates >= 10:
            return "wrapped_arch_maintainer"
        if len(authored) >= 3 and all(a.get("year") == 2026 for a in authored):
            return "wrapped_arch_rookie_star"
        return "wrapped_arch_creator"

    if has_all:
        return "wrapped_arch_all_seeing"
    if sub_count >= 50:
        return "wrapped_arch_hoarder"
    if sub_count >= 15:
        return "wrapped_arch_collector"
    if caught_updates >= 25:
        return "wrapped_arch_update_hunter"
    if quiz_passed and sub_count <= 3:
        return "wrapped_arch_quiz_master"
    if top_category and top_category in CATEGORY_ARCHETYPES:
        return CATEGORY_ARCHETYPES[top_category]
    return "wrapped_arch_explorer"


def snapshot_wrapped_sources() -> Dict[str, Any]:
    plugins_raw = (load_plugins() or {}).get("plugins") or []
    subs_raw = (load_subscriptions() or {}).get("subscriptions") or {}
    stats_raw = load_stats() or {}
    users_raw = (load_users() or {}).get("users") or {}
    return {
        "plugins": list(plugins_raw),
        "subscriptions": {
            uid: list(slugs) if isinstance(slugs, list) else slugs
            for uid, slugs in list(subs_raw.items())
        },
        "plugin_opens": dict(list((stats_raw.get("plugin_opens") or {}).items())),
        "moderation_activity": list(stats_raw.get("moderation_activity") or []),
        "users": {
            uid: dict(rec) if isinstance(rec, dict) else rec
            for uid, rec in list(users_raw.items())
        },
    }


def resolve_wrapped_target(
    raw_arg: Optional[str],
    default_user_id: int,
    default_username: Optional[str] = None,
    snapshot: Optional[Dict[str, Any]] = None,
) -> Tuple[int, Optional[str]]:
    token = (raw_arg or "").strip()
    if not token:
        return int(default_user_id), default_username

    if snapshot is None:
        users_map = {
            uid: dict(rec) if isinstance(rec, dict) else rec
            for uid, rec in list(((load_users() or {}).get("users") or {}).items())
        }
        mod_activity = list((load_stats() or {}).get("moderation_activity") or [])
        plugins_list = list((load_plugins() or {}).get("plugins") or [])
    else:
        users_map = snapshot.get("users") or {}
        mod_activity = snapshot.get("moderation_activity") or []
        plugins_list = snapshot.get("plugins") or []

    if token.isdigit():
        target_id = int(token)
        found_username: Optional[str] = None
        user_rec = users_map.get(str(target_id))
        if isinstance(user_rec, dict) and user_rec.get("username"):
            found_username = str(user_rec["username"]).lstrip("@")
        if not found_username:
            for ev in reversed(mod_activity):
                if ev.get("user_id") is not None and int(ev["user_id"]) == target_id and ev.get("username"):
                    found_username = str(ev["username"]).lstrip("@")
                    break
        if not found_username:
            for p in plugins_list:
                for sub in p.get("submitters") or []:
                    if isinstance(sub, dict) and str(sub.get("user_id") or "") == str(target_id) and sub.get("username"):
                        found_username = str(sub["username"]).lstrip("@")
                        break
                if found_username:
                    break
        if target_id == int(default_user_id) and not found_username:
            found_username = default_username
        return target_id, found_username

    handle_norm = _normalize_handle(token)
    if not handle_norm:
        return int(default_user_id), default_username

    for uid_str, rec in users_map.items():
        if isinstance(rec, dict) and _normalize_handle(rec.get("username")) == handle_norm:
            try:
                return int(uid_str), handle_norm
            except ValueError:
                pass
    for ev in reversed(mod_activity):
        if _normalize_handle(ev.get("username")) == handle_norm and ev.get("user_id") is not None:
            return int(ev["user_id"]), handle_norm
    for p in plugins_list:
        for sub in p.get("submitters") or []:
            if isinstance(sub, dict) and _normalize_handle(sub.get("username")) == handle_norm and sub.get("user_id"):
                try:
                    return int(sub["user_id"]), handle_norm
                except ValueError:
                    pass
    return 0, handle_norm


def build_wrapped_data(
    user_id: int,
    username: Optional[str] = None,
    lang: str = "ru",
    include_moderation: bool = True,
    snapshot: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    src = snapshot if snapshot is not None else snapshot_wrapped_sources()
    plugins_list = src.get("plugins") or []
    subs_map = src.get("subscriptions") or {}
    opens_map = src.get("plugin_opens") or {}
    mod_activity = src.get("moderation_activity") or []
    users_map = src.get("users") or {}
    channel_snap = load_channel_snapshot()
    channel_plugins = channel_snap.get("plugins") or {}

    by_slug: Dict[str, Dict[str, Any]] = {}
    for p in plugins_list:
        slug = p.get("slug")
        if slug:
            by_slug[slug] = p

    sub_by_slug: Counter = Counter()
    all_user_sub_counts: List[int] = []
    all_channel_subs = 0
    for uid_str, slugs in subs_map.items():
        if not isinstance(slugs, list):
            continue
        all_user_sub_counts.append(len(slugs))
        for slug in slugs:
            sub_by_slug[slug] += 1
            if slug == "all":
                all_channel_subs += 1

    user_slugs = list(subs_map.get(str(user_id)) or [])
    has_all = "all" in user_slugs
    plugin_slugs = [s for s in user_slugs if s != "all"]
    sub_count = len(user_slugs)

    percentile = 0.0
    if all_user_sub_counts and sub_count > 0:
        below = sum(1 for c in all_user_sub_counts if c < sub_count)
        percentile = round(below * 100.0 / len(all_user_sub_counts), 1)

    sub_cats: Counter = Counter()
    sub_authors: Counter = Counter()
    caught_updates = 0
    sub_rows: List[Dict[str, Any]] = []
    for slug in plugin_slugs:
        p = by_slug.get(slug)
        if not p:
            continue
        cat = str(p.get("category") or "other")
        sub_cats[cat] += 1
        for h in ((p.get("authors") or {}).get("handles") or []):
            if h:
                sub_authors[str(h).strip()] += 1
        upds = len(p.get("updates") or [])
        caught_updates += upds
        ch = channel_plugins.get(slug) or {}
        sub_rows.append(
            {
                "slug": slug,
                "name": _plugin_name(p, lang),
                "views": int(ch.get("v") or 0),
                "subs": int(sub_by_slug.get(slug, 0)),
                "updates": upds,
                "year": _plugin_year(p),
            }
        )

    handle_norm = _normalize_handle(username)
    authored: List[Dict[str, Any]] = []
    authored_cats = set()
    for p in plugins_list:
        if not _plugin_matches_user(p, user_id, handle_norm):
            continue
        slug = p.get("slug") or ""
        ch = channel_plugins.get(slug) or {}
        upds = len(p.get("updates") or [])
        cat = str(p.get("category") or "other")
        authored_cats.add(cat)
        authored.append(
            {
                "slug": slug,
                "name": _plugin_name(p, lang),
                "views": int(ch.get("v") or 0),
                "reactions": int(ch.get("r") or 0),
                "subs": int(sub_by_slug.get(slug, 0)),
                "opens": int(opens_map.get(slug, 0)),
                "updates": upds,
                "year": _plugin_year(p),
            }
        )
    authored.sort(key=lambda x: (-x["views"], -x["subs"], -x["opens"]))

    mod_totals_by_uid: Counter = Counter()
    user_mod = {"total": 0, "votes_yes": 0, "votes_no": 0, "decisions": 0, "published": 0, "rejected": 0}
    for ev in mod_activity:
        ev_uid = ev.get("user_id")
        if ev_uid is None:
            continue
        mod_totals_by_uid[int(ev_uid)] += 1
        if int(ev_uid) == int(user_id):
            user_mod["total"] += 1
            kind = ev.get("kind")
            val = ev.get("value")
            if kind == "vote":
                if val == "yes":
                    user_mod["votes_yes"] += 1
                elif val == "no":
                    user_mod["votes_no"] += 1
            elif kind == "decision":
                user_mod["decisions"] += 1
                if val == "published":
                    user_mod["published"] += 1
                elif val == "rejected":
                    user_mod["rejected"] += 1

    mod_block: Optional[Dict[str, Any]] = None
    if include_moderation and user_mod["total"] > 0:
        ranked_mods = [uid for uid, _ in mod_totals_by_uid.most_common()]
        rank = ranked_mods.index(int(user_id)) + 1 if int(user_id) in ranked_mods else len(ranked_mods)
        v_tot = user_mod["votes_yes"] + user_mod["votes_no"]
        yes_pct = round(user_mod["votes_yes"] * 100.0 / v_tot, 1) if v_tot else 0.0
        mod_block = {
            "rank": rank,
            "team_size": len(ranked_mods),
            "total": user_mod["total"],
            "votes": v_tot,
            "yes_pct": yes_pct,
            "decisions": user_mod["decisions"],
            "published": user_mod["published"],
            "rejected": user_mod["rejected"],
        }

    top_cat = sub_cats.most_common(1)[0][0] if sub_cats else None
    top_author = sub_authors.most_common(1)[0][0] if sub_authors else None
    user_rec = users_map.get(str(user_id)) or {}
    quiz_passed = bool(user_rec.get("quiz_passed_at")) if isinstance(user_rec, dict) else False

    authored_views = sum(a["views"] for a in authored)
    authored_reactions = sum(a["reactions"] for a in authored)
    authored_subs = sum(a["subs"] for a in authored)
    authored_updates = sum(a["updates"] for a in authored)
    authored_categories = len(authored_cats)

    archetype_key = _choose_archetype_key(
        mod_block=mod_block,
        authored=authored,
        authored_views=authored_views,
        authored_subs=authored_subs,
        authored_updates=authored_updates,
        authored_categories=authored_categories,
        has_all=has_all,
        sub_count=sub_count,
        caught_updates=caught_updates,
        quiz_passed=quiz_passed,
        top_category=top_cat,
    )

    global_top = []
    for p in plugins_list:
        slug = p.get("slug") or ""
        ch = channel_plugins.get(slug) or {}
        global_top.append(
            {
                "slug": slug,
                "name": _plugin_name(p, lang),
                "views": int(ch.get("v") or 0),
                "subs": int(sub_by_slug.get(slug, 0)),
                "opens": int(opens_map.get(slug, 0)),
                "year": _plugin_year(p),
            }
        )
    global_top.sort(key=lambda x: (-(x["subs"] * 400 + x["views"] + x["opens"] * 200)))

    plugins_2026 = sum(1 for p in plugins_list if _plugin_year(p) == 2026)
    updates_total = sum(len(p.get("updates") or []) for p in plugins_list)
    ch_totals = channel_snap.get("totals") or {}

    return {
        "user_id": int(user_id),
        "username": f"@{handle_norm}" if handle_norm else f"id{user_id}",
        "lang": lang,
        "quiz_passed": quiz_passed,
        "has_all": has_all,
        "all_channel_subs": all_channel_subs,
        "sub_count": sub_count,
        "percentile": percentile,
        "top_category": top_cat,
        "top_author": top_author,
        "caught_updates": caught_updates,
        "sub_rows": sub_rows[:7],
        "authored": authored,
        "authored_views": authored_views,
        "authored_reactions": authored_reactions,
        "authored_subs": authored_subs,
        "authored_updates": authored_updates,
        "authored_categories": authored_categories,
        "moderation": mod_block,
        "archetype_key": archetype_key,
        "archetype_label": t(archetype_key, lang),
        "archetype_desc": t(archetype_key.replace("wrapped_arch_", "wrapped_arch_desc_", 1), lang),
        "global": {
            "channel_subscribers": int(channel_snap.get("channel_subscribers") or 0),
            "bot_users": len(users_map),
            "total_plugins": len(plugins_list),
            "plugins_2026": plugins_2026,
            "total_updates": updates_total,
            "total_subscriptions": sum(sub_by_slug.values()),
            "channel_views": int(ch_totals.get("views_all_plugins") or 0),
            "channel_reactions": int(ch_totals.get("reactions_all_plugins") or 0),
            "top_plugins": global_top[:7],
        },
    }


@lru_cache(maxsize=64)
def _load_mono_font(size: int, bold: bool = False, lang: str = "ru"):
    if lang == "zh":
        for path in FONT_CANDIDATES_CJK:
            if not Path(path).is_file():
                continue
            try:
                idx = 1 if (bold and path.endswith("PingFang.ttc")) else 0
                return ImageFont.truetype(path, size, index=idx)
            except Exception:
                try:
                    return ImageFont.truetype(path, size)
                except Exception:
                    continue
    candidates = FONT_CANDIDATES_BOLD if bold else FONT_CANDIDATES_REGULAR
    for path in candidates:
        if not Path(path).is_file():
            continue
        try:
            font = ImageFont.truetype(path, size)
            if bold:
                try:
                    font.set_variation_by_name("Bold")
                except Exception:
                    pass
            return font
        except Exception:
            continue
    return ImageFont.load_default()


@lru_cache(maxsize=16)
def _load_sans_bold_font(size: int):
    for path, idx in FONT_CANDIDATES_SANS_BOLD:
        if not Path(path).is_file():
            continue
        try:
            return ImageFont.truetype(path, size, index=idx)
        except Exception:
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    return _load_mono_font(size, bold=True)


def _draw_tilted_mascot(canvas, cx: int, cy: int, size: int = 58, angle: float = -12.0) -> None:
    scale = 4
    box = int(size * 1.65) * scale
    patch = Image.new("RGBA", (box, box), (0, 0, 0, 0))
    pd = ImageDraw.Draw(patch)
    s = size * scale
    x0 = (box - s) // 2
    y0 = (box - s) // 2
    red = (232, 48, 48, 255)
    white = (255, 255, 255, 255)
    pd.rounded_rectangle((x0, y0, x0 + s, y0 + s), radius=int(s * 0.27), fill=red)
    eye_r = int(s * 0.085)
    el_x = x0 + int(s * 0.34)
    er_x = x0 + int(s * 0.66)
    e_y = y0 + int(s * 0.38)
    pd.ellipse((el_x - eye_r, e_y - eye_r, el_x + eye_r, e_y + eye_r), fill=white)
    pd.ellipse((er_x - eye_r, e_y - eye_r, er_x + eye_r, e_y + eye_r), fill=white)
    smile_box = (x0 + int(s * 0.25), y0 + int(s * 0.34), x0 + int(s * 0.75), y0 + int(s * 0.76))
    pd.arc(smile_box, start=20, end=160, fill=white, width=int(s * 0.085))
    rotated = patch.rotate(angle, resample=Image.BICUBIC, expand=False)
    final_box = box // scale
    icon = rotated.resize((final_box, final_box), resample=Image.LANCZOS)
    canvas.alpha_composite(icon, (cx - final_box // 2, cy - final_box // 2))


def _draw_dashed_line(d, x1: int, x2: int, y: int, color: Tuple[int, int, int, int]) -> None:
    x = x1
    dash = 8
    gap = 8
    while x < x2:
        d.line((x, y, min(x + dash, x2), y), fill=color, width=2)
        x += dash + gap


@lru_cache(maxsize=1)
def _load_header_logo():
    if Image is None or not HEADER_LOGO_PATH.is_file():
        return None
    with Image.open(HEADER_LOGO_PATH) as opened:
        return opened.convert("RGBA").resize((362, 118), resample=Image.LANCZOS)


@lru_cache(maxsize=4)
def _build_grain_tile(seed: int, tile_s: int = 128):
    rng = random.Random(seed)
    tile = Image.new("RGBA", (tile_s, tile_s), (0, 0, 0, 0))
    tp = tile.load()
    for ty in range(tile_s):
        for tx in range(tile_s):
            if rng.random() < 0.5:
                tp[tx, ty] = (59, 59, 59, 13)
    return tile


def _apply_paper_grain(paper_layer, rx1: int, ry1: int, rx2: int, ry2: int, seed: int) -> None:
    tile_s = 128
    tile = _build_grain_tile(seed, tile_s)
    noise_full = Image.new("RGBA", paper_layer.size, (0, 0, 0, 0))
    for ny in range(ry1, ry2, tile_s):
        for nx in range(rx1, rx2, tile_s):
            noise_full.paste(tile, (nx, ny))
    mask = paper_layer.getchannel("A")
    clipped = Image.new("RGBA", paper_layer.size, (0, 0, 0, 0))
    clipped.paste(noise_full, (0, 0), mask)
    paper_layer.alpha_composite(clipped)


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def render_wrapped_receipt_png(data: Dict[str, Any], mode: str = "personal") -> Optional[bytes]:
    if Image is None:
        return None

    lang = data.get("lang", "ru")
    authored = data.get("authored") or []
    mod = data.get("moderation")
    is_global = mode == "global"

    brand_red = (232, 48, 48, 255)
    paper = (249, 249, 249, 255)
    ink = (20, 22, 28, 255)
    muted = (108, 112, 122, 255)
    dash_col = (108, 112, 122, 166)
    coral = (232, 68, 42, 255)
    cobalt = (52, 84, 220, 255)

    sections: List[Tuple[str, Optional[Tuple[int, int, int, int]], List[Tuple[str, str]]]] = []

    if is_global:
        g = data["global"]
        top_rows = []
        for idx, p in enumerate(g["top_plugins"][:7], 1):
            label = f"{idx:02d}  {_truncate(p['name'], 20)}"
            val = f"{_fmt_compact(p['views'])} / {p['subs']}" if p["views"] else f"{p['subs']}"
            top_rows.append((label, val))
        sections.append((t("wrapped_rcpt_sec_top2026", lang), None, top_rows))
        sections.append(
            (
                t("wrapped_rcpt_sec_ecosystem", lang),
                coral,
                [
                    (t("wrapped_rcpt_k_ch_subs", lang), f"{g['channel_subscribers']:,}"),
                    (t("wrapped_rcpt_k_bot_users", lang), f"{g['bot_users']:,}"),
                    (t("wrapped_rcpt_k_plugins_yr", lang), f"{g['plugins_2026']} / {g['total_plugins']}"),
                    (t("wrapped_rcpt_k_updates", lang), f"{g['total_updates']:,}"),
                    (t("wrapped_rcpt_k_views", lang), f"{g['channel_views']:,}"),
                    (t("wrapped_rcpt_k_reactions", lang), f"{g['channel_reactions']:,}"),
                    (t("wrapped_rcpt_k_bot_subs", lang), f"{g['total_subscriptions']:,}"),
                ],
            )
        )
    else:
        if authored:
            author_rows = []
            for idx, p in enumerate(authored[:7], 1):
                yr = f" ({p['year']})" if p.get("year") else ""
                label = f"{idx:02d}  {_truncate(p['name'], 19)}{yr}"
                val = f"{_fmt_compact(p['views'])} / {p['subs']}" if p["views"] else f"{p['subs']}"
                author_rows.append((label, val))
            sections.append((t("wrapped_rcpt_sec_published", lang, n=len(authored)), None, author_rows))
            hit_2026 = next((a for a in authored if a.get("year") == 2026), authored[0])
            hit_val = (
                f"{_truncate(hit_2026['name'], 15)} ({_fmt_compact(hit_2026['views'])})"
                if hit_2026.get("views")
                else _truncate(hit_2026["name"], 18)
            )
            sections.append(
                (
                    t("wrapped_rcpt_sec_creator", lang),
                    coral,
                    [
                        (t("wrapped_rcpt_k_views", lang), f"{data['authored_views']:,}"),
                        (t("wrapped_rcpt_k_reactions", lang), f"{data['authored_reactions']:,}"),
                        (t("wrapped_rcpt_k_author_subs", lang), f"{data['authored_subs']:,}"),
                        (t("wrapped_rcpt_k_updates", lang), f"{data['authored_updates']:,}"),
                        (t("wrapped_rcpt_k_cats", lang), f"{data['authored_categories']} / 8"),
                        (t("wrapped_rcpt_k_top_hit", lang), hit_val),
                    ],
                )
            )
        else:
            sub_rows = data.get("sub_rows") or []
            if sub_rows:
                rows = []
                for idx, p in enumerate(sub_rows[:7], 1):
                    label = f"{idx:02d}  {_truncate(p['name'], 22)}"
                    val = f"{_fmt_compact(p['views'])} / {p['subs']}" if p["views"] else f"{p['subs']}"
                    rows.append((label, val))
                sections.append((t("wrapped_rcpt_sec_subs", lang, n=data["sub_count"]), None, rows))
            else:
                rows = []
                for idx, p in enumerate(data["global"]["top_plugins"][:5], 1):
                    label = f"{idx:02d}  {_truncate(p['name'], 22)}"
                    val = f"{_fmt_compact(p['views'])} / {p['subs']}" if p["views"] else f"{p['subs']}"
                    rows.append((label, val))
                sections.append((t("wrapped_rcpt_sec_hits", lang), None, rows))

            pct_val = (
                t("wrapped_rcpt_v_top_pct", lang, pct=max(1, round(100 - data["percentile"])))
                if data["sub_count"]
                else t("wrapped_rcpt_v_new", lang)
            )
            summary_rows = [
                (t("wrapped_rcpt_k_my_subs", lang), str(data["sub_count"])),
                (t("wrapped_rcpt_k_percentile", lang), pct_val),
                (t("wrapped_rcpt_k_caught_upd", lang), str(data["caught_updates"])),
                (t("wrapped_rcpt_k_top_cat", lang), (data["top_category"] or "all").upper()),
            ]
            if data.get("top_author"):
                summary_rows.append((t("wrapped_rcpt_k_fav_author", lang), _truncate(data["top_author"], 18)))
            if data.get("quiz_passed"):
                summary_rows.append((t("wrapped_rcpt_k_quiz", lang), t("wrapped_rcpt_v_quiz_ok", lang)))
            sections.append((t("wrapped_rcpt_sec_profile", lang), coral, summary_rows))

        if mod:
            sections.append(
                (
                    t("wrapped_rcpt_sec_mod", lang),
                    cobalt,
                    [
                        (
                            t("wrapped_rcpt_k_mod_rank", lang),
                            t("wrapped_rcpt_v_mod_rank", lang, rank=mod["rank"], total=mod["team_size"]),
                        ),
                        (t("wrapped_rcpt_k_mod_acts", lang), f"{mod['total']:,}"),
                        (
                            t("wrapped_rcpt_k_mod_dec", lang),
                            t(
                                "wrapped_rcpt_v_mod_dec",
                                lang,
                                dec=f"{mod['decisions']:,}",
                                pub=mod["published"],
                                rej=mod["rejected"],
                            ),
                        ),
                        (
                            t("wrapped_rcpt_k_mod_yes", lang),
                            t("wrapped_rcpt_v_mod_yes", lang, pct=mod["yes_pct"], votes=mod["votes"]),
                        ),
                    ],
                )
            )

    total_rows = sum(len(rows) for _, _, rows in sections)
    paper_h = 568 + len(sections) * 76 + total_rows * 37
    W = 1080
    H = max(1240, paper_h + 157)
    rx1, ry1, rx2, ry2 = 96, 68, 984, H - 89

    img = Image.new("RGBA", (W, H), brand_red)

    pts = []
    tooth = 22
    x = rx1
    up = True
    while x < rx2:
        pts.append((x, ry1 if up else ry1 + 15))
        x += tooth
        up = not up
    pts.append((rx2, ry1))
    pts.append((rx2, ry2))
    x = rx2
    up = False
    while x > rx1:
        pts.append((x, ry2 if up else ry2 - 15))
        x -= tooth
        up = not up
    pts.append((rx1, ry2))

    paper_layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    pd = ImageDraw.Draw(paper_layer)
    pd.polygon(pts, fill=paper)
    _apply_paper_grain(paper_layer, rx1, ry1, rx2, ry2, seed=1488)
    img.alpha_composite(paper_layer)

    logo_im = _load_header_logo()
    if logo_im is not None:
        img.alpha_composite(logo_im, (360, 114))
        d = ImageDraw.Draw(img)
    else:
        _draw_tilted_mascot(img, W // 2, 144, size=56, angle=-12.0)
        d = ImageDraw.Draw(img)
        d.text((W // 2, 190), "exteraPlugins Robot", font=_load_sans_bold_font(44), fill=ink, anchor="ma")

    f_sec = _load_mono_font(21, True, lang)
    f_user = _load_mono_font(25, True, lang)
    f_row = _load_mono_font(20, False, lang)
    f_sm = _load_mono_font(17, False, lang)

    L, R = 148, 931

    def center(y_pos: int, txt_str: str, font, fill=ink):
        d.text((W // 2, y_pos), txt_str, font=font, fill=fill, anchor="ma")

    _draw_dashed_line(d, L, R, 265, dash_col)

    if is_global:
        d.text((L, 289), t("wrapped_rcpt_edition_global", lang), font=f_sec, fill=ink)
        d.text((R, 289), t("wrapped_rcpt_plugins_badge", lang, n=data["global"]["total_plugins"]), font=f_sec, fill=cobalt, anchor="ra")
        d.text((L, 325), "2026 · @exteraPluginsSup", font=f_sm, fill=muted)
    else:
        cust_lbl = t("wrapped_rcpt_customer", lang)
        d.text((L, 289), cust_lbl, font=f_sec, fill=muted)
        cust_w = int(d.textlength(cust_lbl, font=f_sec))
        d.text((L + cust_w + 18, 285), _truncate(data["username"], 22), font=f_user, fill=ink)
        if data["has_all"] and data["sub_count"] > 1:
            sub_badge = t("wrapped_rcpt_sub_all", lang, n=data["sub_count"] - 1)
        elif data["has_all"]:
            sub_badge = t("wrapped_rcpt_sub_all_only", lang)
        else:
            sub_badge = t("wrapped_rcpt_subs_badge", lang, n=data["sub_count"])
        d.text((R, 289), sub_badge, font=f_sec, fill=cobalt, anchor="ra")

        if data["has_all"]:
            status_txt = t("wrapped_rcpt_status_all", lang, n=max(1, data["all_channel_subs"]))
        elif authored:
            status_txt = t("wrapped_rcpt_status_creator", lang)
        elif data["sub_count"] > 0:
            status_txt = t("wrapped_rcpt_status_top", lang, pct=max(1, round(100 - data["percentile"])))
        else:
            status_txt = t("wrapped_rcpt_status_new", lang)
        d.text((L, 325), _truncate(status_txt, 60), font=f_sm, fill=muted)

    _draw_dashed_line(d, L, R, 367, dash_col)
    y = 393

    dot_step = max(1.0, d.textlength(".", font=f_row))
    for sec_idx, (header, header_color, rows) in enumerate(sections):
        d.text((L, y), header, font=f_sec, fill=header_color or ink)
        if header_color is None:
            d.text((R, y), t("wrapped_rcpt_col_views_subs", lang), font=f_sec, fill=ink, anchor="ra")
        y += 40 if sec_idx == 0 else 38
        row_step = 38 if sec_idx == 0 else 36
        target_dot_x = 515 if sec_idx == 0 else 495
        for k, v in rows:
            d.text((L, y), k, font=f_row, fill=ink)
            d.text((R, y), v, font=f_row, fill=ink, anchor="ra")
            key_w = d.textlength(k, font=f_row)
            val_w = d.textlength(v, font=f_row)
            max_end_x = min(target_dot_x, R - val_w - 24)
            start_x = L + key_w + 14
            if max_end_x > start_x + dot_step * 2:
                dots_n = max(2, int((max_end_x - start_x) // dot_step))
                d.text((start_x, y), "." * dots_n, font=f_row, fill=ink)
            y += row_step
        _draw_dashed_line(d, L, R, y + 12, dash_col)
        y += 38

    stamp_w = 430
    stamp_label = t("wrapped_rcpt_era_stamp", lang) if is_global else _truncate(data["archetype_label"].upper(), 26)
    f_stamp_top = _load_mono_font(14, True, lang)
    f_stamp_val = _load_mono_font(20, True, lang)
    if d.textlength(stamp_label, font=f_stamp_val) > stamp_w - 28:
        f_stamp_val = _load_mono_font(17, True, lang)
    d.rounded_rectangle((L, y, L + stamp_w, y + 74), radius=12, outline=coral, width=3)
    d.text((L + stamp_w // 2, y + 24), t("wrapped_rcpt_stamp_title", lang), font=f_stamp_top, fill=coral, anchor="mm")
    d.text((L + stamp_w // 2, y + 51), stamp_label, font=f_stamp_val, fill=coral, anchor="mm")

    f_right_top = _load_mono_font(18, True, lang)
    f_right_sub = _load_mono_font(17, True, lang)
    if is_global:
        d.text((R, y + 14), t("wrapped_rcpt_right_top_author", lang), font=f_right_top, fill=ink, anchor="ra")
        d.text((R, y + 46), t("wrapped_rcpt_right_top_author_sub", lang), font=f_right_sub, fill=cobalt, anchor="ra")
    elif authored:
        top_hit = authored[0]
        d.text((R, y + 14), t("wrapped_rcpt_right_hit", lang, name=_truncate(top_hit["name"], 15)), font=f_right_top, fill=ink, anchor="ra")
        d.text((R, y + 46), t("wrapped_rcpt_right_views", lang, views=_fmt_compact(top_hit["views"])), font=f_right_sub, fill=cobalt, anchor="ra")
    else:
        d.text((R, y + 14), t("wrapped_rcpt_right_subs", lang, n=data["sub_count"]), font=f_right_top, fill=ink, anchor="ra")
        d.text((R, y + 46), t("wrapped_rcpt_right_upds", lang, n=data["caught_updates"]), font=f_right_sub, fill=cobalt, anchor="ra")

    by = y + 100
    pattern = [5, 2, 6, 2, 3, 5, 2, 2, 8, 3, 2, 4, 6, 2, 3, 2, 5, 4, 2, 7, 3, 2, 4, 2, 7, 3, 5, 2, 4, 2, 6, 3, 2, 5, 4, 2, 3, 6, 2, 5, 3, 2, 7, 2, 4, 5, 2, 3]
    total_bw = sum(w * 2 + 4 for w in pattern)
    cx = (W - total_bw) // 2
    for idx, w in enumerate(pattern):
        bw = w * 2
        if idx % 2 == 0:
            d.rectangle((cx, by, cx + bw, by + 62), fill=ink)
        cx += bw + 4

    center(by + 78, t("wrapped_rcpt_footer", lang), f_sm, muted)

    buf = BytesIO()
    img.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def render_wrapped_caption(data: Dict[str, Any], mode: str = "personal") -> str:
    lang = data.get("lang", "ru")
    if mode == "global":
        g = data["global"]
        return t(
            "wrapped_global_caption",
            lang,
            channel_subs=_fmt_compact(g["channel_subscribers"]),
            bot_users=f"{g['bot_users']:,}".replace(",", " "),
            plugins_2026=g["plugins_2026"],
            total_plugins=g["total_plugins"],
            views=_fmt_compact(g["channel_views"]),
            reactions=f"{g['channel_reactions']:,}".replace(",", " "),
        )
    if data.get("authored"):
        return t(
            "wrapped_creator_caption",
            lang,
            username=html.escape(str(data["username"])),
            archetype=html.escape(str(data["archetype_label"])),
            archetype_desc=html.escape(str(data.get("archetype_desc", ""))),
            count=len(data["authored"]),
            views=_fmt_compact(data["authored_views"]),
            subs=data["authored_subs"],
        )
    return t(
        "wrapped_personal_caption",
        lang,
        username=html.escape(str(data["username"])),
        archetype=html.escape(str(data["archetype_label"])),
        archetype_desc=html.escape(str(data.get("archetype_desc", ""))),
        subs=data["sub_count"],
        updates=data["caught_updates"],
    )


def render_wrapped_inline_text(data: Dict[str, Any], mode: str = "personal") -> str:
    if mode == "global":
        g = data["global"]
        lines = [
            "EXTERA PLUGINS · WRAPPED 2026",
            "------------------------------",
            f"CHANNEL ..... {_fmt_compact(g['channel_subscribers'])} subs",
            f"BOT USERS ... {g['bot_users']:,}",
            f"PLUGINS ..... {g['plugins_2026']} in 2026 ({g['total_plugins']} all)",
            f"VIEWS ....... {_fmt_compact(g['channel_views'])}",
            f"REACTIONS ... {g['channel_reactions']:,}",
            f"UPDATES ..... {g['total_updates']:,}",
            "------------------------------",
            "ERA: LIQUID GLASS 2026",
        ]
        return f"<b>exteraPlugins Wrapped 2026</b>\n<pre>{chr(10).join(lines)}</pre>"

    username = html.escape(str(data["username"]))
    archetype_label = html.escape(str(data["archetype_label"]))
    lines = [
        "EXTERA PLUGINS · RECEIPT #2026",
        "------------------------------",
        f"USER ........ {username}",
        f"ARCHETYPE ... {archetype_label}",
    ]
    authored = data.get("authored") or []
    if authored:
        top_hit = html.escape(_truncate(str(authored[0]["name"]), 18))
        lines.extend(
            [
                f"PLUGINS ..... {len(authored)}",
                f"VIEWS ....... {_fmt_compact(data['authored_views'])}",
                f"REACTIONS ... {data['authored_reactions']:,}",
                f"SUBSCRIBERS . {data['authored_subs']:,}",
                f"TOP HIT ..... {top_hit}",
            ]
        )
    else:
        lines.extend(
            [
                f"SUBS ........ {data['sub_count']}",
                f"UPDATES ..... {data['caught_updates']}",
                f"CATEGORY .... {html.escape(str((data['top_category'] or 'all').upper()))}",
            ]
        )
        if data.get("top_author"):
            lines.append(f"FAV AUTHOR .. {html.escape(_truncate(str(data['top_author']), 18))}")
    lines.append("------------------------------")
    return f"<b>exteraPlugins Wrapped 2026 — {username}</b>\n<pre>{chr(10).join(lines)}</pre>"
