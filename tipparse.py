"""Stage 2: decide whether a post holds betting tips and extract their details.
Offline and rule-based. Anything not found confidently stays None, shown as unknown.
OCR words read with low confidence arrive as [?] and never match, so they stay unknown."""
import re
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from zoneinfo import ZoneInfo

N = r"\d+(?:[.,]\d+)?"
I = re.I

def num(s):
    return float(s.replace(",", "."))

SPORTS = {"football": r"football|soccer|\u26bd|\u0444\u0443\u0442\u0431\u043e\u043b|premier league|la liga|bundesliga|serie a|champions league|\u0420\u041f\u041b|\bPhilippines PFL\b",
          "basketball": r"basketball|\bbasquete\b|\bfiba\b|\bnba\b|\bquarters?\b|\bnbb\b|euroleague|\U0001f3c0|\u0431\u0430\u0441\u043a\u0435\u0442",
          "handball": r"\bhandball\b|гандбол",
          "table_tennis": r"\b(?:table tennis|ping[ -]pong|TT Elite Series|настольный теннис)\b",
          "tennis": r"tennis|\batp\b|\bwta\b|\U0001f3be|\u0442\u0435\u043d\u043d\u0438\u0441",
          "hockey": r"hockey|\bnhl\b|\bkhl\b|\u041a\u0425\u041b|\U0001f3d2|\u0445\u043e\u043a\u043a\u0435\u0439",
          "american_football": r"\bnfl\b|american football|\U0001f3c8",
          "baseball": r"\bmlb\b|baseball|\u26be|\u0431\u0435\u0439\u0441\u0431\u043e\u043b",
          "mma": r"\bufc\b|\bmma\b|\U0001f94a",
          "esports": r"\bcs2\b|\bcs:go\b|\bcounter[ -]strike\b|dota|esports|\bEuropean Pro League\b|\u043a\u0438\u0431\u0435\u0440\u0441\u043f\u043e\u0440\u0442"}
RECAP = re.compile(r"\u2705|\u274c|\u0437\u0430\u0448\u043b\u043e|\u043d\u0435 \u0437\u0430\u0448\u043b\u043e|\bwon\b|\blost\b|\bresults?:|\u0438\u0442\u043e\u0433\u0438", I)
_PHOTO_SELECTION = re.compile(r"^(?:BUTTON|TOTAL_BUTTON|SET_WINNER_BUTTON|ESPORTS_BUTTON|DOUBLE_CHANCE_BUTTON|MARK|BLUE|SLIP):", I | re.M)
_TABLE_TENNIS = re.compile(r"\b(?:table tennis|ping[ -]pong|TT Elite Series|настольный теннис)\b", I)
_SET_STATUS = re.compile(r"\b(?:[1-7](?:st|nd|rd|th)\s+set|[1-7](?:-й)?\s+сет|finished|match ended)\b", I)
_SET_SCOREBOARD = re.compile(r"\b(?:[3-7]\s+(?:sets|сетов|сета)|log\s*in)\b", I)
ACCA = re.compile(r"\b(acca|accumulator|parlay|express|combo)\b|\u044d\u043a\u0441\u043f\u0440\u0435\u0441\u0441|\u043a\u043e\u043c\u0431\u043e", I)
SEP = re.compile(r"\s+(?:vs\.?|v\.?|[-\u2013\u2014]|\u043f\u0440\u043e\u0442\u0438\u0432)\s+", I)
LABEL = re.compile(r"^.*?\b(?:match|event|game|\u043c\u0430\u0442\u0447|\u0441\u043e\u0431\u044b\u0442\u0438\u0435|\u0438\u0433\u0440\u0430)\s*[:\-]\s*", I)
CUT = re.compile(r"\s*(?:[|,;:@(\[]|\d{1,2}[:.]\d{2}|\b(?:over|under|total|btts|both|draw|win|to win|handicap|ah|eh|dnb|odds|tip|pick|stake)\b"
                  r"|(?<!\w)(?:\u0422\u0411|\u0422\u041c|\u0442\u043e\u0442\u0430\u043b|\u043e\u0431\u0435|\u043d\u0438\u0447\u044c\u044f|\u043f\u043e\u0431\u0435\u0434|\u041f1|\u041f2|\u04241|\u04242|\u0444\u043e\u0440\u0430|\u043a\u0444|\u043a\u043e\u044d\u0444|\u0441\u0442\u0430\u0432\u043a\u0430|\u043f\u0440\u043e\u0433\u043d\u043e\u0437)|\s(?:1X|X2|W1|W2)\b|$)", I)
_BOOKMAKER = re.compile(r"\b(?:bet\s*365|1xbet|1xstavka|unibet|pinnacle|betfair|betway|bwin|william hill|"
                        r"draftkings|fanduel|pointsbet|marathonbet|fonbet|winline|888sport|melbet|"
                        r"betano|10bet|mostbet|olimpbet|liga stavok|favbet|betsson|22bet|betvictor|"
                        r"ladbrokes|parimatch)\b", I)
_EVENT_NOISE = re.compile(r"\b(?:bonus|total|over|under|spread|money(?:line)?|in\s+possession|payment|"
                          r"bet\s+builder|flash\s+bets?)\b|\u043e\u043f\u043b\u0430\u0442\w*", I)
_TEAM_SUFFIX = re.compile(r"\s+\((?:w|women)\)\s*$", I)
_TEAM_UI = re.compile(r"^(?:stream(?:ing)?|live(?: stream)?|watch(?: live)?|video|tv|scoreboard|"
                      r"summary|stats|highlights|трансляция|смотреть|эфир|лайв|main markets|match markets|"
                      r"map\s*\d*|winner(?:\s+map(?:\s*\d+)?)?|map handicap|total maps|"
                      r"match(?: summary)?|popular|football|soccer|basketball|handball|tennis|hockey|baseball|"
                      r"dire|radiant|league\s+\d+|(?:\d+(?:st|nd|rd|th)\s+)?map result|"
                      r"(?:first|second|[12](?:st|nd))\s+half main markets)$", I)
_TEAM_HEADING = re.compile(r"\b(?:pre[\s–—-]*match|live|pgl\s+major)\b|"
                           r"^\s*esports(?:\s+(?:counter[\s-]*strike|cs2|dota|valorant))?$", I)
_SPORT_BREADCRUMB = re.compile(
    r"^(?:live\s*[>›]\s*)?(?:football|soccer|basketball|handball|tennis|hockey|baseball|esports)"
    r"\s*[/›>]", I)
_LEADING_TEAM_GARBAGE = re.compile(r"^\s*(?:(?:(?:гоп|го)[!.,:;…]+|ставка[!.,:;…]*)\s+)+", I)
_SLIP_TOTAL = re.compile(r"(?im)^[ \t]*(?:(?P<focused>SLIP:)|[x×]+|\[\?\])?[ \t]*"
                         r"(?P<side>over|under)[ \t]+(?P<line>\d+(?:[.,]\d+)?)(?:[ \t]+@?(?P<odds>\d+[.,]\d+))?"
                         r"[ \t]*\n[ \t]*(?:total[ \t]+2[- ]way|goal[ \t]+line|"
                         r"(?P<half>(?:1st|2nd|first|second)[ \t]+half)[ \t]+goals)[ \t]*\n(?P<teams>[^\n]+)")
_ODDS_VALUE = r"\d{1,3}[.,]\d{1,3}|\d{1,2}/\d{1,2}"
ODDS = re.compile(rf"(?:@|(?<!\w)(?:odds?|\u043a\u043e\u044d\u0444\w*|\u043a\u0444|\u043a\u044d\u0444|k)\s*[:=.]?)\s*({_ODDS_VALUE})(?![\d/])", I)
_ACCA_ODDS = re.compile(r"\s*(?:(?:total|combined|overall|acca|accumulator|parlay|express|combo)\s+odds?"
                        r"|(?:общий|итоговый)\s+(?:коэф\w*|кэф|кф)|(?:total|итого?)\s*(?=[:=@]))"
                        rf"\s*[:=]?\s*@?\s*({_ODDS_VALUE})\s*", I)
STAKE = re.compile(r"(?:stake|units?|\u0441\u0442\u0430\u0432\u043a\u0430|\u0431\u0430\u043d\u043a|\u0441\u0443\u043c\u043c\u0430)\s*[:\-]?\s*(\d+(?:[.,]\d+)?\s*(?:%|/10|u\b|units?|\u044e\u043d\u0438\u0442\w*)?)", I)
_HALF = re.compile(r"\b(?:half\s+([12])|([12])(?:h|[- ]?(?:й|ый)?\s*тайм)|"
                   r"(1st|first|2nd|second)\s+half)\b", I)
_SPECIAL_PERIOD = re.compile(
    r"период|\bperiod\b|\bquarters?\b|четверт|\bset\b|\bсет\b|\bcorners?\b|углов|\bcards?\b|карточ|жёлт|\byellow\b", I
)
_HALF_SELECTION = re.compile(r"\b(?:total|over|under|winner|win|draw|w[12]|[тТ][бБмМ]|п[12])\b|тотал|побед", I)
COND = re.compile(r"(?:\bif\b|only|\blive\b|\u043b\u0430\u0439\u0432|\u0435\u0441\u043b\u0438|\u043f\u0440\u0438 \u0443\u0441\u043b\u043e\u0432\u0438\u0438|\u0434\u043e \u043d\u0430\u0447\u0430\u043b\u0430|not lower|\u043d\u0435 \u043d\u0438\u0436\u0435)[^\n]*", I)
TIME = re.compile(r"(?<![\d.:])([01]?\d|2[0-3]):([0-5]\d)(?!\d)")
DATE_ISO = re.compile(r"(20\d\d)-(\d\d)-(\d\d)")
DATE_DM = re.compile(r"(?<![\d.,@])(\d{1,2})[./](\d{1,2})(?:[./](20\d\d|\d\d))?(?![\d])")
TOMORROW = re.compile(r"tomorrow|\u0437\u0430\u0432\u0442\u0440\u0430", I)

