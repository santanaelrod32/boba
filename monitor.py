"""Бот читает указанные каналы Telegram, находит спортивные прогнозы и сверяет результаты."""
import sys
if sys.version_info < (3, 12):
    raise SystemExit("Нужен Python 3.12 или новее.")
import asyncio, concurrent.futures, getpass, hashlib, html, json, os, signal, time, tomllib
import logging, math, re, secrets as secrets_module, warnings
from collections import Counter
from functools import partial
from hmac import compare_digest
from pathlib import Path
from urllib.error import HTTPError
import secrets_store as ss
from logutil import error_ru, setup_logging

BASE = Path(__file__).resolve().parent
DATA, BACKUPS = BASE / "data", BASE / "backups"
IMAGES = DATA / "images"
H = 3600
_INTERRUPTED = False
_INTERRUPT_LOOP = None
_INTERRUPT_TASK = None
_INTERRUPT_CLIENT = None
_INTERRUPT_EXECUTOR = None
HELP = """Команды:
  setup         сохранить api_id и api_hash для входа в Telegram
  bot-setup     привязать или сменить получателя уведомлений
  models        загрузить модели перевода (необязательно)
  list          показать каналы и их ID
  check         проверить доступ к каналам из config.toml
  run           запустить мониторинг (остановка: Ctrl+C)
  stats         показать статистику каналов
  check-now     сразу проверить ожидающие и нерешённые прогнозы (сначала останови бота)
  reset-unresolved  проверить нерешённые прогнозы и поставить фото в очередь (сначала останови бота)
  backup        создать зашифрованную копию базы
  backup-key    показать ключ восстановления
  restore ФАЙЛ  восстановить базу из копии (сначала останови бота)
  logout        удалить локальную сессию Telegram"""

def load_config(required=True):
    p = BASE / "config.toml"
    if not p.exists():
        if required:
            raise SystemExit("Не найден config.toml. Верни свой файл настроек в папку бота.")
        return {}
    with open(p, "rb") as f:
        cfg = tomllib.load(f)
    if required and not cfg.get("channels"):
        raise SystemExit("В config.toml не указано ни одного канала для чтения.")
    return cfg

def ref(x):
    x = str(x).strip()
    return int(x) if x.lstrip("-").isdigit() else x

def _exit_now(status):
    # Avoid interpreter shutdown joining a provider worker that may be blocked.
    os._exit(status)

def _handle_sigint(_signum, _frame):
    global _INTERRUPTED
    if _INTERRUPTED:
        _exit_now(130)
    _INTERRUPTED = True
    if _INTERRUPT_LOOP is not None and _INTERRUPT_TASK is not None and _INTERRUPT_LOOP.is_running():
        _INTERRUPT_LOOP.call_soon_threadsafe(_INTERRUPT_TASK.cancel)
        return
    raise KeyboardInterrupt

async def _shutdown_for_interrupt():
    try:
        import sports
        sports.close_browser(timeout=0.25)
    except Exception:
        pass
    if _INTERRUPT_EXECUTOR is not None:
        _INTERRUPT_EXECUTOR.shutdown(wait=False, cancel_futures=True)
    client = _INTERRUPT_CLIENT
    if client is not None:
        try:
            done, _ = await asyncio.wait({asyncio.ensure_future(client.disconnect())}, timeout=1)
            if done:
                done.pop().result()
        except (Exception, asyncio.CancelledError):
            pass
    _exit_now(130)

def _shutdown_for_interrupt_sync():
    try:
        import sports
        sports.close_browser(timeout=0.25)
    except Exception:
        pass
    if _INTERRUPT_EXECUTOR is not None:
        _INTERRUPT_EXECUTOR.shutdown(wait=False, cancel_futures=True)
    _exit_now(130)

async def client_start(*, receive_updates=True):
    global _INTERRUPT_CLIENT
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    api_id, api_hash = ss.get("api_id"), ss.get("api_hash")
    if not api_id or not api_hash:
        raise SystemExit("Не настроен вход в Telegram. Сначала выполни: python monitor.py setup")
    client = TelegramClient(StringSession(ss.get("session") or ""), int(api_id), api_hash,
                            connection_retries=3, retry_delay=3, auto_reconnect=True,
                            request_retries=5, timeout=20, receive_updates=receive_updates)
    if _INTERRUPT_TASK is not None:
        _INTERRUPT_CLIENT = client
    await client.start()  # first run asks phone, code and 2FA password in this terminal only
    session = client.session.save()
    ss.put("session", session)
    if receive_updates:
        await client.get_dialogs()
    return client, [api_hash, session]

