"""Core pipeline: post -> tips -> status -> message -> result checks -> statistics.
Independent of Telegram so it can be tested offline."""
import json, math, re, time
from pathlib import Path
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import notify, ocr, settle, sports, stats, tipparse
from logutil import error_ru, ocr_note_ru, STATUS_RU
from storage import Store
from tipstore import TipStore

H = 3600
FIRST_CHECK = 5 * H
# first result check 5 h after the tip arrives, then retries at +1.5 h, +3 h, +7 h, +19 h; after that: Unknown
RETRY_OFFSETS = [0, int(1.5 * H), 3 * H, 7 * H, 19 * H]
DURATION = {"football": int(2.5 * H), "hockey": 3 * H, "basketball": 3 * H, "american_football": 4 * H, "baseball": 4 * H}
RULES = ("\u041f\u0440\u043e\u0445\u043e\u0434\u0438\u043c\u043e\u0441\u0442\u044c = \u0432\u044b\u0438\u0433\u0440\u044b\u0448\u0438 / (\u0432\u044b\u0438\u0433\u0440\u044b\u0448\u0438 + \u043f\u0440\u043e\u0438\u0433\u0440\u044b\u0448\u0438). "
         "Void, Push, Unknown \u0438 \u043e\u0436\u0438\u0434\u0430\u044e\u0449\u0438\u0435 \u043d\u0435 \u0443\u0447\u0438\u0442\u044b\u0432\u0430\u044e\u0442\u0441\u044f. "
         "\u00bd-\u0432\u044b\u0438\u0433\u0440\u044b\u0448 = 0.5 \u0432\u044b\u0438\u0433\u0440\u044b\u0448\u0430, \u00bd-\u043f\u0440\u043e\u0438\u0433\u0440\u044b\u0448 = 0.5 \u043f\u0440\u043e\u0438\u0433\u0440\u044b\u0448\u0430. "
         "\u042d\u043a\u0441\u043f\u0440\u0435\u0441\u0441 = \u043e\u0434\u0438\u043d \u043f\u0440\u043e\u0433\u043d\u043e\u0437.")

_VS = re.compile(r"[ \t]+(?:vs\.?|v\.?|против)[ \t]+|[ \t]*[–—−][ \t]*|[ \t]+[-/][ \t]+", re.I)
_CONNECTOR = re.compile(r"^(?:vs\.?|v\.?|против|[-–—−/])$", re.I)
_OCR_META = re.compile(r"^\s*(?:SCORE_TEAMS|TEAMS|HDR|MARK|ODDS|BLUE|BUTTON|SET_WINNER_BUTTON)\s*:", re.I)
_SCORE_TEAMS = re.compile(r"^SCORE_TEAMS:[ \t]*([^|\n]+)\|([^|\n]+)$", re.M)
_NAME_REJECT = re.compile(r"(?:https?://|t\.me/|[|:?@]|\b(?:subscribe|telegram|promo|stake|odds|coefficient)\b|"
                          r"(?:подпис|промокод|коэффициент|прогноз|ставка|букмекер))", re.I)


def _team_name(value):
    value = (value or '').strip()
    return tipparse.valid_team(value) and not _NAME_REJECT.search(value)


def _has_pair(leg):
    h, a = leg.get('home'), leg.get('away')
    return _team_name(h) and _team_name(a) and h.strip().casefold() != a.strip().casefold()


def _fixture_evidence(image_text):
    seen = {}
    lines = [ln.strip() for ln in image_text.splitlines() if ln.strip()]
    for i, raw in enumerate(lines):
        code = _OCR_META.match(raw)
        if code and raw.upper().startswith('TEAMS:'):
            names = [tipparse.clean_team_name(part) for part in raw.partition(':')[2].split('|')]
        else:
            if code and not raw.upper().startswith('HDR:'):
                continue
            line = _OCR_META.sub('', raw).strip() if code else raw
            if _CONNECTOR.fullmatch(line) and 0 < i < len(lines) - 1:
                line = f'{lines[i - 1]} vs {lines[i + 1]}'
            if len(_VS.findall(line)) != 1 or '[?]' in line:
                continue
            match = _VS.search(line)
            names = tipparse._teams(line[:match.start()] + ' vs ' + line[match.end():]) or ()
        if len(names) == 2 and _has_pair(dict(home=names[0], away=names[1])):
            h, a = (n.strip() for n in names)
            seen.setdefault((h.casefold(), a.casefold()), (h, a))
    return list(seen.values())


def _complete_photo_pick(leg):
    market = leg.get('market') or {}
    return (_has_pair(leg) and bool(market.get('type') and market.get('side'))
            and leg.get('odds') is not None
            and (market['type'] not in ('total', 'handicap', 'handicap_eu') or market.get('line') is not None))


