import html
import json
import logging
import os
import re
from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    Update,
    WebAppInfo,
)
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# ================= CONFIGURATION ================= #
BOT_TOKEN = os.getenv("BOT_TOKEN", "YOUR_BOT_TOKEN_PASTE_KORO_AITA_UTHAY_DIYE")   # tomar bot er token
OWNER_ID = int(os.getenv("OWNER_ID", "6647598285"))  # tomar chat id, source chat id archive chat id bot a bosano jabe

DATA_FILE = "saved_data.json"
CONFIG_FILE = "config.json"
LOG_FILE = "bot.log"

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
    handlers=[
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
        logging.StreamHandler(),
    ],
)
logger = logging.getLogger(__name__)



def normalize_chat_id(value) -> str:
    return str(value).strip()


def is_valid_chat_id(value: str) -> bool:
    return bool(re.fullmatch(r"-?\d{5,20}", value.strip()))


def load_config() -> dict:
    default = {
        "archive_enabled": True,
        "archive_groups": [],   # [{"id": "-100...", "auto_forward": True}]
        "sources": [],          # ["-100...", ...]
    }
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                # Migrate legacy archive_chat_id if present
                groups = raw.get("archive_groups")
                if not isinstance(groups, list):
                    groups = []
                legacy_id = raw.get("archive_chat_id")
                if legacy_id and not any(normalize_chat_id(g.get("id")) == normalize_chat_id(legacy_id) for g in groups if isinstance(g, dict)):
                    groups.append({"id": normalize_chat_id(legacy_id), "auto_forward": True})

                clean_groups = []
                seen = set()
                for g in groups:
                    if not isinstance(g, dict) or g.get("id") is None:
                        continue
                    gid = normalize_chat_id(g["id"])
                    if gid in seen:
                        continue
                    seen.add(gid)
                    clean_groups.append({
                        "id": gid,
                        "auto_forward": bool(g.get("auto_forward", True)),
                    })

                sources = []
                if isinstance(raw.get("sources"), list):
                    sources = sorted({normalize_chat_id(s) for s in raw["sources"] if is_valid_chat_id(str(s))})

                return {
                    "archive_enabled": bool(raw.get("archive_enabled", True)),
                    "archive_groups": clean_groups,
                    "sources": sources,
                }
        except json.JSONDecodeError:
            logger.error("Config file corrupted, resetting.")
    return default


def save_config(config: dict) -> None:
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=4, ensure_ascii=False)


def upsert_archive_group(config: dict, chat_id: str, auto_forward: bool = True) -> dict:
    gid = normalize_chat_id(chat_id)
    groups = config.get("archive_groups", [])
    for g in groups:
        if normalize_chat_id(g["id"]) == gid:
            g["auto_forward"] = auto_forward
            return g
    entry = {"id": gid, "auto_forward": auto_forward}
    groups.append(entry)
    return entry


def load_data() -> list:
    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, list) else []
        except json.JSONDecodeError:
            logger.error("Data file corrupted, resetting.")
    return []


def save_data(data: list) -> None:
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)


def is_owner(update: Update) -> bool:
    return bool(update.effective_user and update.effective_user.id == OWNER_ID)


def parse_serial_list(text: str, max_len: int) -> tuple[list[int], list[str]]:
    parts = [p.strip() for p in text.split(",") if p.strip()]
    if not parts:
        return [], ["Empty input"]
    indices = []
    invalid = []
    for p in parts:
        if not p.isdigit():
            invalid.append(p)
            continue
        num = int(p)
        if num < 1 or num > max_len:
            invalid.append(p)
            continue
        idx = num - 1
        if idx not in indices:
            indices.append(idx)
    return indices, invalid


def format_file_summary(index: int, entry: dict) -> str:
    ftype = str(entry.get("type", "unknown")).upper()
    name = entry.get("file_name") or entry.get("content_preview") or "Untitled"
    name = html.escape(str(name).replace("\n", " ")[:48])
    src = html.escape(str(entry.get("chat_id", "?")))
    return f"<b>{index}.</b> [{ftype}] {name} <code>({src})</code>"


# ================= KEYBOARDS ================= #

