"""Stage 5: work out a tip's outcome from a confirmed final score.
Rules (shown to the user in the README):
- Football and hockey markets settle on regular time. If the final score includes extra time,
  overtime or a shootout, the outcome is unknown (the regular-time score is not in the free data).
- Basketball and American football include overtime, as bookmakers usually do.
- Quarter lines (2.25, -0.75 ...) split the stake in two halves: half win / half loss.
- Football half totals and 1X2 use the scores for the selected half.
- Volleyball match and set winners use completed SofaScore set scores only.
- Football first-half three-way handicap team picks use the halftime score.
- Handball handicaps use the final match score; table-tennis handicaps require an explicit match-set scope.
- Other period markets, corners, cards and team totals stay unknown.
- Cancelled or postponed events: void.
- Esports settle on the series score (maps won): match winner, total maps and maps handicap.
  Map/round handicaps use the confirmed score for that map, never the series score.
  A map winner uses the confirmed result for that map, never the series score.
"""
import math
import re
from tipparse import esports_map_number, half_number

REGULAR_TIME = {"football", "hockey", None}
AUTO_SPORTS = {"football", "hockey", "basketball", "american_football", "baseball", "esports", "volleyball",
               "handball", "table_tennis", None}
HALF_MARKETS = {"total", "1x2"}
ESPORTS_SERIES = {"1x2": "1x2", "map_handicap": "handicap", "map_total": "total"}
SERIES_MAPS = "Series maps"

def _lines(line):
    if round(line * 4) % 2:
        return [line - 0.25, line + 0.25]
    return [line]

def _handicap_lines(market, line):
    split_lines = market.get("split_lines")
    if split_lines is None:
        return _lines(line)
    if (not isinstance(split_lines, (list, tuple)) or len(split_lines) != 2
            or any(type(value) not in (int, float) or not math.isfinite(value) for value in split_lines)):
        return None
    if (any(abs(value * 2 - round(value * 2)) > 1e-9 for value in split_lines)
            or abs(abs(split_lines[0] - split_lines[1]) - 0.5) > 1e-9
            or abs(sum(split_lines) / 2 - line) > 1e-9):
        return None
    return list(split_lines)

def _one(x):
    return "win" if x > 1e-9 else "loss" if x < -1e-9 else "push"

def _merge(parts):
    s = set(parts)
    if len(s) == 1:
        return parts[0]
    if s == {"win", "push"}:
        return "half_win"
    if s == {"loss", "push"}:
        return "half_loss"
    return "unknown"


def _full_match_period(period):
    if period is None or (isinstance(period, str) and not period.strip()):
        return True
    if not isinstance(period, str):
        return False
    normalized = re.sub(r"[_-]+", " ", period.strip().casefold())
    return normalized in {"match", "full match", "full time", "fulltime", "final", "match set", "match sets",
                          "full match set", "full match sets", "match game", "match games"}


def _table_tennis_match_sets_handicap(market):
    return (market.get("type") == "handicap" and market.get("period") == "Match sets"
            and market.get("unit") == "sets")


def _settle_esports_map_handicap(market, result):
    number = esports_map_number(market)
    line = market.get("line")
    if (number is None or market.get("side") not in ("home", "away")
            or type(line) not in (int, float) or not math.isfinite(line)):
        return "unknown", "map handicap requires a selected map, team and valid line"
    scores = result.get("map_scores")
    score = scores.get(number) if isinstance(scores, dict) else None
    if not _valid_score(score):
        return "pending", "confirmed score for selected map not available"
    home, away = score
    if result.get("swapped"):
        home, away = away, home
    return settle_market(dict(market, type="handicap", period=None), home, away)


def _settle_handball_handicap(market, result):
    if market.get("type") != "handicap" or not _full_match_period(market.get("period")):
        return "unknown", "only final-match handball handicaps are supported"
    score = (result.get("home_score"), result.get("away_score"))
    if not _valid_score(score):
        return "pending", "final score not available"
    home, away = score
    if result.get("swapped"):
        home, away = away, home
    return settle_market(dict(market, period=None), home, away)


