"""Message and command handlers for the support bot."""

import logging
import asyncio
from typing import List, Optional
from aiogram import Router, Bot, F
from aiogram.types import Message, CallbackQuery
from aiogram.filters import Command, CommandStart
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from datetime import datetime
from .db import Database
from .relay import (
    copy_message_safe, send_album, mirror_edit, buffer_media_group,
    get_message_kind, format_message_preview, format_conversation_history
)
from .scheduler import send_new_dialog_notification
def _kind_label(kind: str) -> str:
    # краткая метка типа сообщения для истории
    mapping = {
        "text": "text",
        "photo": "photo",
        "video": "video",
        "voice": "voice",
        "document": "file",
        "sticker": "sticker",
        "animation": "gif",
        "audio": "audio",
        "location": "location",
        "contact": "contact",
        "venue": "venue",
    }
    return mapping.get(kind, kind or "msg")
logger = logging.getLogger(__name__)
def require_tz(key: str):
    try:
        return ZoneInfo(key)
    except ZoneInfoNotFoundError as e:
        # Явная и понятная ошибка, чтобы не было "странных" падений
        raise RuntimeError(
            f"IANA time zone '{key}' not found. Install tzdata: pip install tzdata"
        ) from e
MSK_TZ = require_tz("Europe/Moscow")
# Create router for handlers
router = Router()

# Global variables (will be set during initialization)
db: Optional[Database] = None
bot: Optional[Bot] = None
admin_ids: List[int] = []
def extract_content(msg: Message) -> str:
    """
    Берём текст (или подпись), чистим лишние пробелы и ограничиваем для истории.
    История — однострочная, поэтому заменим переносы на пробел.
    """
    raw = msg.text or msg.caption or ""
    one_line = " ".join(raw.split())
    return one_line[:500]  # чтобы история не раздувалась

def init_handlers(database: Database, bot_instance: Bot, admins: List[int]) -> None:
    """Initialize handlers with database and bot instances."""
    global db, bot, admin_ids
    db = database
    bot = bot_instance
    admin_ids = admins


def is_admin(user_id: int) -> bool:
    """Check if user is an admin."""
    return user_id in admin_ids


@router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    """Handle /start command from users."""
    if is_admin(message.from_user.id):
        await message.answer(
            "Добро пожаловать в панель администратора!\n\n"
            "Доступные команды:\n"
            "/list - список всех диалогов\n"
            "/list unread - только непрочитанные диалоги\n"
            "/connect <ID> - подключиться к диалогу\n"
            "/end - завершить текущий диалог"
        )
    else:
        await message.answer(
            "👋 Добро пожаловать в PoizShop Support&Payments, мы заботимся о том чтобы заказ был выполнен и ничего не вызывало у вас дискомфорт!\n\n"
            "ВЫ хотите оплатить товар или у вас какая-то проблема? Мы обязательно поможем вам. "
            "Наш администратор свяжется с вами в ближайшее время."
        )
        logger.info(f"User {message.from_user.id} started conversation")


@router.message(Command("list"))
async def cmd_list(message: Message) -> None:
    if not is_admin(message.from_user.id):
        return

    try:
        args = (message.text or "").split()
        unread_only = any(a.lower() == "unread" for a in args[1:])
        # простая пагинация: /list 2  или  /list unread 3
        page = 1
        for a in args[1:]:
            if a.isdigit():
                page = max(1, int(a))
        PAGE_SIZE = 30

        conversations = await db.get_conversations_list(unread_only=unread_only)
        if not conversations:
            await message.answer("Нет диалогов." + (" (только непрочитанные)" if unread_only else ""))
            return

        start = (page - 1) * PAGE_SIZE
        end = start + PAGE_SIZE
        codes = [f"{c['internal_id']:04d}" for c in conversations[start:end]]

        text = "\n".join(codes) if codes else "Пусто на этой странице."
        suffix = f"\n\nСтр. {page}" if len(conversations) > PAGE_SIZE else ""
        await message.answer(text + suffix)
    except Exception as e:
        logger.error(f"Error in /list command: {e}")
        await message.answer("Ошибка при получении списка диалогов.")

def _format_history_line(direction: str, created_at: int, kind: str, content: str) -> str:
    icon = "👤" if direction == "user" else "🛠️"
    try:
        t = datetime.fromtimestamp(created_at, tz=MSK_TZ).strftime("%H:%M")
    except Exception:
        t = "--:--"

    # если есть текст/подпись — показываем его; иначе метку типа
    if content:
        return f"{icon} [{t}] {content}"
    else:
        # как раньше, если текста нет
        label = _kind_label(kind)
        return f"{icon} [{t}] [{label}]"