def half_number(period):
    match = _HALF.fullmatch((period or "").strip())
    if not match:
        return None
    number, shorthand, ordinal = match.groups()
    return int(number or shorthand) if not ordinal else (1 if ordinal.lower() in ("1st", "first") else 2)


def _market_period(text):
    special = _SPECIAL_PERIOD.search(text)
    if special:
        return special[0]
    halves = {half_number(m[0]) for m in _HALF.finditer(text)}
    if len(halves) == 1:
        # A live-score header like "1st half 00:34" does not specify the market.
        if any(_HALF.search(line) and _HALF_SELECTION.search(line) for line in text.splitlines()):
            return f"Half {halves.pop()}"
        return "unverified half"
    return "ambiguous half" if halves else None


def _market(seg, home, away):
    s = seg
    period = _market_period(s)
    def mk(t, side=None, line=None):
        return {"type": t, "side": side, "line": line, "period": period}
    if re.search(r"\u0418\u0422[12]?\s*[\u0411\u041c]|team total|individual total", s, I):
        return mk("team_total")
    m = re.search(r"\b(btts|both teams to score)\b\s*[:\-]?\s*(yes|no)?|\u043e\u0431\u0435 (?:\u043a\u043e\u043c\u0430\u043d\u0434\u044b )?\u0437\u0430\u0431\u044c\u044e\u0442\s*[:\-]?\s*(\u0434\u0430|\u043d\u0435\u0442)?", s, I)
    if m:
        no = (m.group(2) or "").lower() == "no" or (m.group(3) or "").lower() == "\u043d\u0435\u0442"
        return mk("btts", "no" if no else "yes")
    m = re.search(rf"(?<!\w)(over|under|TO|TU|\u0422\u0411|\u0422\u041c|(?:\u0442\u043e\u0442\u0430\u043b\s+|total\s+)?(?:\u0431\u043e\u043b\u044c\u0448\u0435|\u043c\u0435\u043d\u044c\u0448\u0435))\s*\(?\s*({N})\)?", s, I)
    if m:
        w = m.group(1).lower()
        side = "under" if w in ("under", "tu", "\u0442\u043c") or "\u043c\u0435\u043d\u044c\u0448\u0435" in w else "over"
        return mk("total", side, num(m.group(2)))
    if re.search(r"\b(dnb|draw no bet)\b|\u0431\u0435\u0437 \u043d\u0438\u0447\u044c\u0435\u0439|(?:F|W|\u0424|\u041f)[12]\s*\(0\)", s, I):
        selection = "\n".join(line for line in s.splitlines() if not _teams(line))
        code = re.search(r"(?<!\w)(?:[F\u0424]([12])\s*\(0\)|[W\u041f]([12])(?!\w))", selection, I)
        if code:
            side = "home" if (code.group(1) or code.group(2)) == "1" else "away"
        else:
            selected = [side for team, side in ((home, "home"), (away, "away"))
                        if team and re.search(rf"(?<!\w){re.escape(team)}(?!\w)", selection, I)]
            side = selected[0] if len(selected) == 1 else None
        return mk("dnb", side)
    m = re.search(rf"(?<!\w)(AH|EH|handicap|\u0444\u043e\u0440\u0430|\u0424[12]|F[12]|H[12])\s*([12])?\s*\(?\s*([+-]?{N})\)?", s, I)
    if m:
        tag = m.group(1).upper()
        side = "away" if tag in ("\u04242", "F2", "H2") or m.group(2) == "2" else "home"
        pre = s[:m.start()] + s[m.end():]
        if tag in ("AH", "HANDICAP", "\u0424\u041e\u0420\u0410") and away and re.search(re.escape(away), pre, I) and not (home and re.search(re.escape(home), pre, I)):
            side = "away"
        return mk("handicap_eu" if tag == "EH" else "handicap", side, num(m.group(3)))
    for team, side in ((home, "home"), (away, "away")):
        if team:
            m = re.search(rf"{re.escape(team)}\s*\(?\s*([+-]{N})\s*\)?", s, I)
            if m and not SEP.search(s[m.start():m.end() + 3]):
                return mk("handicap", side, num(m.group(1)))
    dc_label = re.search(r"\b(double chance|dc)\b|\u0434\u0432\u043e\u0439\u043d\u043e\u0439 \u0448\u0430\u043d\u0441", s, I)
    selection = "\n".join(line for line in s.splitlines() if not _teams(line))
    code = re.search(r"(?<![\w.])(1X|X2|2X)(?![\w.])", selection, I)
    code_side = code.group(1).upper() if code else None
    if not code_side:
        for line in selection.splitlines():
            clean = re.sub(r"^\s*(?:double chance|dc)\s*[:\-]?\s*", "", line, flags=I)
            if re.fullmatch(r"\s*12(?:\s+(?:@\s*)?\d{1,3}[.,]\d{1,3})?\s*", clean, I):
                code_side = "12"
                break
    named = None
    named_selection = False
    for team, side in ((home, "home"), (away, "away")):
        if not team:
            continue
        team_pattern = rf"(?<!\w){re.escape(team)}(?!\w)"
        selected = bool(re.search(rf"{team_pattern}\s+(?:or|/)\s+(?:a\s+)?draw|\bdraw\s+(?:or|/)\s+{team_pattern}", selection, I))
        named_selection = named_selection or selected
        if selected or dc_label and re.search(team_pattern, selection, I):
            if named is not None:
                named = None
                break
            named = side
    named_selection = named_selection or bool(re.search(
        r"(?m)^\s*.+\s+(?:or|/)\s+(?:a\s+)?draw(?:\s+\d{1,3}[.,]\d{1,3})?\s*$|^\s*draw\s+(?:or|/)\s+.+$",
        selection, I))
    if dc_label or code_side or named_selection:
        side = code_side or ({"home": "1X", "away": "X2"}.get(named))
        return mk("dc", "X2" if side == "2X" else side)
    if re.search(r"(?<!\w)(W1|\u041f1|home win)(?!\w)", s, I):
        return mk("1x2", "home")
    if re.search(r"(?<!\w)(W2|\u041f2|away win)(?!\w)", s, I):
        return mk("1x2", "away")
    if half_number(period):
        winner = re.search(r"(?im)^[ \t]*" + _HALF.pattern
                           + r"[ \t]*:?[ \t]+winner[: \t]+(?P<pick>[12x])(?=[ \t@]|$)", s)
        if winner:
            return mk("1x2", {"1": "home", "2": "away", "x": "draw"}[winner["pick"].lower()])
    if re.search(r"\b(draw)\b|\u043d\u0438\u0447\u044c\u044f|(?:pick|tip|\u043f\u0440\u043e\u0433\u043d\u043e\u0437)\s*[:\-]?\s*X\b", s, I):
        return mk("1x2", "draw")
    m = re.search(r"(?:pick|tip|\u043f\u0440\u043e\u0433\u043d\u043e\u0437|\u0441\u0442\u0430\u0432\u043a\u0430)\s*[:\-]?\s*([12])(?![\d.,:/])", s, I)
    if m:
        return mk("1x2", "home" if m.group(1) == "1" else "away")
    for team, side in ((home, "home"), (away, "away")):
        if team and re.search(rf"{re.escape(team)}\s+(?:to win|wins?|ml|moneyline|\u043f\u043e\u0431\u0435\u0434\w*)|(?:win|\u043f\u043e\u0431\u0435\u0434\w*)\s*[:\-]?\s*{re.escape(team)}", s, I):
            return mk("1x2", side)
    return None

def clean_team_name(team):
    return _LEADING_TEAM_GARBAGE.sub("", team).strip()


def valid_team(team):
    name = _TEAM_SUFFIX.sub("", team).strip()
    if name.casefold() == "b8":
        return True
    return (2 < len(name) <= 72 and len(name.split()) <= 5 and sum(c.isalpha() for c in name) >= 2
            and not re.search(r"[\[\]|:?@]|https?://|t\.me/", team)
            and not _TEAM_UI.fullmatch(name) and not _TEAM_HEADING.search(name)
            and not _BOOKMAKER.search(team) and not _EVENT_NOISE.search(team))


def _teams(line):
    line = re.sub(r"\s+", " ", line or "").strip()
    if not line or _SPORT_BREADCRUMB.match(line) or re.search(r"\[\s*\?\s*\]", line) or _BOOKMAKER.search(line):
        return None
    # "Home v Away v": the arrow of a bookmaker's fixture dropdown reads as a second "v".
    line = re.sub(r"(\s[vV]\.?\s.+?)\s+[vV∨]$", r"\1", line)
    m = SEP.search(line) or re.search(r"\s+/\s+", line)
    if not m:
        return None
    home = LABEL.sub("", line[:m.start()])
    home = re.sub(r"^[^\w]+|^\s*(?:\d{1,2}[./]\d{1,2}(?:[./]\d{2,4})?\s*)?(?:\d{1,2}:\d{2}\s*)?", "", home).strip(" .-")
    home = re.split(r"\s*(?:\||/|[\u2022\u00b7])\s*", home)[-1].strip(" .-")
    home = clean_team_name(home)
    away_text = clean_team_name(line[m.end():])
    suffix = _TEAM_SUFFIX.search(away_text)
    qualifier = suffix.group(0) if suffix else ""
    if suffix:
        away_text = away_text[:suffix.start()]
    away = CUT.split(away_text, maxsplit=1)[0].strip(" .-") + qualifier
    if (not valid_team(home) or not valid_team(away) or home.casefold() == away.casefold()
            or SEP.search(away)):
        return None
    return home, away

def _odds(seg):
    m = ODDS.search(seg)
    if not m:
        return None
    v = m.group(1)
    if "/" in v:
        a, b = v.split("/")
        o = 1 + int(a) / int(b) if int(b) else None
    else:
        o = num(v)
    return round(o, 3) if o and 1.01 <= o <= 1000 else None