def _settle_table_tennis_handicap(market, result):
    if not _table_tennis_match_sets_handicap(market):
        return "unknown", "table-tennis handicap requires an explicit match-sets scope"
    score = (result.get("home_score"), result.get("away_score"))
    if not _valid_score(score):
        return "pending", "final match-set score not available"
    home, away = score
    if result.get("swapped"):
        home, away = away, home
    return settle_market(dict(market, period=None), home, away)

def settle_market(market, hs, aw):
    """Returns (outcome, note). hs/aw are home/away scores as the tip names the teams."""
    if not market:
        return "unknown", "market not recognised"
    t, side, line = market.get("type"), market.get("side"), market.get("line")
    if market.get("period"):
        return "unknown", f"period/special market ({market['period']}) is not settled automatically"
    if t == "1x2":
        res = "home" if hs > aw else "away" if aw > hs else "draw"
        return ("win" if res == side else "loss"), ""
    if t == "dc":
        side = side.upper() if isinstance(side, str) else side
        ok = {"1X": hs >= aw, "X2": aw >= hs, "2X": aw >= hs, "12": hs != aw}.get(side)
        return ("unknown", "bad double chance") if ok is None else ("win" if ok else "loss", "")
    if t == "dnb":
        if side not in ("home", "away"):
            return "unknown", "bad draw-no-bet selection"
        if hs == aw:
            return "push", "draw: stake returned"
        return ("win" if (hs > aw) == (side == "home") else "loss"), ""
    if t == "total" and line is not None:
        tot = hs + aw
        return _merge([_one(tot - l if side == "over" else l - tot) for l in _lines(line)]), ""
    if t == "handicap" and line is not None:
        diff = hs - aw if side == "home" else aw - hs
        lines = _handicap_lines(market, line)
        if lines is None:
            return "unknown", "invalid split handicap lines"
        return _merge([_one(diff + l) for l in lines]), ""
    if t == "btts":
        both = hs > 0 and aw > 0
        return ("win" if both == (side == "yes") else "loss"), ""
    return "unknown", f"market type {t} is not settled automatically"

def _settle_esports(market, result):
    if market.get("type") == "map_result":
        number, side = esports_map_number(market), market.get("side")
        if type(number) is not int or number < 1 or side not in ("home", "away"):
            return "unknown", "invalid map winner selection"
        winner = result.get("map_winners", {}).get(number)
        if winner not in (1, 2):
            return "pending", "confirmed map winner not available"
        if result.get("swapped"):
            winner = 3 - winner
        return ("win" if winner == (1 if side == "home" else 2) else "loss"), ""
    if (market.get("type") in ("map_handicap", "round_handicap")
            and esports_map_number(market) is not None):
        return _settle_esports_map_handicap(market, result)
    market_type, period = market.get("type"), market.get("period")
    kind = ESPORTS_SERIES.get(market_type)
    supported_period = (
        market_type == "1x2" and period is None
        or market_type == "map_handicap" and period == SERIES_MAPS
        or market_type == "map_total" and period in (None, SERIES_MAPS)
    )
    if not kind or not supported_period:
        return "unknown", "only the series winner, total maps and maps handicap are settled for esports"
    hs, aw = result.get("home_score"), result.get("away_score")
    if not _valid_score((hs, aw)):
        return "pending", "final score not available"
    if hs + aw == 0:
        return "pending", "completed series map count not available"
    if kind == "1x2" and hs == aw:
        return "unknown", "drawn series: a two-way winner bet is void, a three-way one loses"
    if result.get("swapped"):
        hs, aw = aw, hs
    return settle_market(dict(market, type=kind, period=None), hs, aw)


def _volleyball_final_sets(result):
    scores = result.get("set_scores")
    if not isinstance(scores, (tuple, list)) or len(scores) != 5:
        return None, "pending", "final volleyball set scores not available"

    completed, missing = [], False
    for number, score in enumerate(scores, 1):
        if score is None:
            missing = True
            continue
        if missing:
            return None, "unknown", "volleyball set scores are incomplete or out of order"
        if not _valid_score(score):
            return None, "pending", "complete volleyball set scores not available"
        home, away = score
        target = 15 if number == 5 else 25
        points, margin = max(home, away), abs(home - away)
        if points < target or margin < 2 or (points > target and margin != 2):
            return None, "unknown", f"Некорректный итоговый счёт сета №{number}"
        completed.append(score)

    if len(completed) < 3:
        return None, "pending", "complete volleyball match score not available"
    wins = [0, 0]
    for index, (home, away) in enumerate(completed):
        wins[0 if home > away else 1] += 1
        if max(wins) == 3 and index != len(completed) - 1:
            return None, "unknown", "volleyball set scores continue after the match was decided"
    if max(wins) != 3:
        return None, "pending", "complete volleyball match score not available"
    aggregate = (result.get("home_score"), result.get("away_score"))
    if _valid_score(aggregate) and tuple(wins) != aggregate:
        return None, "pending", "volleyball set scores do not agree with the match score"
    return completed, None, ""


