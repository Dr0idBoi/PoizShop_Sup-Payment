"""Scheduler for periodic digest notifications."""

import asyncio
import logging
from datetime import datetime, timezone, timedelta
from typing import List
from aiogram import Bot

logger = logging.getLogger(__name__)


async def start_digest_scheduler(bot: Bot, db, admin_ids: List[int]) -> None:
    """
    Ежечасный/ежеквартальный планировщик, безопасный к отмене.
    ВАЖНО: не глотаем asyncio.CancelledError, чтобы задача завершалась на shutdown.
    """
    logger.info("Starting digest scheduler")

    while True:
        try:
            # Текущие 15-минутки по Москве (как у тебя было)
            now_moscow = datetime.now(timezone(timedelta(hours=3)))
            minutes = now_moscow.minute
            next_quarter = ((minutes // 15) + 1) * 15
            if next_quarter >= 60:
                next_time = now_moscow.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
            else:
                next_time = now_moscow.replace(minute=next_quarter, second=0, microsecond=0)

            sleep_seconds = (next_time - now_moscow).total_seconds()
            logger.info(f"Next digest scheduled for {next_time.strftime('%H:%M')} MSK (in {sleep_seconds:.0f}s)")

            # Критично: дать возможности отмены во время sleep
            try:
                await asyncio.sleep(sleep_seconds)
            except asyncio.CancelledError:
                logger.info("Digest scheduler cancelled during sleep.")
                raise

            # Отправляем дайджест
            await send_digest_to_admins(bot, db, admin_ids)

            # Следующая отправка через 15 минут
            try:
                await asyncio.sleep(900)
            except asyncio.CancelledError:
                logger.info("Digest scheduler cancelled after digest.")
                raise

        except asyncio.CancelledError:
            # Даём выйти наружу — это и есть нормальная отмена таски
            logger.info("Digest scheduler task cancelled. Exiting loop.")
            break
        except Exception as e:
            logger.error(f"Error in digest scheduler: {e}")
            # Даже здесь НЕ ловим CancelledError, только реальные ошибки
            try:
                await asyncio.sleep(300)
            except asyncio.CancelledError:
                logger.info("Digest scheduler cancelled during backoff.")
                break

async def send_digest_to_admins(bot: Bot, db, admin_ids: List[int]) -> None:
    """Send digest message to all admins."""
    try:
        # Get digest statistics
        unread_messages, unread_dialogs = await db.get_digest_stats()
        
        # Format digest message
        digest_text = f"Ожидают ответа: {unread_messages} сообщений в {unread_dialogs} диалогах"
        
        # Send to all admins
        for admin_id in admin_ids:
            try:
                await bot.send_message(
                    chat_id=admin_id,
                    text=digest_text
                )
                logger.info(f"Sent digest to admin {admin_id}: {unread_messages} messages, {unread_dialogs} dialogs")
            except Exception as e:
                logger.error(f"Failed to send digest to admin {admin_id}: {e}")
        
        # Log digest event
        logger.info(f"Digest sent: {unread_messages} unread messages in {unread_dialogs} dialogs")
        
    except Exception as e:
        logger.error(f"Failed to send digest: {e}")


async def send_new_dialog_notification(bot: Bot, admin_ids: List[int], internal_id: int) -> None:
    """Send notification about new dialog to all admins."""
    notification_text = f"Новый диалог: {internal_id:04d}"
    
    for admin_id in admin_ids:
        try:
            await bot.send_message(
                chat_id=admin_id,
                text=notification_text
            )
            logger.info(f"Sent new dialog notification to admin {admin_id}: {internal_id:04d}")
        except Exception as e:
            logger.error(f"Failed to send new dialog notification to admin {admin_id}: {e}")
