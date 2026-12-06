"""Stage 4: messages to you through your own Telegram bot (Bot API: free).
No links to the original post are ever included; links inside the post text are removed."""
import html, json, re, urllib.parse, urllib.request, uuid
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
from translate import SPORT_RU, FIELD_RU, UNK, market_ru

STATUS_RU = {"Upcoming": "\U0001f7e2 \u041f\u0440\u0435\u0434\u0441\u0442\u043e\u0438\u0442", "Live": "\U0001f534 \u0418\u0434\u0451\u0442 (\u043b\u0430\u0439\u0432)",
             "Finished": "\u26ab \u0417\u0430\u0432\u0435\u0440\u0448\u0435\u043d\u043e", "Unknown": "\u2753 \u041d\u0435\u0438\u0437\u0432\u0435\u0441\u0442\u043d\u043e",
             "unresolved": "\u2753 Матч не подтверждён; поиск не повторится"}
OUT_RU = {"win": "\u2705 \u0412\u044b\u0438\u0433\u0440\u044b\u0448", "loss": "\u274c \u041f\u0440\u043e\u0438\u0433\u0440\u044b\u0448",
          "half_win": "\u2705\u00bd \u041f\u043e\u043b\u043e\u0432\u0438\u043d\u0430 \u0432\u044b\u0438\u0433\u0440\u044b\u0448\u0430",
          "half_loss": "\u274c\u00bd \u041f\u043e\u043b\u043e\u0432\u0438\u043d\u0430 \u043f\u0440\u043e\u0438\u0433\u0440\u044b\u0448\u0430",
          "void": "\u21a9\ufe0f Void (\u0432\u043e\u0437\u0432\u0440\u0430\u0442)", "push": "\u21a9\ufe0f Push (\u0432\u043e\u0437\u0432\u0440\u0430\u0442)",
          "unknown": "\u2753 Unknown (\u043d\u0435 \u043f\u043e\u0434\u0442\u0432\u0435\u0440\u0436\u0434\u0435\u043d\u043e)"}
LINK = re.compile(r"(?:https?://|www\.|t\.me/|telegram\.me/)\S+|@\w{5,}", re.I)

def clean(s, limit=700):
    s = LINK.sub("[\u0441\u0441\u044b\u043b\u043a\u0430 \u0443\u0434\u0430\u043b\u0435\u043d\u0430]", s or "").strip()
    return html.escape(s[:limit] + ("\u2026" if len(s) > limit else ""))

def when(ts, tz):
    return datetime.fromtimestamp(ts, ZoneInfo(tz)).strftime("%d.%m.%Y %H:%M") if ts else UNK

def _leg_line(l):
    o = f" @ {l['odds']:g}" if l.get("odds") else ""
    return f"\u2022 {html.escape(l.get('event') or UNK)} \u2014 {html.escape(market_ru(l.get('market'), l.get('home'), l.get('away')))}{o}"

SEP = "\u2500" * 14

def _link(t):
    return f'\U0001f517 <a href="{html.escape(t["link"], quote=True)}">\u041e\u0442\u043a\u0440\u044b\u0442\u044c \u0441\u043e\u043e\u0431\u0449\u0435\u043d\u0438\u0435 \u0432 \u043a\u0430\u043d\u0430\u043b\u0435</a>' if t.get("link") else None


def post_link(channel_id, msg_id, *, username=None, is_channel=False):
    if username:
        return f"https://t.me/{username}/{msg_id}"
    raw_id = str(channel_id)
    if re.fullmatch(r"-100[0-9]+", raw_id):
        channel_id = int(raw_id[4:])
    elif is_channel and re.fullmatch(r"[0-9]+", raw_id):
        channel_id = int(raw_id)
    else:
        return None
    return f"https://t.me/c/{channel_id}/{msg_id}" if channel_id else None


def format_ocr_failure(channel, msg_id, link=None):
    text = f"⚠️ Не удалось распознать прогноз в канале {html.escape(channel)}. Пост №{msg_id}."
    if link:
        escaped = html.escape(link, quote=True)
        text += f' Ссылка: <a href="{escaped}">{escaped}</a>'
    return text


