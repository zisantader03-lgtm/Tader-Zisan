import asyncio
import html
import json
import logging
import os
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import aiohttp
from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# ==========================================
# CONFIGURATION
# ==========================================
BOT_TOKEN = "8703362324:AAHJTF3ZbcjJmJfPJ8f7GuSwNbyRlSRQFeQ"  # @BotFather token
OWNER_ID = 8721067568               # Your numeric Telegram user ID
DATA_FILE = "bot_data.json"

DEFAULT_PATH_30S = "saasLottery/WinGo?gameCode=WinGo_30S&lottery=WinGo"
DEFAULT_PATH_1M = "saasLottery/WinGo?gameCode=WinGo_1M&lottery=WinGo"

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)


# ==========================================
# PERSISTENT DATA STORAGE
# ==========================================
def default_emojis() -> Dict[str, str]:
    return {
        "header": "💎",
        "big": "🔥",
        "small": "❄️",
        "win": "✅",
        "loss": "❌",
        "alert": "🚨",
        "trophy": "🏆",
        "button": "🟢",
    }


def default_config() -> Dict[str, Any]:
    return {
        "brand_name": "VIP WINGO SIGNAL PRO",
        "active_game": "30S",       # "30S" or "1M"
        "api_url_30s": "",
        "api_url_1m": "",
        "api_method": "GET",        # GET or POST
        "admin_contact": "",        # @username or numeric ID
        "admins": [OWNER_ID],
        "groups": [],               # [{"id": -100..., "title": "Group Name"}]
        "round_seconds": 30,        # 30 for 30S, 60 for 1M (or custom)
        "popup_delay": 8,           # Pre-signal popup countdown seconds
        "cooldown_seconds": 2,      # Delay after result before next signal
        "max_signals": 0,           # 0 = Unlimited
        "session_minutes": 0,       # 0 = Unlimited
        "result_timeout": 25,       # Extra seconds to wait for API result
        "prediction_mode": "SMART", # SMART, TREND, ANTI_TREND, STREAK_BREAK, MIRROR
        "max_step": 3,              # Martingale max level
        "base_bet": 10,             # Base bet amount display
        "bet_multiplier": 3,        # Multiplier per loss step
        "emoji_mode": "STANDARD",   # STANDARD, CUSTOM, OFF
        "emojis": default_emojis(),
        "timer_presets": [],
        "stats": {
            "total_sessions": 0,
            "total_signals": 0,
            "total_wins": 0,
            "total_losses": 0,
            "best_streak": 0,
            "history": [],
        },
    }


def load_config() -> Dict[str, Any]:
    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            cfg = default_config()
            if "api_url" in data and not data.get("api_url_30s"):
                data["api_url_30s"] = data["api_url"]
            for k, v in data.items():
                if k == "stats" and isinstance(v, dict):
                    cfg["stats"].update(v)
                elif k == "emojis" and isinstance(v, dict):
                    cfg["emojis"].update(v)
                elif k in cfg:
                    cfg[k] = v
            if OWNER_ID not in cfg["admins"]:
                cfg["admins"].append(OWNER_ID)
            return cfg
        except Exception as e:
            logger.error("Failed to load config: %s", e)
    return default_config()


def save_config(cfg: Dict[str, Any]) -> None:
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)


CONFIG: Dict[str, Any] = load_config()
USER_STATES: Dict[int, str] = {}
SIGNAL_STATE: Dict[str, Any] = {
    "running": False,
    "task": None,
    "stop_event": None,
    "start_time": None,
    "total_signals": 0,
    "wins": 0,
    "losses": 0,
    "step": 1,
    "streak": 0,
    "max_session_streak": 0,
    "round_log": [],  # [{"no": 1, "period": "...", "pred": "BIG", "actual": "BIG", "num": 7, "result": "WIN"}]
    "summary_sent": False,
}


# ==========================================
# EMOJI, GREEN BUTTON & SAFE SEND HELPERS
# ==========================================
def is_admin(user_id: int) -> bool:
    return user_id == OWNER_ID or user_id in CONFIG.get("admins", [])


def get_active_api_url(game_mode: Optional[str] = None) -> str:
    mode = game_mode or CONFIG.get("active_game", "30S")
    if mode == "1M":
        return CONFIG.get("api_url_1m", "").strip()
    return CONFIG.get("api_url_30s", "").strip()


def em(key: str, space_after: bool = True) -> str:
    mode = CONFIG.get("emoji_mode", "STANDARD")
    if mode == "OFF":
        return ""
    if mode == "STANDARD":
        val = default_emojis().get(key, "")
    else:
        val = CONFIG.get("emojis", {}).get(key) or default_emojis().get(key, "")
    if not val:
        return ""
    return f"{val} " if space_after else val


def strip_tg_emoji(text: str) -> str:
    return re.sub(r"<tg-emoji[^>]*>(.*?)</tg-emoji>", r"\1", text)


def plain_btn_emoji(key: str) -> str:
    mode = CONFIG.get("emoji_mode", "STANDARD")
    if mode == "OFF":
        return ""
    raw = (
        default_emojis().get(key, "")
        if mode == "STANDARD"
        else CONFIG.get("emojis", {}).get(key, default_emojis().get(key, ""))
    )
    cleaned = strip_tg_emoji(raw).strip()
    return f"{cleaned} " if cleaned else ""


def g_btn(
    text: str,
    callback_data: Optional[str] = None,
    url: Optional[str] = None,
    use_style: bool = True,
) -> InlineKeyboardButton:
    kwargs: Dict[str, Any] = {}
    if use_style:
        kwargs["api_kwargs"] = {"style": "success"}
    if url is not None:
        return InlineKeyboardButton(text=text, url=url, **kwargs)
    return InlineKeyboardButton(text=text, callback_data=callback_data, **kwargs)


def g_key(text: str, use_style: bool = True) -> KeyboardButton:
    if use_style:
        return KeyboardButton(text=text, api_kwargs={"style": "success"})
    return KeyboardButton(text=text)


def main_menu_keyboard(use_style: bool = True) -> ReplyKeyboardMarkup:
    keyboard = [
        [g_key("GRUP MANEJ", use_style), g_key("ADMIN", use_style)],
        [g_key("MARKET VALU", use_style), g_key("TIMER & STATS", use_style)],
        [g_key("START SIGNAL", use_style), g_key("STOP SIGNAL", use_style)],
    ]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)


def get_admin_button_markup(use_style: bool = True) -> Optional[InlineKeyboardMarkup]:
    contact = CONFIG.get("admin_contact", "").strip()
    if not contact:
        return None

    if contact.startswith("@"):
        url = f"https://t.me/{contact[1:]}"
    elif contact.isdigit():
        url = f"tg://user?id={contact}"
    elif contact.startswith(("http://", "https://", "tg://")):
        url = contact
    else:
        url = f"https://t.me/{contact}"

    btn_prefix = plain_btn_emoji("button")
    return InlineKeyboardMarkup(
        [[g_btn(f"{btn_prefix}CONTACT ADMIN / VIP SUPPORT", url=url, use_style=use_style)]]
    )


async def send_safe_reply(
    target_message: Any,
    text: str,
    markup_builder: Any = None,
) -> None:
    for use_style in (True, False):
        for clean_emoji in (False, True):
            payload_text = strip_tg_emoji(text) if clean_emoji else text
            markup = markup_builder(use_style) if markup_builder else None
            try:
                await target_message.reply_text(
                    text=payload_text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=markup,
                    disable_web_page_preview=True,
                )
                return
            except BadRequest as e:
                err_s = str(e).lower()
                if "style" in err_s and use_style:
                    break
                if ("emoji" in err_s or "parse" in err_s or "entity" in err_s) and not clean_emoji:
                    continue
                if use_style:
                    break
                logger.error("send_safe_reply failed: %s", e)
                return


async def edit_safe_query(
    query: Any,
    text: str,
    markup_builder: Any = None,
) -> None:
    for use_style in (True, False):
        for clean_emoji in (False, True):
            payload_text = strip_tg_emoji(text) if clean_emoji else text
            markup = markup_builder(use_style) if markup_builder else None
            try:
                await query.edit_message_text(
                    text=payload_text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=markup,
                    disable_web_page_preview=True,
                )
                return
            except BadRequest as e:
                err_s = str(e).lower()
                if "message is not modified" in err_s:
                    return
                if "style" in err_s and use_style:
                    break
                if ("emoji" in err_s or "parse" in err_s or "entity" in err_s) and not clean_emoji:
                    continue
                if use_style:
                    break
                logger.error("edit_safe_query failed: %s", e)
                return