async def cmd_list():
    client, _ = await client_start()
    async for d in client.iter_dialogs():
        if d.is_channel and not d.is_group:
            print(d.id, "|", d.name)
    await client.disconnect()

async def cmd_check(cfg):
    client, _ = await client_start()
    ok = 0
    for r in cfg["channels"]:
        try:
            ent = await client.get_entity(ref(r))
            last = await client.get_messages(ent, limit=1)
            print(f"Доступ есть: {getattr(ent, 'title', r)}. Последняя публикация: {last[0].date.isoformat() if last else 'нет'}.")
            ok += 1
        except Exception as e:
            print(f"Нет доступа к каналу {r}: {error_ru(e)}")
    print(f"{ok}/{len(cfg['channels'])} каналов доступны.")
    await client.disconnect()

# v1 has one notification recipient. Keep its record separate from v2's.
BOT_PAIR_KEY = "bot_credentials_v1"
PAIRING_TTL = 120
_NON_DIRECT_PAIRING_FIELDS = frozenset({
    "forward_origin", "forward_date", "forward_from", "forward_from_chat",
    "forward_from_message_id", "forward_sender_name", "forward_signature",
    "is_automatic_forward", "is_from_offline", "via_bot", "sender_chat",
    "business_connection_id",
})


class PairingConfigError(SystemExit):
    """Saved notification credentials cannot safely be used."""


def _valid_bot_token(token):
    return isinstance(token, str) and re.fullmatch(r"[1-9][0-9]*:[A-Za-z0-9_-]+", token) is not None


def _valid_private_chat(chat_id):
    return isinstance(chat_id, (str, int)) and re.fullmatch(r"[1-9][0-9]*", str(chat_id)) is not None


def _saved_bot_pair():
    raw = ss.get(BOT_PAIR_KEY)
    if raw is not None:
        try:
            pair = json.loads(raw)
            token, chat_id = pair["token"], pair["chat_id"]
            if _valid_bot_token(token) and _valid_private_chat(chat_id):
                return token, str(chat_id)
        except (ValueError, TypeError, KeyError):
            pass
    else:
        token, chat_id = ss.get("bot_token"), ss.get("bot_chat_id")
        if not token or not chat_id:
            return None
        if _valid_bot_token(token) and _valid_private_chat(chat_id):
            return token, str(chat_id)
    raise PairingConfigError("Привязка уведомлений повреждена. Запусти start_bot.bat pair.")


def make_bot(pair=None):
    from notify import Bot
    if pair is None:
        pair = _saved_bot_pair()
    return Bot(*pair) if pair else None


def _pairing_chat_id(message, code, issued_at):
    if not isinstance(message, dict) or _NON_DIRECT_PAIRING_FIELDS.intersection(message):
        return None
    chat, sender = message.get("chat"), message.get("from")
    if not isinstance(chat, dict) or not isinstance(sender, dict) or chat.get("type") != "private":
        return None
    chat_id, sender_id = chat.get("id"), sender.get("id")
    if (type(chat_id) is not int or type(sender_id) is not int or chat_id <= 0
            or chat_id != sender_id or sender.get("is_bot") is not False):
        return None
    sent_at, text = message.get("date"), message.get("text")
    if (type(sent_at) is int and sent_at >= issued_at and isinstance(text, str)
            and text.isascii() and compare_digest(text, code)):
        return str(chat_id)
    return None


def _poll_pairing_chat(bot, code, issued_at, deadline):
    offset = None
    while (remaining := deadline - time.monotonic()) > 0:
        updates = bot.updates(offset, min(10, math.ceil(remaining)))
        if not isinstance(updates, list):
            raise ValueError("Invalid Telegram response")
        if time.monotonic() >= deadline:
            return None
        for update in updates:
            if not isinstance(update, dict):
                continue
            update_id = update.get("update_id")
            if type(update_id) is not int or update_id < (offset or 0):
                continue
            offset = update_id + 1
            chat_id = _pairing_chat_id(update.get("message"), code, issued_at)
            if chat_id is not None:
                return chat_id
    return None