def _settle_volleyball(market, result):
    if market.get("type") != "1x2":
        return "unknown", f"market type {market.get('type')} is not settled automatically for volleyball"
    period = market.get("period")
    set_number = None
    if period:
        match = re.fullmatch(r"set\s*([1-5])", str(period).strip(), re.IGNORECASE)
        if not match:
            return "unknown", f"period/special market ({period}) is not settled automatically for volleyball"
        set_number = int(match.group(1))
    side = market.get("side")
    if side not in ("home", "away"):
        return "unknown", "invalid volleyball winner selection"
    if result.get("status") != "Finished":
        return "pending", "final volleyball set scores not available"
    scores, outcome, note = _volleyball_final_sets(result)
    if scores is None:
        return outcome, note
    if result.get("swapped"):
        scores = [(away, home) for home, away in scores]
    if set_number is not None:
        if len(scores) < set_number:
            return "unknown", f"Сет №{set_number} не сыгран; проверьте правила возврата букмекера"
        home, away = scores[set_number - 1]
    else:
        home = sum(home > away for home, away in scores)
        away = len(scores) - home
    winner = "home" if home > away else "away"
    return ("win" if side == winner else "loss"), ""


def _settle_next_goal(market, result, sport):
    if sport != "football":
        return "unknown", "next-goal settlement is only supported for football"
    side, ordinal = market.get("side"), market.get("line")
    if side not in ("home", "away", "none") or type(ordinal) is not int or ordinal < 1:
        return "unknown", "invalid next-goal selection"
    score = _football_final_score(result)
    if score is None:
        return "pending", "confirmed regulation score not available"
    goals = sum(score)
    if side == "none":
        return ("win" if goals < ordinal else "loss"), ""
    if goals < ordinal:
        return "loss", ""
    return "unknown", "Автор следующего гола не подтверждается итоговым счётом"