@router.message(Command("connect"))
async def cmd_connect(message: Message) -> None:
    if not is_admin(message.from_user.id):
        return

    try:
        parts = (message.text or "").split(maxsplit=1)
        if len(parts) < 2:
            await message.answer("Нужно указать код: /connect 0001", parse_mode=None)
            return

        code_str = parts[1].strip()
        if not code_str.isdigit():
            await message.answer("Код должен быть числом формата 0001.", parse_mode=None)
            return

        internal_id = int(code_str)

        # пробуем атомарно назначить диалог
        ok = await db.assign_conversation(internal_id=internal_id, admin_id=message.from_user.id)
        if not ok:
            await message.answer(f"Диалог {internal_id:04d} уже занят или не в ожидании.", parse_mode=None)
            return

        # получаем инфо о диалоге и историю
        conv = await db.get_conversation_by_internal_id(internal_id)
        if not conv:
            await message.answer("Диалог не найден.", parse_mode=None)
            return

        user_tg_id = conv["user_tg_id"]

        history = await db.get_recent_messages_by_internal_id(internal_id, limit=10)
        if history:
            lines = "\n".join(
                _format_history_line(h["direction"], h["created_at"], h["kind"], h["content"])
                for h in history
            )
        else:
            lines = "— (нет сообщений)"

        text = (
            f"✅ Подключен к диалогу {internal_id:04d}\n"
            f"Пользователь: {user_tg_id}\n\n"
            f"История диалога:\n"
            f"{lines}"
        )

        # parse_mode=None => никакой разметки, всё отображается «как есть»
        await message.answer(text, parse_mode=None)

        # Доп. уведомление в лог/чат можно не слать — ты просил именно такой текст в ответ команды.
    except Exception as e:
        logger.error(f"/connect error: {e}")
        await message.answer("Ошибка при подключении к диалогу.", parse_mode=None)


@router.message(Command("end"))
async def cmd_end(message: Message) -> None:
    if not is_admin(message.from_user.id):
        return

    try:
        internal_id = await db.release_conversation_for_admin(message.from_user.id)
        if internal_id is None:
            await message.answer("У вас нет активного диалога.", parse_mode=None)
            return

        await message.answer(f"🛑 Админ отключился от диалога {internal_id:04d}", parse_mode=None)
    except Exception as e:
        logger.error(f"/end error: {e}")
        await message.answer("Ошибка при отключении от диалога.", parse_mode=None)


@router.message(F.media_group_id)
async def handle_media_group(message: Message) -> None:
    """Handle media group messages with buffering."""
    if is_admin(message.from_user.id):
        await handle_admin_message(message)
    else:
        await handle_user_message(message)


@router.message()
async def handle_regular_message(message: Message) -> None:
    """Handle regular (non-media-group) messages."""
    if is_admin(message.from_user.id):
        await handle_admin_message(message)
    else:
        await handle_user_message(message)


async def handle_user_message(message: Message) -> None:
    try:
        if message.chat.type != "private":
            return

        conv_id, internal_id = await db.get_or_create_conversation(message.from_user.id)

        # сохраним до обновления, чтобы понять было ли уже "awaiting_admin_reply"
        conv_before = await db.get_conversation_by_internal_id(internal_id)

        kind = get_message_kind(message)
        content = extract_content(message)

        await db.add_message(
            conv_id=conv_id,
            direction='user',
            chat_id=message.chat.id,
            msg_id=message.message_id,
            media_group_id=message.media_group_id,
            kind=kind,
            content=content
        )

        await db.update_conversation_state(conv_id, 'user', 1)

        conv_after = await db.get_conversation_by_internal_id(internal_id)

        # уведомим только если диалог ждёт ответа и раньше не ждал
        if conv_after and conv_after['status'] == 'waiting':
            if conv_before and not conv_before.get('awaiting_admin_reply'):
                await send_new_dialog_notification(bot, admin_ids, internal_id)

        # если диалог назначен админу — релеим
        if conv_after and conv_after['assigned_admin_id']:
            await relay_to_admin(message, conv_after['assigned_admin_id'])

        logger.info(f"User {message.from_user.id} sent message in conversation {internal_id:04d}")
    except Exception as e:
        logger.error(f"Error handling user message: {e}")

