"""Logging configuration for the support bot."""

import json
import logging
import sys
from datetime import datetime
from typing import Any, Dict, Optional


class JSONFormatter(logging.Formatter):
    """Custom JSON formatter for structured logging."""
    
    def format(self, record: logging.LogRecord) -> str:
        """Format log record as JSON."""
        log_data: Dict[str, Any] = {
            "time": datetime.utcnow().isoformat() + "Z",
            "level": record.levelname,
            "event": record.getMessage(),
        }
        
        # Add optional fields if present
        if hasattr(record, 'chat_id'):
            log_data["chat_id"] = record.chat_id
        
        if hasattr(record, 'internal_id'):
            log_data["internal_id"] = record.internal_id
        
        if hasattr(record, 'error'):
            log_data["error"] = record.error
        
        # Add exception info if present
        if record.exc_info:
            log_data["exception"] = self.formatException(record.exc_info)
        
        return json.dumps(log_data, ensure_ascii=False)


def setup_logging(level: str = "INFO") -> None:
    """Setup JSON logging configuration."""
    # Remove default handlers
    root_logger = logging.getLogger()
    for handler in root_logger.handlers[:]:
        root_logger.removeHandler(handler)
    
    # Create console handler with JSON formatter
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(JSONFormatter())
    
    # Set level
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    console_handler.setLevel(numeric_level)
    
    # Add handler to root logger
    root_logger.addHandler(console_handler)
    root_logger.setLevel(numeric_level)
    
    # Set specific logger levels
    logging.getLogger("aiogram").setLevel(logging.WARNING)
    logging.getLogger("aiosqlite").setLevel(logging.WARNING)


def log_event(level: str, message: str, chat_id: Optional[int] = None, 
              internal_id: Optional[int] = None, error: Optional[str] = None) -> None:
    """Log an event with structured data."""
    logger = logging.getLogger(__name__)
    
    # Create log record with extra attributes
    record = logger.makeRecord(
        logger.name, getattr(logging, level.upper()), "", 0, message, (), None
    )
    
    if chat_id is not None:
        record.chat_id = chat_id
    
    if internal_id is not None:
        record.internal_id = internal_id
    
    if error is not None:
        record.error = error
    
    logger.handle(record)