def format_sofascore_failure(channel, msg_id, link=None):
    text = f"⚠️ Не удалось найти матч на SofaScore в канале {html.escape(channel)}. Пост №{msg_id}."
    if link:
        escaped = html.escape(link, quote=True)
        text += f' Ссылка: <a href="{escaped}">{escaped}</a>'
    return text


def format_settlement_failure(t, msg_id, reason, link=None):
    legs = (t.get("legs") or [t]) if t.get("is_acca") else [t]
    bets = []
    for leg in legs[:4]:
        try:
            market = market_ru(leg.get("market"), leg.get("home"), leg.get("away"))
        except (AttributeError, TypeError, ValueError):
            market = UNK
        if market.startswith(UNK) and leg.get("selection_text"):
            market = leg["selection_text"]
        teams = leg.get("event") or f"{leg.get('home') or UNK} — {leg.get('away') or UNK}"
        bets.append(f"{clean(market, 250)} для {clean(teams, 250)}")
    subject = "; ".join(bets)
    if len(legs) > 4:
        subject += f" (ещё {len(legs) - 4})"
    destination = html.escape(link, quote=True) if link else None
    link_text = f'<a href="{destination}">{destination}</a>' if destination else "недоступна"
    return (f"⚠️ Не удалось рассчитать ставку {subject}. Причина: {clean(reason, 500)}. "
            f"Пост №{msg_id}. Ссылка: {link_text}")


def _match_score(result):
    h, a = result.get("home_score"), result.get("away_score")
    return f"{h}:{a}" if h is not None and a is not None else None


def format_match_found(t, result, tz, *, outcome=None, stats_updated=False):
    if outcome == "unknown":
        return ""
    home, away = result.get("home") or t.get("home"), result.get("away") or t.get("away")
    if not home or not away:
        return ""
    event = f"{html.escape(home)} vs {html.escape(away)}"
    score = _match_score(result)
    if outcome is not None and score is not None:
        tip = {"half_win": "Half win", "half_loss": "Half loss"}.get(outcome, outcome.capitalize())
        stats = " Channel stats updated." if stats_updated else ""
        return f"Match finished: {event} — {score}. Tip: {tip}.{stats}"
    if result.get("status") == "Live":
        return f"Match found (LIVE): {event} — Current score {score or 'unavailable'}. Status: In progress."
    if result.get("status") == "Upcoming":
        _, start = _fixture_metadata(t, result)
        kickoff = when(start, tz) if start else "time unknown"
        return f"Match found (Upcoming): {event} at {kickoff}. Waiting for result."
    return ""


def _fixture_metadata(t, status):
    fixtures = t.get("sofa_fixtures") or []
    saved = (fixtures[0] or {}) if len(fixtures) == 1 else {}
    sport = (status.get("sport") if status.get("fixture_verified") else None) or saved.get("sport") or t.get("sport")
    start = status.get("start") or saved.get("start") or (None if t.get("time_assumed") else t.get("event_time"))
    return SPORT_RU.get(sport), start


def format_pending(t, channel, status, next_check_at, tz):
    if t.get("home") and t.get("away"):
        event = f"{clean(t['home'], 120)} — {clean(t['away'], 120)}"
    else:
        event = clean(t.get("event") or UNK, 240)
    _, start = _fixture_metadata(t, status)
    state = status["status"]
    kickoff = when(start, tz) if start and state == "Upcoming" else STATUS_RU.get(state, STATUS_RU["Unknown"])
    return (f"⏳ Прогноз добавлен в ожидание: {event}. Канал: {clean(channel, 120)}. "
            f"Начало: {kickoff}. Проверка запланирована на {when(next_check_at, tz)}.")