def settle_leg(leg, sport, result):
    """result: dict from sports.lookup with status Finished."""
    if result.get("void"):
        return "void", result.get("detail") or "event cancelled or postponed"
    if isinstance(sport, str):
        normalized_sport = sport.strip().casefold().replace("-", "_").replace(" ", "_")
        if normalized_sport in ("table_tennis", "tabletennis"):
            sport = "table_tennis"
        elif normalized_sport == "handball":
            sport = "handball"
    if sport not in AUTO_SPORTS:
        return "unknown", f"automatic settlement not supported for {sport}"
    market = leg.get("market") or {}
    if market.get("type") == "next_goal":
        return _settle_next_goal(market, result, sport)
    if sport == "handball":
        return _settle_handball_handicap(market, result)
    if sport == "table_tennis":
        return _settle_table_tennis_handicap(market, result)
    period = market.get("period")
    quarter = (re.fullmatch(r"quarter\s+([1-4])|([1-4])(?:st|nd|rd|th)\s+quarter", period.strip(), re.I)
               if isinstance(period, str) else None)
    if quarter and market.get("type") == "handicap":
        if sport != "basketball":
            return "unknown", "quarter handicaps are only supported for basketball"
        quarter_scores = result.get("quarter_scores")
        number = int(quarter[1] or quarter[2])
        score = quarter_scores.get(number) if isinstance(quarter_scores, dict) else None
        if not _valid_score(score):
            return "pending", "selected quarter score not available"
        hs, aw = score
        if result.get("swapped"):
            hs, aw = aw, hs
        return settle_market(dict(market, period=None), hs, aw)
    if market.get("type") == "handicap_eu":
        if sport != "football" or half_number(market.get("period")) != 1:
            return "unknown", "only football first-half three-way handicaps are supported"
        side, line = market.get("side"), market.get("line")
        if side not in ("home", "away") or type(line) not in (int, float) or not float(line).is_integer():
            return "unknown", "three-way handicap requires a team and an integer line"
        score = result.get("halftime_score")
        if not _valid_score(score):
            return "pending", "half-time score not available"
        home, away = reversed(score) if result.get("swapped") else score
        margin = home - away if side == "home" else away - home
        # The adjusted draw is a separate outcome, not a refund on a team pick.
        return ("win" if margin + line > 0 else "loss"), ""
    if sport == "volleyball":
        return _settle_volleyball(market, result)
    if sport == "esports" or market.get("type") in ("map_handicap", "map_total"):
        return _settle_esports(market, result)
    in_play_handicap = sport == "football" and market.get("type") == "handicap" and period == "in-play"
    baseline = None
    if period and not in_play_handicap:
        half = half_number(period)
        if sport != "football" or not half or market.get("type") not in HALF_MARKETS:
            return "unknown", f"period/special market ({period}) is not settled automatically"
        ht = result.get("halftime_score")
        if not _valid_score(ht):
            return "pending", "half-time score not available"
        hs, aw = ht
        if half == 2:
            ft = result.get("regulation_score")
            if not _valid_score(ft) or ft[0] < hs or ft[1] < aw:
                return "pending", "end-of-regulation score not available or inconsistent"
            hs, aw = ft[0] - hs, ft[1] - aw
        market = dict(market, period=None)
    else:
        if in_play_handicap:
            baseline = in_play_score(market)
            if baseline is None:
                return "unknown", "valid in-play score at bet time is required"
            market = dict(market, period=None)
        if sport == "football" and market.get("type") in ("1x2", "total", "handicap"):
            regulation = _football_final_score(result)
            if regulation is None:
                return "pending", "end-of-regulation score not available"
            hs, aw = regulation
        elif result.get("extra_time") and sport in REGULAR_TIME:
            return "unknown", "final score includes extra time/overtime; regular-time score not available"
        else:
            hs, aw = result.get("home_score"), result.get("away_score")
        if hs is None or aw is None:
            return "pending", "final score not available"
    if result.get("swapped"):
        hs, aw = aw, hs
    if in_play_handicap:
        if hs < baseline[0] or aw < baseline[1]:
            return "unknown", "in-play score at bet time exceeds the regulation score"
        hs, aw = hs - baseline[0], aw - baseline[1]
    return settle_market(market, hs, aw)

def _valid_score(score):
    return (isinstance(score, (tuple, list)) and len(score) == 2
            and all(type(goals) is int and goals >= 0 for goals in score))


def in_play_score(market):
    score = market.get("score")
    pair = (score.get("home"), score.get("away")) if isinstance(score, dict) else None
    return pair if _valid_score(pair) else None


def football_regulation_score(result):
    score = result.get("regulation_score")
    return score if _valid_score(score) else None


def _football_final_score(result):
    if score := football_regulation_score(result):
        return score
    if result.get("extra_time"):
        return None
    score = (result.get("home_score"), result.get("away_score"))
    return score if _valid_score(score) else None


def leg_return(outcome, odds):
    return {"win": odds, "half_win": (1 + odds) / 2 if odds else None, "push": 1.0, "void": 1.0,
            "half_loss": 0.5, "loss": 0.0}.get(outcome)

def settle_acca(outcomes, odds):
    """Accumulator = one tip. Any lost leg loses it. Void/push legs drop out (odds recalculated).
    With half results the payout decides: above stake = win, below = loss, equal = push."""
    if "loss" in outcomes:
        return "loss", "a leg lost"
    if "unknown" in outcomes:
        return "unknown", "a leg could not be confirmed"
    if "pending" in outcomes:
        return "pending", ""
    if all(o in ("void", "push") for o in outcomes):
        return "push", "all legs void/push"
    if all(o in ("win", "void", "push") for o in outcomes):
        return "win", ""
    if any(x is None for x in odds):
        return "unknown", "half result in a leg without odds"
    r = 1.0
    for o, x in zip(outcomes, odds):
        r *= leg_return(o, x)
    r = round(r, 6)
    return ("win" if r > 1 else "loss" if r < 1 else "push"), f"payout {r:.3f}x stake"