async def send_to_groups(
    app: Application,
    text: str,
    include_admin_btn: bool = True,
    reply_map: Optional[Dict[int, int]] = None,
) -> Dict[int, int]:
    """
    সব কানেক্টেড গ্রুপে মেসেজ পাঠায় এবং {chat_id: message_id} রিটার্ন করে,
    যাতে পরবর্তীতে সিগন্যাল মেসেজে সরাসরি Reply করে 1-to-1 WIN/LOSS দেখানো যায়।
    """
    groups = CONFIG.get("groups", [])
    sent_ids: Dict[int, int] = {}

    for grp in list(groups):
        chat_id = grp["id"]
        reply_id = reply_map.get(chat_id) if reply_map else None
        delivered = False

        for use_style in (True, False):
            if delivered:
                break
            for clean_emoji in (False, True):
                payload_text = strip_tg_emoji(text) if clean_emoji else text
                markup = get_admin_button_markup(use_style=use_style) if include_admin_btn else None
                try:
                    msg = await app.bot.send_message(
                        chat_id=chat_id,
                        text=payload_text,
                        parse_mode=ParseMode.HTML,
                        reply_markup=markup,
                        reply_to_message_id=reply_id,
                        disable_web_page_preview=True,
                    )
                    sent_ids[chat_id] = msg.message_id
                    delivered = True
                    break
                except BadRequest as e:
                    err_s = str(e).lower()
                    if "reply" in err_s or "message to reply not found" in err_s:
                        reply_id = None
                        continue
                    if "style" in err_s and use_style:
                        break
                    if ("emoji" in err_s or "parse" in err_s) and not clean_emoji:
                        continue
                    logger.error("Group send BadRequest (%s): %s", chat_id, e)
                    break
                except Exception as e:
                    logger.error("Group send error (%s): %s", chat_id, e)
                    delivered = True
                    break
    return sent_ids


# ==========================================
# API PARSER & PREDICTION ENGINE
# ==========================================
def extract_records(payload: Any) -> List[Dict[str, Any]]:
    raw_list = None

    if isinstance(payload, list):
        raw_list = payload
    elif isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, dict):
            for key in ("list", "records", "rows", "history", "data"):
                if isinstance(data.get(key), list):
                    raw_list = data[key]
                    break
        elif isinstance(data, list):
            raw_list = data

        if raw_list is None:
            for key in ("list", "records", "rows", "result", "history"):
                if isinstance(payload.get(key), list):
                    raw_list = payload[key]
                    break

    if not raw_list:
        return []

    parsed: List[Dict[str, Any]] = []
    for item in raw_list:
        if not isinstance(item, dict):
            continue

        issue = (
            item.get("issueNumber")
            or item.get("period")
            or item.get("issue")
            or item.get("expect")
            or item.get("gamePeriod")
            or item.get("drawIssue")
        )
        num_val = (
            item.get("number")
            if item.get("number") is not None
            else item.get("openNum")
            if item.get("openNum") is not None
            else item.get("code")
            if item.get("code") is not None
            else item.get("openCode")
            if item.get("openCode") is not None
            else item.get("result")
        )

        if issue is None or num_val is None or str(num_val).strip() == "":
            continue

        try:
            num_str = str(num_val).strip()
            if "," in num_str:
                num_str = num_str.split(",")[-1].strip()
            number = int(num_str) % 10
        except ValueError:
            continue

        size = "BIG" if number >= 5 else "SMALL"
        if number in (0, 5):
            color = "VIOLET"
        elif number in (1, 3, 7, 9):
            color = "GREEN"
        else:
            color = "RED"

        parsed.append(
            {
                "issue": str(issue),
                "number": number,
                "size": size,
                "color": color,
            }
        )
    return parsed