async def handle_admin_message(message: Message) -> None:
    """Handle message from admin."""
    try:
        # Get admin's active conversation
        active_conv = await db.get_admin_active_conversation(message.from_user.id)
        
        if not active_conv:
            await message.answer("У вас нет активного диалога. Используйте /connect для подключения.")
            return
        
        # Save message to database
        kind = get_message_kind(message)
        await db.add_message(
            conv_id=active_conv['id'],
            direction='admin',
            chat_id=message.chat.id,
            msg_id=message.message_id,
            media_group_id=message.media_group_id,
            kind=kind
        )
        
        # Relay to user
        await relay_to_user(message, active_conv['user_tg_id'])
        
        # Mark user messages as answered
        await db.mark_messages_answered(active_conv['id'])
        
        # Update conversation state
        await db.update_conversation_state(active_conv['id'], 'admin', 0)
        
        logger.info(f"Admin {message.from_user.id} sent message in conversation {active_conv['internal_id']:04d}")
        
    except Exception as e:
        logger.error(f"Error handling admin message: {e}")


async def relay_to_admin(message: Message, admin_id: int) -> None:
    try:
        if message.media_group_id:
            group = await buffer_media_group(message, message.media_group_id)
            if group:
                sent = await send_album(bot, admin_id, group)
                if sent:
                    for src_msg, dst_msg in zip(group, sent):
                        await db.add_message_map(
                            src_chat=src_msg.chat.id,
                            src_msg=src_msg.message_id,
                            dst_chat=admin_id,
                            dst_msg=dst_msg.message_id,
                            kind=get_message_kind(src_msg)
                        )
        else:
            copied = await copy_message_safe(
                bot, admin_id, message.chat.id, message.message_id, get_message_kind(message)
            )
            if copied:
                await db.add_message_map(
                    src_chat=message.chat.id,
                    src_msg=message.message_id,
                    dst_chat=admin_id,
                    dst_msg=copied.message_id,
                    kind=get_message_kind(message)
                )
    except Exception as e:
        logger.error(f"Error relaying to admin {admin_id}: {e}")


async def relay_to_user(message: Message, user_id: int) -> None:
    try:
        # узнаём id диалога один раз
        conv_id = await db.get_conversation_id_by_user(user_id)

        if message.media_group_id:
            # буферим альбом, шлём пачкой
            group = await buffer_media_group(message, message.media_group_id)
            if group:
                sent = await send_album(bot, user_id, group)
                if sent:
                    # маппинг 1:1 и лог в БД для каждого элемента альбома
                    for src_msg, dst_msg in zip(group, sent):
                        await db.add_message_map(
                            src_chat=src_msg.chat.id,
                            src_msg=src_msg.message_id,
                            dst_chat=user_id,
                            dst_msg=dst_msg.message_id,
                            kind=get_message_kind(src_msg)
                        )
                        # пишем содержимое админского сообщения (текст/подпись) в историю
                        if conv_id:
                            await db.add_message(
                                conv_id=conv_id,
                                direction='admin',
                                chat_id=src_msg.chat.id,
                                msg_id=src_msg.message_id,
                                media_group_id=src_msg.media_group_id,
                                kind=get_message_kind(src_msg),
                                content=extract_content(src_msg)  # <-- вот тут текст/подпись
                            )
        else:
            # одиночное сообщение
            copied = await copy_message_safe(
                bot, user_id, message.chat.id, message.message_id, get_message_kind(message)
            )
            if copied:
                await db.add_message_map(
                    src_chat=message.chat.id,
                    src_msg=message.message_id,
                    dst_chat=user_id,
                    dst_msg=copied.message_id,
                    kind=get_message_kind(message)
                )
                # логируем текст/подпись в историю
                if conv_id:
                    await db.add_message(
                        conv_id=conv_id,
                        direction='admin',
                        chat_id=message.chat.id,
                        msg_id=message.message_id,
                        media_group_id=message.media_group_id,
                        kind=get_message_kind(message),
                        content=extract_content(message)  # <-- вот тут текст/подпись
                    )
    except Exception as e:
        logger.error(f"Error relaying to user {user_id}: {e}")


@router.edited_message()
async def handle_edited_message(message: Message) -> None:
    """Handle edited messages."""
    try:
        # Find mirror message and edit it
        success = await mirror_edit(
            bot, db, message.chat.id, message.message_id,
            new_text=message.text, new_caption=message.caption
        )
        
        if success:
            logger.info(f"Mirrored edit for message {message.message_id} in chat {message.chat.id}")
        else:
            logger.warning(f"Failed to mirror edit for message {message.message_id} in chat {message.chat.id}")
        
    except Exception as e:
        logger.error(f"Error handling edited message: {e}")