def _bind_notification_bot(Bot):
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise SystemExit("Для привязки запусти start_bot.bat pair в открытом окне CMD.")

    try:
        existing = _saved_bot_pair()
        has_pair = existing is not None
    except PairingConfigError:
        existing, has_pair = None, True
    saved_token = existing[0] if existing else None
    prompt = "Токен бота из BotFather (ввод скрыт"
    prompt += "; Enter = оставить текущий): " if saved_token else "): "
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            token = getpass.getpass(prompt).strip() or saved_token
    except getpass.GetPassWarning:
        raise SystemExit("Не удалось скрыть токен. Введи его в обычном окне CMD. Привязка не изменена.") from None
    if not _valid_bot_token(token):
        raise SystemExit("Неверный формат токена. Привязка не изменена.")

    code = "pair-" + secrets_module.token_urlsafe(18)
    issued_at = int(time.time())
    deadline = time.monotonic() + PAIRING_TTL
    print(f"В течение {PAIRING_TTL} секунд отправь этот код обычным сообщением в личный чат с ботом с нового аккаунта:")
    print(code, flush=True)
    print("Жду сообщение с этим кодом в Telegram.", flush=True)
    try:
        chat_id = _poll_pairing_chat(Bot(token, None), code, issued_at, deadline)
    except HTTPError as exc:
        if exc.code == 409:
            reason = "Telegram отклонил опрос. Останови другие экземпляры с этим токеном; проверь, не включён ли вебхук."
        elif exc.code in (401, 404):
            reason = "Telegram не принял токен бота."
        else:
            reason = "Telegram не вернул сообщения для привязки."
        raise SystemExit(f"{reason} Привязка не изменена.") from None
    except (OSError, TypeError, ValueError, AttributeError):
        raise SystemExit("Не удалось прочитать сообщения из Telegram. Привязка не изменена.") from None
    if chat_id is None:
        raise SystemExit("Срок действия кода истёк. Привязка не изменена.")

    action = "REPLACE" if has_pair else "PAIR"
    answer = input(f"Чат подтверждён (ID заканчивается на {chat_id[-4:]}). Введи {action}: ")
    if answer.strip() != action or time.monotonic() >= deadline:
        raise SystemExit("Подтверждение отменено или просрочено. Привязка не изменена.")
    try:
        result = Bot(token, chat_id).send("✅ Бот подключён. Сюда будут приходить уведомления.")
        if not isinstance(result, dict) or result.get("ok") is not True:
            raise ValueError("Confirmation not accepted")
    except (OSError, TypeError, ValueError, AttributeError):
        raise SystemExit("Проверочное сообщение не отправилось. Привязка не изменена.") from None

    try:
        ss.put(BOT_PAIR_KEY, json.dumps({"token": token, "chat_id": chat_id}))
    except Exception:
        raise SystemExit("Не удалось сохранить привязку в хранилище учётных данных Windows.") from None
    print("Готово. Проверочное сообщение отправлено, получатель уведомлений сохранён.")


def cmd_bot_setup():
    from notify import Bot
    try:
        _bind_notification_bot(Bot)
    except (EOFError, KeyboardInterrupt):
        raise SystemExit("Привязка прервана.") from None


def backup_key():
    import backup
    k = ss.get("backup_key")
    if not k:
        k = backup.new_key()
        ss.put("backup_key", k)
    return k

def do_backup(cfg, bot=None):
    import backup
    f = backup.make_backup(DATA / "tips.db", BACKUPS, backup_key(), keep=int(cfg.get("backup_keep", 14)))
    if bot and cfg.get("backup_to_bot", True):
        bot.send_document(f, "Encrypted backup of tips.db")
    return f

def cmd_restore(path):
    import backup
    key = ss.get("backup_key") or getpass.getpass("Ключ восстановления (ввод скрыт): ").strip()
    backup.restore_backup(Path(path), DATA / "tips.db", key)
    print("База восстановлена. Прежняя версия сохранена в data/tips.before-restore-*.db")

def offline_app(cfg):
    import logging
    from app import App
    DATA.mkdir(exist_ok=True)
    app = App(cfg, logging.getLogger("tips"), None, DATA / "tips.db")
    app.channel_names = [r[0] for r in app.tips.db.execute("SELECT DISTINCT channel_name FROM tips ORDER BY 1")]
    return app