async def fetch_wingo_results(
    game_mode: Optional[str] = None,
) -> Tuple[bool, List[Dict[str, Any]], str]:
    mode = game_mode or CONFIG.get("active_game", "30S")
    api_url = get_active_api_url(mode)
    if not api_url:
        return (
            False,
            [],
            f"WinGo {mode} API URL is not set. Configure it in ADMIN menu.",
        )

    method = CONFIG.get("api_method", "GET").upper()
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept": "application/json, text/plain, */*",
    }

    try:
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            req_coro = (
                session.post(api_url, headers=headers)
                if method == "POST"
                else session.get(api_url, headers=headers)
            )
            async with req_coro as resp:
                if resp.status != 200:
                    return False, [], f"{mode} API HTTP Status: {resp.status}"
                text = await resp.text()
                try:
                    data = json.loads(text)
                except json.JSONDecodeError:
                    return False, [], f"{mode} API did not return valid JSON."

                records = extract_records(data)
                if not records:
                    return (
                        False,
                        [],
                        f"{mode} API responded, but result list could not be parsed.",
                    )
                return True, records, "OK"
    except Exception as e:
        return False, [], f"{mode} API Connection Failed: {e}"


def predict_next_signal(records: List[Dict[str, Any]]) -> Tuple[str, str, int]:
    mode = CONFIG.get("prediction_mode", "SMART")
    recent = records[:12]
    sizes = [r["size"] for r in recent]
    big_count = sizes.count("BIG")
    small_count = sizes.count("SMALL")

    if mode == "TREND":
        prediction = sizes[0]
        confidence = 84
    elif mode == "ANTI_TREND":
        prediction = "SMALL" if sizes[0] == "BIG" else "BIG"
        confidence = 82
    elif mode == "STREAK_BREAK":
        if len(sizes) >= 2 and sizes[0] == sizes[1]:
            prediction = "SMALL" if sizes[0] == "BIG" else "BIG"
            confidence = 88
        else:
            prediction = sizes[0]
            confidence = 80
    elif mode == "MIRROR":
        idx = min(3, len(sizes) - 1)
        prediction = sizes[idx]
        confidence = 83
    else:
        if len(sizes) >= 3 and sizes[0] == sizes[1] == sizes[2]:
            prediction = "SMALL" if sizes[0] == "BIG" else "BIG"
            confidence = 90
        elif len(sizes) >= 4 and sizes[0] != sizes[1] and sizes[1] != sizes[2]:
            prediction = "SMALL" if sizes[0] == "BIG" else "BIG"
            confidence = 87
        else:
            prediction = "BIG" if small_count > big_count else "SMALL"
            confidence = 85

    color_hint = "GREEN / RED" if prediction == "BIG" else "RED / GREEN"
    return prediction, color_hint, confidence


def next_issue_number(current_issue: str) -> str:
    match = re.search(r"(\d+)$", current_issue)
    if match:
        num_str = match.group(1)
        prefix = current_issue[: match.start(1)]
        nxt = str(int(num_str) + 1).zfill(len(num_str))
        return f"{prefix}{nxt}"
    return f"{current_issue}+1"


def calculate_step_bet(step: int) -> int:
    base = CONFIG.get("base_bet", 10)
    mult = CONFIG.get("bet_multiplier", 3)
    return int(base * (mult ** max(0, step - 1)))


# ==========================================
# SIGNAL ENGINE & 1-BY-1 WIN/LOSS TRACKER
# ==========================================
def record_session_stats(reason: str, duration_str: str, game_mode: str) -> None:
    total = SIGNAL_STATE["total_signals"]
    wins = SIGNAL_STATE["wins"]
    losses = SIGNAL_STATE["losses"]
    if total <= 0:
        return

    stats = CONFIG["stats"]
    stats["total_sessions"] += 1
    stats["total_signals"] += total
    stats["total_wins"] += wins
    stats["total_losses"] += losses
    if SIGNAL_STATE["max_session_streak"] > stats.get("best_streak", 0):
        stats["best_streak"] = SIGNAL_STATE["max_session_streak"]

    win_rate = round((wins / total) * 100, 1)
    entry = {
        "time": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "game": game_mode,
        "signals": total,
        "wins": wins,
        "losses": losses,
        "rate": win_rate,
        "duration": duration_str,
        "reason": reason,
    }
    history = stats.get("history", [])
    history.insert(0, entry)
    stats["history"] = history[:10]
    save_config(CONFIG)


def format_one_by_one_log(limit: int = 8) -> str:
    logs = SIGNAL_STATE.get("round_log", [])
    if not logs:
        return "<i>No completed rounds yet.</i>"
    recent = logs[-limit:]
    lines = []
    for r in recent:
        tag = f"{em('win', True)}WIN" if r["result"] == "WIN" else f"{em('loss', True)}LOSS"
        short_p = r["period"][-5:]
        lines.append(
            f"<code>#{r['no']:02d}</code> <code>{html.escape(short_p)}</code> "
            f"<b>{r['pred']:<5}</b> -> <code>{r['num']}</code> | {tag}"
        )
    return "\n".join(lines)


async def send_final_summary(app: Application, reason: str, game_mode: str) -> None:
    if SIGNAL_STATE.get("summary_sent"):
        return
    SIGNAL_STATE["summary_sent"] = True

    total = SIGNAL_STATE["total_signals"]
    wins = SIGNAL_STATE["wins"]
    losses = SIGNAL_STATE["losses"]
    win_rate = (wins / total * 100) if total > 0 else 0.0
    best_streak = SIGNAL_STATE["max_session_streak"]

    start_dt: Optional[datetime] = SIGNAL_STATE.get("start_time")
    duration_str = "0m 0s"
    if start_dt:
        secs = int((datetime.now() - start_dt).total_seconds())
        duration_str = f"{secs // 60}m {secs % 60}s"

    record_session_stats(reason, duration_str, game_mode)
    brand = html.escape(CONFIG.get("brand_name", "VIP WINGO SIGNAL PRO"))
    board = format_one_by_one_log(limit=15)

    summary_text = (
        f"┏━━━━━━━━━━━━━━━━━━━━━━━━━━┓\n"
        f"  {em('trophy')}<b>{brand} - FINAL REPORT</b>\n"
        f"┗━━━━━━━━━━━━━━━━━━━━━━━━━━┛\n\n"
        f"<blockquote><b>Status   :</b> {html.escape(reason)}\n"
        f"<b>Game     :</b> WinGo {game_mode}\n"
        f"<b>Duration :</b> <code>{duration_str}</code>\n"
        f"<b>Signals  :</b> <code>{total}</code>\n"
        f"<b>Wins     :</b> {em('win')}<code>{wins}</code>\n"
        f"<b>Losses   :</b> {em('loss')}<code>{losses}</code>\n"
        f"<b>Streak   :</b> <code>{best_streak}</code>\n"
        f"<b>Accuracy :</b> <code>{win_rate:.1f}%</code></blockquote>\n\n"
        f"<b>1-BY-1 ROUND SCOREBOARD:</b>\n"
        f"{board}\n\n"
        f"<i>Thank you for trading with us. Contact Admin below for VIP access.</i>"
    )
    await send_to_groups(app, summary_text, include_admin_btn=True)


async def signal_loop(app: Application, admin_chat_id: int) -> None:
    stop_event: asyncio.Event = SIGNAL_STATE["stop_event"]
    SIGNAL_STATE["start_time"] = datetime.now()
    SIGNAL_STATE["total_signals"] = 0
    SIGNAL_STATE["wins"] = 0
    SIGNAL_STATE["losses"] = 0
    SIGNAL_STATE["step"] = 1
    SIGNAL_STATE["streak"] = 0
    SIGNAL_STATE["max_session_streak"] = 0
    SIGNAL_STATE["round_log"] = []
    SIGNAL_STATE["summary_sent"] = False

    brand = html.escape(CONFIG.get("brand_name", "VIP WINGO SIGNAL PRO"))
    game_mode = CONFIG.get("active_game", "30S")
    round_seconds = CONFIG.get("round_seconds", 30 if game_mode == "30S" else 60)
    popup_delay = CONFIG.get("popup_delay", 8)
    cooldown_seconds = CONFIG.get("cooldown_seconds", 2)
    max_signals = CONFIG.get("max_signals", 0)
    session_minutes = CONFIG.get("session_minutes", 0)
    result_timeout = CONFIG.get("result_timeout", 25)

    try:
        # 1. Pre-signal Popup Alert
        popup_text = (
            f"┏━━━━━━━━━━━━━━━━━━━━━━━━━━┓\n"
            f"  {em('alert')}<b>{brand} - SESSION ALERT</b>\n"
            f"┗━━━━━━━━━━━━━━━━━━━━━━━━━━┛\n\n"
            f"<blockquote><b>Status   :</b> LIVE SIGNALS STARTING\n"
            f"<b>Game     :</b> WinGo {game_mode} ({round_seconds}s)\n"
            f"<b>Strategy :</b> {CONFIG.get('prediction_mode', 'SMART')} ({CONFIG.get('max_step', 3)}-Step)\n"
            f"<b>Base Bet :</b> <code>{CONFIG.get('base_bet', 10)}</code> (x{CONFIG.get('bet_multiplier', 3)})\n"
            f"<b>Target   :</b> <code>{max_signals if max_signals > 0 else 'Unlimited'}</code> Signals\n"
            f"<b>Starts In:</b> <code>{popup_delay} Seconds</code></blockquote>\n\n"
            f"<i>Keep your balance ready. Stay active in the group.</i>"
        )
        await send_to_groups(app, popup_text, include_admin_btn=True)

        for _ in range(popup_delay):
            if stop_event.is_set():
                return
            await asyncio.sleep(1)

        last_sent_issue = None

        while not stop_event.is_set():
            if session_minutes > 0:
                elapsed_min = (datetime.now() - SIGNAL_STATE["start_time"]).total_seconds() / 60
                if elapsed_min >= session_minutes:
                    await send_final_summary(
                        app, f"Session Timer Completed ({session_minutes} Min)", game_mode
                    )
                    break

            if max_signals > 0 and SIGNAL_STATE["total_signals"] >= max_signals:
                await send_final_summary(
                    app, f"Signal Target Completed ({max_signals} Signals)", game_mode
                )
                break

            ok, records, err = await fetch_wingo_results(game_mode)
            if not ok or not records:
                await app.bot.send_message(
                    chat_id=admin_chat_id,
                    text=f"[WARN] Signal Loop ({game_mode}): {err}\nRetrying in 5s...",
                )
                for _ in range(5):
                    if stop_event.is_set():
                        break
                    await asyncio.sleep(1)
                continue

            latest_issue = records[0]["issue"]
            target_issue = next_issue_number(latest_issue)

            if target_issue == last_sent_issue:
                await asyncio.sleep(2)
                continue

            prediction, color_hint, confidence = predict_next_signal(records)
            step = SIGNAL_STATE["step"]
            bet_amt = calculate_step_bet(step)
            pred_em = em("big") if prediction == "BIG" else em("small")
            round_no = SIGNAL_STATE["total_signals"] + 1

            # 2. Premium Signal Card
            signal_text = (
                f"┏━━━━━━━━━━━━━━━━━━━━━━━━━━┓\n"
                f"  {em('header')}<b>{brand}</b>\n"
                f"┗━━━━━━━━━━━━━━━━━━━━━━━━━━┛\n\n"
                f"<blockquote><b>Round  :</b> <code>#{round_no:02d}</code>\n"
                f"<b>Period :</b> <code>{html.escape(target_issue)}</code>\n"
                f"<b>Game   :</b> WinGo {game_mode} ({round_seconds}s)\n"
                f"<b>Signal :</b> {pred_em}<b>[ {prediction} ]</b>\n"
                f"<b>Color  :</b> {color_hint}\n"
                f"<b>Step   :</b> <code>LEVEL {step}</code> (Unit: <code>{bet_amt}</code>)\n"
                f"<b>Power  :</b> <code>{confidence}%</code></blockquote>\n\n"
                f"<i>Result will auto-update after {round_seconds}s...</i>"
            )
            signal_msg_map = await send_to_groups(app, signal_text, include_admin_btn=True)
            last_sent_issue = target_issue

            # 3. Robust Result Polling (matches target_issue OR newest completed period)
            wait_limit = round_seconds + result_timeout
            waited = 0
            result_record = None

            while waited < wait_limit and not stop_event.is_set():
                await asyncio.sleep(3)
                waited += 3
                ok2, new_records, _ = await fetch_wingo_results(game_mode)
                if ok2 and new_records:
                    for rec in new_records:
                        if rec["issue"] == target_issue:
                            result_record = rec
                            break
                    if not result_record and new_records[0]["issue"] != latest_issue:
                        result_record = new_records[0]
                if result_record:
                    break

            if stop_event.is_set():
                break

            if not result_record:
                await send_to_groups(
                    app,
                    f"<b>[TIMEOUT]</b> Period <code>{html.escape(target_issue)}</code> API response delayed. Moving to next round.",
                    include_admin_btn=False,
                    reply_map=signal_msg_map,
                )
                continue

            # 4. 1-to-1 WIN / LOSS Evaluation & Reply
            actual_issue = result_record["issue"]
            actual_size = result_record["size"]
            actual_num = result_record["number"]
            actual_color = result_record["color"]
            is_win = actual_size == prediction

            SIGNAL_STATE["total_signals"] += 1
            if is_win:
                SIGNAL_STATE["wins"] += 1
                SIGNAL_STATE["streak"] += 1
                if SIGNAL_STATE["streak"] > SIGNAL_STATE["max_session_streak"]:
                    SIGNAL_STATE["max_session_streak"] = SIGNAL_STATE["streak"]
                SIGNAL_STATE["step"] = 1
                res_label = "WIN"
                status_banner = f"{em('win')}<b>RESULT : [ WIN ]</b> {em('win', False)}"
            else:
                SIGNAL_STATE["losses"] += 1
                SIGNAL_STATE["streak"] = 0
                if SIGNAL_STATE["step"] < CONFIG.get("max_step", 3):
                    SIGNAL_STATE["step"] += 1
                else:
                    SIGNAL_STATE["step"] = 1
                res_label = "LOSS"
                status_banner = f"{em('loss')}<b>RESULT : [ LOSS ]</b> (NEXT STEP)"

            SIGNAL_STATE["round_log"].append(
                {
                    "no": SIGNAL_STATE["total_signals"],
                    "period": actual_issue,
                    "pred": prediction,
                    "actual": actual_size,
                    "num": actual_num,
                    "result": res_label,
                }
            )

            tot = SIGNAL_STATE["total_signals"]
            rate = (SIGNAL_STATE["wins"] / tot * 100) if tot > 0 else 0.0
            recent_log = format_one_by_one_log(limit=5)

            result_text = (
                f"┏━━━━━━━━━━━━━━━━━━━━━━━━━━┓\n"
                f"  {status_banner}\n"
                f"┗━━━━━━━━━━━━━━━━━━━━━━━━━━┛\n\n"
                f"<blockquote><b>Period :</b> <code>{html.escape(actual_issue)}</code>\n"
                f"<b>Result :</b> <code>{actual_num}</code> ({actual_size} | {actual_color})\n"
                f"<b>Score  :</b> {em('win')}<code>{SIGNAL_STATE['wins']}</code>  |  {em('loss')}<code>{SIGNAL_STATE['losses']}</code> (<code>{rate:.1f}%</code>)\n"
                f"<b>Streak :</b> <code>{SIGNAL_STATE['streak']}</code></blockquote>\n\n"
                f"<b>1-BY-1 SCOREBOARD:</b>\n"
                f"{recent_log}"
            )
            await send_to_groups(
                app, result_text, include_admin_btn=True, reply_map=signal_msg_map
            )

            for _ in range(cooldown_seconds):
                if stop_event.is_set():
                    break
                await asyncio.sleep(1)

    except asyncio.CancelledError:
        pass
    finally:
        if stop_event.is_set() and SIGNAL_STATE["total_signals"] > 0:
            await send_final_summary(app, "Stopped Manually by Admin", game_mode)
        SIGNAL_STATE["running"] = False
        SIGNAL_STATE["task"] = None


# ==========================================
# PANEL VIEWS (ALL GREEN BUTTONS)
# ==========================================
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_chat.type != "private":
        return
    user = update.effective_user
    if not is_admin(user.id):
        await update.message.reply_text("[ACCESS DENIED] This bot is restricted to Admins only.")
        return

    USER_STATES.pop(user.id, None)
    text = (
        f"┏━━━━━━━━━━━━━━━━━━━━━━━━━━┓\n"
        f"  {em('header')}<b>{html.escape(CONFIG.get('brand_name', 'VIP WINGO SIGNAL PRO'))}</b>\n"
        f"┗━━━━━━━━━━━━━━━━━━━━━━━━━━┛\n\n"
        f"<blockquote>Welcome, <b>{html.escape(user.first_name)}</b>\n"
        f"<b>Active Game :</b> WinGo {CONFIG.get('active_game', '30S')}\n"
        f"<b>Emoji Mode  :</b> {CONFIG.get('emoji_mode', 'STANDARD')}</blockquote>\n\n"
        f"Select an option from the green control panel below:"
    )
    await send_safe_reply(update.message, text, main_menu_keyboard)


async def add_group_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    chat = update.effective_chat
    if not is_admin(user.id):
        return
    if chat.type not in ("group", "supergroup"):
        await update.message.reply_text("[INFO] Run /addgroup inside your target group.")
        return

    groups = CONFIG.get("groups", [])
    if any(g["id"] == chat.id for g in groups):
        await update.message.reply_text("[OK] This group is already connected.")
        return

    groups.append({"id": chat.id, "title": chat.title or str(chat.id)})
    CONFIG["groups"] = groups
    save_config(CONFIG)
    await update.message.reply_text(
        f"[CONNECTED] Group Added Successfully\n"
        f"Name : {html.escape(chat.title or 'Group')}\n"
        f"ID   : <code>{chat.id}</code>",
        parse_mode=ParseMode.HTML,
    )


async def show_group_manage(update: Update, edit: bool = False) -> None:
    groups = CONFIG.get("groups", [])
    grp_lines = (
        "\n".join(
            [f"- <b>{html.escape(g['title'])}</b> (<code>{g['id']}</code>)" for g in groups]
        )
        if groups
        else "<i>No groups connected yet.</i>"
    )

    text = (
        f"┏━━━━━━━━━━━━━━━━━━━━━━━━━━┓\n"
        f"  <b>GROUP MANAGEMENT PANEL</b>\n"
        f"┗━━━━━━━━━━━━━━━━━━━━━━━━━━┛\n\n"
        f"<blockquote><b>Connected Groups ({len(groups)}):</b>\n{grp_lines}</blockquote>\n\n"
        f"<i>Tip: Make bot Admin in your group and send /addgroup inside the group.</i>"
    )

    def build_markup(use_style: bool) -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            [
                [
                    g_btn("ADD GROUP ID", callback_data="grp_add", use_style=use_style),
                    g_btn("REMOVE GROUP", callback_data="grp_remove", use_style=use_style),
                ],
                [
                    g_btn("TEST POPUP", callback_data="grp_test_popup", use_style=use_style),
                    g_btn("BROADCAST MSG", callback_data="grp_broadcast", use_style=use_style),
                ],
            ]
        )

    if edit and update.callback_query:
        await edit_safe_query(update.callback_query, text, build_markup)
    else:
        await send_safe_reply(update.message, text, build_markup)


async def show_admin_panel(update: Update, edit: bool = False) -> None:
    active_game = CONFIG.get("active_game", "30S")
    api_30s = CONFIG.get("api_url_30s") or "NOT SET"
    api_1m = CONFIG.get("api_url_1m") or "NOT SET"
    contact = CONFIG.get("admin_contact") or "NOT SET"
    brand = CONFIG.get("brand_name", "VIP WINGO SIGNAL PRO")

    text = (
        f"┏━━━━━━━━━━━━━━━━━━━━━━━━━━┓\n"
        f"  <b>ADMIN CONTROL PANEL</b>\n"
        f"┗━━━━━━━━━━━━━━━━━━━━━━━━━━┛\n\n"
        f"<blockquote><b>Active Game :</b> <code>WinGo {active_game}</code> ({CONFIG.get('round_seconds', 30)}s)\n"
        f"<b>30S API     :</b> <code>{html.escape(api_30s[:40])}</code>\n"
        f"<b>1M API      :</b> <code>{html.escape(api_1m[:40])}</code>\n"
        f"<b>API Method  :</b> <code>{CONFIG.get('api_method', 'GET')}</code>\n"
        f"<b>Brand Name  :</b> <code>{html.escape(brand)}</code>\n"
        f"<b>Green Btn ID:</b> <code>{html.escape(contact)}</code>\n"
        f"<b>Emoji Mode  :</b> <code>{CONFIG.get('emoji_mode', 'STANDARD')}</code>\n"
        f"<b>Pred Mode   :</b> <code>{CONFIG.get('prediction_mode', 'SMART')}</code>\n"
        f"<b>Money Mgmt  :</b> <code>Step {CONFIG.get('max_step', 3)} | Base {CONFIG.get('base_bet', 10)} x{CONFIG.get('bet_multiplier', 3)}</code></blockquote>"
    )

    def build_markup(use_style: bool) -> InlineKeyboardMarkup:
        switch_label = f"SWITCH TO {'1M' if active_game == '30S' else '30S'} (NOW: {active_game})"
        return InlineKeyboardMarkup(
            [
                [g_btn(switch_label, callback_data="adm_switch_game", use_style=use_style)],
                [
                    g_btn("SET 30S API", callback_data="adm_set_api_30s", use_style=use_style),
                    g_btn("TEST 30S API", callback_data="adm_test_30s", use_style=use_style),
                ],
                [
                    g_btn("SET 1M API", callback_data="adm_set_api_1m", use_style=use_style),
                    g_btn("TEST 1M API", callback_data="adm_test_1m", use_style=use_style),
                ],
                [
                    g_btn("PREMIUM EMOJI SYSTEM", callback_data="adm_emoji_menu", use_style=use_style),
                    g_btn("SET GREEN BTN ID", callback_data="adm_set_contact", use_style=use_style),
                ],
                [
                    g_btn("PREDICTION MODE", callback_data="adm_mode", use_style=use_style),
                    g_btn("MONEY MANAGEMENT", callback_data="adm_money", use_style=use_style),
                ],
                [
                    g_btn("API METHOD", callback_data="adm_api_method", use_style=use_style),
                    g_btn("SET BRAND NAME", callback_data="adm_brand", use_style=use_style),
                ],
                [
                    g_btn("ADD SUB-ADMIN", callback_data="adm_add_admin", use_style=use_style),
                ],
            ]
        )

    if edit and update.callback_query:
        await edit_safe_query(update.callback_query, text, build_markup)
    else:
        await send_safe_reply(update.message, text, build_markup)


async def show_emoji_menu(update: Update, edit: bool = False) -> None:
    mode = CONFIG.get("emoji_mode", "STANDARD")
    emojis = CONFIG.get("emojis", default_emojis())

    text = (
        f"┏━━━━━━━━━━━━━━━━━━━━━━━━━━┓\n"
        f"  <b>PREMIUM EMOJI ADD SYSTEM</b>\n"
        f"┗━━━━━━━━━━━━━━━━━━━━━━━━━━┛\n\n"
        f"<blockquote><b>Current Mode :</b> <code>{mode}</code>\n"
        f"<b>HEADER :</b> {emojis.get('header', '')}\n"
        f"<b>BIG    :</b> {emojis.get('big', '')}\n"
        f"<b>SMALL  :</b> {emojis.get('small', '')}\n"
        f"<b>WIN    :</b> {emojis.get('win', '')}\n"
        f"<b>LOSS   :</b> {emojis.get('loss', '')}\n"
        f"<b>ALERT  :</b> {emojis.get('alert', '')}\n"
        f"<b>TROPHY :</b> {emojis.get('trophy', '')}\n"
        f"<b>BUTTON :</b> {emojis.get('button', '')}</blockquote>\n\n"
        f"<i>Tip: Send any Telegram Premium Animated Emoji or Standard Emoji to save it!</i>"
    )

    def build_markup(use_style: bool) -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            [
                [g_btn(f"EMOJI MODE: {mode} (TAP TO SWITCH)", callback_data="emj_toggle_mode", use_style=use_style)],
                [
                    g_btn("SET HEADER", callback_data="emj_set_header", use_style=use_style),
                    g_btn("SET ALERT", callback_data="emj_set_alert", use_style=use_style),
                ],
                [
                    g_btn("SET BIG", callback_data="emj_set_big", use_style=use_style),
                    g_btn("SET SMALL", callback_data="emj_set_small", use_style=use_style),
                ],
                [
                    g_btn("SET WIN", callback_data="emj_set_win", use_style=use_style),
                    g_btn("SET LOSS", callback_data="emj_set_loss", use_style=use_style),
                ],
                [
                    g_btn("SET TROPHY", callback_data="emj_set_trophy", use_style=use_style),
                    g_btn("SET BUTTON", callback_data="emj_set_button", use_style=use_style),
                ],
                [
                    g_btn("RESET DEFAULT EMOJIS", callback_data="emj_reset", use_style=use_style),
                    g_btn("BACK TO ADMIN", callback_data="adm_back", use_style=use_style),
                ],
            ]
        )

    if edit and update.callback_query:
        await edit_safe_query(update.callback_query, text, build_markup)
    else:
        await send_safe_reply(update.message, text, build_markup)


async def show_timer_and_stats(update: Update, edit: bool = False) -> None:
    presets = CONFIG.get("timer_presets", [])
    stats = CONFIG.get("stats", {})
    tot_sig = stats.get("total_signals", 0)
    tot_win = stats.get("total_wins", 0)
    tot_loss = stats.get("total_losses", 0)
    rate = (tot_win / tot_sig * 100) if tot_sig > 0 else 0.0

    text = (
        f"┏━━━━━━━━━━━━━━━━━━━━━━━━━━┓\n"
        f"  <b>CUSTOM TIMER &amp; STATS</b>\n"
        f"┗━━━━━━━━━━━━━━━━━━━━━━━━━━┛\n\n"
        f"<blockquote><b>ACTIVE TIMER (WinGo {CONFIG.get('active_game', '30S')})</b>\n"
        f"Round Interval : <code>{CONFIG.get('round_seconds', 30)}s</code>\n"
        f"Popup Delay    : <code>{CONFIG.get('popup_delay', 8)}s</code>\n"
        f"Cooldown Delay : <code>{CONFIG.get('cooldown_seconds', 2)}s</code>\n"
        f"Max Signals    : <code>{CONFIG.get('max_signals', 0) or 'Unlimited'}</code>\n"
        f"Session Limit  : <code>{CONFIG.get('session_minutes', 0) or 'Unlimited'} Min</code>\n"
        f"Saved Presets  : <code>{len(presets)}</code></blockquote>\n\n"
        f"<blockquote><b>LIFETIME PERFORMANCE</b>\n"
        f"Sessions : <code>{stats.get('total_sessions', 0)}</code> | Signals : <code>{tot_sig}</code>\n"
        f"Wins     : <code>{tot_win}</code> | Losses  : <code>{tot_loss}</code>\n"
        f"Best Str : <code>{stats.get('best_streak', 0)}</code> | Rate    : <code>{rate:.1f}%</code></blockquote>"
    )

    def build_markup(use_style: bool) -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            [
                [
                    g_btn("EDIT CUSTOM TIMER", callback_data="tmr_edit_custom", use_style=use_style),
                    g_btn("SAVE AS PRESET", callback_data="tmr_save_preset", use_style=use_style),
                ],
                [
                    g_btn("LOAD TIMER PRESETS", callback_data="tmr_list_presets", use_style=use_style),
                    g_btn("LIVE 1-BY-1 SCORE", callback_data="tmr_live_score", use_style=use_style),
                ],
                [
                    g_btn("SESSION HISTORY", callback_data="tmr_history", use_style=use_style),
                    g_btn("RESET STATS", callback_data="tmr_reset_stats", use_style=use_style),
                ],
            ]
        )

    if edit and update.callback_query:
        await edit_safe_query(update.callback_query, text, build_markup)
    else:
        await send_safe_reply(update.message, text, build_markup)


async def show_live_scoreboard(update: Update, edit: bool = False) -> None:
    running = SIGNAL_STATE.get("running", False)
    wins = SIGNAL_STATE.get("wins", 0)
    losses = SIGNAL_STATE.get("losses", 0)
    total = SIGNAL_STATE.get("total_signals", 0)
    rate = (wins / total * 100) if total > 0 else 0.0
    board = format_one_by_one_log(limit=15)

    text = (
        f"┏━━━━━━━━━━━━━━━━━━━━━━━━━━┓\n"
        f"  <b>LIVE 1-BY-1 WIN/LOSS BOARD</b>\n"
        f"┗━━━━━━━━━━━━━━━━━━━━━━━━━━┛\n\n"
        f"<blockquote><b>Running :</b> <code>{'YES' if running else 'NO'}</code>\n"
        f"<b>Signals :</b> <code>{total}</code> | <b>WIN:</b> <code>{wins}</code> | <b>LOSS:</b> <code>{losses}</code> (<code>{rate:.1f}%</code>)</blockquote>\n\n"
        f"<b>ROUND BY ROUND LOG:</b>\n{board}"
    )

    def build_markup(use_style: bool) -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            [
                [
                    g_btn("+ MARK WIN", callback_data="live_mark_win", use_style=use_style),
                    g_btn("+ MARK LOSS", callback_data="live_mark_loss", use_style=use_style),
                ],
                [
                    g_btn("REFRESH BOARD", callback_data="tmr_live_score", use_style=use_style),
                    g_btn("BACK TO TIMER", callback_data="tmr_back", use_style=use_style),
                ],
            ]
        )

    if edit and update.callback_query:
        await edit_safe_query(update.callback_query, text, build_markup)
    else:
        await send_safe_reply(update.message, text, build_markup)


async def show_market_value(update: Update, edit: bool = False) -> None:
    game_mode = CONFIG.get("active_game", "30S")
    ok, records, err = await fetch_wingo_results(game_mode)
    if not ok:
        text = (
            f"┏━━━━━━━━━━━━━━━━━━━━━━━━━━┓\n"
            f"  <b>MARKET VALUE (WINGO {game_mode})</b>\n"
            f"┗━━━━━━━━━━━━━━━━━━━━━━━━━━┛\n\n{html.escape(err)}"
        )
    else:
        top10 = records[:10]
        big_c = sum(1 for r in top10 if r["size"] == "BIG")
        small_c = len(top10) - big_c
        big_pct = int((big_c / len(top10)) * 100)
        small_pct = 100 - big_pct

        rows = "\n".join(
            [
                f"<code>{r['issue'][-6:]}</code> | <b>{r['number']}</b> | {r['size']:<5} | {r['color']}"
                for r in top10
            ]
        )
        next_p = next_issue_number(top10[0]["issue"])
        pred, _, conf = predict_next_signal(records)

        text = (
            f"┏━━━━━━━━━━━━━━━━━━━━━━━━━━┓\n"
            f"  <b>MARKET VALUE (WINGO {game_mode})</b>\n"
            f"┗━━━━━━━━━━━━━━━━━━━━━━━━━━┛\n\n"
            f"<blockquote><b>BIG Ratio   :</b> <code>{big_pct}%</code>\n"
            f"<b>SMALL Ratio :</b> <code>{small_pct}%</code>\n"
            f"<b>Next Period :</b> <code>{html.escape(next_p[-6:])}</code> -> <b>[ {pred} ]</b> ({conf}%)</blockquote>\n\n"
            f"<b>Last 10 Results:</b>\n{rows}"
        )

    def build_markup(use_style: bool) -> InlineKeyboardMarkup:
        other = "1M" if game_mode == "30S" else "30S"
        return InlineKeyboardMarkup(
            [
                [
                    g_btn("REFRESH MARKET", callback_data="mkt_refresh", use_style=use_style),
                    g_btn(f"SWITCH TO {other}", callback_data="mkt_switch", use_style=use_style),
                ]
            ]
        )

    if edit and update.callback_query:
        await edit_safe_query(update.callback_query, text, build_markup)
    else:
        await send_safe_reply(update.message, text, build_markup)


# ==========================================
# TEXT MESSAGE & INPUT HANDLER
# ==========================================
async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.message.text:
        return
    if update.effective_chat.type != "private":
        return

    user_id = update.effective_user.id
    if not is_admin(user_id):
        return

    text = update.message.text.strip()

    if text == "GRUP MANEJ":
        USER_STATES.pop(user_id, None)
        await show_group_manage(update)
        return
    elif text == "ADMIN":
        USER_STATES.pop(user_id, None)
        await show_admin_panel(update)
        return
    elif text == "MARKET VALU":
        USER_STATES.pop(user_id, None)
        await show_market_value(update)
        return
    elif text == "TIMER & STATS":
        USER_STATES.pop(user_id, None)
        await show_timer_and_stats(update)
        return
    elif text == "START SIGNAL":
        USER_STATES.pop(user_id, None)
        if SIGNAL_STATE["running"]:
            await update.message.reply_text("[INFO] Signal session is already running.")
            return
        active_game = CONFIG.get("active_game", "30S")
        if not get_active_api_url(active_game):
            await update.message.reply_text(
                f"[ERROR] WinGo {active_game} API URL is not set. Set it in ADMIN menu first."
            )
            return
        if not CONFIG.get("groups"):
            await update.message.reply_text("[ERROR] Add at least 1 group in GRUP MANEJ first.")
            return

        SIGNAL_STATE["running"] = True
        SIGNAL_STATE["stop_event"] = asyncio.Event()
        SIGNAL_STATE["task"] = asyncio.create_task(
            signal_loop(context.application, update.effective_chat.id)
        )
        await update.message.reply_text(
            f"[STARTED] WinGo {active_game} Signal Engine is now running.\n"
            f"Popup and live signals are being sent to groups."
        )
        return
    elif text == "STOP SIGNAL":
        USER_STATES.pop(user_id, None)
        if not SIGNAL_STATE["running"]:
            await update.message.reply_text("[INFO] No active signal session is running.")
            return
        stop_event: asyncio.Event = SIGNAL_STATE["stop_event"]
        if stop_event:
            stop_event.set()
        await update.message.reply_text(
            "[STOPPING] Signal loop is stopping. Final 1-by-1 Win/Loss report will be posted to groups."
        )
        return

    # State Input Handling
    state = USER_STATES.get(user_id)
    if not state:
        return

    if state.startswith("WAIT_EMOJI_"):
        slot = state.replace("WAIT_EMOJI_", "")
        entities = update.message.entities or []
        custom_ent = next(
            (e for e in entities if e.type == "custom_emoji" and e.custom_emoji_id),
            None,
        )
        if custom_ent:
            fallback_char = text[custom_ent.offset : custom_ent.offset + custom_ent.length] or "*"
            saved_val = (
                f'<tg-emoji emoji-id="{custom_ent.custom_emoji_id}">'
                f"{html.escape(fallback_char)}</tg-emoji>"
            )
        elif text.isdigit() and len(text) > 10:
            saved_val = f'<tg-emoji emoji-id="{text}">*</tg-emoji>'
        else:
            saved_val = html.escape(text[:10])

        CONFIG.setdefault("emojis", default_emojis())[slot] = saved_val
        CONFIG["emoji_mode"] = "CUSTOM"
        save_config(CONFIG)
        USER_STATES.pop(user_id, None)
        await send_safe_reply(
            update.message,
            f"[SAVED] Custom Emoji for <b>{slot.upper()}</b> saved: {saved_val}\n(Emoji Mode set to CUSTOM)",
        )
        await show_emoji_menu(update)
        return

    if state == "WAIT_API_URL_30S":
        if not text.startswith(("http://", "https://")):
            await update.message.reply_text(
                f"[ERROR] Enter full URL starting with http:// or https://\n"
                f"Example: <code>https://your-site.com/{DEFAULT_PATH_30S}</code>",
                parse_mode=ParseMode.HTML,
            )
            return
        CONFIG["api_url_30s"] = text
        save_config(CONFIG)
        USER_STATES.pop(user_id, None)
        await update.message.reply_text("[SAVED] WinGo 30S API URL updated.")
        await show_admin_panel(update)

    elif state == "WAIT_API_URL_1M":
        if not text.startswith(("http://", "https://")):
            await update.message.reply_text(
                f"[ERROR] Enter full URL starting with http:// or https://\n"
                f"Example: <code>https://your-site.com/{DEFAULT_PATH_1M}</code>",
                parse_mode=ParseMode.HTML,
            )
            return
        CONFIG["api_url_1m"] = text
        save_config(CONFIG)
        USER_STATES.pop(user_id, None)
        await update.message.reply_text("[SAVED] WinGo 1M API URL updated.")
        await show_admin_panel(update)

    elif state == "WAIT_ADMIN_CONTACT":
        CONFIG["admin_contact"] = text
        save_config(CONFIG)
        USER_STATES.pop(user_id, None)
        await update.message.reply_text(
            f"[SAVED] Green Button Admin Contact: <code>{html.escape(text)}</code>",
            parse_mode=ParseMode.HTML,
        )
        await show_admin_panel(update)

    elif state == "WAIT_BRAND_NAME":
        CONFIG["brand_name"] = text[:40]
        save_config(CONFIG)
        USER_STATES.pop(user_id, None)
        await update.message.reply_text(
            f"[SAVED] Brand Name updated to: <code>{html.escape(CONFIG['brand_name'])}</code>",
            parse_mode=ParseMode.HTML,
        )
        await show_admin_panel(update)

    elif state == "WAIT_MONEY_MGMT":
        parts = text.split()
        if len(parts) != 3 or not all(p.isdigit() for p in parts):
            await update.message.reply_text(
                "[ERROR] Invalid format. Send: <code>MAX_STEP BASE_BET MULTIPLIER</code>\n"
                "Example: <code>3 10 3</code> (3 Steps, Base 10, x3 -> 10, 30, 90)",
                parse_mode=ParseMode.HTML,
            )
            return
        step, base, mult = int(parts[0]), int(parts[1]), int(parts[2])
        if step < 1 or base < 1 or mult < 1:
            await update.message.reply_text("[ERROR] All values must be at least 1.")
            return
        CONFIG["max_step"] = step
        CONFIG["base_bet"] = base
        CONFIG["bet_multiplier"] = mult
        save_config(CONFIG)
        USER_STATES.pop(user_id, None)
        await update.message.reply_text("[SAVED] Money Management settings updated.")
        await show_admin_panel(update)

    elif state == "WAIT_CUSTOM_TIMER":
        parts = text.split()
        if len(parts) != 5 or not all(p.isdigit() for p in parts):
            await update.message.reply_text(
                "[ERROR] Send 5 numbers separated by space:\n"
                "<code>ROUND_SEC POPUP_SEC COOLDOWN_SEC MAX_SIGNALS SESSION_MIN</code>\n\n"
                "Examples:\n"
                "<code>30 8 2 10 0</code> -> 30s round, 8s popup, 2s cooldown, 10 signals stop\n"
                "<code>60 10 2 0 30</code> -> 60s (1M) round, 10s popup, 30 min stop",
                parse_mode=ParseMode.HTML,
            )
            return
        r_sec, p_sec, c_sec, m_sig, s_min = [int(x) for x in parts]
        if r_sec < 5:
            await update.message.reply_text("[ERROR] ROUND_SEC must be at least 5 seconds.")
            return
        CONFIG["round_seconds"] = r_sec
        CONFIG["popup_delay"] = p_sec
        CONFIG["cooldown_seconds"] = c_sec
        CONFIG["max_signals"] = m_sig
        CONFIG["session_minutes"] = s_min
        save_config(CONFIG)
        USER_STATES.pop(user_id, None)
        await update.message.reply_text("[SAVED] Custom Timer settings applied.")
        await show_timer_and_stats(update)

    elif state == "WAIT_PRESET_NAME":
        preset_name = text[:25]
        presets = CONFIG.get("timer_presets", [])
        presets = [p for p in presets if p["name"].lower() != preset_name.lower()]
        presets.append(
            {
                "name": preset_name,
                "round_seconds": CONFIG.get("round_seconds", 30),
                "popup_delay": CONFIG.get("popup_delay", 8),
                "cooldown_seconds": CONFIG.get("cooldown_seconds", 2),
                "max_signals": CONFIG.get("max_signals", 0),
                "session_minutes": CONFIG.get("session_minutes", 0),
            }
        )
        CONFIG["timer_presets"] = presets
        save_config(CONFIG)
        USER_STATES.pop(user_id, None)
        await update.message.reply_text(
            f"[SAVED] Timer Preset '<code>{html.escape(preset_name)}</code>' saved.",
            parse_mode=ParseMode.HTML,
        )
        await show_timer_and_stats(update)

    elif state == "WAIT_GROUP_ID":
        try:
            gid = int(text)
        except ValueError:
            await update.message.reply_text(
                "[ERROR] Enter valid numeric Group ID (e.g. <code>-1001234567890</code>)",
                parse_mode=ParseMode.HTML,
            )
            return
        groups = CONFIG.get("groups", [])
        if not any(g["id"] == gid for g in groups):
            groups.append({"id": gid, "title": f"Group {gid}"})
            CONFIG["groups"] = groups
            save_config(CONFIG)
        USER_STATES.pop(user_id, None)
        await update.message.reply_text(f"[SAVED] Group <code>{gid}</code> added.", parse_mode=ParseMode.HTML)
        await show_group_manage(update)

    elif state == "WAIT_BROADCAST":
        USER_STATES.pop(user_id, None)
        brand = html.escape(CONFIG.get("brand_name", "VIP WINGO SIGNAL PRO"))
        msg_text = (
            f"┏━━━━━━━━━━━━━━━━━━━━━━━━━━┓\n"
            f"  {em('alert')}<b>{brand} - ANNOUNCEMENT</b>\n"
            f"┗━━━━━━━━━━━━━━━━━━━━━━━━━━┛\n\n"
            f"<blockquote>{html.escape(text)}</blockquote>"
        )
        sent = await send_to_groups(context.application, msg_text, include_admin_btn=True)
        await update.message.reply_text(f"[SENT] Broadcast delivered to {len(sent)} group(s).")

    elif state == "WAIT_SUB_ADMIN":
        try:
            aid = int(text)
        except ValueError:
            await update.message.reply_text("[ERROR] Enter valid numeric Telegram User ID.")
            return
        if aid not in CONFIG["admins"]:
            CONFIG["admins"].append(aid)
            save_config(CONFIG)
        USER_STATES.pop(user_id, None)
        await update.message.reply_text(f"[SAVED] Sub-Admin <code>{aid}</code> added.", parse_mode=ParseMode.HTML)
        await show_admin_panel(update)


# ==========================================
# INLINE CALLBACK HANDLERS
# ==========================================
async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    user_id = query.from_user.id
    if not is_admin(user_id):
        await query.answer("Access Denied: Admin Only", show_alert=True)
        return

    await query.answer()
    data = query.data

    # Market Value Callbacks
    if data == "mkt_refresh":
        await show_market_value(update, edit=True)

    elif data == "mkt_switch":
        new_mode = "1M" if CONFIG.get("active_game", "30S") == "30S" else "30S"
        CONFIG["active_game"] = new_mode
        CONFIG["round_seconds"] = 60 if new_mode == "1M" else 30
        save_config(CONFIG)
        await show_market_value(update, edit=True)

    # Admin Panel Callbacks
    elif data == "adm_back":
        await show_admin_panel(update, edit=True)

    elif data == "adm_switch_game":
        new_mode = "1M" if CONFIG.get("active_game", "30S") == "30S" else "30S"
        CONFIG["active_game"] = new_mode
        CONFIG["round_seconds"] = 60 if new_mode == "1M" else 30
        save_config(CONFIG)
        await show_admin_panel(update, edit=True)

    elif data == "adm_set_api_30s":
        USER_STATES[user_id] = "WAIT_API_URL_30S"
        await query.message.reply_text(
            f"Send your full <b>WinGo 30S API URL</b> (with https://):\n\n"
            f"Example:\n<code>https://your-domain.com/{DEFAULT_PATH_30S}</code>",
            parse_mode=ParseMode.HTML,
        )

    elif data == "adm_set_api_1m":
        USER_STATES[user_id] = "WAIT_API_URL_1M"
        url_30s = CONFIG.get("api_url_30s", "")
        msg = (
            f"Send your full <b>WinGo 1M API URL</b> (with https://):\n\n"
            f"Example:\n<code>https://your-domain.com/{DEFAULT_PATH_1M}</code>"
        )
        if "WinGo_30S" in url_30s:
            def auto_1m_markup(use_style: bool) -> InlineKeyboardMarkup:
                return InlineKeyboardMarkup(
                    [[g_btn("AUTO GENERATE 1M FROM 30S API", callback_data="adm_auto_1m", use_style=use_style)]]
                )
            await send_safe_reply(query.message, msg, auto_1m_markup)
        else:
            await query.message.reply_text(msg, parse_mode=ParseMode.HTML)

    elif data == "adm_auto_1m":
        url_30s = CONFIG.get("api_url_30s", "")
        if not url_30s:
            await query.message.reply_text("[ERROR] 30S API URL is not set.")
            return
        url_1m = url_30s.replace("WinGo_30S", "WinGo_1M")
        CONFIG["api_url_1m"] = url_1m
        save_config(CONFIG)
        USER_STATES.pop(user_id, None)
        await query.message.reply_text(
            f"[SAVED] 1M API URL auto-generated:\n<code>{html.escape(url_1m)}</code>",
            parse_mode=ParseMode.HTML,
        )
        await show_admin_panel(update)

    elif data == "adm_test_30s":
        ok, records, err = await fetch_wingo_results("30S")
        if ok:
            latest = records[0]
            await query.message.reply_text(
                f"[30S API TEST OK]\n"
                f"Period : <code>{html.escape(latest['issue'])}</code>\n"
                f"Number : <code>{latest['number']}</code> ({latest['size']} | {latest['color']})",
                parse_mode=ParseMode.HTML,
            )
        else:
            await query.message.reply_text(f"[30S API TEST FAILED]\n{html.escape(err)}", parse_mode=ParseMode.HTML)

    elif data == "adm_test_1m":
        ok, records, err = await fetch_wingo_results("1M")
        if ok:
            latest = records[0]
            await query.message.reply_text(
                f"[1M API TEST OK]\n"
                f"Period : <code>{html.escape(latest['issue'])}</code>\n"
                f"Number : <code>{latest['number']}</code> ({latest['size']} | {latest['color']})",
                parse_mode=ParseMode.HTML,
            )
        else:
            await query.message.reply_text(f"[1M API TEST FAILED]\n{html.escape(err)}", parse_mode=ParseMode.HTML)

    elif data == "adm_api_method":
        CONFIG["api_method"] = "POST" if CONFIG.get("api_method", "GET") == "GET" else "GET"
        save_config(CONFIG)
        await show_admin_panel(update, edit=True)

    elif data == "adm_set_contact":
        USER_STATES[user_id] = "WAIT_ADMIN_CONTACT"
        await query.message.reply_text(
            "Send your Admin @username or Numeric User ID for the green contact button:"
        )

    elif data == "adm_mode":
        modes = ["SMART", "TREND", "ANTI_TREND", "STREAK_BREAK", "MIRROR"]
        cur = CONFIG.get("prediction_mode", "SMART")
        nxt = modes[(modes.index(cur) + 1) % len(modes)] if cur in modes else "SMART"
        CONFIG["prediction_mode"] = nxt
        save_config(CONFIG)
        await show_admin_panel(update, edit=True)

    elif data == "adm_money":
        USER_STATES[user_id] = "WAIT_MONEY_MGMT"
        await query.message.reply_text(
            "Send Money Management values: <code>MAX_STEP BASE_BET MULTIPLIER</code>\n"
            "Example: <code>3 10 3</code> (Level 1=10, Level 2=30, Level 3=90)",
            parse_mode=ParseMode.HTML,
        )

    elif data == "adm_brand":
        USER_STATES[user_id] = "WAIT_BRAND_NAME"
        await query.message.reply_text("Send your custom Brand/Channel Name (max 40 chars):")

    elif data == "adm_add_admin":
        USER_STATES[user_id] = "WAIT_SUB_ADMIN"
        await query.message.reply_text("Send the numeric Telegram User ID of the new Sub-Admin:")

    # Premium Emoji System Callbacks
    elif data == "adm_emoji_menu":
        await show_emoji_menu(update, edit=True)

    elif data == "emj_toggle_mode":
        modes = ["STANDARD", "CUSTOM", "OFF"]
        cur = CONFIG.get("emoji_mode", "STANDARD")
        nxt = modes[(modes.index(cur) + 1) % len(modes)] if cur in modes else "STANDARD"
        CONFIG["emoji_mode"] = nxt
        save_config(CONFIG)
        await show_emoji_menu(update, edit=True)

    elif data.startswith("emj_set_"):
        slot = data.replace("emj_set_", "")
        USER_STATES[user_id] = f"WAIT_EMOJI_{slot}"
        await query.message.reply_text(
            f"Send the <b>Telegram Premium Emoji</b> (or normal emoji) for <b>{slot.upper()}</b>:",
            parse_mode=ParseMode.HTML,
        )

    elif data == "emj_reset":
        CONFIG["emojis"] = default_emojis()
        CONFIG["emoji_mode"] = "STANDARD"
        save_config(CONFIG)
        await show_emoji_menu(update, edit=True)

    # Timer & Live 1-by-1 Scoreboard Callbacks
    elif data == "tmr_edit_custom":
        USER_STATES[user_id] = "WAIT_CUSTOM_TIMER"
        await query.message.reply_text(
            "<b>CUSTOM TIMER SETUP</b>\n"
            "Send 5 numbers separated by space:\n"
            "<code>ROUND_SEC POPUP_SEC COOLDOWN_SEC MAX_SIGNALS SESSION_MIN</code>\n\n"
            "Examples:\n"
            "- <code>30 8 2 10 0</code> (30S mode, 10 signals stop)\n"
            "- <code>60 10 2 10 0</code> (1M mode, 10 signals stop)",
            parse_mode=ParseMode.HTML,
        )

    elif data == "tmr_save_preset":
        USER_STATES[user_id] = "WAIT_PRESET_NAME"
        await query.message.reply_text(
            "Send a name for this timer preset (e.g. <code>1M 10 Shots</code>):",
            parse_mode=ParseMode.HTML,
        )

    elif data == "tmr_list_presets":
        presets = CONFIG.get("timer_presets", [])
        if not presets:
            await query.message.reply_text("[INFO] No timer presets saved yet. Use SAVE AS PRESET first.")
            return

        def build_preset_markup(use_style: bool) -> InlineKeyboardMarkup:
            rows = []
            for idx, p in enumerate(presets):
                label = (
                    f"LOAD: {p['name']} "
                    f"({p['round_seconds']}s | S:{p['max_signals'] or 'INF'} | M:{p['session_minutes'] or 'INF'})"
                )
                rows.append(
                    [
                        g_btn(label, callback_data=f"tmr_load_{idx}", use_style=use_style),
                        g_btn("DEL", callback_data=f"tmr_del_{idx}", use_style=use_style),
                    ]
                )
            rows.append([g_btn("BACK TO TIMER", callback_data="tmr_back", use_style=use_style)])
            return InlineKeyboardMarkup(rows)

        await edit_safe_query(
            query,
            "<b>SAVED TIMER PRESETS</b>\nSelect a preset to activate:",
            build_preset_markup,
        )

    elif data.startswith("tmr_load_"):
        idx = int(data.replace("tmr_load_", ""))
        presets = CONFIG.get("timer_presets", [])
        if 0 <= idx < len(presets):
            p = presets[idx]
            CONFIG["round_seconds"] = p["round_seconds"]
            CONFIG["popup_delay"] = p["popup_delay"]
            CONFIG["cooldown_seconds"] = p["cooldown_seconds"]
            CONFIG["max_signals"] = p["max_signals"]
            CONFIG["session_minutes"] = p["session_minutes"]
            save_config(CONFIG)
            await show_timer_and_stats(update, edit=True)

    elif data.startswith("tmr_del_"):
        idx = int(data.replace("tmr_del_", ""))
        presets = CONFIG.get("timer_presets", [])
        if 0 <= idx < len(presets):
            presets.pop(idx)
            CONFIG["timer_presets"] = presets
            save_config(CONFIG)
        await show_timer_and_stats(update, edit=True)

    elif data == "tmr_back":
        await show_timer_and_stats(update, edit=True)

    elif data == "tmr_live_score":
        await show_live_scoreboard(update, edit=True)

    elif data in ("live_mark_win", "live_mark_loss"):
        is_w = data == "live_mark_win"
        SIGNAL_STATE["total_signals"] += 1
        if is_w:
            SIGNAL_STATE["wins"] += 1
            SIGNAL_STATE["streak"] += 1
            if SIGNAL_STATE["streak"] > SIGNAL_STATE["max_session_streak"]:
                SIGNAL_STATE["max_session_streak"] = SIGNAL_STATE["streak"]
            SIGNAL_STATE["step"] = 1
        else:
            SIGNAL_STATE["losses"] += 1
            SIGNAL_STATE["streak"] = 0
        SIGNAL_STATE["round_log"].append(
            {
                "no": SIGNAL_STATE["total_signals"],
                "period": "MANUAL",
                "pred": "MAN",
                "actual": "MAN",
                "num": "-",
                "result": "WIN" if is_w else "LOSS",
            }
        )
        await show_live_scoreboard(update, edit=True)

    elif data == "tmr_history":
        history = CONFIG.get("stats", {}).get("history", [])
        if not history:
            text = "<b>SESSION HISTORY</b>\n\n<i>No completed sessions recorded yet.</i>"
        else:
            lines = []
            for i, h in enumerate(history, 1):
                gm = h.get("game", "30S")
                lines.append(
                    f"{i}. <code>{h['time']}</code> [{gm}] | S:{h['signals']} W:{h['wins']} L:{h['losses']} ({h['rate']}%) | {h['duration']}"
                )
            text = "<b>LAST 10 SESSIONS HISTORY</b>\n------------------------------------\n" + "\n".join(lines)

        def back_markup(use_style: bool) -> InlineKeyboardMarkup:
            return InlineKeyboardMarkup(
                [[g_btn("BACK TO TIMER & STATS", callback_data="tmr_back", use_style=use_style)]]
            )

        await edit_safe_query(query, text, back_markup)

    elif data == "tmr_reset_stats":
        CONFIG["stats"] = {
            "total_sessions": 0,
            "total_signals": 0,
            "total_wins": 0,
            "total_losses": 0,
            "best_streak": 0,
            "history": [],
        }
        save_config(CONFIG)
        await show_timer_and_stats(update, edit=True)

    # Group Management Callbacks
    elif data == "grp_add":
        USER_STATES[user_id] = "WAIT_GROUP_ID"
        await query.message.reply_text(
            "Send numeric Group ID (e.g. <code>-1001234567890</code>)\n"
            "Or make the bot Admin in your group and send <code>/addgroup</code> inside the group.",
            parse_mode=ParseMode.HTML,
        )

    elif data == "grp_remove":
        groups = CONFIG.get("groups", [])
        if not groups:
            await query.message.reply_text("[INFO] No groups available to remove.")
            return

        def del_markup(use_style: bool) -> InlineKeyboardMarkup:
            return InlineKeyboardMarkup(
                [
                    [g_btn(f"REMOVE: {g['title']}", callback_data=f"grp_del_{g['id']}", use_style=use_style)]
                    for g in groups
                ]
            )

        await send_safe_reply(query.message, "Select a group to remove:", del_markup)

    elif data.startswith("grp_del_"):
        gid = int(data.replace("grp_del_", ""))
        CONFIG["groups"] = [g for g in CONFIG.get("groups", []) if g["id"] != gid]
        save_config(CONFIG)
        await query.message.reply_text(f"[REMOVED] Group <code>{gid}</code> removed.", parse_mode=ParseMode.HTML)
        await show_group_manage(update)

    elif data == "grp_test_popup":
        if not CONFIG.get("groups"):
            await query.message.reply_text("[ERROR] No groups connected.")
            return
        brand = html.escape(CONFIG.get("brand_name", "VIP WINGO SIGNAL PRO"))
        sent = await send_to_groups(
            context.application,
            f"┏━━━━━━━━━━━━━━━━━━━━━━━━━━┓\n"
            f"  {em('alert')}<b>{brand} - TEST ALERT</b>\n"
            f"┗━━━━━━━━━━━━━━━━━━━━━━━━━━┛\n\n"
            f"<blockquote><b>Active Game :</b> WinGo {CONFIG.get('active_game', '30S')}\n"
            f"<b>Status      :</b> ONLINE &amp; READY\n"
            f"<b>Green Button:</b> ACTIVE</blockquote>",
            include_admin_btn=True,
        )
        await query.message.reply_text(f"[OK] Test popup sent to {len(sent)} group(s).")

    elif data == "grp_broadcast":
        if not CONFIG.get("groups"):
            await query.message.reply_text("[ERROR] No groups connected.")
            return
        USER_STATES[user_id] = "WAIT_BROADCAST"
        await query.message.reply_text("Send the announcement message you want to broadcast to all groups:")


# ==========================================
# MAIN RUNNER
# ==========================================
def main() -> None:
    if BOT_TOKEN == "YOUR_BOT_TOKEN_HERE":
        print("ERROR: Set BOT_TOKEN and OWNER_ID at the top of bot.py before running.")
        return

    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("addgroup", add_group_cmd))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    print("WinGo 30S / 1M VIP Signal Bot is running...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()