def format_tip(t, channel, status, tz, translation=None, src_note="", edited=False, stats_text=""):
    e = html.escape
    sport, start = _fixture_metadata(t, status)
    head = "\u270f\ufe0f <b>\u041f\u0440\u043e\u0433\u043d\u043e\u0437 \u0438\u0437\u043c\u0435\u043d\u0451\u043d</b>" if edited else "\U0001f3af <b>\u041d\u043e\u0432\u044b\u0439 \u043f\u0440\u043e\u0433\u043d\u043e\u0437</b>"
    out = [f"{head}  \u00b7  {e(channel)}", SEP,
           f"\U0001f3c5 {sport or UNK}"]
    if t.get("is_acca"):
        out.append(f"\U0001f9fe <b>\u042d\u043a\u0441\u043f\u0440\u0435\u0441\u0441, {len(t['legs'])} \u0441\u043e\u0431\u044b\u0442\u0438\u044f:</b>")
        out += [_leg_line(l) for l in t["legs"]]
    else:
        out.append(f"\u2694\ufe0f <b>{e(t.get('event') or UNK)}</b>")
    if start:
        out.append(f"\U0001f552 \u041d\u0430\u0447\u0430\u043b\u043e: {when(start, tz)}")
    out.append(SEP)
    if not t.get("is_acca"):
        out.append(f"\U0001f4cc \u0421\u0442\u0430\u0432\u043a\u0430: <b>{e(market_ru(t.get('market'), t.get('home'), t.get('away')))}</b>")
    odds = f"{t['odds']:g}" + (" (\u0440\u0430\u0441\u0441\u0447\u0438\u0442\u0430\u043d \u0438\u0437 \u043d\u043e\u0433)" if t.get("odds_computed") else "") if t.get("odds") else "\u043d\u0435 \u0440\u0430\u0441\u043f\u043e\u0437\u043d\u0430\u043d"
    out.append(f"\U0001f4b0 \u041a\u043e\u044d\u0444\u0444\u0438\u0446\u0438\u0435\u043d\u0442: <b>{odds}</b>")
    if t.get("stake"):
        out.append(f"\U0001f4b5 \u0420\u0430\u0437\u043c\u0435\u0440 \u0441\u0442\u0430\u0432\u043a\u0438: <b>{e(str(t['stake']))}</b>")
    if t.get("conditions"):
        out.append(f"\u26a0\ufe0f \u0423\u0441\u043b\u043e\u0432\u0438\u044f: {clean(t['conditions'], 200)}")
    st = STATUS_RU.get(status["status"], status["status"])
    score = ""
    if status["status"] in ("Live", "Finished") and status.get("home_score") is not None and status.get("away_score") is not None:
        a, b = (status["away_score"], status["home_score"]) if status.get("swapped") else (status["home_score"], status["away_score"])
        score = f" \u00b7 \u0441\u0447\u0451\u0442 {a}:{b}"
    chk = datetime.fromtimestamp(status["checked_at"], ZoneInfo(tz)).strftime("%H:%M") if status.get("checked_at") else ""
    out.append(f"\U0001f4e1 \u0421\u0442\u0430\u0442\u0443\u0441: {st}{score}" + (f"  \u00b7  \U0001f504 {chk}" if chk else ""))
    if status["status"] in ("Unknown", "unresolved") and status.get("detail"):
        out.append(f"\u2139\ufe0f {e(str(status['detail'])[:160])}")
    known = {"sport": sport, "event": t.get("event"), "event_time": start, "odds": t.get("odds")}
    miss = [FIELD_RU[field] for field, value in known.items() if not value]
    if miss:
        out.append("\u2754 \u041d\u0435 \u0440\u0430\u0441\u043f\u043e\u0437\u043d\u0430\u043d\u043e: " + ", ".join(miss))
    lk = _link(t)
    if lk:
        out.append(lk)
    if stats_text:
        out += [SEP, stats_text]
    message = "\n".join(out)
    found = format_match_found(t, status, tz)
    return (f"{found}\n\n{message}" if found else message)[:4000]