def cmd_reset_unresolved():
    import sports
    if not (DATA / "tips.db").is_file():
        raise SystemExit("База data/tips.db не найдена: проверять нечего.")
    cfg = load_config(required=False)
    app = offline_app(cfg)
    try:
        now = int(time.time())
        tip_ids = app.tips.reset_unresolved_ids(now)
        queued = len(tip_ids)
        posts = app.store.queue_unresolved_posts()
        pair = _saved_bot_pair() if queued else None
        app.log = log = setup_logging(DATA / "monitor.log", [pair[0]] if pair else [])
        log.info("На немедленную проверку поставлено прогнозов: %s.", queued, extra={"standalone": True})
        log.info("Публикаций без распознанной ставки поставлено в очередь: %s.", posts)
        if queued:
            if pair:
                app.bot = make_bot(pair)
            else:
                log.warning("Получатель не привязан: результаты будут записаны без уведомлений Telegram.")
            try:
                _warm_up_browser(cfg)
                app.tick(now, tip_ids=tip_ids, manual=True)
            finally:
                sports.close_browser()
    finally:
        app.store.close()

def _warm_up_browser(cfg):
    import sports
    try:
        sports.warm_up(show_browser=cfg.get("show_browser", sports.SHOW_BROWSER),
                       profile_path=cfg.get("chrome_profile_path"))
    except sports.SofaBrowserError as exc:
        raise SystemExit(f"SofaScore: {exc}") from exc

async def cmd_check_now():
    import sports
    if not (DATA / "tips.db").is_file():
        raise SystemExit("База data/tips.db не найдена: проверять нечего.")
    cfg = load_config(required=False)
    try:
        await asyncio.to_thread(_warm_up_browser, cfg)
        await cmd_run(cfg, check_only=True)
    finally:
        if not _INTERRUPTED:
            await asyncio.to_thread(sports.close_browser)

def _check_saved_tips(cfg, log, bot):
    app = offline_app(cfg)
    app.log, app.bot = log, bot
    try:
        now = int(time.time())
        tip_ids = app.tips.queue_immediate_checks(now)
        log.info("На немедленную проверку поставлено прогнозов: %s.", len(tip_ids), extra={"standalone": True})
        if tip_ids:
            app.tick(now, tip_ids=tip_ids, manual=True)
    finally:
        app.store.close()

def pending_text(app):
    import notify
    e = html.escape
    rows = app.tips.db.execute("SELECT channel_name, data, next_check_at FROM tips WHERE active=1 AND outcome='pending'"
                               " ORDER BY next_check_at").fetchall()
    if not rows:
        return "\u041d\u0435\u0442 \u043f\u0440\u043e\u0433\u043d\u043e\u0437\u043e\u0432, \u043e\u0436\u0438\u0434\u0430\u044e\u0449\u0438\u0445 \u0440\u0435\u0437\u0443\u043b\u044c\u0442\u0430\u0442\u0430."
    out = [f"\u23f3 <b>\u041e\u0436\u0438\u0434\u0430\u044e\u0442 \u0440\u0435\u0437\u0443\u043b\u044c\u0442\u0430\u0442\u0430: {len(rows)}</b>"]
    for r in rows[:20]:
        d = json.loads(r["data"])
        out.append(f"\n\u2022 <b>{e(str(d.get('event') or '?'))}</b>\n   {e(r['channel_name'])} \u00b7 \u043f\u0440\u043e\u0432\u0435\u0440\u043a\u0430 {notify.when(r['next_check_at'], app.tz)}")
    return "\n".join(out)

STARTUP_POSTS = 30
POLL_SECONDS = 60
CATCHUP_PAGE = 25
TELEGRAM_CONNECT_TIMEOUT = 30
TELEGRAM_CATCHUP_TIMEOUT = 30


class _TelegramTransportMessages(logging.Filter):
    """Translate the specific Telethon warning without hiding unrelated errors."""
    def __init__(self, log):
        self.log = log
        self.last_notice = None

    def filter(self, record):
        if str(record.msg).startswith('Server closed the connection:'):
            now = time.monotonic()
            if self.last_notice is None or now - self.last_notice >= 30:
                self.last_notice = now
                self.log.warning('Telegram закрыл сетевое соединение. Бот попробует восстановить связь и дочитать новые посты.')
            return False
        return True