_SELECTED_BUTTON = re.compile(
    rf"^(BLUE|BUTTON):[ \t]*odds=({N})[ \t]+selection=([12])(?:[ \t]+line=([+-]{N}))?[ \t]*$", I | re.M
)
_TOTAL_BUTTON = re.compile(
    rf"^TOTAL_BUTTON:[ \t]*odds=({N})[ \t]+selection=(over|under)[ \t]+line=({N})(?:[ \t]+half=([12]))?[ \t]*$",
    I | re.M,
)
_ESPORTS_BUTTON = re.compile(
    rf"^ESPORTS_BUTTON: market=(map_result|map_handicap|round_handicap|map_total|round_total|result) "
    rf"odds=({N}) selection=([12]|over|under)(?: line=([+-]?{N}))?(?: map=([1-9]\d*))?$", I | re.M,
)
_NUMBERED_MAP_HANDICAP = re.compile(r"\b([1-9]\d*)(?:st|nd|rd|th)\s+map\s+(?:rounds?\s+)?handicap\b", I)
_SERIES_MAP_HANDICAP = re.compile(r"\b(?:maps?\s+handicap|handicap\s+(?:on\s+)?maps?|фора\s+(?:по|no)\s+картам)\b", I)
ESPORTS_TOTAL_MAPS = re.compile(r"\b(?:total\s+maps|тотал\s+(?:карт|по\s+картам))\b", I)
_SET_WINNER_BUTTON = re.compile(
    rf"^SET_WINNER_BUTTON:[ \t]*odds=({N})[ \t]+selection=([12])[ \t]+set=([1-7])[ \t]*$", I | re.M
)
_DOUBLE_CHANCE_BUTTON = re.compile(
    r"^DOUBLE_CHANCE_BUTTON:[ \t]*odds=(\d+(?:[.,]\d+)?)[ \t]+selection=(1X|X2|12)[ \t]*$", I | re.M
)
_FOCUSED_PHOTO = re.compile(r"^(SLIP|TOTAL_BUTTON|SET_WINNER_BUTTON|ESPORTS_BUTTON|DOUBLE_CHANCE_BUTTON):", I | re.M)
_ESPORTS_RESULT_TABLE = re.compile(
    r"^ESPORTS_RESULT_TABLE:[ \t]*([^|\n]+?)[ \t]+@[ \t]*(\d{1,2}[.,]\d{1,3})[ \t]*\|[ \t]*"
    r"([^|\n]+?)[ \t]+@[ \t]*(\d{1,2}[.,]\d{1,3})[ \t]*$", I | re.M,
)
_HANDICAP_TABLE = re.compile(
    rf"^HANDICAP_TABLE:[ \t]*([+-]{N})[ \t]+@[ \t]*({N})[ \t]*\|[ \t]*([+-]{N})[ \t]+@[ \t]*({N})[ \t]*$",
    I | re.M,
)
_HANDICAP_HEADING = re.compile(
    r"^[ \t]*(?:[^\w\s]+[ \t]*|(?:[^\W\d_]{1,3}|[0-9][xх])[ \t]+)?"
    r"(?:(?:quarter[ \t]+(?P<quarter>[1-4])[ \t]*[:\-–—]?[ \t]*)|(?P<sets>(?:match[ \t]+)?sets?)[ \t]+)?"
    r"(?:handicap|фора)[^\w\n]*(?:[av][ \t]*)?$", I | re.M,
)


def focused_photo_source(text):
    tag = _FOCUSED_PHOTO.search(text)
    if tag:
        return tag[1].upper()
    if re.search(r"^ESPORTS_RESULT_TABLE:", text, I | re.M):
        return "ESPORTS_RESULT_TABLE"
    if _HANDICAP_HEADING.search(text) and any(
            tag.upper() == "BUTTON" and spread for tag, _, _, spread in _SELECTED_BUTTON.findall(text)):
        return "HANDICAP"
    if re.search(r"^HANDICAP_TABLE:", text, I | re.M):
        return "HANDICAP_TABLE"
    if re.search(r"^BLUE:", text, I | re.M):
        heading = esports_heading(text)
        if heading and heading[0] == "map_result":
            return "BLUE"
    return None


def _photo_odds(text):
    selections = {(num(odds), side, line) for _, odds, side, line in _SELECTED_BUTTON.findall(text)}
    if selections:
        if len(selections) == 1:
            odds, side, line = selections.pop()
            if not line and 1.01 <= odds <= 30:
                return odds, side
        return None, None
    tagged = re.search(r"(?m)^ODDS:\s*([^|\n]+)\|\s*([^\n]+)", text, I)
    if not tagged or re.fullmatch(r"\s*\d{1,2}[.,]\d{1,3}\s*", tagged.group(1)):
        return None, None
    value = re.fullmatch(r"\s*(\d{1,2}[.,]\d{1,3})\s*", tagged.group(2))
    odds = num(value.group(1)) if value else None
    return (odds, None) if odds and 1.01 <= odds <= 30 else (None, None)


def _photo_pick(teams, posted, kind, side, line, odds, description):
    home, away = teams
    return {"home": home, "away": away, "event": f"{home} — {away}",
            "market": {"type": kind, "side": side, "line": line, "period": None},
            "odds": odds, "event_time": int(posted.timestamp()), "event_time_text": None,
            "time_assumed": True, "selection_text": description}


def esports_map_number(market):
    kind, line = market.get("type"), market.get("line")
    if kind == "map_result":
        return line if type(line) is int and line > 0 else None
    period = market.get("period")
    if kind in ("map_handicap", "round_handicap") and isinstance(period, str):
        if match := re.fullmatch(r"Map ([1-9]\d*)", period, I):
            return int(match[1])
    return None


def esports_heading(text):
    lines = text.splitlines()
    for i, raw in reversed(list(enumerate(lines))):
        line = re.sub(r"^[\W_]+|[ \t]+[avxх^]+$", "", raw.strip().lower())
        if match := re.search(r"\b([1-9]\d*)(?:st|nd|rd|th)\s+map\s+(?:result|winner)\b", line):
            return "map_result", int(match[1])
        if match := re.fullmatch(r"(?:карта|kapta|map)\s+([1-9]\d*)\s*[:.\-–—]\s*(?:победитель|winner)", line):
            return "map_result", int(match[1])
        if match := re.fullmatch(r"([1-9]\d*)\s*(?:карта|kapta)\s+(?:победитель|winner)", line):
            return "map_result", int(match[1])
        if match := _NUMBERED_MAP_HANDICAP.search(line):
            return "round_handicap", int(match[1])
        if _SERIES_MAP_HANDICAP.search(line):
            return "map_handicap", None
        if ESPORTS_TOTAL_MAPS.search(line):
            return "map_total", None
        if match := re.search(r"\b([1-9]\d*)(?:st|nd|rd|th)\s+map\s+(?:rounds?\s+total|total\s+rounds?)\b|"
                              r"\b([1-9]\d*)\s+карта\s*[-–—]\s*тотал\s+раундов\b", line):
            return "round_total", int(match[1] or match[2])
        if title := re.fullmatch(r"(?:[^\W\d_]{1,2}[\W_]+)?(?:result|winner|исход|результат|победитель)"
                                 r"(?:[\s:/–—-]+((?:map|карта|kapta)\s+[1-9]\d*))?", line):
            label = title[1] or next((s.strip() for s in lines[i + 1:] if s.strip()), "")
            number = re.fullmatch(r"(?:map|карта|kapta)\s+([1-9]\d*)", label, I)
            return ("map_result", int(number[1])) if number else ("result", None)
    return None


def _esports_button_pick(text, posted, teams):
    rows = _ESPORTS_BUTTON.findall(text)
    if len(rows) != 1:
        return None
    kind, price, number, spread, map_no = rows[0]
    kind = kind.lower()
    if kind == "map_handicap" and not map_no:
        numbered = set(_NUMBERED_MAP_HANDICAP.findall(text))
        if len(numbered) == 1 and not _SERIES_MAP_HANDICAP.search(_NUMBERED_MAP_HANDICAP.sub("", text)):
            kind, map_no = "round_handicap", numbered.pop()
    odds = num(price)
    if not 1.01 <= odds <= 30:
        return None
    side = "home" if number == "1" else "away"
    if kind == "map_result" and map_no and not spread and number in ("1", "2"):
        pick = _photo_pick(teams, posted, kind, side, int(map_no), odds,
                           f"Map {map_no} result — {teams[int(number) - 1]}")
        pick["market"]["period"] = f"Map {map_no}"
        return pick
    if (kind in ("map_handicap", "round_handicap") and number in ("1", "2")
            and spread.startswith(("+", "-")) and bool(map_no) == (kind == "round_handicap")):
        period = f"Map {map_no}" if map_no else "Series maps"
        pick = _photo_pick(teams, posted, kind, side, num(spread), odds, f"{period}: {number} ({spread})")
        pick["market"]["period"] = period
        return pick
    if (kind in ("map_total", "round_total") and number.lower() in ("over", "under")
            and spread and num(spread) >= 0 and bool(map_no) == (kind == "round_total")):
        period = f"Map {map_no}" if map_no else "Series maps"
        pick = _photo_pick(teams, posted, kind, number.lower(), num(spread), odds,
                           f"{period}: {number.title()} {num(spread):g}")
        pick["market"]["period"] = period
        return pick
    if kind == "result" and not map_no and not spread and number in ("1", "2"):
        return _photo_pick(teams, posted, "1x2", side, None, odds, f"Match result — {teams[int(number) - 1]}")
    return None


