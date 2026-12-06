"""Russian output. Structured fields (selection, line, odds) are written in Russian from fixed
templates, so they never depend on machine translation. Free text is translated offline with
Argos Translate (free, open-source, runs on your PC). If it is not installed the original is shown."""
import re

SPORT_RU = {"football": "\u0424\u0443\u0442\u0431\u043e\u043b", "basketball": "\u0411\u0430\u0441\u043a\u0435\u0442\u0431\u043e\u043b",
            "tennis": "\u0422\u0435\u043d\u043d\u0438\u0441", "hockey": "\u0425\u043e\u043a\u043a\u0435\u0439",
            "handball": "Гандбол", "volleyball": "Волейбол", "table_tennis": "Настольный теннис",
            "american_football": "\u0410\u043c\u0435\u0440\u0438\u043a\u0430\u043d\u0441\u043a\u0438\u0439 \u0444\u0443\u0442\u0431\u043e\u043b",
            "baseball": "\u0411\u0435\u0439\u0441\u0431\u043e\u043b", "mma": "\u041c\u041c\u0410", "esports": "\u041a\u0438\u0431\u0435\u0440\u0441\u043f\u043e\u0440\u0442"}
FIELD_RU = {"sport": "\u0432\u0438\u0434 \u0441\u043f\u043e\u0440\u0442\u0430", "event": "\u0441\u043e\u0431\u044b\u0442\u0438\u0435",
            "event_time": "\u0434\u0430\u0442\u0430/\u0432\u0440\u0435\u043c\u044f", "odds": "\u043a\u043e\u044d\u0444\u0444\u0438\u0446\u0438\u0435\u043d\u0442",
            "stake": "\u0441\u0443\u043c\u043c\u0430 \u0441\u0442\u0430\u0432\u043a\u0438"}
UNK = "\u043d\u0435\u0438\u0437\u0432\u0435\u0441\u0442\u043d\u043e"

def detect_lang(text, default="en"):
    cyr = len(re.findall(r"[\u0400-\u04ff]", text or ""))
    lat = len(re.findall(r"[A-Za-z]", text or ""))
    if cyr > lat:
        return "uk" if re.search(r"[\u0456\u0457\u0454\u0491]", text, re.I) else "ru"
    return default

def machine_translate(text, src):
    if not (text or "").strip() or src == "ru":
        return None, "\u043e\u0440\u0438\u0433\u0438\u043d\u0430\u043b \u043d\u0430 \u0440\u0443\u0441\u0441\u043a\u043e\u043c"
    try:
        import argostranslate.translate as at
        return at.translate(text, src, "ru"), "Argos Translate (\u043e\u0444\u043b\u0430\u0439\u043d)"
    except Exception:
        return None, "\u043c\u0430\u0448\u0438\u043d\u043d\u044b\u0439 \u043f\u0435\u0440\u0435\u0432\u043e\u0434 \u043d\u0435\u0434\u043e\u0441\u0442\u0443\u043f\u0435\u043d"

def install_models(sources=("en",)):
    import argostranslate.package as ap
    ap.update_package_index()
    avail = ap.get_available_packages()
    for src in sources:
        pairs = [(src, "ru")] if any(p.from_code == src and p.to_code == "ru" for p in avail) else [(src, "en"), ("en", "ru")]
        for a, b in pairs:
            pkg = next((p for p in avail if p.from_code == a and p.to_code == b), None)
            if pkg:
                ap.install_from_path(pkg.download())
                print(f"installed {a}->{b}")
            else:
                print(f"no free model for {a}->{b}")

def _l(x):
    return f"{x:+g}" if x is not None else UNK

def market_ru(m, home=None, away=None):
    if not m:
        return UNK
    t, side, line = m.get("type"), m.get("side"), m.get("line")
    team = (home if side == "home" else away) or ("\u0445\u043e\u0437\u044f\u0435\u0432" if side == "home" else "\u0433\u043e\u0441\u0442\u0435\u0439")
    if t == "map_result" and line is not None:
        return f"Карта {line:g}: победа {team}"
    if t in ("map_handicap", "round_handicap") and line is not None:
        period = m.get("period", "").removeprefix("Map ")
        label = "Фора по картам" if t == "map_handicap" else f"Карта {period}: фора по раундам"
        return f"{label} ({_l(line)}) на {team}"
    if t in ("map_total", "round_total") and line is not None:
        period = m.get("period", "").removeprefix("Map ")
        label = "Тотал карт" if t == "map_total" else f"Карта {period}: тотал раундов"
        return f"{label} {'больше' if side == 'over' else 'меньше'} {line:g}"
    if t == "next_goal" and line is not None:
        if side == "none":
            return f"Не будет {line:g}-го гола"
        return f"{line:g}-й гол: {team}"
    if t == "1x2":
        s = "\u041d\u0438\u0447\u044c\u044f (X)" if side == "draw" else f"\u041f{1 if side == 'home' else 2} (\u043f\u043e\u0431\u0435\u0434\u0430 {team})"
    elif t == "dc":
        if side not in ("1X", "X2", "12"):
            return "Двойной шанс (исход не распознан)"
        s = f"\u0414\u0432\u043e\u0439\u043d\u043e\u0439 \u0448\u0430\u043d\u0441 {side}"
        chosen = home if side == "1X" else away if side == "X2" else None
        if chosen:
            s += f" ({chosen} или ничья)"
    elif t == "dnb":
        if side not in ("home", "away"):
            return "Без ничьей (команда не распознана)"
        s = f"\u041f\u043e\u0431\u0435\u0434\u0430 {team} \u0431\u0435\u0437 \u043d\u0438\u0447\u044c\u0435\u0439 (\u043f\u0440\u0438 \u043d\u0438\u0447\u044c\u0435\u0439 \u0432\u043e\u0437\u0432\u0440\u0430\u0442)"
    elif t == "total":
        over = side == "over"
        s = f"\u0422\u043e\u0442\u0430\u043b {'\u0431\u043e\u043b\u044c\u0448\u0435' if over else '\u043c\u0435\u043d\u044c\u0448\u0435'} {line:g} (\u0422{'\u0411' if over else '\u041c'} {line:g})"
    elif t in ("handicap", "handicap_eu"):
        kind = "\u0415\u0432\u0440\u043e\u043f\u0435\u0439\u0441\u043a\u0430\u044f \u0444\u043e\u0440\u0430" if t == "handicap_eu" else "\u0424\u043e\u0440\u0430"
        s = f"{kind} {1 if side == 'home' else 2} ({_l(line)}) \u043d\u0430 {team}"
    elif t == "btts":
        s = f"\u041e\u0431\u0435 \u0437\u0430\u0431\u044c\u044e\u0442 \u2014 {'\u0434\u0430' if side == 'yes' else '\u043d\u0435\u0442'}"
    elif t == "team_total":
        s = "\u0418\u043d\u0434\u0438\u0432\u0438\u0434\u0443\u0430\u043b\u044c\u043d\u044b\u0439 \u0442\u043e\u0442\u0430\u043b (\u0434\u0435\u0442\u0430\u043b\u0438 \u0432 \u043e\u0440\u0438\u0433\u0438\u043d\u0430\u043b\u0435)"
    else:
        s = UNK
    if m.get("period"):
        s += f" \u00b7 \u043f\u0435\u0440\u0438\u043e\u0434/\u0440\u044b\u043d\u043e\u043a: {m['period']}"
    return s
