# __main__.py
import asyncio
import logging
import signal
import sys
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
# from aiogram.enums import ParseMode  # не нужен, если не используем разметку

from .config import Config
from .db import Database
from .handlers import router, init_handlers
from .scheduler import start_digest_scheduler
from .logging_config import setup_logging

logger = logging.getLogger(__name__)

class SupportBot:
    """Main bot application class."""
    def __init__(self):
        self.config = Config.from_env()
        self.db = Database(self.config.db_path)
        self.bot = Bot(
            token=self.config.bot_token,
            default=DefaultBotProperties()  # без ParseMode, по умолчанию None
        )
        self.dp = Dispatcher()
        self.scheduler_task: asyncio.Task | None = None
        self.polling_task: asyncio.Task | None = None
        self._stopping = False  # защита от повторных вызовов

    async def start(self) -> None:
        """Start the bot."""
        try:
            setup_logging()
            logger.info("Starting support bot")

            await self.db.init_db()
            logger.info("Database initialized")

            init_handlers(self.db, self.bot, self.config.admin_ids)
            self.dp.include_router(router)
            logger.info("Handlers initialized")

            # Планировщик как отдельная задача
            self.scheduler_task = asyncio.create_task(
                start_digest_scheduler(self.bot, self.db, self.config.admin_ids),
                name="digest_scheduler"
            )
            logger.info("Digest scheduler started")

            # Polling как отдельная задача, чтобы можно было отменить
            self.polling_task = asyncio.create_task(
                self.dp.start_polling(self.bot, handle_signals=False),
                name="polling"
            )
            logger.info("Polling task started")

            # Ждём завершения polling (или отмены)
            await self.polling_task

        except asyncio.CancelledError:
            # Нормальная отмена при остановке
            logger.info("Start cancelled, shutting down...")
        except Exception as e:
            logger.error(f"Error starting bot: {e}")
            raise

    async def stop(self) -> None:
        """Stop the bot gracefully."""
        if self._stopping:
            return
        self._stopping = True

        logger.info("Stopping support bot")

        # Останавливаем polling
        if self.polling_task and not self.polling_task.done():
            self.polling_task.cancel()
            try:
                await self.polling_task
            except asyncio.CancelledError:
                pass

        # Останавливаем планировщик
        if self.scheduler_task and not self.scheduler_task.done():
            self.scheduler_task.cancel()
            try:
                await self.scheduler_task
            except asyncio.CancelledError:
                pass

        # Закрываем HTTP-сессию бота
        await self.bot.session.close()
        logger.info("Bot stopped")

async def main() -> None:
    """Main function."""
    bot_app = SupportBot()

    # Грейсфул сигнал-хэндлер, который вызывается один раз
    def signal_handler(signum, frame):
        if not bot_app._stopping:
            logger.info(f"Received signal {signum}, shutting down...")
            asyncio.create_task(bot_app.stop())

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    try:
        await bot_app.start()
    except KeyboardInterrupt:
        logger.info("Received keyboard interrupt")
    except Exception as e:
        logger.error(f"Fatal error: {e}")
        sys.exit(1)
    finally:
        await bot_app.stop()

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Bot stopped by user")
    except Exception as e:
        logger.error(f"Failed to start bot: {e}")
        sys.exit(1)