def get_main_keyboard(archive_enabled: bool) -> ReplyKeyboardMarkup:
    toggle_label = "⏸️ Archive: ON" if archive_enabled else "▶️ Archive: OFF"
    keyboard = [
        [KeyboardButton("📁 Saved Files"), KeyboardButton("📤 Specific Push")],
        [KeyboardButton("📂 Manage Sources"), KeyboardButton("🗑️ Delete File")],
        [KeyboardButton(toggle_label), KeyboardButton("ℹ️ Help")],
        [
            KeyboardButton(
                text="🌐 Developer",
                web_app=WebAppInfo(url="https://sr7mods.github.io/about-dev/"),
            )
        ],
    ]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True, one_time_keyboard=False)


def get_sources_inline(config: dict) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton("➕ Add Source ID", callback_data="src:add"),
            InlineKeyboardButton("➖ Remove Source ID", callback_data="src:del"),
        ],
        [
            InlineKeyboardButton("➕ Add Archive ID", callback_data="arc:add"),
            InlineKeyboardButton("🔄 Refresh", callback_data="src:refresh"),
        ],
    ]
    for i, g in enumerate(config.get("archive_groups", []), 1):
        state = "ON" if g.get("auto_forward", True) else "OFF"
        rows.append([
            InlineKeyboardButton(
                f"Group {i} Auto-Forward: {state}",
                callback_data=f"arc:toggle:{i - 1}",
            )
        ])
    return InlineKeyboardMarkup(rows)


def clear_owner_flows(context: ContextTypes.DEFAULT_TYPE) -> None:
    for key in (
        "flow",
        "pending_delete_indices",
        "push_group_indices",
    ):
        context.user_data.pop(key, None)


# ================= RENDERERS ================= #

def build_status_text(config: dict, data: list) -> str:
    global_state = "✅ Enabled" if config.get("archive_enabled", True) else "❌ Disabled"
    groups = config.get("archive_groups", [])
    group_lines = []
    for i, g in enumerate(groups, 1):
        af = "ON" if g.get("auto_forward", True) else "OFF"
        group_lines.append(f"  {i}. <code>{html.escape(g['id'])}</code> — Auto-Forward: <b>{af}</b>")
    groups_block = "\n".join(group_lines) if group_lines else "  None set (use /setarchive inside group)"

    return (
        "<b>🤖 SR7 FILE SAVER BOT</b>\n\n"
        f"• Global Archive: <b>{global_state}</b>\n"
        f"• Saved Files: <b>{len(data)}</b>\n"
        f"• Tracked Sources: <b>{len(config.get('sources', []))}</b>\n"
        f"• Archive Groups:\n{groups_block}\n\n"
        "DM se sab control karo. Only /setarchive command will work on group."
    )


def build_sources_text(config: dict) -> str:
    sources = config.get("sources", [])
    groups = config.get("archive_groups", [])

    src_lines = [f"{i}. <code>{html.escape(s)}</code>" for i, s in enumerate(sources, 1)]
    grp_lines = [
        f"{i}. <code>{html.escape(g['id'])}</code> (Auto-Forward: <b>{'ON' if g.get('auto_forward', True) else 'OFF'}</b>)"
        for i, g in enumerate(groups, 1)
    ]
    return (
        "<b>📂 Manage Sources &amp; Archive Groups</b>\n\n"
        "<b>Tracked Sources:</b>\n"
        + ("\n".join(src_lines) if src_lines else "None")
        + "\n\n<b>Archive Groups (Serial for Specific Push):</b>\n"
        + ("\n".join(grp_lines) if grp_lines else "None")
    )


async def send_saved_files_list(message, data: list, archive_enabled: bool, page: int = 0) -> None:
    if not data:
        await message.reply_text("📭 No Saved File Found.", reply_markup=get_main_keyboard(archive_enabled))
        return

    per_page = 20
    total_pages = (len(data) - 1) // per_page + 1
    page = max(0, min(page, total_pages - 1))
    start_idx = page * per_page
    end_idx = min(len(data), start_idx + per_page)

    lines = [f"<b>📁 Saved Files ({len(data)}) — Page {page + 1}/{total_pages}</b>\n"]
    for i in range(start_idx, end_idx):
        lines.append(format_file_summary(i + 1, data[i]))

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"files:page:{page - 1}"))
    if page < total_pages - 1:
        nav.append(InlineKeyboardButton("Next ➡️", callback_data=f"files:page:{page + 1}"))
    markup = InlineKeyboardMarkup([nav]) if nav else None

    await message.reply_text(
        "\n".join(lines),
        parse_mode="HTML",
        reply_markup=markup or get_main_keyboard(archive_enabled),
    )