async def _watch_telegram(client, log, online, wake, *, pause=asyncio.sleep):
    """Keep the same client, handlers and in-memory cursors across a disconnect."""
    from telethon.errors import ServerError, TimedOutError

    def reason(exc):
        if isinstance(exc, EOFError):
            return 'Telegram закрыл соединение до получения ответа.'
        if isinstance(exc, (ServerError, TimedOutError)):
            return 'Telegram временно не ответил на запрос.'
        return error_ru(exc)

    temporary = (OSError, EOFError, ServerError, TimedOutError)
    delay = 2
    reconnecting = not client.is_connected()
    while True:
        if not reconnecting and client.is_connected():
            online.set()
            wake.set()
            try:
                await client.disconnected
                updates_error = getattr(client, '_updates_error', None)
                if updates_error is not None:
                    raise updates_error
            except temporary as exc:
                log.warning('Связь с Telegram прервалась: %s', reason(exc))
            else:
                log.warning('Связь с Telegram прервалась.')
            finally:
                online.clear()
            reconnecting = True
        elif not client.is_connected():
            online.clear()
            reconnecting = True

        await pause(delay)
        try:
            if not client.is_connected():
                await asyncio.wait_for(client.connect(), timeout=TELEGRAM_CONNECT_TIMEOUT)
            if not client.is_connected():
                raise ConnectionError()
            await asyncio.wait_for(client.catch_up(), timeout=TELEGRAM_CATCHUP_TIMEOUT)
        except temporary as exc:
            log.warning('Не удалось восстановить связь с Telegram: %s Повторю подключение.', reason(exc))
            delay = min(delay * 2, 30)
            continue
        log.info('Связь с Telegram восстановлена. Проверяю публикации, появившиеся во время обрыва.')
        online.set()
        wake.set()
        delay = 2
        reconnecting = False


def _is_forwarded(message):
    return getattr(message, 'fwd_from', None) is not None


def _has_attached_photo(message):
    from telethon.tl.types import MessageMediaPhoto
    return isinstance(getattr(message, 'media', None), MessageMediaPhoto) and bool(message.photo)