def _selected_button_pick(text, posted, teams):
    picks = _SELECTED_BUTTON.findall(text)
    totals = _TOTAL_BUTTON.findall(text)
    if totals:
        if len(totals) != 1 or any(tag.upper() == "BUTTON" for tag, *_ in picks):
            return None
        price, direction, line, half = totals[0]
        odds, line = num(price), num(line)
        if not 1.01 <= odds <= 30 or line < 0 or abs(line * 4 - round(line * 4)) > 1e-6:
            return None
        selection = f"{direction.title()} {line:g}"
        pick = _photo_pick(teams, posted, "total", direction.lower(), line, odds,
                           f"Half {half}: Total {selection}" if half else selection)
        if half:
            pick["market"]["period"] = f"Half {half}"
        return pick
    if len(picks) != 1:
        return None
    tag, price, number, spread = picks[0]
    odds = num(price)
    if not 1.01 <= odds <= 30:
        return None
    side = "home" if number == "1" else "away"
    if tag.upper() == "BLUE":
        heading = esports_heading(text)
        if not heading or heading[0] != "map_result":
            return None
        map_no = heading[1]
        period = f"Map {map_no}"
        pick = _photo_pick(teams, posted, "map_result", side, map_no, odds,
                           f"{period} result — {teams[int(number) - 1]}")
        pick["market"]["period"] = period
        return pick
    if tag.upper() != "BUTTON":
        return None
    # A selected tab isn't the market; require a standalone heading.
    headings = {re.sub(r"\[\?\]|[^\w ]|\s+A$", "", line, flags=re.I).strip().lower()
                for line in text.splitlines()}
    if spread and (heading := _HANDICAP_HEADING.search(text)):
        pick = _photo_pick(teams, posted, "handicap", side, num(spread), odds, f"{number} ({spread})")
        if heading["quarter"]:
            pick["market"]["period"] = f"Quarter {heading['quarter']}"
        elif heading["sets"]:
            pick["market"].update(period="Match sets", unit="sets")
        return pick
    if not spread:
        winners = {line for line in headings
                   if line == "winner" or re.fullmatch(r"(?:half [12]|set [1-7]) winner", line)}
        if "full time result" in headings:
            winners.add("winner")
        if len(winners) == 1:
            heading = winners.pop()
            if heading == "winner":
                return _photo_pick(teams, posted, "1x2", side, None, odds, "Winner")
            period = heading.removesuffix(" winner").title()
            pick = _photo_pick(teams, posted, "1x2", side, None, odds, f"{period}: Winner")
            pick["market"]["period"] = period
            return pick
    return None


def _alternative_handicap_pick(text, posted, teams):
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    for i, label in enumerate(lines[1:-1], 1):
        if not re.fullmatch(r"Alternative Handicap\s+2[- ]Way", label, I) or _teams(lines[i + 1]) != teams:
            continue
        odds, _ = _photo_odds(text)
        for team, side in zip(teams, ("home", "away")):
            row = re.fullmatch(rf"(?:[X×]\s+)?{re.escape(team)}\s+([+-]{N})(?:\s+({N}))?", lines[i - 1], I)
            if row:
                price = num(row[2]) if row[2] else odds
                if price is not None and 1.01 <= price <= 30:
                    return _photo_pick(teams, posted, "handicap", side, num(row[1]), price, lines[i - 1])
    return None


def _map_result_pick(text, posted, teams, tz_name="Europe/Minsk"):
    market = re.search(r"(?i)\b([1-9]\d*)(?:st|nd|rd|th)\s+map\s+result\b", text)
    odds, selection = _photo_odds(text)
    if not market or not odds or selection not in ("1", "2"):
        return None
    home, away = teams
    side = "home" if selection == "1" else "away"
    number = int(market.group(1))
    period = f"Map {number}"
    return {
        "home": home, "away": away, "event": f"{home} — {away}",
        "market": {"type": "map_result", "side": side, "line": number, "period": period},
        "odds": odds, "event_time": int(posted.timestamp()), "event_time_text": None,
        "time_assumed": True, "selection_text": f"{period} result — {home if side == 'home' else away}",
    }


