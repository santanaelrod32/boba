import logging
import re
import threading
from urllib.error import HTTPError, URLError

PHONE = re.compile(r"\+?\d[\d \-]{9,16}\d")

STATUS_RU = {"Upcoming": "ожидается", "Live": "идёт сейчас", "Finished": "завершилось",
             "Unknown": "не подтверждён", "unresolved": "не подтверждён; без повтора"}
LEVEL_RU = {logging.DEBUG: "Отладка", logging.INFO: "Инфо", logging.WARNING: "Внимание", logging.ERROR: "Ошибка", logging.CRITICAL: "Сбой"}


def error_ru(exc):
    """Use safe fields rather than raw errors which can contain a bot URL or private data."""
    name = type(exc).__name__
    if isinstance(exc, ModuleNotFoundError):
        module = exc.name
        if module and re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_.]{0,79}", module):
            msg = f"Не найден модуль Python «{module}»."
        else:
            msg = "Не найден необходимый модуль Python."
        return f"{msg} Проверь зависимости: python -m pip install -r requirements.txt."
    if isinstance(exc, HTTPError):
        meanings = {401: "Сервис не принял данные для входа", 403: "Доступ запрещён",
                    404: "Запрошенный ресурс не найден", 409: "Конфликт запросов", 429: "Слишком много запросов"}
        return f"{meanings.get(exc.code, 'Ошибка ответа сервиса')} (HTTP {exc.code})."
    if isinstance(exc, TimeoutError):
        return "Сервис не ответил вовремя."
    if isinstance(exc, (URLError, ConnectionError)):
        return "Не удалось соединиться с сервисом. Проверь интернет."
    if isinstance(exc, PermissionError):
        return "Нет доступа к файлу или папке. Проверь права доступа и не открыт ли файл в другой программе."
    if isinstance(exc, FileNotFoundError):
        return "Нужный файл не найден. Проверь папку бота и путь к файлу."
    if name == "TOMLDecodeError":
        return "В config.toml ошибка формата. Проверь последние изменения в файле."
    if name == "NoKeyringError":
        return "Недоступно хранилище учётных данных. Проверь, что бот запущен под твоей учётной записью Windows."
    if name in {"ChannelPrivateError", "UsernameNotOccupiedError", "UsernameInvalidError"}:
        return "Telegram не дал открыть канал. Проверь ссылку в config.toml и доступ текущего аккаунта."
    return f"Тип ошибки: {name}."


def ocr_note_ru(note):
    note = str(note or "")
    if note.startswith("OCR not installed"):
        return "нет библиотек для распознавания. Установи зависимости: python -m pip install -r requirements.txt."
    if note == "OCR failed: TesseractNotFoundError":
        return "не найден Tesseract. Установи его и добавь в PATH, затем проверь: tesseract --list-langs."
    if note == "OCR failed: TesseractError":
        return "Tesseract не обработал фото. Проверь доступные языки: tesseract --list-langs."
    if note.startswith("OCR failed: "):
        kind = note.removeprefix("OCR failed: ")
        if re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]{0,79}", kind):
            return f"ошибка распознавания (тип: {kind})."
    return "на фото не удалось распознать текст."


class RedactFilter(logging.Filter):
    """Masks known secrets and phone numbers in every log line."""
    def __init__(self, secrets=()):
        super().__init__()
        self.secrets = [s for s in secrets if s and len(s) >= 6]

    def filter(self, record):
        msg = record.getMessage()
        for s in self.secrets:
            msg = msg.replace(s, "***")
        record.msg, record.args = PHONE.sub("[номер скрыт]", msg), ()
        return True


_POST = re.compile(r"пост[а]? №\s*(\d+)", re.I)
_CHANNEL = re.compile(r"канал[а-я]* «([^»]*)»", re.I)


class ConsoleFormatter(logging.Formatter):
    """Russian level names, and an empty line between the posts that console lines belong to.

    A line naming a post opens that post's block. Search details logged by worker threads carry no
    post number and stay with the post being processed; other lines form a general block.
    Pass extra={"standalone": True} for a notice that belongs to no post, even if it names one."""
    _FIRST = object()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._block = self._FIRST
        self._post = None

    def _block_of(self, record, message):
        if getattr(record, "standalone", False):
            return None
        post = _POST.search(message)
        if post:
            channel = _CHANNEL.search(message)
            self._post = (channel[1] if channel else None, post[1])
            return self._post
        return self._post if record.thread != threading.main_thread().ident else None

    @staticmethod
    def _same(a, b):
        return a == b or bool(a and b and a[1] == b[1] and None in (a[0], b[0]))

    def format(self, record):
        record.level_ru = LEVEL_RU.get(record.levelno, "Сообщение")
        line = super().format(record)
        block = self._block_of(record, record.getMessage())
        if self._block is not self._FIRST and self._same(block, self._block):
            return line
        gap = "" if self._block is self._FIRST else "\n"
        self._block = block
        return gap + line


def setup_logging(path, secrets=()):
    log = logging.getLogger("tips")
    log.setLevel(logging.INFO)
    f = RedactFilter(secrets)
    for handler in list(log.handlers):
        if getattr(handler, '_tips_handler', False):
            log.removeHandler(handler)
            handler.close()
    file_handler = logging.FileHandler(path, encoding="utf-8")
    file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(ConsoleFormatter("%(asctime)s [%(level_ru)s] %(message)s", datefmt="%H:%M:%S"))
    for handler in (file_handler, console_handler):
        handler._tips_handler = True
        handler.addFilter(f)
        log.addHandler(handler)
    logging.getLogger("telethon").setLevel(logging.WARNING)
    return log