async def cmd_run(cfg, *, check_only=False):
    global _INTERRUPT_CLIENT, _INTERRUPT_EXECUTOR
    from telethon import events
    from app import App
    from notify import post_link
    if not check_only:
        IMAGES.mkdir(parents=True, exist_ok=True)
    pair = _saved_bot_pair()
    bot = make_bot(pair) if pair else None
    print("Подключаюсь к Telegram…" if check_only else "Подключаюсь к Telegram для чтения каналов…", flush=True)
    client, secrets = await client_start(receive_updates=not check_only)
    _INTERRUPT_CLIENT = client
    secrets += [s for s in (pair[0] if pair else None, ss.get("backup_key")) if s]
    log = setup_logging(DATA / "monitor.log", secrets)
    if not bot:
        log.warning("Получатель не привязан. Прогнозы будут сохраняться в базе. Чтобы получать их в Telegram, останови бота и выполни: start_bot.bat pair")
    else:
        log.info("Получатель уведомлений настроен.")
    if check_only:
        ex = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        _INTERRUPT_EXECUTOR = ex
        try:
            await asyncio.get_running_loop().run_in_executor(ex, _check_saved_tips, cfg, log, bot)
        finally:
            if not _INTERRUPTED:
                try:
                    await client.disconnect()
                finally:
                    await asyncio.to_thread(ex.shutdown, wait=True, cancel_futures=True)
        return
    log.info("Проверяю доступ к каналам: %d.", len(cfg["channels"]))
    chats = []
    seen_channels = set()
    for entry in cfg['channels']:
        try:
            chat = await client.get_entity(ref(entry))
        except Exception as e:
            log.error('Не удалось открыть канал «%s»: %s Проверь доступ аккаунта и ссылку в config.toml.', entry, error_ru(e))
            continue
        if chat.id not in seen_channels:
            seen_channels.add(chat.id)
            chats.append(chat)
    if not chats:
        await client.disconnect()
        raise RuntimeError('Не доступен ни один канал из config.toml. Проверь, что Telegram-аккаунт может читать эти каналы.')
    app = App(cfg, log, bot, DATA / 'tips.db')
    ex = concurrent.futures.ThreadPoolExecutor(max_workers=1)  # serial SQLite and Playwright access
    _INTERRUPT_EXECUTOR = ex
    loop = asyncio.get_running_loop()
    app.channel_names = [getattr(c, 'title', str(c.id)) for c in chats]

    async def process(chat, m, *, startup=False):
        name = getattr(chat, 'title', str(chat.id))
        if not _has_attached_photo(m):
            log.info('Post skipped: no photo (канал «%s», пост №%s).', name, m.id, extra={'standalone': True})
            return 'empty'
        if startup:
            log.info('Канал «%s», пост №%s: разбираю публикацию.', name, m.id)
        try:
            data = await m.download_media(file=bytes)
            if not data:
                raise ValueError('empty image')
            digest = hashlib.sha256(data).hexdigest()
            path = IMAGES / f'{chat.id}_{m.id}.jpg'
            path.write_bytes(data)
        except Exception as e:
            log.error('Канал «%s», пост №%s: не удалось скачать фото. Повторю попытку: %s', name, m.id, error_ru(e))
            return 'retry'
        link = post_link(chat.id, m.id, username=getattr(chat, 'username', None),
                         is_channel=type(chat).__name__ in ('Channel', 'ChannelForbidden'))
        await loop.run_in_executor(ex, partial(app.handle_post, chat.id, name, m.id, m.message or '', str(path),
                                               digest, int(m.date.timestamp()), not startup, None, link,
                                               startup=startup, forwarded=_is_forwarded(m)))
        return 'handled'

    last_id, startup_retry, edits = {}, {}, {}
    boot_done, online, wake = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def on_new(_event):
        # Read new posts in order from the last processed ID; a live event must not skip a gap.
        wake.set()

    async def on_edit(event):
        try:
            chat = await event.get_chat()
            if chat and chat.id in seen_channels:
                edits[chat.id, event.message.id] = (chat, event.message)
                wake.set()
        except Exception as exc:
            log.warning('Не удалось получить правку поста №%s: %s', event.message.id, error_ru(exc))

    client.add_event_handler(on_new, events.NewMessage(chats=chats))
    client.add_event_handler(on_edit, events.MessageEdited(chats=chats))

    async def handle(chat, msg, *, startup=False):
        try:
            return await process(chat, msg, startup=startup)
        except Exception as exc:
            log.error('Канал «%s», пост №%s: не удалось обработать публикацию: %s',
                      getattr(chat, 'title', chat.id), msg.id, error_ru(exc))
            return 'retry'

    async def read_startup(chat, counts):
        name = getattr(chat, 'title', str(chat.id))
        try:
            msgs = [m async for m in client.iter_messages(chat, limit=STARTUP_POSTS)]
        except Exception as exc:
            log.warning('Канал «%s»: не удалось прочитать публикации для старта. Повторю попытку: %s', name, error_ru(exc))
            return
        head = max((m.id for m in msgs), default=0)
        recent_ids = {m.id for m in msgs}
        queued = await loop.run_in_executor(ex, app.store.queued_unresolved_posts, chat.id)
        older = [msg_id for msg_id in queued if msg_id not in recent_ids]
        if older:
            try:
                msgs.extend(m for m in await client.get_messages(chat, ids=older) if m)
            except Exception as exc:
                log.warning('Канал «%s»: не удалось прочитать публикации для повторной проверки: %s', name, error_ru(exc))
        log.info('Канал «%s»: получено публикаций для стартовой проверки: %d.', name, len(msgs))
        counts['read'] += len(msgs)
        for msg in sorted(msgs, key=lambda m: m.id):
            outcome = await handle(chat, msg, startup=True)
            counts[outcome] += 1
            if outcome == 'retry':
                startup_retry[chat.id, msg.id] = (chat, msg)
        last_id[chat.id] = initial_heads[chat.id] = head

    async def poll_channels():
        log.info('Стартовая проверка: до %d последних публикаций из каждого доступного канала (%d) '
                 'и публикации, поставленные на повторную проверку. '
                 'Итоги записываю в статистику без рассылки старых прогнозов.', STARTUP_POSTS, len(chats))
        counts = Counter()
        for chat in chats:
            await online.wait()
            await read_startup(chat, counts)
        log.info('Первый проход: прочитано %d; разобрано %d; без фото %d; отложено из-за ошибок %d; '
                 'каналов без ответа %d. Итог каждого поста указан выше.', counts['read'], counts['handled'],
                 counts['empty'], counts['retry'], len(chats) - len(last_id))
        log.info('Мониторинг запущен. Каналов: %d. Для остановки нажми Ctrl+C.', len(chats))
        boot_done.set()
        # Immediately drain posts that appeared during startup. Subsequent passes run on
        # notification, reconnect, or on the safety poll if a notification was missed.
        while True:
            await online.wait()
            wake.clear()
            more = False
            for key, queued in list(startup_retry.items()):
                chat, msg = queued
                if await handle(chat, msg, startup=True) != 'retry':
                    startup_retry.pop(key, None)
            for chat in chats:
                if not online.is_set():
                    break
                if chat.id not in last_id:
                    await read_startup(chat, Counter())
                    continue
                try:
                    msgs = [m async for m in client.iter_messages(chat, limit=CATCHUP_PAGE,
                                                                 min_id=last_id[chat.id], reverse=True)]
                except Exception as exc:
                    log.warning('Канал «%s»: не удалось прочитать новые публикации. Повторю попытку: %s',
                                getattr(chat, 'title', chat.id), error_ru(exc))
                    continue
                msgs.sort(key=lambda m: m.id)
                for msg in msgs:
                    if msg.id <= last_id[chat.id]:
                        continue
                    if await handle(chat, msg) == 'retry':
                        break  # Do not advance past a failed post.
                    last_id[chat.id] = msg.id
                else:
                    more |= len(msgs) == CATCHUP_PAGE
            for key, queued in list(edits.items()):
                chat, msg = queued
                if not online.is_set():
                    break
                if chat.id not in last_id or msg.id > last_id[chat.id]:
                    continue  # History must see the new post before an edit can be replayed.
                try:
                    latest = await client.get_messages(chat, ids=msg.id)
                except Exception as exc:
                    log.warning('Не удалось прочитать правку поста №%s. Повторю попытку: %s', msg.id, error_ru(exc))
                    continue
                # Edits to the startup window stay quiet, even if they arrive from catch-up.
                retry = latest and await handle(chat, latest, startup=msg.id <= initial_heads.get(chat.id, 0)) == 'retry'
                if not retry and edits.get(key) is queued:
                    edits.pop(key, None)
            if more:
                continue
            try:
                await asyncio.wait_for(wake.wait(), timeout=POLL_SECONDS)
                await asyncio.sleep(1)  # Coalesce a burst of channel notifications.
            except TimeoutError:
                pass

    initial_heads = {}

    async def scheduler():
        await boot_done.wait()
        while True:
            try:
                await loop.run_in_executor(ex, lambda: app.tick(backup_fn=lambda: do_backup(cfg, bot)))
            except Exception as e:
                log.error('Ошибка фоновой проверки результатов или резервных копий: %s', error_ru(e))
            await asyncio.sleep(POLL_SECONDS)

    async def commands():
        offset = None
        while bot:
            try:
                ups = await loop.run_in_executor(None, bot.updates, offset, 30)
            except Exception:
                await asyncio.sleep(15)
                continue
            for u in ups:
                offset = u["update_id"] + 1
                cq = u.get("callback_query")
                if cq:  # tap on the "update" button under a tip
                    try:
                        import notify
                        m = cq.get("message") or {}
                        if str(m.get("chat", {}).get("id")) != bot.chat_id or not str(cq.get("data", "")).startswith("upd:"):
                            continue
                        tid = int(cq["data"][4:])
                        await loop.run_in_executor(None, bot.answer_callback, cq["id"], "\U0001f504 \u041f\u0440\u043e\u0432\u0435\u0440\u044f\u044e \u0441\u0430\u0439\u0442\u044b\u2026")
                        res = await loop.run_in_executor(ex, app.refresh_tip, tid)
                        if res and res.get("text"):
                            mk = None if res["closed"] else notify.tip_markup(tid)
                            await loop.run_in_executor(None, lambda: bot.edit(m["chat"]["id"], m["message_id"], res["text"], mk, bool(m.get("photo"))))
                        elif res:
                            await loop.run_in_executor(ex, app.send, res["toast"])
                    except Exception as e:
                        log.error("Не удалось обновить прогноз по кнопке в Telegram: %s", error_ru(e))
                    continue
                msg = u.get("message") or {}
                if str(msg.get("chat", {}).get("id")) != bot.chat_id:
                    continue  # only you can use the bot
                cmd = (msg.get("text") or "").strip().split("@")[0]
                if cmd == "/stats":
                    text = await loop.run_in_executor(ex, app.all_stats_text)
                elif cmd == "/pending":
                    text = await loop.run_in_executor(ex, pending_text, app)
                else:
                    text = "/stats \u2014 \u0441\u0442\u0430\u0442\u0438\u0441\u0442\u0438\u043a\u0430 \u043a\u0430\u043d\u0430\u043b\u043e\u0432\n/pending \u2014 \u043e\u0436\u0438\u0434\u0430\u044e\u0442 \u0440\u0435\u0437\u0443\u043b\u044c\u0442\u0430\u0442\u0430"
                await loop.run_in_executor(ex, app.send, text)

    transport = logging.getLogger('telethon.network.connection.connection')
    transport_filter = _TelegramTransportMessages(log)
    transport.addFilter(transport_filter)
    tasks = [asyncio.create_task(coro) for coro in
             (_watch_telegram(client, log, online, wake), poll_channels(), scheduler())]
    if bot:  # With no recipient, there is no command loop to supervise.
        tasks.append(asyncio.create_task(commands()))
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()  # Keep the actual reason if a worker failed.
        raise RuntimeError('Одна из фоновых задач мониторинга остановилась.')
    finally:
        for task in tasks:
            task.cancel()
        transport.removeFilter(transport_filter)
        if not _INTERRUPTED:
            await asyncio.gather(*tasks, return_exceptions=True)
            try:
                await client.disconnect()
            finally:
                await asyncio.to_thread(ex.shutdown, wait=True, cancel_futures=True)
                app.store.close()

