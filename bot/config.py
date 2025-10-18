"""Configuration management for the support bot."""

import os
from dataclasses import dataclass
from typing import List
from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()


@dataclass
class Config:
    """Bot configuration loaded from environment variables."""
    
    bot_token: str
    admin_ids: List[int]
    db_path: str
    
    @classmethod
    def from_env(cls) -> 'Config':
        """Load configuration from environment variables."""
        bot_token = os.getenv('BOT_TOKEN')
        if not bot_token:
            raise ValueError("BOT_TOKEN environment variable is required")
        
        admin_ids_str = os.getenv('ADMIN_IDS', '')
        if not admin_ids_str:
            raise ValueError("ADMIN_IDS environment variable is required")
        
        try:
            admin_ids = [int(admin_id.strip()) for admin_id in admin_ids_str.split(',')]
        except ValueError as e:
            raise ValueError(f"Invalid ADMIN_IDS format: {e}")
        
        db_path = os.getenv('DB_PATH', './data/support.sqlite')
        
        return cls(
            bot_token=bot_token,
            admin_ids=admin_ids,
            db_path=db_path
        )