def format_result(t, channel, outcome, note, result, tz, stats_text):
    e = html.escape
    sport, start = _fixture_metadata(t, result)
    has = result.get("home_score") is not None and result.get("away_score") is not None
    score = f"{e(str(result.get('home')))} <b>{result.get('home_score')}:{result.get('away_score')}</b> {e(str(result.get('away')))}" if has else UNK
    bet = market_ru(t.get("market"), t.get("home"), t.get("away")) if not t.get("is_acca") else "\u044d\u043a\u0441\u043f\u0440\u0435\u0441\u0441"
    out = [f"\U0001f3c1 <b>\u0418\u0442\u043e\u0433 \u043f\u0440\u043e\u0433\u043d\u043e\u0437\u0430</b>  \u00b7  {e(channel)}", SEP]
    if sport:
        out.append(f"\U0001f3c5 {sport}")
    if start:
        out.append(f"\U0001f552 \u041d\u0430\u0447\u0430\u043b\u043e: {when(start, tz)}")
    out += [
           f"\u2694\ufe0f <b>{e(t.get('event') or UNK)}</b>",
           f"\U0001f4cc \u0421\u0442\u0430\u0432\u043a\u0430: {e(bet)}" + (f" @ {t['odds']:g}" if t.get("odds") and not t.get("is_acca") else ""),
           f"\U0001f4cb \u0421\u0447\u0451\u0442: {score}", SEP,
           f"<b>{OUT_RU.get(outcome, outcome)}</b>" + (f"  ({e(note)})" if note else "")]
    if result.get("source"):
        out.append(f"\u0418\u0441\u0442\u043e\u0447\u043d\u0438\u043a: {e(str(result['source']))}")
    lk = _link(t)
    if lk:
        out.append(lk)
    out += [SEP, stats_text]
    message = "\n".join(out)
    found = format_match_found(t, result, tz, outcome=outcome, stats_updated=bool(stats_text))
    return (f"{found}\n\n{message}" if found else message)[:4000]

def tip_markup(tid):
    return {"inline_keyboard": [[{"text": "\U0001f504 \u041e\u0431\u043d\u043e\u0432\u0438\u0442\u044c \u043f\u0440\u043e\u0433\u043d\u043e\u0437", "callback_data": f"upd:{tid}"}]]}

class Bot:
    def __init__(self, token, chat_id):
        self.base = f"https://api.telegram.org/bot{token}/"
        self.chat_id = str(chat_id) if chat_id else None

    def _call(self, method, params=None, timeout=40):
        data = urllib.parse.urlencode(params or {}).encode()
        with urllib.request.urlopen(self.base + method, data=data, timeout=timeout) as r:
            return json.load(r)

    def send(self, text, markup=None):
        p = {"chat_id": self.chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": "true"}
        if markup:
            p["reply_markup"] = json.dumps(markup)
        return self._call("sendMessage", p)

    def answer_callback(self, cid, text=""):
        return self._call("answerCallbackQuery", {"callback_query_id": cid, "text": text[:190]})

    def edit(self, chat_id, message_id, text, markup=None, caption=False):
        p = {"chat_id": chat_id, "message_id": message_id, "parse_mode": "HTML",
             "caption" if caption else "text": text[:1024] if caption else text[:4000],
             "reply_markup": json.dumps(markup if markup else {"inline_keyboard": []})}
        return self._call("editMessageCaption" if caption else "editMessageText", p)

    def send_photo(self, path, caption="", markup=None):
        b = uuid.uuid4().hex
        with open(path, "rb") as f:
            blob = f.read()
        fields = {"chat_id": self.chat_id, "caption": caption[:1024], "parse_mode": "HTML"}
        if markup:
            fields["reply_markup"] = json.dumps(markup)
        parts = [f"--{b}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode() for k, v in fields.items()]
        parts += [f"--{b}\r\nContent-Disposition: form-data; name=\"photo\"; filename=\"{Path(path).name}\"\r\nContent-Type: image/jpeg\r\n\r\n".encode(),
                  blob, f"\r\n--{b}--\r\n".encode()]
        req = urllib.request.Request(self.base + "sendPhoto", data=b"".join(parts),
                                     headers={"Content-Type": f"multipart/form-data; boundary={b}"})
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.load(r)

    def send_document(self, path, caption=""):
        b = uuid.uuid4().hex
        with open(path, "rb") as f:
            blob = f.read()
        parts = [f"--{b}\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n{self.chat_id}\r\n".encode(),
                 f"--{b}\r\nContent-Disposition: form-data; name=\"caption\"\r\n\r\n{caption}\r\n".encode(),
                 f"--{b}\r\nContent-Disposition: form-data; name=\"document\"; filename=\"{path.name}\"\r\nContent-Type: application/octet-stream\r\n\r\n".encode(),
                 blob, f"\r\n--{b}--\r\n".encode()]
        req = urllib.request.Request(self.base + "sendDocument", data=b"".join(parts),
                                     headers={"Content-Type": f"multipart/form-data; boundary={b}"})
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.load(r)

    def updates(self, offset=None, timeout=30):
        p = {"timeout": timeout}
        if offset:
            p["offset"] = offset
        return self._call("getUpdates", p, timeout=timeout + 10).get("result", [])