async def _run_async(awaitable):
    global _INTERRUPT_LOOP, _INTERRUPT_TASK, _INTERRUPT_CLIENT, _INTERRUPT_EXECUTOR
    task = asyncio.current_task()
    _INTERRUPT_LOOP = asyncio.get_running_loop()
    _INTERRUPT_TASK = task
    try:
        return await awaitable
    except asyncio.CancelledError:
        if _INTERRUPTED:
            await _shutdown_for_interrupt()
        raise
    finally:
        if _INTERRUPT_TASK is task:
            _INTERRUPT_LOOP = _INTERRUPT_TASK = None
            _INTERRUPT_CLIENT = _INTERRUPT_EXECUTOR = None

def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "help"
    if cmd == "setup":
        ss.setup_interactive()
    elif cmd == "bot-setup":
        cmd_bot_setup()
    elif cmd == "models":
        import translate
        cfg = load_config(required=False)
        langs = {cfg.get("default_language", "en")} | set((cfg.get("channel_language") or {}).values())
        translate.install_models(sorted(l for l in langs if l != "ru"))
    elif cmd == "list":
        asyncio.run(_run_async(cmd_list()))
    elif cmd == "check":
        asyncio.run(_run_async(cmd_check(load_config())))
    elif cmd == "run":
        _warm_up_browser(load_config())
        while True:  # auto-restart if the connection is lost
            try:
                asyncio.run(_run_async(cmd_run(load_config())))
            except Exception as e:
                print(f"Мониторинг прервался: {error_ru(e)} Повторный запуск через 15 секунд. Для остановки нажми Ctrl+C.")
                time.sleep(15)
    elif cmd == "stats":
        print(offline_app(load_config(required=False)).all_stats_text())
    elif cmd == "check-now":
        asyncio.run(_run_async(cmd_check_now()))
    elif cmd == "reset-unresolved":
        cmd_reset_unresolved()
    elif cmd == "backup":
        print("Резервная копия сохранена:", do_backup(load_config(required=False), make_bot()))
    elif cmd == "backup-key":
        print("Ключ восстановления. Храни его отдельно, например в менеджере паролей:")
        print(backup_key())
    elif cmd == "restore" and len(sys.argv) > 2:
        cmd_restore(sys.argv[2])
    elif cmd == "logout":
        ss.delete("session")
        print("Локальная сессия удалена. Чтобы завершить её в Telegram, открой «Настройки → Устройства».")
    else:
        print(__doc__ + "\n" + HELP)

if __name__ == "__main__":
    signal.signal(signal.SIGINT, _handle_sigint)
    try:
        main()
    except KeyboardInterrupt:
        print("Команда отменена.", file=sys.stderr, flush=True)
        if _INTERRUPTED:
            _shutdown_for_interrupt_sync()
        raise SystemExit(130) from None
    except Exception as exc:
        print(f"Не удалось выполнить команду: {error_ru(exc)}", file=sys.stderr)
        raise SystemExit(1) from None