def _next_goal_pick(text, posted, teams, tz_name="Europe/Minsk"):
    if not re.search(r"(?i)\bnext\s+goal\b", text):
        return None
    home, away = teams
    candidates = []
    for raw in text.splitlines():
        ordinal = re.search(r"(?i)\bto\s+score\s+([1-9]\d*)(?:st|nd|rd|th)\s+goal\b", raw)
        if not ordinal:
            continue
        selected = [
            side for name, side in ((home, "home"), (away, "away"))
            if re.search(rf"(?i)(?<!\w){re.escape(name)}(?!\w)", raw[:ordinal.start()])
        ]
        if len(selected) == 1:
            candidates.append((selected[0], int(ordinal.group(1))))
    if not candidates or len(set(candidates)) != 1:
        return None
    odds, _ = _photo_odds(text)
    if not odds:
        return None
    side, number = candidates[0]
    suffix = "th" if number % 100 in (11, 12, 13) else {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th")
    selected_team = home if side == "home" else away
    when = _when(text, posted, ZoneInfo(tz_name))
    return {
        "home": home, "away": away, "event": f"{home} — {away}",
        "market": {"type": "next_goal", "side": side, "line": number, "period": "Next Goal"},
        "odds": odds, "event_time": when[0], "event_time_text": when[1],
        "time_assumed": when[2], "selection_text": f"{selected_team} to score {number}{suffix} goal",
    }


def _when(text, posted, tz):
    """Returns (epoch or None, raw text or None, assumed: bool)."""
    t = TIME.search(text)
    d = DATE_ISO.search(text)
    ymd = (int(d.group(1)), int(d.group(2)), int(d.group(3))) if d else None
    if not ymd:
        for m in DATE_DM.finditer(text):
            day, mon = int(m.group(1)), int(m.group(2))
            near_time = t and abs(t.start() - m.end()) <= 6
            if 1 <= day <= 31 and 1 <= mon <= 12 and (m.group(3) or near_time):
                y = m.group(3)
                y = (2000 + int(y) if len(y) == 2 else int(y)) if y else posted.year
                ymd = (y, mon, day)
                break
    raw = " ".join(x.group(0) for x in (d, t) if x) or None
    if not t:
        return None, raw, False
    hh, mm = int(t.group(1)), int(t.group(2))
    loc = posted.astimezone(tz)
    try:
        if ymd:
            dt = datetime(ymd[0], ymd[1], ymd[2], hh, mm, tzinfo=tz)
            raw = f"{ymd[2]:02d}.{ymd[1]:02d}.{ymd[0]} {hh:02d}:{mm:02d}"
            return int(dt.timestamp()), raw, False
        dt = loc.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if TOMORROW.search(text):
            dt += timedelta(days=1)
        elif dt < loc - timedelta(hours=3):
            dt += timedelta(days=1)
        return int(dt.timestamp()), f"{hh:02d}:{mm:02d}", True
    except ValueError:
        return None, raw, False

def _sport(text):
    for k, pat in SPORTS.items():
        if re.search(pat, text, I):
            return k
    return None

def _blocks(text):
    blocks, cur = [], None
    head = []
    for line in text.splitlines():
        tm = _teams(line)
        if tm:
            cur = {"teams": tm, "lines": [line]}
            blocks.append(cur)
        elif cur:
            cur["lines"].append(line)
        else:
            head.append(line)
    return head, blocks

_NOISE = re.compile(r"\s*(?:\[\?\]|\btimeout\b|[^\w\s.'&-])(?:\s*(?:\[\?\]|[^\w\s.'&-]))*\s*", I)

_UI_WORDS = {"\u043c\u0430\u0442\u0447", "\u0438\u0441\u0445\u043e\u0434", "\u0441\u0435\u0433\u043e\u0434\u043d\u044f", "\u0437\u0430\u0432\u0442\u0440\u0430", "\u043a\u0438\u0431\u0435\u0440\u0441\u043f\u043e\u0440\u0442", "\u043a\u0430\u0440\u0442\u0430",
             "\u0432\u0441\u0435", "info", "match", "outcome", "today", "tomorrow", "live", "stats", "summary", "popular", "timeout", "odds", "handicap", "total", "bets", "halves", "quarters"}
_DAYWORD = re.compile(r"\u0441\u0435\u0433\u043e\u0434\u043d\u044f|today|\u0437\u0430\u0432\u0442\u0440\u0430|tomorrow|\d{1,2}[./]\d{1,2}[./]\d{2,4}", I)

def _line_parts(line):
    line_c = re.sub(r"\d{1,2}[:.]\d{2}", " ", line)  # round timer / score like 00:42
    parts = [re.sub(r"^(?:\d+\s+)+|(?:\s+\d+)+$", "", p.strip(" .-:")) for p in _NOISE.split(line_c)]
    return [p for p in parts if sum(c.isalpha() for c in p) >= 2]

def _team_like(p):
    w = p.lower().split()
    return (valid_team(p) and len(w) <= 4 and not re.search(r"\d", p)
            and not any(x.strip(".,") in _UI_WORDS for x in w))

def _hc_odds(lines, side, line):
    """Odds of a 'Handicap by maps' block: two rows of two buttons. Labels may be unreadable, so the row is also
    found by elimination (the other row shows the opposite line)."""
    rows = []
    for k, l in enumerate(lines):
        if re.search(r"\u0444\u043e\u0440\u0430|handicap", l, I):
            for r in lines[k + 1:k + 7]:
                od = [num(x) for x in re.findall(r"(?<![\d.,+-])(\d{1,2}[.,]\d{1,2})(?!\d)", r)]
                lb = [num(x) for x in re.findall(r"[+-]\d+[.,]\d+", r)]
                if len(od) == 2:
                    rows.append((od, lb if len(lb) == 2 else None))
            break
    idx = 0 if side == "home" else 1
    for od, lb in rows:
        if lb and abs(lb[idx] - line) < 1e-9:
            return od[idx]
    for n, (od, lb) in enumerate(rows):
        if lb and abs(lb[idx] + line) < 1e-9:
            others = [o for m, (o, _) in enumerate(rows) if m != n]
            if others:
                return others[0][idx]
    return None

def _handicap_caption(text, cap, posted):
    """Caption is just a handicap line ('-10.5'): teams and the picked side come from the 'Handicap <team> (<line>)' buttons."""
    try:
        want = float(cap.replace(",", "."))
    except ValueError:
        return None
    lines = text.splitlines()
    for k, line in enumerate(lines):
        names = [n.strip(" .-") for n in re.findall(r"Handicap\s+([^()\n]+?)(?=\s*(?:\(|Handicap|$))", line, I)]
        if len(names) != 2:
            continue
        block = "\n".join(lines[k:k + 3])
        vals = re.findall(r"\(([+-]?\d+[.,]\d+)\)", block)
        if len(vals) != 2:
            continue
        sgn = lambda v: float(v.replace(",", ".")) if v[0] in "+-" else abs(float(v.replace(",", ".")))  # a lost sign means '+'
        hit = [i for i, v in enumerate(vals) if abs(sgn(v) - want) < 1e-9]
        if len(hit) != 1:
            continue
        side = "home" if hit[0] == 0 else "away"
        odds = None
        for l in lines[k + 1:k + 5]:
            d = [num(x) for x in re.findall(r"(?<![\d.,(+-])(\d{1,2}[.,]\d{1,2})(?![\d)])", l)]
            if len(d) >= 2 and all(1.01 <= x <= 30 for x in d[:2]):
                odds = d[0] if side == "home" else d[1]
                break
        home, away = names
        return {"home": home, "away": away, "event": f"{home} \u2014 {away}",
                "market": {"type": "handicap", "side": side, "line": want, "period": None}, "odds": odds,
                "event_time": int(posted.timestamp()), "event_time_text": None, "time_assumed": True, "selection_text": cap}
    return None

def _grid_pick(text, posted, teams=None):
    """Odds table (Spread / Total / Money, one row per team) where the channel drew a cyan mark over the chosen price.
    The OCR step reports it as 'MARK: col=Total row=2 odds=1.86'."""
    mk = re.search(r"^MARK:\s*(.+)$", text, re.M)
    if not mk:
        return None
    col = re.search(r"col=(\w+)", mk.group(1))
    row = re.search(r"row=(\d)", mk.group(1))
    od = re.search(r"odds=([\d.]+)", mk.group(1))
    if not col or not row or row.group(1) not in ("1", "2"):
        return None
    col, row = col.group(1).lower(), int(row.group(1))
    side = "home" if row == 1 else "away"
    map_scope = re.search(r"(?im)^\s*map\s+([1-9]\d*)\s+winner\s*$", text)
    if not teams:
        explicit = re.search(r"(?im)^\s*(?:SCORE_TEAMS|TEAMS):\s*(.+?)\s*\|\s*(.+?)\s*$", text)
        if explicit:
            names = tuple(map(clean_team_name, explicit.groups()))
            if all(map(valid_team, names)):
                teams = names
    if not teams:
        for line in text.splitlines():
            m = re.match(r"^\W*([^\W\d_][\w .'()-]{1,40}?)\s+\d{1,3}\s+\d{1,3}\s+([^\W\d_][\w .'()-]{1,40}?)\W*$", line)
            if m:
                names = tuple(map(clean_team_name, m.groups()))
                if all(map(valid_team, names)):
                    teams = names
                    break
    if not teams:
        return None
    home, away = teams
    period = None
    L = text.splitlines()
    hd = next((k for k, l in enumerate(L) if re.search(r"\bspread\b|\btotal\b", l, I)), None)
    if hd is not None:  # the table title just above the column headers ('1st Half'), not a banner like 'END OF 1ST QUARTER'
        for l in reversed(L[max(0, hd - 4):hd]):
            half = half_number(l.strip())
            quarter = re.search(r"\b(?:1st|2nd|3rd|4th|first|second)\s+quarter\b", l, I)
            if half or quarter:
                period = f"Half {half}" if half else quarter[0]
                break
    if period is None and not re.search(r"^\s*Game Lines\b", text, I | re.M):
        if not re.search(r"end of", text, I):
            period = _market_period(text)
            if half_number(period):
                period = "unverified half"
    if col == "total":
        t = re.search(r"\bline=(\d{2,3}[.,][05])\b", mk.group(1)) or re.search(
            r"(?<![\d.,+-])(\d{2,3}[.,][05])(?!\d)", text
        )
        if not t:
            return None
        market = {"type": "total", "side": "over" if row == 1 else "under", "line": num(t.group(1)), "period": period}
    elif col in ("spread", "handicap"):
        t = re.search(r"(?<![\d.])([+-]\d{1,2}[.,]\d)", text)
        if not t:
            return None
        v = num(t.group(1))  # the first signed value belongs to the home row
        market = {"type": "handicap", "side": side, "line": v if row == 1 else -v, "period": period}
    elif col in ("money", "moneyline", "1x2", "winner"):
        if col == "winner" and map_scope:
            number = int(map_scope.group(1))
            market = {"type": "map_result", "side": side, "line": number, "period": f"Map {number}"}
        else:
            market = {"type": "1x2", "side": side, "line": None, "period": period}
    else:
        return None
    return {"home": home, "away": away, "event": f"{home} \u2014 {away}", "market": market,
            "odds": num(od.group(1)) if od else None, "event_time": int(posted.timestamp()), "event_time_text": None,
            "time_assumed": True, "selection_text": "marked on the screenshot"}

_SHORT = {"P1": "1", "\u041f1": "1", "1": "1", "W1": "1", "P2": "2", "\u041f2": "2", "2": "2", "W2": "2", "X": "X", "\u0425": "X",
          "1X": "1X", "1\u0425": "1X", "X2": "X2", "\u04252": "X2", "12": "12"}

def _shorthand_pick(text, cap, posted):
    """Caption is a market code ('P1', '\u041f2', 'X', '1X'...): the outcome of the full-time result / double chance.
    Teams come from the left / right names in the match header, odds from the highlighted button or the odds row."""
    key = _SHORT.get(cap.strip().upper().replace(" ", ""))
    if not key:
        return None
    mt = re.search(r"^TEAMS:\s*(.+?)\s*\|\s*(.+?)\s*$", text, re.M)
    if not mt:
        return None
    home, away = map(clean_team_name, mt.groups())
    if not (valid_team(home) and valid_team(away)):
        return None
    if key == "1":
        market = {"type": "1x2", "side": "home", "line": None, "period": None}
    elif key == "2":
        market = {"type": "1x2", "side": "away", "line": None, "period": None}
    elif key == "X":
        market = {"type": "1x2", "side": "draw", "line": None, "period": None}
    else:
        market = {"type": "dc", "side": key, "line": None, "period": None}
    odds = None
    mb = re.search(r"^BLUE:\s*odds=([\d.]+)", text, re.M)
    if mb:
        odds = float(mb.group(1))
    elif key in ("1", "2"):
        mo = re.search(r"^ODDS:\s*([\d.]+|\?)\s*\|\s*([\d.]+|\?)\s*$", text, re.M)
        if mo:
            v = mo.group(1 if key == "1" else 2)
            odds = float(v) if v != "?" else None
    return {"home": home, "away": away, "event": f"{home} \u2014 {away}", "market": market, "odds": odds,
            "event_time": int(posted.timestamp()), "event_time_text": None, "time_assumed": True, "selection_text": cap}

_WIN = re.compile(r"(?:\u041f\u043e\u0431\u0435\u0434\u0438\u0442\u0435\u043b\u044c|\u0418\u0441\u0445\u043e\u0434|winner|moneyline)[^,\n]*,\s*([^\d\n]+?)\s+(\d{1,2}[.,]\d{1,3})\s*$", I | re.M)
_BETLINE = re.compile(r"^(.*?[^\W\d_].*?)[ \t]+(\d{1,2}[.,]\d{2,3})[ \t]*$", re.M)
_BETWORDS = re.compile(r"\u043f\u043e\u0431\u0435\u0434\u0438\u0442\u0435\u043b\u044c|\u0438\u0441\u0445\u043e\u0434|\u0442\u043e\u0442\u0430\u043b|\u0444\u043e\u0440\u0430|winner|total|handicap|\bover\b|\bunder\b|\u0431\u043e\u043b\u044c\u0448\u0435|\u043c\u0435\u043d\u044c\u0448\u0435|moneyline", I)
_CLOCK = re.compile(r"(?<![\d:])\d{1,3}\s*:\s*\d{1,3}(?![\d:])")  # live clock 58:45 or live score 3 : 4

def _slip_winner(text, posted):
    """Live bet slip without a caption: a header 'clock  Home - Away  x' above a line like
    'Winner (incl. OT), Away  3.47' or 'Total (incl. OT), Under 180.5  2.64'."""
    bet = None
    for m in _BETLINE.finditer(text):
        if _BETWORDS.search(m.group(1)) and 1.01 <= num(m.group(2)) <= 1000 and not m.group(1).startswith("ODDS"):
            bet = m
            break
    if bet:
        body, odds, bet_text = bet.group(1).strip(), num(bet.group(2)), bet.group(0).strip()
    else:  # the odds sit in a coloured button and OCR did not put them on the market line: take them from the image hints
        body = bet_text = None
        for l in text.splitlines():
            if _BETWORDS.search(l) and not l.startswith(("ODDS", "MARK", "BLUE", "TEAMS")) and (
                    re.search(r"\d", l) or re.search(r"\u043f\u043e\u0431\u0435\u0434\u0438\u0442\u0435\u043b\u044c|winner|moneyline", l, I)):
                body = bet_text = l.strip()
                break
        if not body:
            return None
        odds = None
        mb = re.search(r"^BLUE:\s*odds=([\d.]+)", text, re.M)
        if mb:
            odds = float(mb.group(1))
        else:
            mo = re.search(r"^ODDS:\s*([\d.]+|\?)\s*\|\s*([\d.]+|\?)\s*$", text, re.M)
            if mo:
                v = mo.group(2) if mo.group(2) != "?" else mo.group(1)
                odds = float(v) if v != "?" else None
        if not odds or not (1.01 <= odds <= 1000):
            return None
    home = away = None
    teams_line = False
    all_lines = text.splitlines()
    ordered = [l[4:].strip() for l in all_lines if l.startswith("HDR:")] + [l for l in all_lines if not l.startswith("HDR:")]  # tolerant OCR copy first
    for line in ordered:
        sp = re.search(r"\s[-\u2013\u2014]\s", line)
        if not sp or line.strip() == bet_text or not (_CLOCK.search(line[:sp.start()]) or re.search(r"\s[x\u00d7\u2715\u2716]\s*$", line)):
            continue
        teams_line = True
        left = _CLOCK.sub(" ", line[:sp.start()])
        right = re.sub(r"(?:\s+(?:[^\w\s]|[xX\u0445\u0425\u00d7\u2715\u2716]))+\s*$", "", line[sp.end():]).strip(" .,|")  # trailing close icon read as x / = / etc.
        lp = [p_.strip(" .-") for p_ in _NOISE.split(left) if sum(c.isalpha() for c in p_) >= 2]
        home = lp[-1] if lp else None
        away = right if sum(c.isalpha() for c in right) >= 2 else None
        break
    def _script(n):
        return "cyr" if re.search(r"[\u0400-\u04FF]", n or "") else ("lat" if re.search(r"[A-Za-z]", n or "") else None)
    def _junk(n, other):
        return bool(n and other and _script(other) == "cyr" and _script(n) == "lat" and re.search(r"(?<=[A-Za-z])\d|\d(?=[A-Za-z])", n))
    if _junk(home, away):
        home = None
    elif _junk(away, home):
        away = None
    if not teams_line:
        others = [l for l in text.splitlines() if l.strip() and l.strip() != bet_text]
        live = any(_CLOCK.search(l) and not re.search(r"ODDS:", l) for l in others)
        if not live or any(SEP.search(l) for l in others):
            return None  # not a live bet slip (or a normal 'A v B' post): leave it to the normal parser
    hint = None
    wm = re.search(r"(?:\u041f\u043e\u0431\u0435\u0434\u0438\u0442\u0435\u043b\u044c|\u0418\u0441\u0445\u043e\u0434|winner|moneyline)[^,]*,\s*(.+)$", body, I)
    if wm:
        pick = wm.group(1).strip(" .,-")
        def same(a, b):
            return bool(a and b and (a.lower() in b.lower() or b.lower() in a.lower()))
        if sum(c.isalpha() for c in pick) < 2:
            return None
        if same(pick, away):
            side, away = "away", away or pick
        elif same(pick, home):
            side = "home"
        elif home and away:
            return None
        else:
            side, home = "home", (home or pick)
        market = {"type": "1x2", "side": side, "line": None, "period": None}
    else:
        market = _market(body, home, away)
        if not market:
            return None
        if market.get("type") == "total" and re.search(r"\u0432\u043a\u043b\.?\s*[O\u041e0]T|incl\.?\s*OT", body, I) and (market.get("line") or 0) > 100:
            hint = "basketball"
    return {"home": home, "away": away, "event": f"{home or '?'} \u2014 {away or '?'}", "market": market, "odds": odds,
            "event_time": int(posted.timestamp()), "event_time_text": None, "time_assumed": True,
            "selection_text": bet_text, "sport_hint": hint}

def _slip_result_odds(lines, home, away, market):
    labels = [line for line in lines if re.search(r"\b(double chance|dc|dnb|draw no bet)\b|\u0434\u0432\u043e\u0439\u043d\u043e\u0439 \u0448\u0430\u043d\u0441|\u0431\u0435\u0437 \u043d\u0438\u0447\u044c\u0435\u0439", line, I)]

    def same_pick(row):
        candidate = _market(row, home, away)
        if candidate and candidate["type"] == market["type"] and candidate["side"] == market["side"]:
            return True
        candidate = _market("\n".join(labels + [row]), home, away)
        return bool(candidate and candidate["type"] == market["type"] and candidate["side"] == market["side"])

    for i, line in enumerate(lines):
        price = re.search(r"(?<![\d.,])(\d{1,3}[.,]\d{1,3})\s*$", line)
        if price:
            odds = num(price.group(1))
            if 1.01 <= odds <= 1000 and same_pick(line[:price.start()].strip()):
                return round(odds, 3)
        if same_pick(line):
            for next_line in lines[i + 1:i + 2]:
                standalone = re.fullmatch(r"\s*(\d{1,3}[.,]\d{1,3})\s*", next_line)
                if standalone:
                    odds = num(standalone.group(1))
                    if 1.01 <= odds <= 1000:
                        return round(odds, 3)
    return _odds("\n".join(lines))

def _slip_result_market(text, posted, tz, caption):
    """Handle result-market picks placed above the matchup in slip OCR."""
    head, blocks = _blocks(text)
    if not head or not blocks:
        return None
    head_text = "\n".join(head)
    for block in blocks:
        home, away = block["teams"]
        market = _market(head_text, home, away)
        if not market or market["type"] not in ("dc", "dnb"):
            continue
        odds = _slip_result_odds(head, home, away, market)
        when = _when("\n".join((caption or "", block["lines"][0])), posted, tz)
        selection_text = next((line.strip() for line in head
                               if (pick := _market(line, home, away)) and pick["type"] == market["type"]
                               and (market["side"] is None or pick["side"] == market["side"])), None)
        if not selection_text:
            selection_text = next((line.strip() for line in head if _BETWORDS.search(line) or re.search(r"double chance|draw no bet|dnb", line, I)), None)
        return {"home": home, "away": away, "event": f"{home} — {away}", "market": market, "odds": odds,
                "event_time": when[0], "event_time_text": when[1], "time_assumed": when[2],
                "selection_text": selection_text}
    return None

def _caption_pick(text, caption, posted, tz_name="Europe/Minsk"):
    """Post = screenshot of a match + a short caption naming the picked team (e.g. 'ACES').
    Layout A: both teams on one OCR line ('Team ACES [?] [?] FORZE Reload').
    Layout B: teams on two consecutive lines ('Nice Try' / 'GenOne')."""
    raw_cap = (caption or "").strip()
    cap = re.sub(r"\s+", " ", re.sub(r"[^\w\s.'&+-]", " ", raw_cap)).strip()  # drop emoji and decorations like  Team X
    if not cap or len(cap) > 40 or "\n" in cap:
        return None
    hline = None
    mh = re.match(r"^(.*?[^\W\d_].*?)\s+([+-]\d+(?:[.,]\d+)?)$", cap)  # 'Revise +1.5': team + handicap line
    if mh:
        cap, hline = mh.group(1).strip(), float(mh.group(2).replace(",", "."))
    if sum(c.isalpha() for c in cap) < 2 and not re.fullmatch(r"[+-]?\d+(?:[.,]\d+)?", cap):
        return None
    sp = _shorthand_pick(text, cap, posted)
    if sp:
        return sp
    if re.fullmatch(r"[+-]?\d+(?:[.,]\d+)?", cap):
        return _handicap_caption(text, cap, posted)
    pat = re.compile(rf"(?<!\w){re.escape(cap)}(?!\w)", I)
    lines = text.splitlines()
    if lines and lines[0].strip() == raw_cap:  # the first line is the caption itself, not part of the screenshot
        lines[0] = ""
    found = None
    for i, line in enumerate(lines):  # layout A
        parts = _line_parts(line)
        if len(parts) == 2 and sum(bool(pat.search(p)) for p in parts) == 1:
            found = (parts[0], parts[1], "home" if pat.search(parts[0]) else "away", i)
            break
    if not found:  # layout A2: 'Team Synapse InterActive PH' - both names in one text run, the picked one at an edge
        for i, line in enumerate(lines):
            for part in _line_parts(line):
                m = pat.search(part)
                if not m or len(part.split()) > 7 or re.search(r"\d", part):
                    continue
                before, after = part[:m.start()].strip(" .-"), part[m.end():].strip(" .-")
                if after and not before and sum(c.isalpha() for c in after) >= 2:
                    found = (part[m.start():m.end()], after, "home", i)
                elif before and not after and sum(c.isalpha() for c in before) >= 2:
                    found = (before, part[m.start():m.end()], "away", i)
                if found:
                    break
            if found:
                break
    if not found:  # layout B
        for i, line in enumerate(lines):
            parts = _line_parts(line)
            if len(parts) == 1 and pat.search(parts[0]) and _team_like(parts[0]):
                for j, order in ((i + 1, "home"), (i - 1, "away")):
                    if 0 <= j < len(lines):
                        nb = _line_parts(lines[j])
                        if len(nb) == 1 and _team_like(nb[0]) and not pat.search(nb[0]):
                            found = (parts[0], nb[0], "home", i) if order == "home" else (nb[0], parts[0], "away", i)
                            break
                if found:
                    break
    if not found:  # layout C: only the picked team was readable; the side comes from where the unreadable [?] sits
        for i, line in enumerate(lines):
            parts = _line_parts(line)
            hit = [p for p in parts if pat.search(p) and _team_like(p)]
            if len(hit) != 1:
                continue
            k = line.find(hit[0])
            before, after = line[:k], line[k + len(hit[0]):]
            if "[?]" in before and "[?]" not in after:
                found = (None, hit[0], "away", i)
            elif "[?]" in after and "[?]" not in before:
                found = (hit[0], None, "home", i)
            if found:
                break
    if not found:
        return None
    home, away, side, i = found
    odds = None
    mo = re.search(r"^ODDS:\s*([\d.]+|\?)\s*\|\s*([\d.]+|\?)\s*$", text, re.M)
    if mo:
        v = mo.group(1 if side == "home" else 2)
        odds = float(v) if v != "?" else None
    else:
        dec = []
        for l in lines[i + 1:]:
            for m in re.finditer(r"(?<![\d:.,])(\d{1,2}[.,]\d{1,2})(?![\d:])", l):
                if 1.01 <= num(m.group(1)) <= 30:
                    dec.append(num(m.group(1)))
        if len(dec) >= 2:
            odds = dec[0] if side == "home" else dec[1]  # a single number is ambiguous: left unknown
    ts, ttext, assumed = int(posted.timestamp()), None, True
    if _DAYWORD.search(text) and TIME.search(text):  # "Today, 21:00" / "20.11.2026 21:00" printed on the screenshot
        w = _when(text, posted, ZoneInfo(tz_name))
        if w[0]:
            ts, ttext, assumed = w[0], w[1], w[2] and not re.search(r"\u0441\u0435\u0433\u043e\u0434\u043d\u044f|today|\u0437\u0430\u0432\u0442\u0440\u0430|tomorrow", text, I)
    market = {"type": "1x2", "side": "home" if side == "home" else "away", "line": None, "period": None}
    if hline is not None:
        market = {"type": "handicap", "side": market["side"], "line": hline, "period": None}
        odds = _hc_odds(lines, market["side"], hline)  # the 1/2 odds line belongs to the match winner, not to the handicap
    return {"home": home, "away": away, "event": f"{home or '?'} \u2014 {away or '?'}",
            "market": market, "odds": odds,
            "event_time": ts, "event_time_text": ttext, "time_assumed": assumed, "selection_text": cap}

def _slip_total(text, posted, tz, caption, *, focused_only=False):
    # The selection, label and participants must belong to the same slip, not the live odds grid.
    for m in _SLIP_TOTAL.finditer(text):
        if focused_only and not m["focused"]:
            continue
        if m["odds"] and not 1.01 <= num(m["odds"]) <= 1000:
            continue
        pair = _teams(m["teams"])
        if pair:
            h, a = pair
            dt, label, assumed = _when(caption or "", posted, tz)
            selection = f"{m['side']} {m['line']}"
            market = _market(selection, h, a)
            if m["half"]:
                market["period"] = f"Half {half_number(m['half'])}"
            return {"home": h, "away": a, "event": f"{h} — {a}", "market": market,
                    "odds": num(m["odds"]) if m["odds"] else None, "event_time": dt,
                    "event_time_text": label, "time_assumed": assumed, "selection_text": selection}
    return None


_SLIP_RESULT = re.compile(
    r"(?im)^[ \t]*(?:(?P<focused>SLIP:)[ \t]*|(?:[x×✕]+|\[\?\])[ \t]+)?(?P<pick>[^\n]+?)(?:[ \t]+@?(?P<odds>\d+[.,]\d+))?[ \t]*\n"
    r"(?:[ \t]*@?(?P<below>\d+[.,]\d+)[ \t]*\n)?"
    r"[ \t]*(?:(?P<double_chance>double[ \t]+chance)|full[ \t-]*time[ \t]+result|match[ \t]+(?:result|winner))"
    r"[ \t]*\n[ \t]*(?P<teams>[^\n]+)")
_SLIP_HANDICAP = re.compile(
    rf"(?im)^[ \t]*(?P<focused>SLIP:)[ \t]*(?:[x×✕хХ]+[ \t]+)?(?P<pick>[^\n]+?)[ \t]+(?P<odds>{N})[ \t]*\n"
    r"[ \t]*(?P<label>(?:(?:(?:1st|2nd|first|second)[ \t]+half[ \t]+)?3[- ]way[ \t]+handicap|"
    r"asian[ \t]+handicap[ \t]+in[- ]play))[ \t]*\n[ \t]*(?P<teams>[^\n]+)"
)
_SLIP_NEXT_GOAL = re.compile(
    rf"^[ \t]*SLIP:[ \t]*(?:[x×✕х][ \t]+)?(?P<choice>[^\n]+?)[ \t]+@?(?P<odds>{N})[ \t]*\n"
    r"[ \t]*Next[ \t]+Goal[ \t]*\n[ \t]*(?P<teams>[^\n]+)", I | re.M,
)


def _slip_next_goal(text, posted):
    matches = list(_SLIP_NEXT_GOAL.finditer(text))
    if len(matches) != 1:
        return None
    slip = matches[0]
    teams = _teams(slip["teams"])
    odds = num(slip["odds"])
    if not teams or not 1.01 <= odds <= 1000:
        return None
    choice = slip["choice"].strip()
    selected = re.fullmatch(
        r"(?:no|(?P<team>.+?)\s+to\s+score)\s+(?P<goal>[1-9]\d*)(?:st|nd|rd|th)\s+goal", choice, I,
    )
    if not selected:
        return None
    side = "none"
    if name := selected["team"]:
        sides = [side for team, side in zip(teams, ("home", "away")) if team.casefold() == name.casefold()]
        if len(sides) != 1:
            return None
        side = sides[0]
    pick = _photo_pick(teams, posted, "next_goal", side, int(selected["goal"]), odds, choice)
    pick["market"]["period"] = "Next Goal"
    pick["sport_hint"] = "football"
    return pick


def _slip_result(text, *, focused_only=False):
    """Read a result pick and its price from the same slip."""
    for m in _SLIP_RESULT.finditer(text):
        if focused_only and not m["focused"]:
            continue
        pair = _teams(m["teams"])
        price = m["odds"] or m["below"]
        if not pair or (price and not 1.01 <= num(price) <= 1000):
            continue
        h, a = pair
        choice = m["pick"].strip().casefold()
        if m["double_chance"]:
            if not m["focused"]:
                continue
            market = _market(f"{choice}\nDouble Chance", h, a)
            if not market or market["type"] != "dc" or not market["side"]:
                continue
            return {"home": h, "away": a, "event": f"{h} — {a}", "odds": num(price) if price else None,
                    "market": market, "event_time": None, "event_time_text": None, "time_assumed": False,
                    "selection_text": m["pick"].strip()}
        if choice in ("draw", "x", "ничья"):
            side = "draw"
        else:
            # OCR may spell the selection and the fixture line slightly differently.
            near = [SequenceMatcher(None, choice, name.casefold()).ratio() >= 0.85 for name in (h, a)]
            side = ("home" if near[0] else "away") if near[0] != near[1] else None
        if side:
            return {"home": h, "away": a, "event": f"{h} — {a}", "odds": num(price) if price else None,
                    "market": {"type": "1x2", "side": side, "line": None, "period": None},
                    "event_time": None, "event_time_text": None, "time_assumed": False,
                    "selection_text": m["pick"].strip()}
    return None


def _slip_handicap(text):
    """Read only explicitly tagged handicap slips; their rules stay distinct."""
    m = _SLIP_HANDICAP.search(text)
    if not m:
        return None
    pair = _teams(m["teams"])
    price = num(m["odds"])
    if not pair or not 1.01 <= price <= 1000:
        return None

    pick = m["pick"].strip()
    score = None
    score_match = re.match(r"^\((\d{1,2})\s*[-:]\s*(\d{1,2})\)\s*", pick)
    if score_match:
        score = {"home": int(score_match[1]), "away": int(score_match[2])}
        pick = pick[score_match.end():].strip()
    selection = re.fullmatch(
        rf"(?P<team>.+?)\s+(?P<line>[+-]?{N}(?:\s*,\s*[+-]?{N})?)", pick
    )
    if not selection:
        return None
    team = selection["team"].strip()
    matches = [SequenceMatcher(None, team.casefold(), name.casefold()).ratio() for name in pair]
    if max(matches) < 0.82 or abs(matches[0] - matches[1]) < 1e-9:
        return None
    side = "home" if matches[0] > matches[1] else "away"

    values = [num(value) for value in re.findall(rf"[+-]?{N}", selection["line"])]
    if len(values) == 2 and (abs(abs(values[0] - values[1]) - 0.5) > 1e-9
                             or any(abs(value * 2 - round(value * 2)) > 1e-9 for value in values)):
        return None
    if len(values) not in (1, 2):
        return None
    line = sum(values) / len(values)
    label = m["label"].casefold()
    if "3-way" in label or "3 way" in label:
        half = re.search(r"\b(1st|first|2nd|second)\s+half\b", label)
        period = f"Half {1 if half[1] in ('1st', 'first') else 2}" if half else None
        market = {"type": "handicap_eu", "side": side, "line": line, "period": period}
    else:
        market = {"type": "handicap", "side": side, "line": line, "period": "in-play"}
        if len(values) == 2:
            market["split_lines"] = values
        if score is not None:
            market["score"] = score
    home, away = pair
    return {"home": home, "away": away, "event": f"{home} — {away}", "odds": price,
            "market": market, "event_time": None, "event_time_text": None, "time_assumed": False,
            "selection_text": m["pick"].strip()}


def esports_status_teams(text):
    rows = re.findall(
        r"^([^\n|?]+?)[ \t]+(?:(?:\[\?\]|[1iIoо●])[ \t]+)?(?:LIVE|Timeout)[ \t]+([^\n|?]+)$", text, I | re.M,
    )
    pairs = {tuple(map(clean_team_name, row)) for row in rows}
    pairs = {pair for pair in pairs if all(map(valid_team, pair)) and pair[0].casefold() != pair[1].casefold()}
    return pairs.pop() if len(pairs) == 1 else None


def _focused_photo_pick(text, posted, tz, source):
    if source == "SLIP":
        return (_slip_total(text, posted, tz, None, focused_only=True)
                or _slip_result(text, focused_only=True) or _slip_handicap(text) or _slip_next_goal(text, posted))
    rows = re.findall(r"^SCORE_TEAMS:[ \t]*([^|\n]+)\|([^|\n]+)$", text, I | re.M)
    teams = {tuple(map(clean_team_name, row)) for row in rows}
    if not teams and source == "ESPORTS_BUTTON" and (pair := esports_status_teams(text)):
        teams = {pair}
    if len(teams) == 1:
        pair = teams.pop()
        if pair[0].casefold() == pair[1].casefold() or not all(map(valid_team, pair)):
            return None
        if source == "ESPORTS_BUTTON":
            return _esports_button_pick(text, posted, pair)
        if source == "SET_WINNER_BUTTON":
            picks = _SET_WINNER_BUTTON.findall(text)
            if len(picks) != 1:
                return None
            price, number, set_no = picks[0]
            odds = num(price)
            if not 1.01 <= odds <= 30:
                return None
            period = f"Set {set_no}"
            pick = _photo_pick(pair, posted, "1x2", "home" if number == "1" else "away", None, odds,
                               f"{period}: Winner")
            pick["market"]["period"] = period
            return pick
        if source == "DOUBLE_CHANCE_BUTTON":
            picks = _DOUBLE_CHANCE_BUTTON.findall(text)
            if (len(picks) != 1
                    or not re.search(r"(?im)^[ \t]*Double Chance[ \t]*$", text)):
                return None
            price, side = picks[0]
            odds = num(price)
            if not 1.01 <= odds <= 30:
                return None
            description = {
                "1X": f"{pair[0]} or Draw",
                "X2": f"Draw or {pair[1]}",
                "12": f"{pair[0]} or {pair[1]}",
            }[side.upper()]
            return _photo_pick(pair, posted, "dc", side.upper(), None, odds, description)
        return _selected_button_pick(text, posted, pair)
    return None


def is_photo_result(text):
    """Recognize a table-tennis scoreboard without a confirmed selection."""
    return bool(not _PHOTO_SELECTION.search(text) and _TABLE_TENNIS.search(text)
                and _SET_STATUS.search(text) and _SET_SCOREBOARD.search(text))


def _caption_esports_result(text, caption, posted):
    rows = _ESPORTS_RESULT_TABLE.findall(text)
    if len(rows) != 1 or not caption or ACCA.search(caption) or RECAP.search(caption):
        return None
    choice = re.fullmatch(r"(?:pick[ \t]*:[ \t]*)?([^\n@|]+?)[ \t]+@?[ \t]*(\d{1,2}[.,]\d{1,3})",
                          caption.strip(), I)
    if not choice:
        return None
    home, home_odds, away, away_odds = rows[0]
    teams = tuple(map(clean_team_name, (home, away)))
    if not all(map(valid_team, teams)) or teams[0].casefold() == teams[1].casefold():
        return None
    label = " ".join(choice[1].split()).casefold()
    price = num(choice[2])
    odds = tuple(map(num, (home_odds, away_odds)))
    if not all(1.01 <= value <= 30 for value in odds):
        return None
    sides = [i for i, team in enumerate(teams) if team.casefold() == label and odds[i] == price]
    if len(sides) != 1:
        return None
    index = sides[0]
    return _photo_pick(teams, posted, "1x2", ("home", "away")[index], None, price, teams[index])


def _caption_handicap_table(text, caption, posted):
    selection = re.fullmatch(rf"[+-]{N}", (caption or "").strip().replace("−", "-"))
    rows = _HANDICAP_TABLE.findall(text)
    teams = re.findall(r"^SCORE_TEAMS:[ \t]*([^|\n]+)\|([^|\n]+)$", text, I | re.M)
    if not selection or len(rows) != 1 or len(teams) != 1:
        return None
    pair = tuple(map(clean_team_name, teams[0]))
    if not all(map(valid_team, pair)) or pair[0].casefold() == pair[1].casefold():
        return None
    home, home_price, away, away_price = map(num, rows[0])
    if home != -away or not home or not all(1.01 <= price <= 30 for price in (home_price, away_price)):
        return None
    chosen = num(selection[0])
    for side, line, price in (("home", home, home_price), ("away", away, away_price)):
        if chosen == line:
            return _photo_pick(pair, posted, "handicap", side, line, price, f"{line:+g}")
    return None


def parse(text, posted, tz_name="Europe/Minsk", caption=None):
    """Returns a list of tip dicts (empty when the post has no bet)."""
    text = text or ""
    tz = ZoneInfo(tz_name)
    focused = focused_photo_source(text)
    if focused in ("ESPORTS_BUTTON", "ESPORTS_RESULT_TABLE"):
        # Navigation ("Экспресс") and recap footers are outside the confirmed tile.
        pick = (_focused_photo_pick(text, posted, tz, focused) if focused == "ESPORTS_BUTTON"
                else _caption_esports_result(text, caption, posted))
        return [dict(pick, sport="esports", stake=None, conditions=None, is_acca=False,
                     legs=[], missing=["stake"])] if pick else []
    sport = _sport(text)
    if focused == "HANDICAP_TABLE":
        pick = _caption_handicap_table(text, caption, posted) if sport == "basketball" else None
        return [dict(pick, sport=sport, stake=None, conditions=None, is_acca=False,
                     legs=[], missing=["stake"])] if pick else []
    if sport == "esports" and ESPORTS_TOTAL_MAPS.search(text) and not _PHOTO_SELECTION.search(text):
        return []  # A market heading may belong to an unselected table beside the actual pick.
    stake = STAKE.search(text)
    stake = re.sub(r"\s+", " ", stake.group(1)).strip() if stake else None
    conds = "; ".join(c.group(0).strip() for c in COND.finditer(text)) or None
    is_acca = bool(ACCA.search(text))
    if focused and (is_acca or focused != "HANDICAP" and RECAP.search(text)):
        return []
    combined_odds = None
    if is_acca:
        pick_lines = []
        for line in text.splitlines():
            summary = _ACCA_ODDS.fullmatch(line)
            if summary:
                combined_odds = combined_odds or _odds("@" + summary[1])
            else:
                pick_lines.append(line)
        text = "\n".join(pick_lines)
    head, blocks = _blocks(text)
    legs = []
    cap_n = re.sub(r"\s+", " ", re.sub(r"[^\w\s.'&+-]", " ", (caption or ""))).strip()
    pre = _focused_photo_pick(text, posted, tz, focused) if focused else None
    if focused and not (pre and pre.get("odds")):
        return []
    if not pre and cap_n:  # caption like 'P1' decides the pick on its own
        pre = _shorthand_pick(text, cap_n, posted)
    if not pre and not is_acca:
        pre = _slip_total(text, posted, tz, caption) or _slip_result(text) or _slip_handicap(text)
    if not pre and not is_acca:
        pre = _slip_result_market(text, posted, tz, caption)
    pre = pre or _slip_winner(text, posted)  # bet slip 'Winner (incl. OT), Team 3.47'
    for b in ([] if pre else blocks):
        seg = "\n".join(b["lines"])
        h, a = b["teams"]
        mk = _market(seg, h, a)
        slip_odds = None
        if not mk:  # bet slip: market line ('Under 5.5', 'Match Goals') stands above the teams line
            hd = "\n".join(l for l in head[-5:] if re.search(r"\b(over|under|total|handicap|btts|both teams)\b|match goals|\u0442\u043e\u0442\u0430\u043b", l, I))
            mk = _market(hd, h, a)
            if mk and mk.get("line") is not None:
                for d in re.findall(r"(?<![\d.,+-])(\d{1,2}[.,]\d{1,2})(?!\d)", hd):
                    if abs(num(d) - mk["line"]) > 1e-9 and 1.01 <= num(d) <= 30:
                        slip_odds = num(d)
                        break
            if mk and slip_odds is None:  # odds sit at the right end of the slip row; OCR's positional pass finds them
                mo = re.search(r"^ODDS:\s*([\d.]+|\?)\s*\|\s*([\d.]+|\?)\s*$", text, re.M)
                if mo:
                    v = mo.group(2) if mo.group(2) != "?" else mo.group(1)
                    slip_odds = float(v) if v != "?" else None
        when = _when(seg, posted, tz) if TIME.search(seg) else _when("\n".join(head), posted, tz)
        legs.append({"home": h, "away": a, "event": f"{h} \u2014 {a}", "market": mk, "odds": _odds(seg) or slip_odds,
                     "event_time": when[0], "event_time_text": when[1], "time_assumed": when[2],
                     "selection_text": next((l.strip() for l in b["lines"] if _market(l, h, a)), None)})
    if not blocks and not pre:
        mk = _market(text, None, None)
        if mk:
            when = _when(text, posted, tz)
            legs.append({"home": None, "away": None, "event": None, "market": mk, "odds": _odds(text),
                         "event_time": when[0], "event_time_text": when[1], "time_assumed": when[2],
                         "selection_text": next((l.strip() for l in text.splitlines() if _market(l, None, None)), None)})
    if pre:
        legs = [pre]
    legs = [l for l in legs if l["market"] and (l["home"] or l["odds"])]
    if not legs and not RECAP.search(text):
        gp = _grid_pick(text, posted)
        if gp:
            legs = [gp]
    if not legs and not RECAP.search(text):
        sw = _slip_winner(text, posted)
        if sw:
            legs = [sw]
    if not legs and caption and not RECAP.search(text):
        pick = _caption_pick(text, caption, posted, tz_name)
        if pick:
            legs = [pick]
    if not legs or (RECAP.search(text) and not any(l["odds"] for l in legs)):
        return []
    sport = sport or next((l.get("sport_hint") for l in legs if l.get("sport_hint")), None)
    base = {"sport": sport, "stake": stake, "conditions": conds}
    if len(legs) > 1 and is_acca:
        tot = combined_odds or _odds("\n".join(line for line in head if not _market(line, None, None)))
        calc = None
        if not tot and all(l["odds"] for l in legs):
            calc = 1.0
            for l in legs:
                calc *= l["odds"]
        tip = dict(base, is_acca=True, legs=legs, odds=tot or (round(calc, 2) if calc else None), odds_computed=bool(calc),
                   event=" + ".join(l["event"] or "?" for l in legs), market=None,
                   event_time=min([l["event_time"] for l in legs if l["event_time"]] or [None]) if any(l["event_time"] for l in legs) else None)
        tips = [tip]
    else:
        tips = [dict(base, is_acca=False, legs=[], **l) for l in legs]
    for t in tips:
        t["missing"] = [k for k in ("sport", "event", "event_time", "odds", "stake") if not t.get(k)]
    return tips