def _parse_photo(image_text, posted, tz, *, caption=None):
    if source := tipparse.focused_photo_source(image_text):
        caption = caption if source in ('ESPORTS_RESULT_TABLE', 'HANDICAP_TABLE') else None
        return [pick for pick in tipparse.parse(image_text, posted, tz, caption=caption) if _complete_photo_pick(pick)]
    slip = tipparse._slip_result(image_text)
    if slip and not slip.get('odds'):
        return []  # The slip names the bet; odds from the market grid must not stand in for its own.
    express = bool(tipparse.ACCA.search(image_text))
    headers = {names for names in (tuple(map(tipparse.clean_team_name, row))
                                   for row in _SCORE_TEAMS.findall(image_text))
               if _has_pair(dict(home=names[0], away=names[1]))}
    explicit_pairs = _fixture_evidence(image_text) if not express else []
    special_image_market = re.search(
        r"(?i)\b(?:next\s+goal|alternative\s+handicap)\b|\b[1-9]\d*(?:st|nd|rd|th)\s+map\s+result\b", image_text
    )
    if len(explicit_pairs) == 1 and (headers or special_image_market):
        headers = {explicit_pairs[0]}
    elif len(explicit_pairs) > 1 and headers:
        return []
    if headers and not express:
        if len(headers) != 1 or tipparse.RECAP.search(image_text):
            return []
        teams, = headers
        # A scoreboard identifies the fixture; only a slip or a marked odds cell identifies its bet.
        zone = ZoneInfo(tz)
        pick = (tipparse._map_result_pick(image_text, posted, teams, tz)
                or tipparse._next_goal_pick(image_text, posted, teams, tz)
                or tipparse._selected_button_pick(image_text, posted, teams)
                or tipparse._alternative_handicap_pick(image_text, posted, teams)
                or tipparse._slip_total(image_text, posted, zone, None)
                or tipparse._slip_result(image_text)
                or tipparse._slip_result_market(image_text, posted, zone, None))
        if not (pick and (pick['home'], pick['away']) == teams and pick.get('odds')):
            pick = tipparse._grid_pick(image_text, posted, teams=teams)
        if not pick or not _complete_photo_pick(pick):
            return []
        pick.update(is_acca=False, legs=[], sport=tipparse._sport(image_text))
        pick['missing'] = [key for key in ('sport', 'event_time', 'odds', 'stake') if not pick.get(key)]
        return [pick]

    picks = tipparse.parse(image_text, posted, tz)
    if (picks and all(_complete_photo_pick(leg) for tip in picks for leg in (tip.get('legs') or [tip]))
            and (not express or len(picks) == 1 and picks[0].get('is_acca'))):
        return picks
    if not express and not tipparse.RECAP.search(image_text):
        pairs = _fixture_evidence(image_text)
        if len(pairs) == 1:
            h, a = pairs[0]
            # Do not invent another leg or an opponent when the OCR is incomplete.
            if len(picks) == 1 and not picks[0].get('home') and not picks[0].get('away'):
                recovered = dict(picks[0], home=h, away=a, event=f'{h} — {a}')
                if _complete_photo_pick(recovered):
                    recovered['missing'] = [key for key in recovered['missing'] if key != 'event']
                    return [recovered]
    return []


