"""Message relay functionality with rate limiting and edit mirroring."""

import asyncio
import logging
from collections import defaultdict
from typing import Optional, List, Dict, Any
from aiogram import Bot
from aiogram.types import Message, InputMediaPhoto, InputMediaVideo, InputMediaDocument, InputMediaAudio, InputMediaAnimation
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter

logger = logging.getLogger(__name__)

# Per-chat locks for rate limiting (1 msg/sec per chat)
_chat_locks: Dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)

# Media group buffering
_media_groups: Dict[str, List[Message]] = defaultdict(list)


async def copy_message_safe(bot: Bot, to_chat: int, from_chat: int, 
                           msg_id: int, kind: str = 'text') -> Optional[Message]:
    """
    Копирует сообщение с простой сериализацией по целевому чату.
    Не настоящий rate-limit, но снижает вероятность 429.
    """
    async with _chat_locks[to_chat]:
        try:
            await asyncio.sleep(0.2)  # легкая пауза
            copied = await bot.copy_message(chat_id=to_chat, from_chat_id=from_chat, message_id=msg_id)
            logger.info(f"Copied message {msg_id} from {from_chat} to {to_chat}")
            return copied
        except TelegramRetryAfter as e:
            await asyncio.sleep(e.retry_after + 0.1)
            try:
                copied = await bot.copy_message(chat_id=to_chat, from_chat_id=from_chat, message_id=msg_id)
                return copied
            except Exception as e2:
                logger.error(f"RetryAfter failed for {msg_id}: {e2}")
                return None
        except (TelegramBadRequest, TelegramForbiddenError) as e:
            logger.error(f"Copy failed {msg_id}: {e}")
            return None
        except Exception as e:
            logger.error(f"Unexpected error copying {msg_id}: {e}")
            return None


def _to_input_media(msg: Message):
    if msg.photo:
        return InputMediaPhoto(media=msg.photo[-1].file_id, caption=msg.caption)
    if msg.video:
        return InputMediaVideo(media=msg.video.file_id, caption=msg.caption)
    if msg.document:
        return InputMediaDocument(media=msg.document.file_id, caption=msg.caption)
    # audio/animation/voice/sticker/… в альбомах часто не поддерживаются — пропустим
    return None

async def send_album(bot: Bot, chat_id: int, media_group: List[Message]) -> Optional[List[Message]]:
    if not media_group:
        return None
    media_list = []
    for m in media_group:
        im = _to_input_media(m)
        if im:
            media_list.append(im)
    if not media_list:
        return None
    try:
        sent = await bot.send_media_group(chat_id=chat_id, media=media_list)
        logger.info(f"Sent media group with {len(sent)} items to {chat_id}")
        return sent
    except Exception as e:
        logger.error(f"Failed to send media group to {chat_id}: {e}")
        return None


async def mirror_edit(bot: Bot, db, src_chat: int, src_msg: int, 
                     new_text: Optional[str] = None, new_caption: Optional[str] = None) -> bool:
    """
    Mirror an edit to the corresponding message.
    Returns True if successful, False otherwise.
    """
    try:
        # Find mirror message
        mirror = await db.get_message_map(src_chat, src_msg)
        if not mirror:
            logger.warning(f"No mirror found for message {src_msg} in chat {src_chat}")
            return False
        
        dst_chat, dst_msg, kind = mirror
        
        # Try to edit the mirror message
        if new_text is not None:
            # Text message edit
            await bot.edit_message_text(
                chat_id=dst_chat,
                message_id=dst_msg,
                text=new_text
            )
        elif new_caption is not None:
            # Caption edit
            await bot.edit_message_caption(
                chat_id=dst_chat,
                message_id=dst_msg,
                caption=new_caption
            )
        else:
            logger.warning(f"No text or caption provided for edit of message {src_msg}")
            return False
        
        logger.info(f"Mirrored edit from {src_chat}:{src_msg} to {dst_chat}:{dst_msg}")
        return True
        
    except TelegramBadRequest as e:
        # Message not editable, send technical message
        try:
            if new_text is not None:
                fallback_text = f"(сообщение отредактировано: {new_text[:100]}{'...' if len(new_text) > 100 else ''})"
            else:
                fallback_text = f"(сообщение отредактировано: {new_caption[:100]}{'...' if new_caption and len(new_caption) > 100 else ''})"
            
            await bot.send_message(
                chat_id=dst_chat,
                text=fallback_text
            )
            
            logger.info(f"Sent fallback edit message to {dst_chat}")
            return True
            
        except Exception as fallback_error:
            logger.error(f"Failed to send fallback edit message: {fallback_error}")
            return False
            
    except Exception as e:
        logger.error(f"Failed to mirror edit from {src_chat}:{src_msg}: {e}")
        return False


async def buffer_media_group(msg: Message, media_group_id: str) -> Optional[List[Message]]:
    _media_groups[media_group_id].append(msg)
    await asyncio.sleep(0.6)  # даём группе «собраться»
    return _media_groups.pop(media_group_id, None)


def get_message_kind(msg: Message) -> str:
    """Determine the kind of message for database storage."""
    if msg.photo:
        return 'photo'
    elif msg.video:
        return 'video'
    elif msg.document:
        return 'document'
    elif msg.audio:
        return 'audio'
    elif msg.video_note:
        return 'video_note'
    elif msg.animation:
        return 'animation'
    elif msg.voice:
        return 'voice'
    elif msg.sticker:
        return 'sticker'
    elif msg.location:
        return 'location'
    elif msg.contact:
        return 'contact'
    elif msg.poll:
        return 'poll'
    elif msg.venue:
        return 'venue'
    elif msg.dice:
        return 'dice'
    else:
        return 'text'


def format_message_preview(msg: Message, max_length: int = 100) -> str:
    """Format a message for history display."""
    kind = get_message_kind(msg)
    
    if msg.text:
        text = msg.text[:max_length]
        if len(msg.text) > max_length:
            text += '...'
        return f"[{kind}] {text}"
    elif msg.caption:
        caption = msg.caption[:max_length]
        if len(msg.caption) > max_length:
            caption += '...'
        return f"[{kind}] {caption}"
    else:
        return f"[{kind}]"


def format_conversation_history(messages: List[Dict[str, Any]], max_messages: int = 50) -> str:
    """Format conversation history for display."""
    if not messages:
        return "История диалога пуста."
    
    history_lines = []
    for msg in messages[-max_messages:]:  # Show last N messages
        direction = "👤" if msg['direction'] == 'user' else "👨‍💼"
        timestamp = __import__('datetime').datetime.fromtimestamp(msg['created_at']).strftime('%H:%M')
        kind = msg['kind']
        
        history_lines.append(f"{direction} [{timestamp}] [{kind}]")
    
    return "История диалога:\n" + "\n".join(history_lines)