# ================= GROUP COMMAND (ONLY /setarchive) ================= #

async def set_archive_group(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    chat = update.effective_chat
    if not message or not chat:
        return
    if chat.type not in ("group", "supergroup"):
        return
    if not is_owner(update):
        return

    config = load_config()
    upsert_archive_group(config, str(chat.id), auto_forward=True)
    save_config(config)
    logger.info("Archive group registered via /setarchive: %s", chat.id)

    try:
        await context.bot.send_message(
            chat_id=OWNER_ID,
            text=f"✅ Archive group set: <code>{chat.id}</code> (Auto-Forward: ON)",
            parse_mode="HTML",
        )
    except Exception as e:
        logger.warning("Could not DM owner after /setarchive: %s", e)

    await message.reply_text(f"✅ Archive set: <code>{chat.id}</code>", parse_mode="HTML")


# ================= DM COMMANDS ================= #

async def start_dm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or update.effective_chat.type != "private" or not is_owner(update):
        return
    clear_owner_flows(context)
    config = load_config()
    data = load_data()
    await update.message.reply_text(
        build_status_text(config, data),
        parse_mode="HTML",
        reply_markup=get_main_keyboard(config["archive_enabled"]),
    )


async def help_dm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or update.effective_chat.type != "private" or not is_owner(update):
        return
    config = load_config()
    text = (
        "<b>📖 Controls (DM Only)</b>\n\n"
        "• <b>📁 Saved Files</b> — Inline serial list (no search needed)\n"
        "• <b>📂 Manage Sources</b> — Add/remove -100... IDs &amp; toggle per-group Auto-Forward\n"
        "• <b>🗑️ Delete File</b> — Serial number(s) like <code>3</code> or <code>3, 7</code> → Confirm\n"
        "• <b>📤 Specific Push</b> — Group serial(s) like <code>3, 7</code> → File serial(s) like <code>5, 9</code>\n"
        "• <b>⏸️ Archive: ON/OFF</b> — Global archive toggle\n"
        "• Group me sirf <code>/setarchive</code> kaam karega."
    )
    await update.message.reply_text(
        text, parse_mode="HTML", reply_markup=get_main_keyboard(config["archive_enabled"])
    )


# ================= CALLBACKS ================= #

async def callback_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.message:
        return
    if not is_owner(update):
        await query.answer("Owner only.", show_alert=True)
        return

    await query.answer()
    data = query.data or ""
    config = load_config()

    if data.startswith("files:page:"):
        page = int(data.split(":")[-1])
        await send_saved_files_list(query.message, load_data(), config["archive_enabled"], page=page)
        return

    if data == "src:refresh":
        await query.edit_message_text(
            build_sources_text(config),
            parse_mode="HTML",
            reply_markup=get_sources_inline(config),
        )
        return

    if data == "src:add":
        clear_owner_flows(context)
        context.user_data["flow"] = "add_source"
        await query.message.reply_text("Send Source Chat ID (e.g. <code>-1001234567890</code>):", parse_mode="HTML")
        return

    if data == "src:del":
        clear_owner_flows(context)
        context.user_data["flow"] = "remove_source"
        await query.message.reply_text("Send Source Chat ID which you want to remove:", parse_mode="HTML")
        return

    if data == "arc:add":
        clear_owner_flows(context)
        context.user_data["flow"] = "add_archive_group"
        await query.message.reply_text("Send Archive Group Chat ID  (e.g. <code>-1001234567890</code>):", parse_mode="HTML")
        return

    if data.startswith("arc:toggle:"):
        idx = int(data.split(":")[-1])
        groups = config.get("archive_groups", [])
        if 0 <= idx < len(groups):
            groups[idx]["auto_forward"] = not bool(groups[idx].get("auto_forward", True))
            save_config(config)
            await query.edit_message_text(
                build_sources_text(config),
                parse_mode="HTML",
                reply_markup=get_sources_inline(config),
            )
        return

    if data == "del:confirm":
        indices = context.user_data.get("pending_delete_indices") or []
        saved = load_data()
        idx_set = set(indices)
        removed = [saved[i] for i in indices if 0 <= i < len(saved)]
        remaining = [entry for i, entry in enumerate(saved) if i not in idx_set]
        save_data(remaining)
        clear_owner_flows(context)
        await query.edit_message_text(f"✅ {len(removed)} file(s) deleted.")
        return

    if data == "del:cancel":
        clear_owner_flows(context)
        await query.edit_message_text("❌ Delete canceled.")
        return



async def push_entry_to_group(bot, entry: dict, target_chat_id: str) -> None:
    etype = entry.get("type")
    caption = f"Source: {entry.get('chat_id')}"
    if etype == "text":
        await bot.send_message(chat_id=target_chat_id, text=entry.get("content_preview") or "")
        return
    file_id = entry.get("file_id")
    if not file_id:
        raise ValueError("Missing file_id")
    if etype == "document":
        await bot.send_document(chat_id=target_chat_id, document=file_id, caption=caption)
    elif etype == "photo":
        await bot.send_photo(chat_id=target_chat_id, photo=file_id, caption=caption)
    elif etype == "video":
        await bot.send_video(chat_id=target_chat_id, video=file_id, caption=caption)
    elif etype == "audio":
        await bot.send_audio(chat_id=target_chat_id, audio=file_id, caption=caption)
    else:
        await bot.send_message(chat_id=target_chat_id, text=entry.get("content_preview") or "[Unsupported entry]")



async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    chat = update.effective_chat
    if not message or not chat:
        return
    if message.from_user and message.from_user.id == context.bot.id:
        return

    config = load_config()
    archive_groups = config.get("archive_groups", [])
    archive_group_ids = {normalize_chat_id(g["id"]) for g in archive_groups}
    chat_id_str = normalize_chat_id(chat.id)

    # Groups are locked: no bot controls, no auto-save loops from archive groups
    if chat.type in ("group", "supergroup"):
        if chat_id_str in archive_group_ids:
            return
        # Only track/archive non-archive groups if explicitly in sources (or DM)
        sources = {normalize_chat_id(s) for s in config.get("sources", [])}
        if sources and chat_id_str not in sources:
            return
        await save_and_auto_archive(update, context, config, notify_owner=False)
        return

    # Private chat: owner only
    if chat.type != "private" or not is_owner(update):
        return

    text = (message.text or "").strip()

    if text == "📁 Saved Files":
        clear_owner_flows(context)
        await send_saved_files_list(message, load_data(), config["archive_enabled"], page=0)
        return

    if text == "📂 Manage Sources":
        clear_owner_flows(context)
        await message.reply_text(
            build_sources_text(config),
            parse_mode="HTML",
            reply_markup=get_sources_inline(config),
        )
        return

    if text == "🗑️ Delete File":
        clear_owner_flows(context)
        saved = load_data()
        if not saved:
            await message.reply_text("📭 No File Saved.", reply_markup=get_main_keyboard(config["archive_enabled"]))
            return
        context.user_data["flow"] = "await_delete_serials"
        lines = ["<b>🗑️ Delete File — Serial Number(s) Bhejo</b> (e.g. <code>3</code> ya <code>3, 7</code>):\n"]
        for i, entry in enumerate(saved[:30], 1):
            lines.append(format_file_summary(i, entry))
        if len(saved) > 30:
            lines.append(f"...aur {len(saved) - 30} files (total {len(saved)}).")
        await message.reply_text("\n".join(lines), parse_mode="HTML", reply_markup=get_main_keyboard(config["archive_enabled"]))
        return

    if text == "📤 Specific Push":
        clear_owner_flows(context)
        groups = config.get("archive_groups", [])
        if not groups:
            await message.reply_text("❌ No Archive Group set. First, add the bot as group an admin then use /setarchive command or use Archive ID.", reply_markup=get_main_keyboard(config["archive_enabled"]))
            return
        context.user_data["flow"] = "await_push_groups"
        lines = ["<b>📤 Specific Push — Step 1/2: Group Serial(s) Bhejo</b> (e.g. <code>3, 7</code>):\n"]
        for i, g in enumerate(groups, 1):
            af = "ON" if g.get("auto_forward", True) else "OFF"
            lines.append(f"<b>{i}.</b> <code>{html.escape(g['id'])}</code> (Auto-Forward: {af})")
        await message.reply_text("\n".join(lines), parse_mode="HTML", reply_markup=get_main_keyboard(config["archive_enabled"]))
        return

    if text in ("⏸️ Archive: ON", "▶️ Archive: OFF"):
        clear_owner_flows(context)
        config["archive_enabled"] = not bool(config.get("archive_enabled", True))
        save_config(config)
        state_msg = "✅ Global Archive ON ho gaya." if config["archive_enabled"] else "⏸️ Global Archive OFF ho gaya."
        await message.reply_text(state_msg, reply_markup=get_main_keyboard(config["archive_enabled"]))
        return

    if text == "ℹ️ Help":
        clear_owner_flows(context)
        await help_dm(update, context)
        return

    flow = context.user_data.get("flow")

    if flow == "add_source":
        clear_owner_flows(context)
        if not is_valid_chat_id(text):
            await message.reply_text("❌ Invalid Chat ID. Example: <code>-1001234567890</code>", parse_mode="HTML")
            return
        sources = set(config.get("sources", []))
        sources.add(text)
        config["sources"] = sorted(sources)
        save_config(config)
        await message.reply_text(f"✅ Source added: <code>{html.escape(text)}</code>", parse_mode="HTML", reply_markup=get_main_keyboard(config["archive_enabled"]))
        return

    if flow == "remove_source":
        clear_owner_flows(context)
        sources = [s for s in config.get("sources", []) if s != text]
        config["sources"] = sources
        save_config(config)
        await message.reply_text(f"✅ Source removed: <code>{html.escape(text)}</code>", parse_mode="HTML", reply_markup=get_main_keyboard(config["archive_enabled"]))
        return

    if flow == "add_archive_group":
        clear_owner_flows(context)
        if not is_valid_chat_id(text):
            await message.reply_text("❌ Invalid Chat ID. Example: <code>-1001234567890</code>", parse_mode="HTML")
            return
        upsert_archive_group(config, text, auto_forward=True)
        save_config(config)
        await message.reply_text(f"✅ Archive group added: <code>{html.escape(text)}</code>", parse_mode="HTML", reply_markup=get_main_keyboard(config["archive_enabled"]))
        return

    if flow == "await_delete_serials":
        saved = load_data()
        indices, invalid = parse_serial_list(text, len(saved))
        if not indices:
            await message.reply_text("❌ Input valid serial number (e.g. <code>3</code> ya <code>3, 7</code>).", parse_mode="HTML")
            return
        context.user_data["flow"] = "confirm_delete"
        context.user_data["pending_delete_indices"] = indices
        preview = "\n".join(format_file_summary(i + 1, saved[i]) for i in indices)
        warn = f"\n⚠️ Ignored invalid: {', '.join(invalid)}" if invalid else ""
        markup = InlineKeyboardMarkup([[
            InlineKeyboardButton("✅ Confirm Delete", callback_data="del:confirm"),
            InlineKeyboardButton("❌ Cancel", callback_data="del:cancel"),
        ]])
        await message.reply_text(
            f"<b>Confirm Delete ({len(indices)} file(s)):</b>\n{preview}{warn}",
            parse_mode="HTML",
            reply_markup=markup,
        )
        return

    if flow == "await_push_groups":
        groups = config.get("archive_groups", [])
        indices, invalid = parse_serial_list(text, len(groups))
        if not indices:
            await message.reply_text("❌ Input valid group serial(s) (e.g. <code>3</code> ya <code>3, 7</code>).", parse_mode="HTML")
            return
        context.user_data["push_group_indices"] = indices
        context.user_data["flow"] = "await_push_files"
        saved = load_data()
        lines = ["<b>📤 Specific Push — Step 2/2: File Serial(s) Bhejo</b> (e.g. <code>5, 9</code>):\n"]
        for i, entry in enumerate(saved[:30], 1):
            lines.append(format_file_summary(i, entry))
        if invalid:
            lines.append(f"\n⚠️ Ignored invalid group serials: {', '.join(invalid)}")
        await message.reply_text("\n".join(lines), parse_mode="HTML")
        return

    if flow == "await_push_files":
        group_indices = context.user_data.get("push_group_indices") or []
        saved = load_data()
        file_indices, invalid = parse_serial_list(text, len(saved))
        clear_owner_flows(context)
        if not file_indices:
            await message.reply_text("❌ Valid file serial(s) bhejo. Push cancelled.", reply_markup=get_main_keyboard(config["archive_enabled"]))
            return

        groups = config.get("archive_groups", [])
        sent_ok = 0
        errors = []
        for gi in group_indices:
            gid = groups[gi]["id"]
            for fi in file_indices:
                try:
                    await push_entry_to_group(context.bot, saved[fi], gid)
                    sent_ok += 1
                except Exception as e:
                    errors.append(f"G{gi + 1}→F{fi + 1}: {e}")

        summary = f"✅ Pushed {sent_ok} item(s) across {len(group_indices)} group(s) × {len(file_indices)} file(s)."
        if invalid:
            summary += f"\n⚠️ Ignored invalid file serials: {', '.join(invalid)}"
        if errors:
            summary += "\n❌ Errors:\n" + "\n".join(errors[:5])
        await message.reply_text(summary, reply_markup=get_main_keyboard(config["archive_enabled"]))
        return

    # Otherwise save incoming DM text/media/forwards and auto-archive to ON groups
    await save_and_auto_archive(update, context, config, notify_owner=True)


async def save_and_auto_archive(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    config: dict,
    notify_owner: bool,
) -> None:
    message = update.effective_message
    if not message:
        return

    entry = {
        "message_id": message.message_id,
        "chat_id": message.chat.id,
        "date": message.date.isoformat() if message.date else None,
        "type": "unknown",
        "content_preview": None,
        "file_id": None,
        "file_name": None,
        "mime_type": None,
    }

    if message.text:
        entry["type"] = "text"
        entry["content_preview"] = message.text
    elif message.document:
        doc = message.document
        entry.update({
            "type": "document",
            "file_id": doc.file_id,
            "file_name": doc.file_name,
            "mime_type": doc.mime_type,
            "content_preview": f"Document: {doc.file_name}",
        })
    elif message.photo:
        photo = message.photo[-1]
        entry.update({"type": "photo", "file_id": photo.file_id, "content_preview": "Photo"})
    elif message.video:
        vid = message.video
        entry.update({
            "type": "video",
            "file_id": vid.file_id,
            "file_name": vid.file_name,
            "content_preview": f"Video: {vid.file_name or 'Untitled'}",
        })
    elif message.audio:
        aud = message.audio
        entry.update({
            "type": "audio",
            "file_id": aud.file_id,
            "file_name": aud.file_name,
            "content_preview": f"Audio: {aud.title or aud.file_name or 'Untitled'}",
        })

    data = load_data()
    data.append(entry)
    save_data(data)

    archived_ok = 0
    archived_err = []
    if config.get("archive_enabled", True):
        for g in config.get("archive_groups", []):
            if not g.get("auto_forward", True):
                continue
            try:
                await push_entry_to_group(context.bot, entry, g["id"])
                archived_ok += 1
            except Exception as e:
                logger.error("Auto-archive failed for %s: %s", g["id"], e)
                archived_err.append(f"{g['id']}: {e}")

    if notify_owner and entry["type"] != "text":
        msg = f"✅ Saved #{len(data)} ({entry['type']})"
        if archived_ok:
            msg += f" • Auto-archived to {archived_ok} group(s)."
        if archived_err:
            msg += "\n⚠️ Archive error: " + "; ".join(archived_err[:2])
        await message.reply_text(msg, reply_markup=get_main_keyboard(config["archive_enabled"]))


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.error("Unhandled error %s: %s", update, context.error)


def main() -> None:
    application = ApplicationBuilder().token(BOT_TOKEN).build()

    # Only /setarchive works in groups
    application.add_handler(CommandHandler("setarchive", set_archive_group, filters=filters.ChatType.GROUPS))

    # DM-only commands
    application.add_handler(CommandHandler("start", start_dm, filters=filters.ChatType.PRIVATE))
    application.add_handler(CommandHandler("help", help_dm, filters=filters.ChatType.PRIVATE))

    application.add_handler(CallbackQueryHandler(callback_router))
    application.add_handler(MessageHandler(~filters.COMMAND, handle_message))
    application.add_error_handler(error_handler)

    logger.info("Bot starting...")
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