class App:
    def __init__(self, cfg, log, bot, db_path, lookup=None, ocr_fn=None):
        self.cfg, self.log, self.bot = cfg, log, bot
        self.store = Store(db_path)
        self.tips = TipStore(self.store.db)
        self.tz = cfg.get("timezone", "Europe/Minsk")
        self.window = int(cfg.get("repost_window_hours", 48)) * H
        self.aliases = {k.lower(): v for k, v in (cfg.get("aliases") or {}).items()}
        self.custom_lookup = lookup is not None
        self.lookup = lookup or sports.lookup
        self.ocr = ocr_fn or (lambda p: ocr.ocr_image(p, cfg.get("ocr_languages", "eng+rus")))
        self.channel_names = []

    # ---------- messages to you ----------
    def send(self, text, markup=None):
        if not self.bot:
            return False
        try:
            result = self.bot.send(text, markup)
            if isinstance(result, dict) and result.get('ok') is False:
                self.log.error("Telegram не принял сообщение.")
                return False
            return True
        except Exception as e:
            self.log.error("Не удалось отправить сообщение в Telegram: %s", error_ru(e))
            return False

    def send_photo(self, path, text, markup=None):
        if not self.bot:
            return False
        try:
            if len(text) <= 1000:
                self.bot.send_photo(path, text, markup)
                return True
            else:
                self.bot.send_photo(path, "")
                return self.send(text, markup)
        except Exception as e:
            self.log.error("Не удалось отправить фото в Telegram: %s Пробую отправить только текст.", error_ru(e))
            return self.send(text, markup)

    def _send_match_notice(self, st, text, markup=None, image_path=None, *, result_pick=None):
        key = f"result_notice:{result_pick}" if result_pick else None
        if not key and st.get('fixture_verified') and st['status'] in ('Live', 'Upcoming', 'Finished'):
            ids = sorted({str(r['event_id']) for r in st['legs'] if r.get('event_id')})
            if ids:
                key = f"match_notice:{','.join(ids)}:{st['status']}"
        if key and self.store.get_setting(key):
            return
        sent = (self.send_photo(image_path, text, markup) if image_path and Path(image_path).exists()
                else self.send(text, markup))
        if key and sent:
            self.store.set_setting(key, 'sent')

    def _notify_ocr_failure(self, chat_id, name, msg_id, link):
        key = f"ocr_failure:{chat_id}:{msg_id}"
        if not self.store.get_setting(key):
            message = notify.format_ocr_failure(name, msg_id, link or notify.post_link(chat_id, msg_id))
            if not self.send(message):
                self.store.set_stage(chat_id, msg_id, 'retry')
                return
            self.store.set_setting(key, 'sent')
        self.store.set_stage(chat_id, msg_id, 'ocr_alerted')

    def _notify_sofascore_failure(self, chat_id, name, msg_id, link):
        key = f"sofascore_failure:{chat_id}:{msg_id}"
        if self.store.get_setting(key):
            return True
        message = notify.format_sofascore_failure(name, msg_id, link or notify.post_link(chat_id, msg_id))
        if not self.send(message):
            self.store.set_stage(chat_id, msg_id, 'retry')
            return False
        self.store.set_setting(key, 'sent')
        return True

    def _notice_first_pending(self, tid, old, tip, channel, status, *, notify_ok):
        key = f"pending_seen:{tid}"
        if (old and old['outcome'] == 'pending') or self.store.get_setting(key):
            return
        row = self.tips.get(tid)
        if row['outcome'] == 'pending' and row['next_check_at'] is not None:
            self.store.set_setting(key, 'yes')
            if notify_ok:
                self.send(notify.format_pending(tip, channel, status, row['next_check_at'], self.tz))

    def stats_text(self, name):
        s = stats.channel_stats(self.tips.outcomes(), [name])
        return stats.format_channel(name, s[name], show_name=False)

    def all_stats_text(self):
        return stats.format_all(stats.channel_stats(self.tips.outcomes(), self.channel_names)) + "\n\n" + RULES

    # ---------- status ----------
    def _legs(self, t):
        return t["legs"] if t.get("is_acca") else [t]

    def check_status(self, t, now):
        stored = t.get('sofa_fixtures') or []
        rs = []
        for i, leg in enumerate(self._legs(t)):
            fixture = stored[i] if i < len(stored) else None
            sport = (fixture or {}).get('sport') or leg.get('sport_hint') or leg.get('sport') or t.get('sport')
            args = (sport, leg.get('home'), leg.get('away'), (fixture or {}).get('start') or leg.get('event_time'), now, self.aliases)
            if not _has_pair(leg):
                rs.append({'status': 'Unknown', 'checked_at': now, 'source': None,
                           'detail': 'Поиск на SofaScore не запущен: не распознал обе команды или обоих участников.'})
            elif self.custom_lookup:
                rs.append(self.lookup(*args))
            else:
                time_assumed = not (fixture or {}).get('start') and (
                    bool(leg.get('time_assumed')) or not leg.get('event_time'))
                # The Telegram post date anchors the fixture search; OCR dates are too unreliable to filter on.
                market = leg.get('market') or {}
                extra = {}
                if map_number := tipparse.esports_map_number(market):
                    key = 'map_number' if market['type'] == 'map_result' else 'map_score_number'
                    extra[key] = map_number
                rs.append(sports.lookup_sofascore(*args, time_assumed=time_assumed, event_id=(fixture or {}).get('id'),
                                                  post_ts=t.get('post_time'), **extra))
        if len(rs) == 1:
            return dict(rs[0], legs=rs)
        statuses = [r['status'] for r in rs]
        if 'unresolved' in statuses:
            summary = 'unresolved'
        else:
            summary = ('Finished' if all(x == 'Finished' for x in statuses) else 'Live' if 'Live' in statuses
                       else 'Upcoming' if 'Upcoming' in statuses else 'Unknown')
        src = ', '.join(sorted({r['source'] for r in rs if r.get('source')})) or None
        return {'status': summary, 'checked_at': now, 'source': src, 'legs': rs,
                'fixture_verified': all(r.get('fixture_verified') for r in rs),
                'detail': '; '.join(r.get('detail') or '' for r in rs)}

    def _remember_fixtures(self, t, st):
        prior = t.get('sofa_fixtures') or []
        fixtures = [({'id': str(r['event_id']), 'start': r.get('start'), 'sport': r.get('sport')}
                     if r.get('fixture_verified') and r.get('event_id') else prior[i] if i < len(prior) else None)
                    for i, r in enumerate(st['legs'])]
        if any(fixtures):
            t['sofa_fixtures'] = fixtures

    def _pick_key(self, t, st):
        # Odds and formatting are not identity. The fixture, market, line and correct side are.
        parts = []
        for leg, r in zip(self._legs(t), st['legs']):
            market = leg.get('market') or {}
            if not market.get('type') or not r.get('fixture_verified') or not r.get('event_id'):
                return None
            side = market.get('side')
            if r.get('swapped'):
                side = {'home': 'away', 'away': 'home', '1X': 'X2', 'X2': '1X'}.get(side, side)
            line = market.get('line')
            if isinstance(line, (int, float)) and math.isfinite(line):
                line = float(line) or 0.0
            period = market.get('period')
            identity = [str(r['event_id']), market['type'], side, line, period]
            if market['type'] == 'handicap' and period == 'in-play':
                score = settle.in_play_score(market)
                if score is None:
                    return None
                margin = score[0] - score[1]
                if margin:
                    identity.append(-margin if r.get('swapped') else margin)
            parts.append(json.dumps(identity, ensure_ascii=False, separators=(',', ':')))
        return json.dumps(sorted(parts), separators=(',', ':')) if parts else None

    def _collect_status(self, tid, t, st, now, *, post, name):
        self.tips.update(tid, data=json.dumps(t, ensure_ascii=False, sort_keys=True),
                         event_status=st['status'], status_checked_at=now)
        for i, r in enumerate(st['legs']):
            if r['status'] in ('Unknown', 'unresolved') or (r['status'] == 'Finished' and not r.get('void') and
                                                (r.get('home_score') is None or r.get('away_score') is None)):
                detail = r.get('detail') or ''
                if not re.search('[А-Яа-яЁё]', detail):
                    detail = ('Не удалось подтвердить матч или его статус. Проверь названия команд и дату.'
                              if r['status'] == 'Unknown' else 'Итоговый счёт пока недоступен.')
                leg = self._legs(t)[i]
                if r['status'] == 'unresolved':
                    detail = f'unresolved: {detail} Поиск не повторится.'
                self.log.warning('Канал «%s», пост №%s, прогноз №%s, событие «%s»: %s',
                                 name, post, tid, leg.get('event') or 'не распознано', detail)

    def _event_identity(self, t):
        return [(tuple(sorted(sports.norm(leg.get(side), self.aliases) for side in ('home', 'away'))),
                 leg.get('sport_hint') or leg.get('sport') or t.get('sport'), leg.get('event_time'))
                for leg in self._legs(t)]

    def _unresolved_status(self, row):
        detail = next((c['detail'] for c in reversed(self.tips.checks(row['id'])) if c['status'] == 'unresolved'), '')
        return {'status': 'unresolved', 'source': None, 'checked_at': row['status_checked_at'], 'detail': detail}

    def _finish_unresolved(self, tid, row, st, now, *, alert=True):
        outcome = self._finish(tid, row, 'unknown', st['detail'], st, now, {}, notify_ok=False)
        self.tips.update(tid, next_check_at=None)
        if alert and not self.custom_lookup:
            self._notify_sofascore_failure(row['channel_id'], row['channel_name'], row['msg_id'], row['data'].get('link'))
        return outcome

    def _try_outcome(self, t, st):
        try:
            return self._outcome(t, st)
        except Exception as exc:
            self.log.error("Ошибка расчёта ставки: %s", error_ru(exc))
            return 'unknown', 'Ошибка автоматического расчёта; нужна ручная проверка'

    def _outcome(self, t, st):
        outcomes = []
        for leg, r in zip(self._legs(t), st['legs']):
            sport = r.get('sport') or leg.get('sport_hint') or leg.get('sport') or t.get('sport')
            market = leg.get('market') or {}
            typ, side, line = market.get('type'), market.get('side'), market.get('line')
            period = market.get('period')
            sides = {'1x2': {'home', 'away', 'draw'}, 'dc': {'1X', 'X2', '12'}, 'dnb': {'home', 'away'},
                     'total': {'over', 'under'}, 'handicap': {'home', 'away'}, 'handicap_eu': {'home', 'away'},
                     'btts': {'yes', 'no'}, 'next_goal': {'home', 'away', 'none'},
                     'map_total': {'over', 'under'}, 'map_handicap': {'home', 'away'},
                     'round_handicap': {'home', 'away'}, 'map_result': {'home', 'away'}}
            if r.get('void'):
                outcome, note = 'void', 'Матч отменён или прерван.'
            elif not typ or side not in sides.get(typ, set()):
                outcome, note = 'unknown', 'Вид ставки не распознан или не поддерживается автоматическим расчётом.'
            elif typ in ('total', 'handicap', 'map_total', 'map_handicap', 'round_handicap') and (
                    not isinstance(line, (int, float)) or not math.isfinite(line)
                    or abs(line * 4 - round(line * 4)) > 1e-6):
                outcome, note = 'unknown', 'Не удалось распознать линию тотала или форы.'
            elif sport not in settle.AUTO_SPORTS:
                outcome, note = 'unknown', 'Для этого вида спорта автоматический расчёт этой ставки не поддерживается.'
            elif (not period and sport in settle.REGULAR_TIME and r.get('extra_time')
                  and not (sport == 'football' and typ in ('1x2', 'total', 'handicap', 'next_goal'))):
                outcome, note = 'unknown', 'В счёт входит дополнительное время или серия бросков; счёт основного времени не подтверждён.'
            else:
                outcome, note = settle.settle_leg(leg, sport, r)
                if outcome == 'unknown' and not re.search('[А-Яа-яЁё]', note):
                    note = ('Вид ставки не распознан или не поддерживается автоматическим расчётом.'
                            if period else 'Надёжно рассчитать этот вид ставки не удалось.')
                elif outcome == 'push':
                    note = 'Возврат ставки.'
                elif outcome == 'pending':
                    score = ('итог карты' if tipparse.esports_map_number(market) else
                             'итог сета' if period and sport == 'volleyball' else
                             'счёт четверти' if period and sport == 'basketball' and typ == 'handicap' else
                             'счёт основного времени' if sport == 'football' and (
                                 typ == 'next_goal' or not period and typ in ('1x2', 'total', 'handicap')) else
                             'счёт по таймам' if period and sport == 'football' else
                             'итоговый счёт')
                    note = f'Матч завершён, но {score} пока недоступен. Бот повторит проверку.'
            outcomes.append((outcome, note))
        if not t.get('is_acca'):
            return outcomes[0]
        if any(o == 'pending' for o, _ in outcomes):
            return 'pending', 'По одному или нескольким событиям экспресса ещё нет итогового счёта.'
        out, note = settle.settle_acca([o for o, _ in outcomes], [l.get('odds') for l in self._legs(t)])
        if out == 'unknown':
            note = next((f'Событие {i + 1}: {n}' for i, (o, n) in enumerate(outcomes) if o == 'unknown'),
                        'Для расчёта экспресса не хватает коэффициента одного из событий.')
        elif out == 'loss':
            note = 'Одно из событий экспресса проиграло.'
        elif out == 'push':
            note = 'Возврат ставки по экспрессу.'
        else:
            note = ''
        return out, note

    def _skip_duplicate(self, chat_id, post, idx, name, key, existing=None):
        dup = self.tips.duplicate(chat_id, post, idx, key)
        if not dup:
            return False
        if existing and existing['outcome'] in ('pending', 'unknown'):
            self.tips.update(existing['id'], active=0)
        self.log.info('Канал «%s», пост №%s: этот прогноз уже записан по посту №%s. В статистике он один раз.',
                      name, post, dup['msg_id'])
        return True

    def handle_post(self, chat_id, name, msg_id, text, image_path, image_digest, posted_ts,
                    notify_ok=True, now=None, link=None, *, startup=False, forwarded=False):
        if not image_path:
            self.log.info('Post skipped: no photo (канал «%s», пост №%s).', name, msg_id, extra={'standalone': True})
            return 'no_photo', []
        now = int(now or time.time())
        res = self.store.record(chat_id, name, msg_id, text, image_digest, image_path, posted_ts,
                                now=now, repost_window=self.window)
        row = self.store.db.execute('SELECT stage FROM messages WHERE channel_id=? AND msg_id=?', (chat_id, msg_id)).fetchone()
        stage = row[0]
        if res == 'repost' or (res == 'unchanged' and stage == 'repost'):
            self.log.info('Канал «%s», пост №%s: такой текст или снимок уже был. Дубликат пропущен.', name, msg_id)
            return res, []
        if res == 'unchanged' and stage == 'not_tip':
            self.log.info('Post skipped: result post, no bet slip found (канал «%s», пост №%s).', name, msg_id)
            return res, []
        if res == 'unchanged' and stage in ('forwarded_finished', 'ocr_alerted'):
            return res, []
        if res == 'unchanged' and not startup and stage != 'retry':
            return res, []
        if res == 'unchanged' and stage == 'parse_unresolved':
            return res, []
        existing = self.tips.for_post(chat_id, msg_id)
        o, note = self.ocr(image_path)
        if not o or not o.strip():
            self.log.warning('Post skipped: no valid bet found. Канал «%s», пост №%s: не удалось прочитать фото: %s',
                             name, msg_id, ocr_note_ru(note))
            self._notify_ocr_failure(chat_id, name, msg_id, link)
            return res, []
        full = o.strip()
        if tipparse.is_photo_result(full):
            if res == 'edited':
                self.tips.deactivate_extra(chat_id, msg_id, 0)
            self.store.set_stage(chat_id, msg_id, 'not_tip')
            self.log.info('Post skipped: result post, no bet slip found (канал «%s», пост №%s).', name, msg_id)
            return res, []
        posted = datetime.fromtimestamp(posted_ts or now, timezone.utc)
        tz_name = (self.cfg.get('channel_timezone') or {}).get(name, self.tz)
        found = _parse_photo(full, posted, tz_name, caption=text)
        if not found:
            if res == 'edited':
                self.tips.deactivate_extra(chat_id, msg_id, 0)
            self.log.warning('Post skipped: no valid bet found. Канал «%s», пост №%s: поиск на SofaScore не запущен. '
                             'Не удалось распознать участников и ставку по фото; в статистику не включён.', name, msg_id)
            self._notify_ocr_failure(chat_id, name, msg_id, link)
            return res, []
        if res == 'unchanged' and existing and stage in ('new', 'processed') and all(
                x['data'].get('original_text') == full for x in existing.values()):
            if startup:
                checked = False
                for tip in existing.values():
                    if tip['active'] and tip['event_status'] != 'unresolved' and (tip['outcome'] == 'pending' or
                                          (tip['outcome'] == 'unknown' and tip['event_status'] != 'Finished')):
                        checked = True
                        self.log.info('Канал «%s», пост №%s: повторно ищу «%s» на SofaScore.',
                                      name, msg_id, tip['data'].get('event') or 'сохранённый матч')
                        outcome = self.run_result_check(tip['id'], now, startup=True)
                        latest = self.tips.get(tip['id'])
                        if outcome == 'pending' and latest and latest.get('active'):
                            self.log.info('Канал «%s», пост №%s: %s; жду подтверждённого результата.', name, msg_id,
                                          STATUS_RU.get(latest.get('event_status'), 'статус неизвестен'))
                if not checked:
                    self.log.info('Канал «%s», пост №%s: уже проверен. Повторно в статистику не добавлен.', name, msg_id)
            return res, []
        recovering = res == 'unchanged' and stage in ('not_tip', 'parse_incomplete', 'processed', 'late')
        self.store.set_stage(chat_id, msg_id, 'retry')
        self.tips.deactivate_extra(chat_id, msg_id, len(found))
        processed = []
        skipped_forwarded_finished = False
        match_alert_attempted = False
        match_alert_retry = False
        for i, t in enumerate(found):
            old = existing.get(i)
            if old and old['outcome'] not in ('pending', 'unknown'):
                self.log.info('Канал «%s», пост №%s: результат прогноза №%s уже записан.', name, msg_id, old['id'])
                continue  # Never rewrite a confirmed pick from an edited post.
            t['original_text'] = full
            t['post_time'] = int(posted_ts or now)
            if link:
                t['link'] = link
            if old and old['event_status'] == 'unresolved' and self._event_identity(old['data']) == self._event_identity(t):
                st = self._unresolved_status(old)
                st['legs'] = [st.copy() for _ in self._legs(t)]
            else:
                self.log.info('Канал «%s», пост №%s: ищу событие «%s» на SofaScore.', name, msg_id, t['event'])
                st = self.check_status(t, now)
            if not self.custom_lookup and st.get('status') == 'unresolved' and not match_alert_attempted:
                match_alert_attempted = True
                match_alert_retry = not self._notify_sofascore_failure(chat_id, name, msg_id, link)
            if forwarded and not old and st.get('status') == 'Finished':
                skipped_forwarded_finished = True
                self.log.info('Forwarded finished match; skipped stats: канал «%s», пост №%s, событие «%s».',
                              name, msg_id, t.get('event') or '')
                continue
            if (startup or recovering) and not old:
                t['silent_result'] = True
            if old and old['data'].get('silent_result'):
                t['silent_result'] = True
            self._remember_fixtures(t, st)
            key = self._pick_key(t, st)
            if self._skip_duplicate(chat_id, msg_id, i, name, key, old):
                continue
            if not t.get('is_acca') and st.get('source') and st.get('match_score', 0) >= 0.85 and st.get('home') and st.get('away'):
                h, a = (st['away'], st['home']) if st.get('swapped') else (st['home'], st['away'])
                if _has_pair({'home': h, 'away': a}):
                    t['home'], t['away'], t['event'] = h, a, f'{h} — {a}'
            first = now + (300 if st['status'] in ('Unknown', 'Finished') else FIRST_CHECK)
            tid, how = self.tips.upsert(chat_id, msg_id, i, name, t, full, '', now, first)
            if key:
                self.tips.update(tid, pick_key=key)
            self._collect_status(tid, t, st, now, post=msg_id, name=name)
            self.tips.add_check(tid, 'status', st.get('source') or '-', st['status'], st.get('detail') or '', now)
            if st['status'] == 'unresolved':
                self._finish_unresolved(tid, self.tips.get(tid), st, now, alert=False)
            if st['status'] == 'Finished':
                outcome, note = self._try_outcome(t, st)
                if outcome != 'pending':
                    self._finish(tid, self.tips.get(tid), outcome, note, st, now, self._message_result(t, st, now),
                                 notify_ok=self._notify_match(st, notify_ok and not (
                                     startup or recovering or t.get('silent_result'))))
                    processed.append(tid)
                    continue
            else:
                verified = st.get('fixture_verified') and st['status'] in ('Live', 'Upcoming')
                if (how != 'same' or (verified and old and old['event_status'] != st['status'])) and self._notify_match(
                        st, notify_ok and not (startup or recovering)):
                    msg = notify.format_tip(t, name, st, self.tz, '', '', edited=(how == 'updated'), stats_text=self.stats_text(name))
                    mk = None if st['status'] == 'unresolved' else notify.tip_markup(tid)
                    self._send_match_notice(st, msg, mk, image_path=image_path)
            if st['status'] != 'unresolved':
                self._notice_first_pending(tid, old, t, name, st, notify_ok=notify_ok and not startup)
            self.log.info('Канал «%s», пост №%s: прогноз №%s сохранён. Статус события: %s.',
                          name, msg_id, tid, STATUS_RU.get(st['status'], 'неизвестен'))
            processed.append(tid)
        final_stage = 'retry' if match_alert_retry else (
            'forwarded_finished' if skipped_forwarded_finished and not processed else 'processed')
        self.store.set_stage(chat_id, msg_id, final_stage)
        return res, processed

    def _restore_post_time(self, t, row):
        if not t.get('post_time'):
            message = self.store.db.execute('SELECT posted_at FROM messages WHERE channel_id=? AND msg_id=?',
                                            (row['channel_id'], row['msg_id'])).fetchone()
            t['post_time'] = (message[0] if message else None) or row['received_at']

    def _recover_draw_pick(self, t, row):
        market = t.get('market') or {}
        original = t.get('original_text') or row.get('original')
        if t.get('is_acca') or (market.get('type'), market.get('side')) != ('1x2', 'draw') or not original:
            return
        posted = datetime.fromtimestamp(t['post_time'], timezone.utc)
        tz = (self.cfg.get('channel_timezone') or {}).get(row['channel_name'], self.tz)
        picks = tipparse.parse(original, posted, tz)
        if len(picks) != 1 or picks[0].get('is_acca'):
            return
        pick = picks[0]
        if pick['market']['type'] not in ('dc', 'dnb') or not pick['market'].get('side'):
            return
        if not _has_pair(pick) or any(sports.norm(t.get(side), self.aliases) != sports.norm(pick[side], self.aliases)
                                      for side in ('home', 'away')):
            return
        t['market'], t['selection_text'] = pick['market'], pick.get('selection_text')
        t['odds'] = pick.get('odds')

    @staticmethod
    def _message_result(t, st, now):
        results = st['legs']
        if len(results) != 1:
            return {'source': st.get('source'), 'checked_at': now}
        result = results[0]
        market = t.get('market') or {}
        sport = result.get('sport') or t.get('sport_hint') or t.get('sport')
        kind, period = market.get('type'), market.get('period')
        if sport == 'esports' and result['status'] == 'Finished' and (map_no := tipparse.esports_map_number(market)):
            scores = result.get('map_scores') or {}
            if score := scores.get(map_no):
                return dict(result, home_score=score[0], away_score=score[1])
        if (sport == 'football' and result['status'] == 'Finished'
                and (kind == 'next_goal' or kind in ('1x2', 'total', 'handicap') and not period)):
            if score := settle.football_regulation_score(result):
                return dict(result, home_score=score[0], away_score=score[1])
        return result

    @staticmethod
    def _notify_match(st, normally):
        return normally or bool(st.get('fixture_verified') and st['status'] in ('Live', 'Upcoming', 'Finished'))

    def _settlement_failure_text(self, row, note):
        tip = row['data']
        link = tip.get('link') or notify.post_link(row['channel_id'], row['msg_id'])
        return notify.format_settlement_failure(tip, row['msg_id'], note.rstrip('.'), link)

    def _finish(self, tid, row, outcome, note, st, now, result_for_msg, *, notify_ok=True, manual=False):
        if not self.tips.finish_once(tid, outcome, st.get('source'), st['status'], note, now):
            return self.tips.get(tid)['outcome']
        name = row['channel_name']
        if outcome == 'unknown':
            self.log.warning('Канал «%s», пост №%s, прогноз №%s: %s В проходимость не включён.',
                             name, row['msg_id'], tid, note)
            if notify_ok:
                self.send(self._settlement_failure_text(row, note))
        else:
            label = notify.OUT_RU.get(outcome, outcome)
            self.log.info('Канал «%s», пост №%s, прогноз №%s: результат записан: %s. %s',
                          name, row['msg_id'], tid, label, note)
        if notify_ok and outcome != 'unknown':
            message = notify.format_result(row['data'], name, outcome, note, result_for_msg, self.tz, self.stats_text(name))
            # A series result must not suppress the outcome of a separate map bet.
            result_pick = self._pick_key(row['data'], st) if st.get('sport') == 'esports' else None
            if manual and not result_pick:
                result_pick = f"tip:{tid}"
            self._send_match_notice(st, message, result_pick=result_pick)
        return outcome

    def run_result_check(self, tid, now=None, *, startup=False, manual=False):
        now = int(now or time.time())
        row = self.tips.get(tid)
        if not row or not row['active'] or row['outcome'] not in ('pending', 'unknown'):
            return row['outcome'] if row else None
        if row['event_status'] == 'unresolved':
            return row['outcome']
        t, name = row['data'], row['channel_name']
        if not startup:  # A start-up recheck is announced by the post that triggered it.
            self.log.info('Канал «%s», пост №%s, прогноз №%s: проверяю результат «%s».', name, row['msg_id'], tid,
                          t.get('event') or 'событие не распознано')
        self._restore_post_time(t, row)
        self._recover_draw_pick(t, row)
        st = self.check_status(t, now)
        self._remember_fixtures(t, st)
        key = self._pick_key(t, st)
        if self._skip_duplicate(row['channel_id'], row['msg_id'], row['idx'], name, key, row):
            return row['outcome']
        if key:
            self.tips.update(tid, pick_key=key)
        self._collect_status(tid, t, st, now, post=row['msg_id'], name=name)
        self.tips.add_check(tid, 'result', st.get('source') or '-', st['status'], st.get('detail') or '', now)
        if st['status'] == 'unresolved':
            return self._finish_unresolved(tid, row, st, now)
        results = st['legs']
        msg_result = self._message_result(t, st, now)
        if st['status'] == 'Finished':
            outcome, note = self._try_outcome(t, st)
            if outcome != 'pending':
                return self._finish(tid, row, outcome, note, st, now, msg_result,
                                    notify_ok=manual or self._notify_match(st, not (startup or t.get('silent_result'))),
                                    manual=manual)
        if st['status'] in ('Live', 'Upcoming') and st['status'] != row['event_status'] and self._notify_match(st, False):
            self._send_match_notice(st, notify.format_tip(t, name, st, self.tz, stats_text=self.stats_text(name)),
                                    notify.tip_markup(tid))
        if startup:
            # A startup check is additional, so it does not use up a scheduled retry.
            if row['outcome'] == 'pending' and (row['next_check_at'] is None or row['next_check_at'] <= now):
                self.tips.update(tid, next_check_at=now + 300)
            return row['outcome']
        starts = [r.get('start') or l.get('event_time') for l, r in zip(self._legs(t), results)]
        if st['status'] == 'Upcoming' and all(starts):
            later = max(starts) + DURATION.get(t.get('sport'), 3 * H)
            if later > now:
                self.tips.update(tid, next_check_at=int(later))
                return 'pending'
        retries = row['retries'] + 1
        if retries >= len(RETRY_OFFSETS):
            if results and all(r.get('postponed') for r in results):
                return self._finish(tid, row, 'void', 'Матч перенесён и не сыгран за время повторных проверок.', st, now, msg_result, notify_ok=not t.get('silent_result'))
            return self._finish(tid, row, 'unknown', 'Итог не удалось подтвердить за время повторных проверок.', st, now,
                                msg_result, notify_ok=self._notify_match(st, not t.get('silent_result')))
        nxt = int(row['first_check_at'] + RETRY_OFFSETS[retries])
        self.tips.update(tid, retries=retries, next_check_at=nxt if nxt > now else now + 1800)
        return 'pending'

    def refresh_tip(self, tid, now=None):
        now = int(now or time.time())
        row = self.tips.get(tid)
        if not row or not row['active']:
            return {'text': None, 'toast': 'Прогноз не найден или отмечен как дубликат.', 'closed': True}
        if row['event_status'] == 'unresolved':
            st = self._unresolved_status(row)
            return {'text': notify.format_tip(row['data'], row['channel_name'], st, self.tz,
                                              stats_text=self.stats_text(row['channel_name'])),
                    'toast': 'Поиск не повторится.', 'closed': True}
        if row['outcome'] not in ('pending', 'unknown'):
            return {'text': None, 'toast': 'Итог уже записан.', 'closed': True}
        t, name = row['data'], row['channel_name']
        self._restore_post_time(t, row)
        self._recover_draw_pick(t, row)
        st = self.check_status(t, now)
        self._remember_fixtures(t, st)
        key = self._pick_key(t, st)
        if self._skip_duplicate(row['channel_id'], row['msg_id'], row['idx'], name, key, row):
            return {'text': None, 'toast': 'Этот прогноз уже есть в статистике.', 'closed': True}
        if key:
            self.tips.update(tid, pick_key=key)
        self._collect_status(tid, t, st, now, post=row['msg_id'], name=name)
        self.tips.add_check(tid, 'manual', st.get('source') or '-', st['status'], st.get('detail') or '', now)
        if st['status'] == 'unresolved':
            self._finish_unresolved(tid, row, st, now)
            return {'text': notify.format_tip(t, name, st, self.tz, stats_text=self.stats_text(name)),
                    'toast': 'Поиск не повторится.', 'closed': True}
        if st['status'] == 'Finished':
            outcome, note = self._try_outcome(t, st)
            if outcome != 'pending':
                # The button edits the existing notification, so it must not also send a new one.
                result = self._message_result(t, st, now)
                self._finish(tid, row, outcome, note, st, now, result, notify_ok=False)
                text = (self._settlement_failure_text(row, note) if outcome == 'unknown'
                        else notify.format_result(t, name, outcome, note, result, self.tz, self.stats_text(name)))
                return {'text': text, 'toast': 'Итог проверен.', 'closed': True}
        text = notify.format_tip(t, name, st, self.tz, stats_text=self.stats_text(name))
        return {'text': text, 'toast': 'Статус обновлён.', 'closed': False}

    def tick(self, now=None, backup_fn=None, *, tip_ids=None, manual=False):
        now = int(now or time.time())
        done = []
        for tid in self.tips.due(now) if tip_ids is None else tip_ids:
            try:
                done.append((tid, self.run_result_check(tid, now, manual=manual)))
            except Exception as e:
                self.log.error("Не удалось проверить результат прогноза №%s: %s", tid, error_ru(e))
        if backup_fn and now - int(self.store.get_setting("last_backup", 0)) >= 24 * H:
            try:
                backup_fn()
                self.store.set_setting("last_backup", now)
                self.log.info("Резервная копия базы создана.", extra={"standalone": True})
            except Exception as e:
                self.log.error("Не удалось выполнить резервное копирование базы: %s", error_ru(e), extra={"standalone": True})
        return done
