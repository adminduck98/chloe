#!/usr/bin/env python3
"""Запуск Chloe.

    python run.py               # окно с мозгом + голос
    python run.py --fullscreen  # мозг на весь экран
    python run.py --no-window   # только голос, без окна
    python run.py --text        # без микрофона: команды с клавиатуры, ответы текстом
"""

if __name__ == "__main__":
    import sys

    if "--local-chat" in sys.argv[1:]:
        from chloe.dialogue import console
        console()
    else:
        from chloe.app import main
        main()
