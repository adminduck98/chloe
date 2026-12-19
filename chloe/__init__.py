"""Chloe — голосовой ассистент, который сам управляет компьютером. Запуск: python run.py"""


def _drawing_backend():
    # Бинарный Pycairo предпочтителен. При отсутствии заголовков для его сборки
    # можно пользоваться установленной системной библиотекой через cairocffi.
    from importlib.util import find_spec

    if find_spec("cairo") is None:
        try:
            import cairocffi
            cairocffi.install_as_pycairo()
        except (ImportError, OSError):
            pass  # голосовой помощник работает и без графики


_drawing_backend()


def load_tests(loader, tests, pattern):
    """Поиск тестов не заходит внутрь пакета: импорт chloe.* читает настоящие ~/.chloe,
    а тесты должны работать только во временной папке (см. tests/__init__.py)."""
    return tests
