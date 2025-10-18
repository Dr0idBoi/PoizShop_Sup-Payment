#!/usr/bin/env python3

import sys
import os

# Add current directory to Python path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from bot.__main__ import main
    print("Импорт успешен, запускаем бота...")
    import asyncio
    asyncio.run(main())
except ImportError as e:
    print(f"Ошибка импорта: {e}")
    import traceback
    traceback.print_exc()
except Exception as e:
    print(f"Ошибка запуска: {e}")
    import traceback
    traceback.print_exc()
