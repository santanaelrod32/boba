"""Stage 3: event status and final scores from SofaScore."""
import concurrent.futures, json, logging, re, time, unicodedata, urllib.parse, urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from playwright_stealth import Stealth
import wordninja

TR = dict(zip("\u0430\u0431\u0432\u0433\u0434\u0435\u0451\u0436\u0437\u0438\u0439\u043a\u043b\u043c\u043d\u043e\u043f\u0440\u0441\u0442\u0443\u0444\u0445\u0446\u0447\u0448\u0449\u044a\u044b\u044c\u044d\u044e\u044f\u0456\u0457\u0454\u0491",
              ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r", "s", "t", "u", "f", "h", "ts", "ch", "sh", "sch", "", "y", "", "e", "yu", "ya", "i", "i", "e", "g"]))
STOP = {"fc", "cf", "sc", "ac", "afc", "cd", "sv", "fk", "ud", "club", "the", "calcio", "\u0444\u043a"}
# Letters that Unicode decomposition cannot reduce to ASCII ("Şanlıurfaspor" has a dotless i).
_LATIN = str.maketrans({"ı": "i", "ł": "l", "ø": "o", "đ": "d", "ß": "ss", "æ": "ae", "œ": "oe"})

def norm(name, aliases=None):
    n = (name or "").strip()
    if aliases:
        n = aliases.get(n.lower(), n)
    n = re.sub(r"[/–—−-]", " ", n)
    n = "".join(TR.get(c, c) for c in n.lower()).translate(_LATIN)
    n = unicodedata.normalize("NFKD", n).encode("ascii", "ignore").decode()
    words = [w for w in re.split(r"[^a-z0-9]+", n) if w and w not in STOP]
    return " ".join(words)

# ---- SofaScore search via Playwright Chromium ----
SOFA = {"football": "football", "basketball": "basketball", "handball": "handball", "hockey": "ice-hockey",
        "tennis": "tennis", "esports": "esports", "american_football": "american-football", "baseball": "baseball",
        "volleyball": "volleyball", "table_tennis": "table-tennis"}
SOFA_SPORT = {slug: sport for sport, slug in SOFA.items()}
_SOFA_SPORT_ALIASES = {"counter-strike": "esports", "counterstrike": "esports", "cs2": "esports",
                       "dota-2": "esports", "dota2": "esports"}


def _sofa_sport_slug(sport):
    if not sport:
        return None
    key = re.sub(r"[\s_]+", "-", str(sport).strip().casefold())
    key = _SOFA_SPORT_ALIASES.get(key, key)
    return SOFA.get(key, SOFA.get(key.replace("-", "_"), key))


def _sofa_sport_name(sport):
    slug = _sofa_sport_slug(sport)
    return SOFA_SPORT.get(slug, slug) if slug else None


WOMEN_TAGS = re.compile(r"\b(?:women(?: s)?|woman|ladies|w|female|femenino|femenil|feminino|feminin)\b")
_SQUAD_TAG = r"u\s?\d{2}|ii|iii|b|reserves?|youth|academy"
_SQUAD_SUFFIX = re.compile(rf"\s+({_SQUAD_TAG})$")
_SQUAD_MARKERS = re.compile(rf"\b(?:{_SQUAD_TAG})\b")
SOFA_PAGE_TIMEOUT_MS = 10_000
SOFA_DROPDOWN_TIMEOUT_MS = 15_000
SOFA_DATE_WINDOW_DAYS = 2
SOFA_ESPORTS_LOOKBACK_DAYS = 7
SOFA_SEARCH_SECONDS = 60
SOFA_START_TIMEOUT_MS = 20_000
SOFA_VERIFICATION_TIMEOUT_MS = 45_000
_SOFA_CACHE_TTL = {"Upcoming": 300, "Live": 60, "Finished": 3600}
_sofa_cache = {}
SOFA_HOME = "https://www.sofascore.com/"
_SOFA_SITE_HOSTS = {"sofascore.com", "www.sofascore.com"}
SOFA_FOCUSED_INPUT = 'input:focus:is(:not([type]), [type="search"], [type="text"]):not([readonly]):not([disabled]):visible'
SOFA_MATCH_LINK = re.compile(r"/(?P<sport>[-\w]+)/match/(?P<teams>[^/]+)/[^/]+/?$")
SHOW_BROWSER = False
CDP_ENDPOINT = "http://localhost:9222"
_pw = {"page": None}
_pw_ex = concurrent.futures.ThreadPoolExecutor(max_workers=1)

ROOT = Path(__file__).resolve().parent
SOFA_SEARCH_SCREENSHOT = ROOT / "debug_no_searchbar.png"
PROFILE = ROOT / "data" / "browser_profile"
DEFAULT_VISIBLE_PROFILE = "./chrome_profile"
_PROFILE_MARKER = ".sofascore-browser-profile"
class SofaBrowserError(RuntimeError):
    pass


class SofaVerificationRequired(SofaBrowserError):
    pass


def _is_target_closed_error(exc):
    while exc is not None:
        error_type = type(exc)
        if error_type.__name__ == "TargetClosedError" and error_type.__module__.startswith("playwright."):
            return True
        exc = exc.__cause__
    return False


def _is_sofa_verification(url):
    parts = urllib.parse.urlsplit(url)
    return parts.hostname in ("www.sofascore.com", "sofascore.com") and parts.path.rstrip("/") == "/captcha.html"


def _wait_for_sofa_verification(page, *, show_browser, deadline):
    if not _is_sofa_verification(page.url):
        return False
    log = logging.getLogger("tips")
    if not show_browser:
        message = "Cloudflare blocked. Set show_browser = true and solve manually in the visible browser."
        log.warning(message)
        raise SofaVerificationRequired(message)

    from playwright.sync_api import TimeoutError as BrowserTimeout

    message = "Manual SofaScore verification did not complete in time."
    timeout = _sofa_wait_ms(deadline, SOFA_VERIFICATION_TIMEOUT_MS)
    log.warning("SofaScore requires manual verification. Complete it in the visible window (up to %g seconds).",
                round(timeout / 1000, 1))

    def verified_destination(url):
        parts = urllib.parse.urlsplit(url)
        return (parts.scheme == "https" and parts.hostname in ("www.sofascore.com", "sofascore.com")
                and not _is_sofa_verification(url))

    try:
        page.wait_for_url(verified_destination, wait_until="domcontentloaded", timeout=timeout)
    except BrowserTimeout as exc:
        if not _sofa_time_left(deadline):
            raise concurrent.futures.TimeoutError from exc
        raise SofaVerificationRequired(message) from exc
    return True


def open_sofa_home(page, deadline):
    from playwright.sync_api import Error

    try:
        response = page.goto(SOFA_HOME, wait_until="domcontentloaded",
                             timeout=_sofa_wait_ms(deadline, SOFA_PAGE_TIMEOUT_MS))
        if response and response.status >= 400 and not _is_sofa_verification(page.url):
            logging.getLogger("tips").warning("SofaScore homepage returned HTTP %s.", response.status)
    except Error as exc:
        logging.getLogger("tips").warning("SofaScore homepage did not open at startup (%s).", type(exc).__name__)


def _sofa_time_left(deadline):
    return max(0.0, deadline - time.monotonic())


def _sofa_wait_ms(deadline, cap_ms):
    remaining = _sofa_time_left(deadline)
    if not remaining:
        raise concurrent.futures.TimeoutError
    return min(cap_ms, max(1, int(remaining * 1000)))


def _visible_profile(profile_path):
    if profile_path is None:
        profile_path = DEFAULT_VISIBLE_PROFILE
    if not isinstance(profile_path, str) or not profile_path.strip():
        raise SofaBrowserError("chrome_profile_path must be a nonempty directory path.")
    try:
        path = (ROOT / Path(profile_path).expanduser()).resolve()
        path.mkdir(parents=True, exist_ok=True)
        marker = path / _PROFILE_MARKER
        if marker.is_file() and not marker.is_symlink():
            return path
        if not any(path.iterdir()):
            marker.touch()
            return path
    except (OSError, RuntimeError) as exc:
        raise SofaBrowserError(f"Cannot prepare chrome_profile_path: {exc}") from exc
    raise SofaBrowserError(
        "Choose an empty directory for chrome_profile_path, or reuse a profile created by this monitor. "
        "Do not use your everyday Chrome profile.")


def launch_context(p, headless=None, *, profile_path=None, deadline=None):
    headless = not SHOW_BROWSER if headless is None else headless
    if not Path(p.chromium.executable_path).is_file():
        raise SofaBrowserError("Chromium не установлен. Выполни: python -m playwright install chromium")
    profile = PROFILE if headless else _visible_profile(profile_path)
    if headless:
        profile.mkdir(parents=True, exist_ok=True)
    timeout = SOFA_START_TIMEOUT_MS if deadline is None else _sofa_wait_ms(deadline, SOFA_START_TIMEOUT_MS)
    
    # Убираем все флаги, которые палит Cloudflare
    args = ["--start-maximized", "--window-position=100,100", "--disable-backgrounding-occluded-windows"]
    
    launch_args = {}
    if not headless:
        launch_args["no_viewport"] = True
        
    return p.chromium.launch_persistent_context(
        str(profile), channel="chrome", headless=headless, locale="en-US", timeout=timeout, 
        ignore_default_args=["--enable-automation"], # Убираем флаг автоматизации, который добавляет Playwright
        args=args, **launch_args
    )

def _ensure_page(deadline=None):
    if _pw["page"] is None or _pw["page"].is_closed():
        if deadline is None:
            deadline = time.monotonic() + (SOFA_START_TIMEOUT_MS + SOFA_PAGE_TIMEOUT_MS) / 1000
        if deadline is not None and not _sofa_time_left(deadline):
            raise concurrent.futures.TimeoutError
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise SofaBrowserError("Playwright не установлен.") from exc
        if _pw.get("playwright"):
            _close_browser_on_worker()
        p = sync_playwright().start()
        cdp_connected = False
        cdp_target_id = None
        try:
            try:
                browser = p.chromium.connect_over_cdp(
                    CDP_ENDPOINT, timeout=_sofa_wait_ms(deadline, SOFA_START_TIMEOUT_MS))
                ctx = browser.contexts[0]
                page = next((tab for tab in ctx.pages
                             if urllib.parse.urlsplit(tab.url).hostname in ("sofascore.com", "www.sofascore.com")), None)
                if page is None:
                    page = ctx.new_page()
                cdp_connected = True
                try:
                    session = ctx.new_cdp_session(page)
                    try:
                        cdp_target_id = session.send("Target.getTargetInfo")["targetInfo"]["targetId"]
                    finally:
                        session.detach()
                except Exception:
                    pass
                logging.getLogger("tips").info("УСПЕХ: Подключились к твоему запущенному Chrome!")
            except Exception as e:
                logging.getLogger("tips").warning(f"Не удалось подключиться к Chrome на порту 9222 ({e}). Запускаю встроенный браузер.")
                ctx = launch_context(p, headless=not _pw.get("show_browser", SHOW_BROWSER),
                                     profile_path=_pw.get("profile_path"), deadline=deadline)
                page = ctx.pages[0] if ctx.pages else ctx.new_page()

            _pw.update(page=page, context=ctx, playwright=p, cdp_connected=cdp_connected, cdp_target_id=cdp_target_id)
            Stealth().apply_stealth_sync(page)
            
            page.set_default_timeout(SOFA_PAGE_TIMEOUT_MS)
            page.set_default_navigation_timeout(SOFA_PAGE_TIMEOUT_MS)
            open_sofa_home(page, deadline)
        except Exception:
            if _pw.get("playwright") is p:
                _close_browser_on_worker()
            else:
                p.stop()
            raise
    return _pw["page"]

def warm_up(*, show_browser=SHOW_BROWSER, profile_path=None):
    """Check dependencies and launch Chromium before starting the monitor."""
    deadline = time.monotonic() + (SOFA_START_TIMEOUT_MS + SOFA_PAGE_TIMEOUT_MS) / 1000
    _pw.update(show_browser=show_browser, profile_path=profile_path)
    try:
        _pw_ex.submit(_ensure_page, deadline).result(timeout=_sofa_time_left(deadline))
    except SofaBrowserError:
        raise
    except Exception as exc:
        raise SofaBrowserError(
            "Chromium не запустился. Выполни: python -m playwright install chromium. "
            "На Linux проверь системные зависимости; для видимого окна нужен графический сеанс.") from exc

def _close_browser_on_worker():
    page = _pw.get("page")
    context = _pw.get("context")
    playwright = _pw.get("playwright")
    cdp_connected = _pw.get("cdp_connected", False)
    try:
        try:
            if cdp_connected:
                if page is not None and not page.is_closed():
                    page.close()
            elif context is not None:
                context.close()
        except Exception as exc:
            if not _is_target_closed_error(exc):
                raise
    finally:
        try:
            if playwright is not None:
                try:
                    playwright.stop()
                except Exception as exc:
                    if not _is_target_closed_error(exc):
                        raise
        finally:
            _pw.update(page=None, context=None, playwright=None, cdp_connected=False,
                       cdp_target_id=None)

def _close_cdp_page(endpoint, target_id, timeout=0.2):
    if not target_id:
        return False
    url = f"{endpoint.rstrip('/')}/json/close/{urllib.parse.quote(target_id, safe='')}"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return 200 <= response.status < 300
    except OSError:
        return False

def close_browser(timeout=0.25):
    """Close the sync Playwright session on its owning thread, without blocking indefinitely."""
    target_id = _pw.get("cdp_target_id")
    future = _pw_ex.submit(_close_browser_on_worker)
    try:
        future.result(timeout=max(0, timeout))
    except Exception:
        # The Playwright worker may still be waiting for a page when Ctrl+C arrives.
        return _close_cdp_page(CDP_ENDPOINT, target_id)
    return True

def _parse_sofa(data, sport_slug):
    out = []
    for ev in (data or {}).get("events", []):
        try:
            home_team, away_team = ev["homeTeam"], ev["awayTeam"]
            home, away = home_team["name"], away_team["name"]
            st = ev.get("status") or {}
            kind = (st.get("type") or "").lower()
        except (KeyError, TypeError):
            continue
        postponed = kind in ("postponed", "delayed")
        cancelled = kind in ("canceled", "cancelled", "abandoned")
        state = {"notstarted": "Upcoming", "inprogress": "Live", "finished": "Finished"}.get(kind, "Unknown")
        hs, as_ = ev.get("homeScore") or {}, ev.get("awayScore") or {}
        def sc(d, *keys):
            for key in keys:
                try:
                    return int(d[key])
                except (KeyError, TypeError, ValueError):
                    pass
            return None
        extra = any(scores.get(k) is not None for scores in (hs, as_)
                    for k in ("overtime", "extra1", "extra2", "penalties"))
        extra = extra or any(x in (st.get("description") or "").lower() for x in
                             ("extra time", "overtime", "penalties", "shootout"))
        home_score, away_score = sc(hs, "display", "current"), sc(as_, "display", "current")
        sport = SOFA_SPORT.get(sport_slug)
        home_team_id, away_team_id = home_team.get("id"), away_team.get("id")
        if sport == "esports":
            def series_score(values):
                current, display = sc(values, "current"), sc(values, "display")
                if current is not None and display is not None and current != display:
                    return None
                return display if display is not None else current

            home_score, away_score = series_score(hs), series_score(as_)
        period_scores = {}
        if sport == "football" and state == "Finished":
            period_scores["halftime_score"] = (sc(hs, "period1"), sc(as_, "period1"))
            # Only use the overall score when it cannot include extra time or penalties.
            keys = ("normaltime",) if extra else ("normaltime", "current", "display")
            regulation = (sc(hs, *keys), sc(as_, *keys))
            if extra and None in regulation:
                halves = [tuple(sc(scores, key) for key in ("period1", "period2")) for scores in (hs, as_)]
                if all(half is not None and half >= 0 for pair in halves for half in pair):
                    totals = tuple(map(sum, halves))
                    if all(known is None or known == total for known, total in zip(regulation, totals)):
                        regulation = totals
            period_scores["regulation_score"] = regulation
        if sport == "volleyball" and state == "Finished":
            set_scores = []
            for number in range(1, 6):
                score = (sc(hs, f"period{number}"), sc(as_, f"period{number}"))
                set_scores.append(None if score in ((None, None), (0, 0)) else score)
            period_scores["set_scores"] = set_scores
        if sport == "basketball" and state == "Finished" and not cancelled:
            period_scores["quarter_scores"] = {
                number: (sc(hs, f"period{number}"), sc(as_, f"period{number}"))
                for number in range(1, 5)
            }
        tournament = ev.get("tournament") or {}
        if sport == "esports":
            category = tournament.get("category") or ev.get("category") or {}
            names = {norm(category.get(key)).replace(" ", "") for key in ("name", "slug")}
            if "dota2" in names:
                period_scores["esports_game"] = "dota2"
            elif names & {"counterstrike", "counterstrike2", "cs2", "csgo"}:
                period_scores["esports_game"] = "cs2"
        women = any(WOMEN_TAGS.search(norm(t.get("name"))) for t in (tournament, tournament.get("uniqueTournament") or {}))
        out.append({"home": home, "away": away, "home_team_id": home_team_id, "away_team_id": away_team_id,
                    "start": ev.get("startTimestamp"), "women": women,
                    "event_id": ev.get("id"), "sport": sport,
                    "status": "Finished" if cancelled else ("Unknown" if postponed else state),
                    "postponed": postponed, "void": cancelled, "extra_time": extra,
                    "home_score": home_score, "away_score": away_score, "detail": st.get("description") or kind,
                    "source": f"SofaScore ({sport_slug})", **period_scores})
    return out


_SOFA_CLUB_PREFIXES = {"cd", "cdt", "team"}
_SOFA_OPTIONAL_TEAM_PREFIXES = (("royal", "thai"),)
_SOFA_CLUB_SUFFIXES = {"united", "city", "town", "rovers", "athletic", "sporting"}
_SOFA_FOOTBALL_SUFFIX = r"(?:ec|se)"
# First words shared by many clubs; alone they cannot stand for "<word> <town>".
_SOFA_GENERIC_WORDS = {"real", "hapoel", "maccabi", "dinamo", "dynamo", "sporting", "atletico", "deportivo", "racing",
                       "union", "inter", "spartak", "lokomotiv", "torpedo", "olympic", "young", "club", "team"}
_SOFA_ACRONYM_JOINERS = {"de", "del", "el", "la", "las", "los", "y"}
# A club's affiliation, which SofaScore may leave out ("Beit Shean"); two different ones are different clubs.
_SOFA_AFFILIATIONS = {"hapoel", "maccabi", "ironi", "beitar"}
# Turkish club-form words: "68 Aksaray Belediyespor" is "68 Aksarayspor".
_SOFA_CLUB_FORMS = {"belediyespor", "belediye", "spor"}
_SOFA_ESPORTS_COLORS = {"blue", "green", "main"}
_SOFA_ESPORTS_NAME_VARIANTS = {"havu gaming": "havu", "team spirit academy": "spirit academy",
                              "team v": "v", "oldblood": "old blood"}
_SOFA_SUFFIX_TEAM = 4
_SOFA_EXACT_TEAM = 5
# The extra internal token prevents Huixquilucan from matching arbitrary town suffixes.
_SOFA_HUIXQUILUCAN_ALIAS = "leones huixquilucan"
_SOFA_NAME_VARIANTS = {"nagariya": "ironi nahariya", "ironi nagariya": "ironi nahariya",
                       "nahariya": "ironi nahariya", "lroninahariya": "ironi nahariya",
                       "nestos chrisoupolis": "nestos chrysoupolis",
                       "nestos chrisoupolis u19": "nestos chrysoupolis u19",
                       "universitatea alba iulia": "universitar alba iulia",
                       "universitatea alba lulia": "universitar alba iulia",
                       "cs universitar alba iulia": "universitar alba iulia",
                       "acs progresul pecica": "progresul pecica",
                       "antonine baabda": "antonin sportif",
                       "kalamata 80": "kalamata",
                       "san antonio bulo bulo": "san antonio",
                       "cd san antonio bulo bulo": "san antonio",
                       "artesanos huixquilucan": _SOFA_HUIXQUILUCAN_ALIAS}

_SOFA_FOOTBALL_TEAM_ALIASES = {
    "Apejes de Mfou": {"fondation apejes", "apejes", "apejes de mfou"},
    "Puskás U19": {"puskas u19", "puskas academy u19", "puskas akademia u19"},
    "Kubala U19": {"kubala u19", "vasas u19", "vasas kubala akademia u19"},
    "US Tataouine": {"union sportive tataouine", "us tataouine"},
    "AS Mégrine": {"megrine", "as megrine"},
}
_SOFA_BASKETBALL_QUERIES = {
    "darussafaka": "Darüşşafaka", "darussafaka lassa": "Darüşşafaka",
    "gaziantep": "Gaziantep", "gaziantep basketbol": "Gaziantep", "gaziantep basketball": "Gaziantep",
}
_SOFA_SPORT_TEAM_ALIASES = {
    "basketball": {
        "cb queluz": "Clube Basket Queluz",
        "clube basket queluz": "Clube Basket Queluz",
    },
    "esports": {
        "pcific esports": "WRAITH PCIFIC",
        "wraith pcific": "WRAITH PCIFIC",
    },
    "handball": {"hc tallas tallinn": "HC Tallas", "he tallas tallinn": "HC Tallas"},
    "football": {"gv san jose de oruro": "GV San Jose"},
}
_SOFA_KNOWN_FIXTURE_SPORTS = {
    frozenset(("ad galomar", "clube basket queluz")): "basketball",
    frozenset(("arukula sk", "hc tallas tallinn")): "handball",
    frozenset(("arukula sk", "he tallas tallinn")): "handball",
    frozenset(("san antonio", "gv san jose de oruro")): "football",
}


def _sofa_football_team_alias(name, sport):
    if _sofa_sport_slug(sport) != "football":
        return None
    normalized = norm(name)
    return next((canonical for canonical, variants in _SOFA_FOOTBALL_TEAM_ALIASES.items()
                 if normalized in variants), None)


def _sofa_sport_team_alias(name, sport):
    sport = _sofa_sport_name(sport)
    return _SOFA_SPORT_TEAM_ALIASES.get(sport, {}).get(norm(name))


def _known_fixture_sport(home, away, aliases):
    names = [norm(team, aliases) for team in (home, away)]
    names = [_SOFA_NAME_VARIANTS.get(name, name) for name in names]
    if fixture_sport := _SOFA_KNOWN_FIXTURE_SPORTS.get(frozenset(names)):
        return fixture_sport
    basketball_names = [norm(_sofa_sport_team_alias(name, "basketball") or name) for name in names]
    if fixture_sport := _SOFA_KNOWN_FIXTURE_SPORTS.get(frozenset(basketball_names)):
        return fixture_sport
    if {_SOFA_BASKETBALL_QUERIES.get(name) for name in names} == {"Darüşşafaka", "Gaziantep"}:
        return "basketball"
    if any(_sofa_football_team_alias(name, "football") for name in names):
        return "football"
    return None


def _sofa_query_name(team, aliases=None, sport=None):
    team = (aliases or {}).get((team or "").lower(), team or "")
    if alias := _sofa_sport_team_alias(team, sport):
        return alias
    is_esports = _sofa_sport_slug(sport) == "esports"
    if is_esports:
        if norm(team) in ("team v", "oldblood"):
            return _SOFA_ESPORTS_NAME_VARIANTS[norm(team)].title()
        team = re.sub(r"\s+gaming$", "", team.strip(), flags=re.I)
        team_prefix = re.match(r"^team\s+(\S+)", team, re.I)
        if team_prefix and len(team_prefix.group(1)) > 1:
            team = re.sub(r"^team\s+", "", team, flags=re.I)
        if team.casefold() == "spirit academy":
            return "Spirit"  # The shorter query finds both squads; fixture matching still requires Academy.
        if re.fullmatch(r"spirit acade(?:\.{3}|…)", team, re.I):
            return "Spirit Academy"
    if team.strip().casefold() == "авт":
        return "ABT"
    team = re.sub(r"^cd\s+", "", team.strip(), flags=re.I)
    if alias := _sofa_football_team_alias(team, sport):
        return alias
    if _sofa_sport_slug(sport) == "basketball":
        if basketball_name := _SOFA_BASKETBALL_QUERIES.get(norm(team)):
            return basketball_name
    if variant := _SOFA_NAME_VARIANTS.get(norm(team)):
        return variant.title()
    team = re.sub(r"\s+\((?:w|women)\)$", "", team, flags=re.I)
    if sport is None or _sofa_sport_slug(sport) == "football":
        team = re.sub(rf"(?<=\S)\s+{_SOFA_FOOTBALL_SUFFIX}(?=$|\s+(?:{_SQUAD_TAG})$)", "", team, flags=re.I)
    return " ".join(re.sub(r"[^\w\s]|_", " ", team).split())


def _split_esports_name(name):
    # Leave short proper names and initials alone; try only plausible multiword splits.
    if not re.fullmatch(r"[a-zA-Z]{6,40}", name):
        return name
    words = wordninja.split(name)
    return " ".join(words) if 2 <= len(words) <= 3 and all(len(word) >= 3 for word in words) else name


def _sofa_name(value, aliases=None, sport=None):
    value = (value or "").strip()
    value = (aliases or {}).get(value.lower(), value)
    if alias := _sofa_sport_team_alias(value, sport):
        return norm(alias)
    esports = _sofa_sport_slug(sport) == "esports"
    truncated = esports and value.endswith(("...", "…"))
    normalized = "abt" if value.casefold() == "авт" or (esports and value.casefold() == "авт esports") else norm(value)
    if esports:
        if truncated and normalized in ("team spirit acade", "spirit acade"):
            return "spirit academy"
        normalized = _SOFA_ESPORTS_NAME_VARIANTS.get(normalized, normalized)
    if _sofa_sport_slug(sport) == "basketball" and (basketball_name := _SOFA_BASKETBALL_QUERIES.get(normalized)):
        normalized = norm(basketball_name)
    words = normalized.split()
    if len(words) > 1 and words[0] == "ex":
        normalized = " ".join(words[1:])
    words = normalized.split()
    if not esports and len(words) > 1:
        if words[0] == "ao":
            words = words[1:]
        if len(words) > 1 and words[-1] == "ao":
            words = words[:-1]
        normalized = " ".join(words)
    normalized = _SOFA_NAME_VARIANTS.get(normalized, normalized)
    if esports and normalized.endswith(" esports"):
        normalized = normalized[:-len(" esports")]
    if esports and not truncated:
        normalized = _split_esports_name(normalized)
    return normalized + "..." if normalized and truncated else normalized


def _sofa_squad(name):
    name = name.strip()
    match = _SQUAD_SUFFIX.search(name)
    if not match:
        return name, None
    suffix = match[1].replace(" ", "")
    if suffix in ("reserve", "reserves", "b", "ii"):
        suffix = "reserve"
    return name[:match.start()], suffix


def _sofa_esports_color(name):
    words = name.split()
    if len(words) > 1 and words[-1] in _SOFA_ESPORTS_COLORS:
        return " ".join(words[:-1]), words[-1]
    return name, None


def _sofa_core(name):
    words = name.split()
    while len(words) > 1:
        if words[0] in _SOFA_CLUB_PREFIXES and (words[0] != "team" or len(words[1]) > 1):
            words = words[1:]
            continue
        prefix = next((prefix for prefix in _SOFA_OPTIONAL_TEAM_PREFIXES
                       if len(words) > len(prefix) and tuple(words[:len(prefix)]) == prefix), None)
        if prefix:
            words = words[len(prefix):]
            continue
        break
    return " ".join(words)


def _sofa_has_optional_team_prefix(name):
    words = tuple(name.split())
    return any(words[:len(prefix)] == prefix for prefix in _SOFA_OPTIONAL_TEAM_PREFIXES)


def _sofa_respell(words, provider):
    """Give a word OCR read with l for I ("lroni") the provider's spelling ("ironi")."""
    known = {word.replace("l", "i"): word for word in provider}
    return [word if word in provider else known.get(word.replace("l", "i"), word) for word in words]


def _sofa_stems(words):
    """Words without the club forms and endings that bookmakers and SofaScore write differently."""
    stems = []
    for word in words:
        if word in _SOFA_CLUB_FORMS:
            continue
        word = re.sub(r"(?<=[a-z]{4})spor$", "", word)  # Aksarayspor
        stems.append(word[:-1] if len(word) >= 7 and word.endswith("s") else word)  # Katokopias
    return stems


def _sofa_team_rank(want, got, *, ignore_spacing=False, football_suffixes=False):
    for clipped, full in ((want, got), (got, want)):
        # "Team Spirit Acade..." is "Spirit Academy Green" once the optional "Team" is dropped.
        clipped, full = _sofa_core(clipped), _sofa_core(full)
        if (clipped.endswith("...") and not full.endswith("...") and len(clipped.split()) >= 2
                and len(clipped.split()[-1]) >= 7 and full.startswith(clipped[:-3])):
            _, full_squad = _sofa_squad(full)
            if not full_squad or full_squad.startswith(clipped.split()[-1][:-3]):
                return _SOFA_SUFFIX_TEAM
    if want.endswith("...") or got.endswith("..."):
        return _SOFA_EXACT_TEAM if want == got else 0
    optional_prefix = _sofa_has_optional_team_prefix(want) != _sofa_has_optional_team_prefix(got)
    optional_color = False
    if ignore_spacing:
        want, want_color = _sofa_esports_color(want)
        got, got_color = _sofa_esports_color(got)
        if want_color and got_color and want_color != got_color:
            return 0
        optional_color = (want_color is None) != (got_color is None)
    requested_has_squad_marker = bool(_SQUAD_MARKERS.search(want))
    want, want_squad = _sofa_squad(want)
    got, got_squad = _sofa_squad(got)
    want, got = (_SOFA_NAME_VARIANTS.get(name, name) for name in (want, got))
    # This known alias is exact-name-only, not a general town-suffix match.
    if (want == _SOFA_HUIXQUILUCAN_ALIAS) != (got == _SOFA_HUIXQUILUCAN_ALIAS):
        return 0
    optional_youth = want_squad is None and got_squad == "youth" and not requested_has_squad_marker
    left, right = want.split(), got.split()
    if (not left or not right or (want_squad != got_squad and not optional_youth)
            or set(_SQUAD_MARKERS.findall(want)) != set(_SQUAD_MARKERS.findall(got))):
        return 0
    left, right = (_sofa_core(name).split() for name in (" ".join(left), " ".join(right)))
    left = _sofa_respell(left, right)
    if left == right or (ignore_spacing and "".join(left) == "".join(right)):
        return _SOFA_SUFFIX_TEAM if optional_prefix or optional_youth or optional_color else _SOFA_EXACT_TEAM
    if football_suffixes:
        cores = [words[:-1] if len(words) > 1 and re.fullmatch(_SOFA_FOOTBALL_SUFFIX, words[-1]) else words
                 for words in (left, right)]
        if cores[0] == cores[1]:
            return _SOFA_SUFFIX_TEAM
    stems = _sofa_stems(left), _sofa_stems(right)
    if stems[0] and stems[0] == stems[1]:
        return _SOFA_SUFFIX_TEAM
    if len(left) > len(right):
        left, right = right, left
    # A missing suffix is weaker than an exact name; different named clubs stay distinct.
    if (right[-1] in _SOFA_CLUB_SUFFIXES or (ignore_spacing and right[-1] == "gaming")) and left == right[:-1]:
        return _SOFA_SUFFIX_TEAM
    if len(left) > 1 and left[1:] == right[1:]:
        short, full = sorted((left[0], right[0]), key=len)
        if len(short) < 3 and short.isalpha() and full.startswith(short):
            return 3
    if len(left) == 1 < len(right) and left[0].isalpha():
        token = left[0]
        if len(token) >= 4 and token == right[-1]:
            return 2
        acronym = "".join(word[0] for word in right if word not in _SOFA_ACRONYM_JOINERS)
        if len(token) >= 3 and token == acronym:
            return 1
        # "Sioni" for "Sioni Bolnisi": the provider adds the club's town.
        if len(token) >= 4 and len(right) == 2 and token == right[0] and token not in _SOFA_GENERIC_WORDS:
            return 1
    if 2 <= len(left) < len(right) and (left == right[:len(left)] or left == right[-len(left):]):
        return 1
    # "Hapoel Beit Shean Mesilot" for "Beit Shean" or "Hapoel Ironi Beit Shean": same town, no rival affiliation.
    groups = [{word for word in words if word in _SOFA_AFFILIATIONS} for words in (left, right)]
    if groups[0] != groups[1] and (groups[0] <= groups[1] or groups[1] <= groups[0]):
        short, full = sorted((_sofa_stems([word for word in words if word not in _SOFA_AFFILIATIONS])
                              for words in (left, right)), key=len)
        if len(short) >= 2 and full[:len(short)] == short:
            return 1
    return 0


def _sofa_pair_rank(want, got, *, sport=None):
    slug = _sofa_sport_slug(sport)
    ignore_spacing = slug == "esports"
    ranks = []
    used_scoped_alias = False
    for left, right in zip(want, got):
        left_alias = _sofa_football_team_alias(left, sport)
        right_alias = _sofa_football_team_alias(right, sport)
        if left_alias and left_alias == right_alias and norm(left) != norm(right):
            ranks.append(_SOFA_SUFFIX_TEAM)
            used_scoped_alias = True
        else:
            ranks.append(_sofa_team_rank(left, right, ignore_spacing=ignore_spacing,
                                         football_suffixes=sport is None or slug == "football"))
    if used_scoped_alias and any(0 < rank < _SOFA_SUFFIX_TEAM for rank in ranks):
        return 0
    for i, j in ((0, 1), (1, 0)):
        # An explicit reserve matchup can carry the same suffix to its unqualified opponent.
        if ranks[i] == _SOFA_EXACT_TEAM and not ranks[j] and _sofa_squad(want[i])[1] == "reserve":
            wanted, wanted_squad = _sofa_squad(want[j])
            found, found_squad = _sofa_squad(got[j])
            if wanted_squad is None and found_squad == "reserve" and _sofa_team_rank(wanted, found) == _SOFA_EXACT_TEAM:
                ranks[j] = 3
    weak, strong = sorted(ranks)
    # Acronyms and clipped names require the other team to match in full.
    return weak if strong >= (_SOFA_EXACT_TEAM if weak == 1 else 3) else 0


def _sofa_event_names(name, candidate, aliases, women, sport=None):
    want, got = _sofa_name(name, aliases, sport), _sofa_name(candidate, aliases, sport)
    if WOMEN_TAGS.search(want):
        if not women and not WOMEN_TAGS.search(got):
            return want, ""
        want, got = WOMEN_TAGS.sub(" ", want), WOMEN_TAGS.sub(" ", got)
    elif WOMEN_TAGS.search(got):
        return want, ""
    return want, got


def _visible_sofa_links(scope):
    return scope.locator('a[href*="/match/"]:visible').evaluate_all(
        """links => links.flatMap(a => {
            const parent = a.closest('[role="option"], [role="listitem"], [role="row"], li');
            const card = parent?.querySelectorAll('a[href*="/match/"]').length === 1 ? parent : a;
            const dates = [a, card, ...card.querySelectorAll('time, [datetime], [data-start-timestamp]')].flatMap(node =>
                [node.getAttribute('datetime'), node.getAttribute('data-start-timestamp')]).filter(Boolean);
            const href = a.getAttribute('href');
            const labels = [card.innerText, a.innerText, a.getAttribute('aria-label'),
                            card.getAttribute('aria-label'), a.getAttribute('title')];
            const hints = [...new Set([...dates, ...(card.innerText || '').split(/\\n+/)].map(s => s.trim())
                .filter(Boolean))];
            return [...new Set(labels.filter(Boolean).map(s => s.trim()))].map(label => [label, href, hints]);
        })""")


def _sofa_link_rows(scope):
    return list(dict.fromkeys((label, href, tuple(hints)) for label, href, hints in _visible_sofa_links(scope)))


def _open_sofa_search(page, deadline, trace):
    from playwright.sync_api import TimeoutError as BrowserTimeout

    box = page.locator(SOFA_FOCUSED_INPUT).first
    if box.count():
        trace("Reusing the focused SofaScore search input.")
        return box

    trace("Trying Ctrl+K to open SofaScore search.")
    # Playwright emits "K" for an uppercase literal; the shortcut sends "k" without Shift.
    page.keyboard.press("Control+k")
    try:
        box.wait_for(timeout=_sofa_wait_ms(deadline, 1500))
    except BrowserTimeout:
        pass
    else:
        trace("Opened SofaScore search with Ctrl+K.")
        return box

    icon = page.get_by_role("button", name=re.compile(r"^search(?: sofascore)?$", re.I))
    label = page.get_by_text(re.compile(r"^Search Sofascore$", re.I))
    for method, trigger in (("search icon", icon), ('"Search Sofascore" label', label)):
        trace(f"Trying the {method} to open SofaScore search.")
        try:
            trigger.and_(page.locator(":visible")).first.click(timeout=_sofa_wait_ms(deadline, 2000))
            box.wait_for(timeout=_sofa_wait_ms(deadline, 2000))
        except BrowserTimeout:
            continue
        trace(f"Opened SofaScore search with the {method}.")
        return box
    raise BrowserTimeout("No editable input was focused by Ctrl+K, the search icon, or the search label.")


def fill_sofa_search(page, query, *, deadline, show_browser=False, trace=None):
    from playwright.sync_api import Error, TimeoutError as BrowserTimeout

    _wait_for_sofa_verification(page, show_browser=show_browser, deadline=deadline)
    log = logging.getLogger("tips")
    trace = trace or log.info
    try:
        box = _open_sofa_search(page, deadline, trace)
        box.fill("", timeout=_sofa_wait_ms(deadline, 1000))
    except BrowserTimeout as exc:
        log.warning("SofaScore search overlay did not focus an input at %s: %s", page.url, exc)
        try:
            page.screenshot(path=SOFA_SEARCH_SCREENSHOT, timeout=_sofa_wait_ms(deadline, 1000))
            log.warning("Saved %s.", SOFA_SEARCH_SCREENSHOT.name)
        except (Error, concurrent.futures.TimeoutError):
            pass
        raise SofaBrowserError("SofaScore search overlay unavailable; the page was not reloaded.") from exc
    before = set(_sofa_link_rows(page))
    trace(f'Typing query: "{query}"')
    if _sofa_time_left(deadline) <= len(query) * 0.1 + 1:
        raise concurrent.futures.TimeoutError
    page.keyboard.type(query, delay=100)
    page.wait_for_timeout(_sofa_wait_ms(deadline, 1000))
    return box, before


def wait_for_sofa_results(page, box, before, *, deadline, ready=None):
    from playwright.sync_api import TimeoutError as BrowserTimeout

    end = min(deadline, time.monotonic() + SOFA_DROPDOWN_TIMEOUT_MS / 1000)
    try:
        controls = box.get_attribute("aria-controls", timeout=_sofa_wait_ms(end, 500))
    except BrowserTimeout:
        controls = None
    selector = ", ".join(f"[id={json.dumps(value, ensure_ascii=False)}]:visible"
                         for value in (controls or "").split())
    scope = page.locator(selector) if selector else None
    links = []
    while _sofa_time_left(end):
        scoped = _sofa_link_rows(scope) if scope is not None else []
        # The overlay can render results outside aria-controls or reuse an existing href.
        links = list(dict.fromkeys(scoped + [row for row in _sofa_link_rows(page) if row not in before]))
        if ready is not None and ready(links):
            break
        remaining = int(_sofa_time_left(end) * 1000)
        if remaining:
            page.wait_for_timeout(min(500, remaining))
    return page, links


_SOFA_SCORE = re.compile(r"\(\s*\d+\s*[:：–—-]\s*\d+\s*\)")
_SOFA_PAIR_SEPARATOR = re.compile(r"\s+(?:vs?\.?|[-/])\s+|\s*[–—−]\s*", re.I)
_SHORT_RESULT_DATE = r"\d{1,2}/\d{1,2}(?![/\d])"
_RESULT_DATE = re.compile(
    r"\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}[./-]\d{1,2}[./-](?:\d{4}|\d{2})|"
    r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2},?\s+\d{4}|"
    r"\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{4}|"
    rf"{_SHORT_RESULT_DATE}|today|tomorrow|yesterday|live)\b", re.I)


def _sofa_result_day(label, hints, today):
    relative = {"today": 0, "tomorrow": 1, "yesterday": -1}
    dates = _RESULT_DATE.findall(_SOFA_SCORE.sub(" ", label))
    for value in (*dates, *hints):
        if (text := value.strip().lower()) in relative:
            return today + timedelta(days=relative[text])
    if any(value.strip().lower() == "live" for value in (*dates, *hints)):
        return today
    for value in (*hints, *dates):
        text = value.strip()
        if re.fullmatch(r"\d{10}(?:\d{3})?", text):
            return _local_day(int(text) / (1000 if len(text) == 13 else 1))
        if re.fullmatch(_SHORT_RESULT_DATE, text):
            month, day = map(int, text.split("/"))
            if month > 12:
                month, day = day, month
            candidates = []
            for year in (today.year - 1, today.year, today.year + 1):
                try:
                    candidates.append(date(year, month, day))
                except ValueError:
                    continue
            if candidates:
                return min(candidates, key=lambda d: (abs((d - today).days), d > today))
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            pass
        text = text.replace(",", "").replace("-", "/").lower()
        formats = ("%b %d %Y", "%B %d %Y", "%d %b %Y", "%d %B %Y",
                   "%d.%m.%Y", "%d.%m.%y", "%m/%d/%Y", "%m/%d/%y", "%d/%m/%Y", "%d/%m/%y")
        for fmt in formats:
            try:
                return datetime.strptime(text, fmt).date()
            except ValueError:
                continue
    return None


def _local_day(timestamp):
    return datetime.fromtimestamp(timestamp).date()


def _sofa_result_timestamp(label, hints, day):
    for value in (*hints, label):
        text = value.strip()
        if re.fullmatch(r"\d{10}(?:\d{3})?", text):
            stamp = int(text)
            return stamp / 1000 if len(text) == 13 else stamp
        if not re.search(r"[T ]\d{2}:\d{2}", text):
            continue
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
    # Do not treat a live timer or a score as a scheduled kickoff.
    text = _SOFA_SCORE.sub(" ", label)
    for match in _RESULT_DATE.finditer(text):
        if match[0].lower() == "live":
            continue
        clock = re.match(r"[\s•·,]+([01]?\d|2[0-3]):([0-5]\d)\b(?![:\d])", text[match.end():])
        if clock:
            hour, minute = map(int, clock.groups())
            return datetime(day.year, day.month, day.day, hour, minute).timestamp()
    return None


def _sofa_day_allowed(day, anchor, strength, *, known_event=False):
    """The same teams have years of rematches, so a dated fixture must be near the post date."""
    if day is None:
        return known_event or strength >= _SOFA_SUFFIX_TEAM
    return known_event or abs((day - anchor).days) <= SOFA_DATE_WINDOW_DAYS


def _sofa_historical_esports_day_allowed(day, anchor):
    age = (anchor - day).days if day is not None else 0
    return SOFA_DATE_WINDOW_DAYS < age <= SOFA_ESPORTS_LOOKBACK_DAYS


def _sofa_historical_finished_event(event, anchor):
    return (event.get("sport") == "esports" and event.get("status") == "Finished"
            and not event.get("void")
            and all(type(event.get(key)) is int and event[key] >= 0 for key in ("home_score", "away_score"))
            and event.get("start")
            and _sofa_historical_esports_day_allowed(_local_day(event["start"]), anchor))


def _sofa_window(anchor):
    span = timedelta(days=SOFA_DATE_WINDOW_DAYS)
    return f"{anchor - span:%d.%m.%Y}–{anchor + span:%d.%m.%Y}"


def _exact_search_link(links, sport, home, away, aliases, today, *, event_id=None, post_day=None,
                       start_day=None, now=None, rejected=None, allow_historical=False,
                       unique_historical=True):
    """Pick the row naming both teams within the window around post_day (today when unknown).

    `today` resolves relative labels such as "Yesterday". `rejected` collects (href, label, kind, reason)."""
    def name(value):
        return " ".join(WOMEN_TAGS.sub(" ", _sofa_name(value, aliases, sport)).split())

    def reject(href, label, kind, reason):
        if rejected is not None:
            rejected.append((href, " ".join(label.split()), kind, reason))

    h, a = name(home), name(away)
    if not h or not a or h == a:
        reject("", f"{home} / {away}", "teams", "the pick does not name two different teams")
        return None
    anchor = post_day or today
    # A kickoff date read from the image only ranks rows inside the window; it never widens it.
    prefer = start_day if start_day and abs((start_day - anchor).days) <= SOFA_DATE_WINDOW_DAYS else anchor

    def pair_rank(left, right):
        return max(_sofa_pair_rank((h, a), (left, right), sport=sport),
                   _sofa_pair_rank((h, a), (right, left), sport=sport))

    def flat_rank(text):
        words = name(text).split()
        return max((pair_rank(" ".join(words[:i]), " ".join(words[i:])) for i in range(1, len(words))),
                   default=0)

    def label_rank(label):
        ranks = [0]
        for title in _RESULT_DATE.split(_SOFA_SCORE.sub(" ", label)):
            lines = [line.strip() for line in title.splitlines() if name(line)]
            ranks.extend(pair_rank(name(title[:sep.start()]), name(title[sep.end():]))
                         for sep in _SOFA_PAIR_SEPARATOR.finditer(title))
            ranks.extend(map(flat_rank, lines))
            ranks.extend(pair_rank(name(left), name(right)) for left, right in zip(lines, lines[1:]))
        return max(ranks)

    sport_slug = _sofa_sport_slug(sport)
    candidates = []
    historical = []
    for label, href, hints in links:
        url = urllib.parse.urljoin(SOFA_HOME, href)
        parts = urllib.parse.urlsplit(url)
        match = SOFA_MATCH_LINK.search(parts.path)
        if parts.scheme != "https" or parts.netloc not in _SOFA_SITE_HOSTS or not match:
            reject(href, label, "link", "not a SofaScore match link")
            continue
        if sport_slug and match["sport"] != sport_slug:
            reject(href, label, "sport", f"sport is {match['sport']}, expected {sport_slug}")
            continue
        strength = max(label_rank(label), flat_rank(urllib.parse.unquote(match["teams"])))
        if not strength:
            reject(href, label, "teams", f"teams do not match {home} and {away}")
            continue
        linked_id = re.fullmatch(r"id:(\d+)", parts.fragment)
        if event_id is not None and linked_id and linked_id[1] != str(event_id):
            reject(href, label, "event", f"event {linked_id[1]} is not the saved fixture {event_id}")
            continue
        known_event = event_id is not None and linked_id is not None
        day = _sofa_result_day(label, hints, today)
        in_window = _sofa_day_allowed(day, anchor, strength, known_event=known_event)
        old_esports_result = (
            allow_historical and sport_slug == "esports" and strength == _SOFA_EXACT_TEAM
            and _SOFA_SCORE.search(label) and _sofa_historical_esports_day_allowed(day, anchor)
        )
        if not in_window and not old_esports_result:
            if day is None:
                reject(href, label, "undated", "no date shown and the team names are only a partial match")
            else:
                reject(href, label, "date", f"date {day:%d.%m.%Y} is outside {_sofa_window(anchor)} "
                                            f"(post date ±{SOFA_DATE_WINDOW_DAYS} days)")
            continue
        date_distance = abs((day - prefer).days) if day else 0
        distance = date_distance * 86400
        if day is not None and now is not None:
            event_time = _sofa_result_timestamp(label, hints, day)
            if event_time is not None and _local_day(event_time) == day:
                distance = abs(event_time - now)
        rank = (not known_event, day is None, date_distance, distance, -strength)
        target = candidates if in_window else historical
        target.append((rank, (label, href, url, match["sport"])))
    if not candidates:
        if allow_historical and historical:
            if unique_historical:
                distinct = {(_sofa_linked_id(row[2]) or row[2], rank[2]) for rank, row in historical}
                if len(distinct) > 1:
                    for _, row in historical:
                        reject(row[1], row[0], "ambiguous", "several older finished esports matches match equally")
                    return None
            candidates = historical
    if not candidates:
        return None
    rank, match = min(candidates, key=lambda item: item[0])
    if rank[-1] == -_SOFA_SUFFIX_TEAM:
        tied = {_sofa_linked_id(row[2]) or row[2] for key, row in candidates if key == rank}
        if len(tied) > 1:
            for key, row in candidates:
                if key == rank:
                    reject(row[1], row[0], "ambiguous", "several fixtures match the pick equally well")
            return None
    return match


_SOFA_REJECT_ORDER = ("link", "sport", "teams", "event", "undated", "date", "ambiguous")
_SOFA_REJECT_RU = {"link": "не ссылка на матч", "sport": "другой вид спорта", "teams": "не совпали обе команды",
                   "event": "не тот сохранённый матч", "undated": "нет даты при неполном совпадении названий",
                   "date": "дата вне окна", "ambiguous": "несколько одинаково подходящих матчей"}


def _sofa_rejections(rejected):
    """One (label, kind, reason) per link: a row carries several labels, so keep its furthest check."""
    by_link = {}
    for href, label, kind, reason in rejected:
        seen = by_link.get(href)
        if seen is None or _SOFA_REJECT_ORDER.index(kind) > _SOFA_REJECT_ORDER.index(seen[1]):
            by_link[href] = (label, kind, reason)
    return list(by_link.values())


def _sofa_no_match_detail(queries, shown, rows, anchor):
    asked = ", ".join(f"«{query}»" for query in queries)
    if not shown:
        return f"SofaScore не показал ни одного матча по запросу {asked}."
    counts = {}
    for _, kind, _ in rows:
        counts[kind] = counts.get(kind, 0) + 1
    window = f" {_sofa_window(anchor)} (±{SOFA_DATE_WINDOW_DAYS} дня от даты поста)"
    parts = [f"{_SOFA_REJECT_RU[kind]}{window if kind == 'date' else ''} — {counts[kind]}"
             for kind in _SOFA_REJECT_ORDER if kind in counts]
    return f"SofaScore показал матчей: {shown}, ни один не подошёл по запросу {asked}: {'; '.join(parts)}."


def _search_sofa_page(sport, home, away, aliases, today, event_id, deadline, *, post_day=None,
                      start_day=None, now=None, map_number=None, map_score_number=None):
    from playwright.sync_api import Error

    log = logging.getLogger("tips")
    page = _ensure_page(deadline)
    show_browser = _pw.get("show_browser", SHOW_BROWSER)
    is_esports = _sofa_sport_slug(sport) == "esports"

    first_team, second_team = (_sofa_query_name(team, aliases, sport) for team in (home, away))
    query = f"{first_team} {second_team}"
    alternatives = []

    def add_alternative(value):
        if value and value != query and value not in alternatives:
            alternatives.append(value)

    if is_esports:
        add_alternative(f"{first_team} {second_team.casefold()}")
    split_query = None
    if not sport or is_esports:
        split_query = " ".join(map(_split_esports_name, (first_team, second_team)))
        add_alternative(split_query)
    if is_esports:
        add_alternative(query.casefold())
    if first_team and second_team:
        add_alternative(first_team)

    def select(links, rejected=None, *, allow_historical=False, unique_historical=True):
        return _exact_search_link(links, sport, home, away, aliases, today, event_id=event_id,
                                  post_day=post_day, start_day=start_day, now=now, rejected=rejected,
                                  allow_historical=allow_historical, unique_historical=unique_historical)

    def selected_day(links, match):
        return next((_sofa_result_day(label, hints, today) for label, href, hints in links
                     if (label, href) == match[:2]), None)

    ready_state = {"rows": None, "since": None}

    def ready(links):
        match = select(links, allow_historical=True, unique_historical=False)
        # A dated match already passed the window; an undated one may still gain its date.
        dated = match is not None and selected_day(links, match) is not None
        known_event = match is not None and event_id is not None and _sofa_linked_id(match[2]) == str(event_id)
        if not (dated or known_event):
            ready_state.update(rows=None, since=None)
            return False
        rows = tuple((label, href, tuple(hints)) for label, href, hints in links)
        clock = time.monotonic()
        if rows != ready_state["rows"]:
            ready_state.update(rows=rows, since=clock)
            return False
        return clock - ready_state["since"] >= 1

    box = None

    def run_query(text):
        nonlocal box
        box, before = fill_sofa_search(page, text, deadline=deadline, show_browser=show_browser, trace=log.info)
        scope, links = wait_for_sofa_results(page, box, before, deadline=deadline, ready=ready)
        if before and not select(links, allow_historical=True):
            # Retyping a query redraws rows that were on screen before typing; they are results too.
            shown = [row for row in _sofa_link_rows(page) if row in before]
            if select(shown, allow_historical=True):
                log.info("SofaScore kept %d result(s) that were visible before typing; checking them.", len(shown))
                links = shown
        return scope, links

    try:
        queries = [query]
        observed = {}

        def remember(rows):
            for label, href, hints in rows:
                observed[(label, href, tuple(hints))] = ((label, href, hints), queries[-1])

        def observed_rows():
            return [row for row, _ in observed.values()]

        scope, links = run_query(query)
        remember(links)
        for retry in alternatives:
            if links and not is_esports and retry != split_query:
                break
            rejected_attempt = []
            if select(links, rejected_attempt) or any(row[2] == "ambiguous" for row in rejected_attempt):
                break
            budget = 20 if select(observed_rows(), allow_historical=True) else 5
            if _sofa_time_left(deadline) <= budget:
                break
            log.info('SofaScore returned no matching dropdown candidate; retrying with "%s".', retry)
            ready_state.update(rows=None, since=None)
            queries.append(retry)
            scope, links = run_query(retry)
            remember(links)
        _sofa_wait_ms(deadline, 1)
        rejected = []
        match = select(observed_rows(), rejected, allow_historical=True)
        if match and not any(row[:2] == match[:2] for row in links):
            # Results from an earlier query must be visible again before we can click.
            retry = next(query_text for row, query_text in observed.values() if row[:2] == match[:2])
            ready_state.update(rows=None, since=None)
            queries.append(retry)
            scope, links = run_query(retry)
            remember(links)
            match = select(observed_rows(), rejected, allow_historical=True)
            if match and not any(row[:2] == match[:2] for row in links):
                match = None
        if match:
            day = selected_day(links, match)
            historical_match = bool(day and not _sofa_day_allowed(day, post_day or today, _SOFA_EXACT_TEAM))
            extra = {key: value for key, value in (("map_number", map_number),
                                                   ("map_score_number", map_score_number)) if value}
            if match[3] == "esports" and day:
                extra["display_day"] = day
            events = _open_sofa_result(page, scope, match, deadline, show_browser=show_browser, expected_id=event_id,
                                       **extra)
            if day and any(event.get("start") and abs((_local_day(event["start"]) - day).days) > 1 for event in events):
                raise SofaBrowserError("Дата открытого матча SofaScore не совпадает с датой в результатах поиска.")
            if historical_match:
                anchor = post_day or today
                if all(_sofa_historical_finished_event(event, anchor) for event in events):
                    for event in events:
                        event["_sofa_historical_fallback"] = True
            return events
        rows = _sofa_rejections(rejected)
        shown = len({href for _, href, _ in links})
        log.info("No matching SofaScore link after checking %d dropdown candidates.", shown)
        for label, _, reason in rows[:12]:
            log.info('SofaScore candidate rejected: "%s": %s.', label or "(no label)", reason)
        raise SofaBrowserError(_sofa_no_match_detail(queries, shown, rows, post_day or today))
    finally:
        try:
            clear = box if box is not None else page.locator(SOFA_FOCUSED_INPUT).first
            clear.fill("", timeout=500)
        except Error:
            pass


def _sofa_linked_id(url):
    fragment = urllib.parse.urlsplit(url).fragment
    match = re.fullmatch(r"id:(\d+)", fragment)
    return match[1] if match else None


def _sofa_map_results(page, event, deadline, *, read_games=None):
    from playwright.sync_api import Error

    try:
        response = page.request.get(f"{SOFA_HOME}api/v1/event/{event['event_id']}/esports-games",
                                    timeout=_sofa_wait_ms(deadline, 3000))
        try:
            if read_games:
                return read_games(response, event)
            games = response.json().get("games") if response.ok else None
        finally:
            response.dispose()
    except (Error, ValueError, AttributeError, concurrent.futures.TimeoutError) as exc:
        if _is_target_closed_error(exc):
            raise
        return {}
    return _parse_sofa_map_results(games, event)


def _sofa_map_winners(page, event, deadline):
    return _sofa_map_results(page, event, deadline).get("map_winners", {})


def _sofa_provider_id(value):
    if type(value) is int and value > 0:
        return str(value)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _sofa_game_score(game, side):
    value = game.get(f"{side}Score")
    if type(value) is int and value >= 0:
        return value
    if not isinstance(value, dict):
        return None
    scores = []
    for key in ("current", "display"):
        if key not in value:
            continue
        score = value[key]
        if score is None:
            continue
        if type(score) is not int or score < 0:
            return None
        scores.append(score)
    return scores[0] if scores and len(set(scores)) == 1 else None


def _parse_sofa_map_results(games, event):
    scores = (event.get("home_score"), event.get("away_score"))
    if not all(type(score) is int and score >= 0 for score in scores):
        return {}
    event_ids = tuple(_sofa_provider_id(event.get(f"{side}_team_id")) for side in ("home", "away"))
    event_names = tuple(norm(event.get(side)) for side in ("home", "away"))
    # A partial list cannot identify the first map safely, even if a game has finished.
    if not isinstance(games, list) or len(games) != sum(scores):
        return {}
    if not all(isinstance(game, dict) and type(game.get("startTimestamp")) is int
               and game["startTimestamp"] > 0 for game in games):
        return {}
    if len({game["startTimestamp"] for game in games}) != len(games):
        return {}
    winners, map_scores = [], {}
    for number, game in enumerate(sorted(games, key=lambda game: game["startTimestamp"]), 1):
        status, winner = game.get("status"), game.get("winnerCode")
        if not isinstance(status, dict) or status.get("type") != "finished" or type(winner) is not int or winner not in (1, 2):
            return {}
        teams = tuple(game.get(f"{side}Team") or {} for side in ("home", "away"))
        if not all(isinstance(team, dict) for team in teams):
            return {}
        game_ids = tuple(_sofa_provider_id(team.get("id")) for team in teams)
        game_names = tuple(norm(team.get("name")) for team in teams)
        def compatible(game_side, event_side):
            if game_ids[game_side] and event_ids[event_side]:
                return game_ids[game_side] == event_ids[event_side]
            name, expected = game_names[game_side], event_names[event_side]
            return not name or not expected or name == expected

        directions = [i for i, direction in enumerate(((0, 1), (1, 0)))
                      if all(compatible(j, k) for j, k in enumerate(direction))]
        if not directions:
            return {}
        reversed_teams = directions == [1]
        winner = 3 - winner if reversed_teams else winner
        winners.append(winner)

        game_score = (_sofa_game_score(game, "home"), _sofa_game_score(game, "away"))
        # Winner-only feeds historically use event order. Round scores require confirmed orientation.
        if len(directions) != 1 or None in game_score:
            continue
        if reversed_teams:
            game_score = tuple(reversed(game_score))
        # Dota 2's map scores are kills, not the condition that decides the winner.
        if event.get("esports_game") != "dota2" and (
            game_score[0] == game_score[1] or winner != (1 if game_score[0] > game_score[1] else 2)
        ):
            return {}
        map_scores[number] = game_score
    if (winners.count(1), winners.count(2)) != scores:
        return {}
    result = {"map_winners": dict(enumerate(winners, start=1))}
    if map_scores:
        result["map_scores"] = map_scores
    return result


def _parse_sofa_map_winners(games, event):
    return _parse_sofa_map_results(games, event).get("map_winners", {})


_ESPORTS_MAP_HEADING = re.compile(r"^(?:map|game)\s*#?(\d+)(?:\s*[-–—:]\s*.+)?$", re.I)
_ESPORTS_SCORE_PAIR = re.compile(r"(\d{1,3})(?:\s*[-–—−:：]\s*|\n)(\d{1,3})")


def _visible_esports_maps(text, event):
    sides = {norm(event[side]): i for i, side in enumerate(("home", "away"), 1)}
    if len(sides) != 2 or "" in sides:
        return {}
    sections = {}
    blocks = None
    previous_heading = False
    for line in filter(None, map(str.strip, text.splitlines())):
        if heading := _ESPORTS_MAP_HEADING.fullmatch(line):
            # Adjacent headings can be tab labels, not the identity of the visible scorecard.
            blocks = None if previous_heading else sections.setdefault(int(heading[1]), [])
            if blocks is not None:
                blocks.append([])
            previous_heading = True
        else:
            if blocks and len(blocks[-1]) < 12:
                blocks[-1].append(line)
            previous_heading = False

    maps = {}
    total = event["home_score"] + event["away_score"]
    for number, blocks in sections.items():
        if not 1 <= number <= total:
            continue
        candidates = set()
        for lines in blocks:
            if any(re.fullmatch(r"live|upcoming|not started|in progress", line, re.I) for line in lines):
                continue
            winners, scores = set(), set()
            teams = [(i, sides[norm(line)]) for i, line in enumerate(lines) if norm(line) in sides]
            team_scores = {}
            for i, line in enumerate(lines):
                if named := re.fullmatch(r"(?:winner\s*:?\s*(.+)|(.+)\s+(?:won|winner))", line, re.I):
                    if side := sides.get(norm(named[1] or named[2])):
                        winners.add(side)
                if line.rstrip(":").lower() == "winner" and i + 1 < len(lines):
                    if side := sides.get(norm(lines[i + 1])):
                        winners.add(side)
                if row := re.fullmatch(r"(.+?)\s+(\d{1,3})", line):
                    if side := sides.get(norm(row[1])):
                        team_scores.setdefault(side, set()).add(int(row[2]))
            if len(team_scores) == 2 and all(len(values) == 1 for values in team_scores.values()):
                scores.add(tuple(next(iter(team_scores[side])) for side in (1, 2)))
            for (left, first), (right, second) in zip(teams, teams[1:]):
                if first == second or not 2 <= right - left <= 4:
                    continue
                middle = lines[left + 1:right]
                pair = _ESPORTS_SCORE_PAIR.fullmatch("\n".join(middle))
                if pair:
                    score = tuple(map(int, pair.groups()))
                    scores.add(score if first == 1 else score[::-1])
            if len(winners) <= 1 and len(scores) <= 1 and (winners or scores):
                candidates.add((next(iter(winners), None), next(iter(scores), None)))
        if len(candidates) == 1:
            maps[number], = candidates
    return maps


def _esports_map_fallback(event, maps):
    winners = dict(event.get("map_winners", {}))
    scores = dict(event.get("map_scores", {}))
    for number, (winner, score) in maps.items():
        api_winner = winners.get(number)
        if api_winner and winner and api_winner != winner:
            continue
        winner = api_winner or winner
        if score == (0, 0):
            score = None
        if score and event.get("esports_game") == "cs2":
            score_winner = 1 if score[0] > score[1] else 2 if score[1] > score[0] else None
            if not score_winner or (winner and winner != score_winner):
                score = None
            else:
                winner = score_winner
        if winner:
            winners[number] = winner
        if score:
            scores.setdefault(number, score)
    if any(list(winners.values()).count(side) > event[key]
           for side, key in enumerate(("home_score", "away_score"), 1)):
        return {}
    return {"map_winners": winners, "map_scores": scores}


def _finished_esports_card(text, event_id, display_day, start=None):
    """Read one finished series header, not scores from the search list or other fixtures."""
    text = "\n".join(line.strip() for line in text.splitlines() if line.strip())
    team = r"(?=[^\n]*[^\W\d_])[\w][\w .'’&()+-]{0,79}"
    hs, aw = r"(?P<hs>\d{1,2})", r"(?P<as>\d{1,2})"
    score = rf"{hs}(?:\s*[-–—−:：]\s*|\n){aw}"
    final = r"(?:Finished|Full[ -]time|Ended)"
    matches = []
    for middle in (rf"{score}\n{final}\n(?P<away>{team})",
                   rf"{score}\n(?P<away>{team})\n{final}",
                   rf"(?P<away>{team})\n{score}\n{final}",
                   rf"{hs}\n{final}\n{aw}\n(?P<away>{team})"):
        matches.extend(re.finditer(rf"(?im)^(?P<home>{team})\n{middle}$", text))
    if len(matches) != 1:
        return None
    m = matches[0]
    home_score, away_score = int(m["hs"]), int(m["as"])
    if not home_score + away_score:
        return None
    # With no provider kickoff, the visible card must independently identify the match date.
    date_line = text[m.end():].lstrip("\n").split("\n", 2)
    kickoff_text = "\n".join(date_line[:2])
    if (date_match := _RESULT_DATE.match(kickoff_text)) and re.search(r"\d{4}", date_match[0]):
        value = date_match[0].replace(",", "")
        days = set()
        for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%d.%m.%Y",
                    "%d %b %Y", "%d %B %Y", "%b %d %Y", "%B %d %Y"):
            try:
                days.add(datetime.strptime(value, fmt).date())
            except ValueError:
                continue
        expected_day = _local_day(start) if start else display_day
        if expected_day:
            days &= {expected_day}
        if len(days) != 1:
            return None
        if not start:
            day, = days
            clock = re.match(r"[\s•·,]+(\d{1,2}:\d{2})(?:[ \t]*(am|pm))?\b",
                             kickoff_text[date_match.end():], flags=re.I)
            if clock:
                try:
                    when = datetime.strptime(" ".join(v for v in clock.groups() if v),
                                             "%I:%M %p" if clock[2] else "%H:%M").time()
                    start = datetime.combine(day, when).timestamp()
                except ValueError:
                    return None
    if not start:
        return None
    return {"home": m["home"].strip(), "away": m["away"].strip(),
            "start": start, "event_id": int(event_id), "sport": "esports",
            "women": False, "status": "Finished", "void": False, "postponed": False,
            "home_score": home_score, "away_score": away_score, "source": "SofaScore (esports)",
            "detail": "Finished"}


def _has_esports_series_score(result):
    scores = (result.get("home_score"), result.get("away_score"))
    return (result["status"] == "Finished" and all(type(score) is int and score >= 0 for score in scores)
            and sum(scores) > 0)


def _open_sofa_result(page, scope, match, deadline, *, show_browser, expected_id=None, map_number=None,
                      map_score_number=None, display_day=None):
    from playwright.sync_api import Error, TimeoutError as BrowserTimeout

    log = logging.getLogger("tips")
    label, href, url, slug = match
    log.info('[Debug] Clicking result: "%s" (%s)', " ".join(label.split()) or url, url)
    result_url = urllib.parse.urlsplit(url)
    path = result_url.path.rstrip("/")
    selected_id = str(expected_id) if expected_id is not None else _sofa_linked_id(url)

    def is_match_page(value):
        parts = urllib.parse.urlsplit(value)
        route = SOFA_MATCH_LINK.search(parts.path)
        if parts.scheme != "https" or parts.netloc not in _SOFA_SITE_HOSTS or not route or route["sport"] != slug:
            return False
        opened_id = _sofa_linked_id(value)
        if selected_id is not None and opened_id is not None:
            return opened_id == selected_id
        return parts.path.rstrip("/") == path

    details_url = re.compile(r"^https://(?:www\.|api\.)?sofascore\.com/api/v1/event/(\d+)"
                             r"(?P<maps>/esports-games)?/?(?:\?.*)?$")
    requests, completed = {}, {}
    completed_maps = {}
    opened = False
    fetched = False
    parsed = result = None
    evidence = {}
    opened_url = None
    next_map_fetch = 0
    map_api_forbidden = False

    def score_evidence(source, raw):
        if evidence.get(source) != raw:
            evidence[source] = raw
            log.info("[Debug] Raw %s: %r", source, raw)

    def on_request(request):
        route = details_url.fullmatch(request.url)
        if opened and route and (selected_id is None or selected_id == route[1]):
            requests[request] = (route[1], bool(route["maps"]))

    def on_finished(request):
        if entry := requests.pop(request, None):
            event_id, maps = entry
            (completed_maps if maps else completed).setdefault(event_id, []).append(request)

    def on_failed(request):
        requests.pop(request, None)

    def read_event(response, event_id):
        if response is not None:
            if not response.ok:
                raise SofaBrowserError(f"SofaScore вернул HTTP {response.status} для матча.")
            try:
                data = response.json().get("event") or {}
                if str(data.get("id")) == event_id:
                    if slug == "esports":
                        score_evidence("event score fields", {k: data.get(k) for k in ("status", "homeScore", "awayScore")})
                    return data
            except (Error, ValueError, AttributeError):
                pass
        return None

    def read_match_text(limit):
        try:
            main = page.locator("main:visible, [role='main']:visible").first
            return (main if main.count() else page.locator("body")).inner_text(timeout=_sofa_wait_ms(limit, 500))
        except (Error, concurrent.futures.TimeoutError) as exc:
            if _is_target_closed_error(exc):
                raise
            score_evidence("match header", "(not readable)")
            return None

    def read_visible_result(opened_id, limit, parsed):
        visible = read_match_text(limit)
        if visible is None:
            return None
        lines = [line for line in visible.splitlines() if line.strip()]
        header = "\n".join(lines[:16])
        if parsed:
            names = {norm(parsed[side]) for side in ("home", "away")}
            index = next((i for i, line in enumerate(lines) if norm(line) in names), 0)
            header = "\n".join(lines[index:index + 12])
        score_evidence("match header", header[:900])
        if not opened_id or not is_match_page(page.url):
            return None
        if _sofa_linked_id(page.url) != opened_id and not (parsed and str(parsed["event_id"]) == opened_id):
            return None
        fallback = _finished_esports_card(header if parsed else visible, opened_id, display_day,
                                         parsed["start"] if parsed else None)
        if fallback and parsed is not None:
            names = tuple(_sofa_name(parsed[side], sport=slug) for side in ("home", "away"))
            visible_names = tuple(_sofa_name(fallback[side], sport=slug) for side in ("home", "away"))
            direct = _sofa_pair_rank(names, visible_names, sport=slug)
            reverse = _sofa_pair_rank(names, visible_names[::-1], sport=slug)
            if direct == reverse:
                return None
            scores = fallback["home_score"], fallback["away_score"]
            if reverse > direct:
                scores = scores[::-1]
            if parsed["status"] == "Finished" and any(parsed[key] not in (None, 0, score)
                                                      for key, score in zip(("home_score", "away_score"), scores)):
                return None
            return dict(parsed, status="Finished", start=fallback["start"], home_score=scores[0], away_score=scores[1],
                        detail="Finished")
        return fallback

    def read_games(response, result):
        nonlocal map_api_forbidden
        if response is not None and not response.ok and response.status == 403:
            map_api_forbidden = True
        games = response.json().get("games") if response is not None and response.ok else None
        score_evidence("esports-games", repr(games)[:1200] if games is not None
                       else f"HTTP {response.status}" if response is not None else "(no response)")
        return _parse_sofa_map_results(games, result)

    def read_captured_map_results(opened_id, result):
        for request in completed_maps.pop(opened_id, ()):
            try:
                if maps := read_games(request.response(), result):
                    return maps
            except (Error, ValueError, AttributeError) as exc:
                if _is_target_closed_error(exc):
                    raise
                score_evidence("esports-games", str(exc)[:300])
        return {}

    def has_requested_maps(result):
        return ((not map_number or map_number in result.get("map_winners", {}))
                and (not map_score_number or map_score_number in result.get("map_scores", {})))

    until = min(deadline, time.monotonic() + SOFA_PAGE_TIMEOUT_MS / 1000)
    verified = False
    api_error = None
    link = scope.locator(f"a[href={json.dumps(href, ensure_ascii=False)}]:visible").first
    page.on("request", on_request)
    page.on("requestfinished", on_finished)
    page.on("requestfailed", on_failed)
    try:
        try:
            opened = True
            link.click(timeout=_sofa_wait_ms(until, SOFA_PAGE_TIMEOUT_MS))
            page.wait_for_url(lambda value: is_match_page(value) or _is_sofa_verification(value),
                              wait_until="domcontentloaded", timeout=_sofa_wait_ms(until, SOFA_PAGE_TIMEOUT_MS))
        except (BrowserTimeout, concurrent.futures.TimeoutError):
            if not _is_sofa_verification(page.url):
                raise
        while True:
            if _is_sofa_verification(page.url):
                if verified:
                    raise SofaVerificationRequired("SofaScore still requires verification for the match page.")
                verified = _wait_for_sofa_verification(page, show_browser=show_browser, deadline=deadline)
                until = min(deadline, time.monotonic() + SOFA_PAGE_TIMEOUT_MS / 1000)
            if is_match_page(page.url):
                if opened_url is None:
                    opened_url = page.url
                    log.info("[Debug] Opened match page: %s", opened_url)
                    if slug == "esports":
                        until = min(deadline, time.monotonic() + SOFA_PAGE_TIMEOUT_MS / 1000)
                opened_id = selected_id or _sofa_linked_id(page.url)
                response_id = opened_id or (next(iter(completed)) if len(completed) == 1 else None)
                pending = completed.get(response_id, [])
                event = None
                try:
                    for request in pending:
                        event = read_event(request.response(), response_id)
                        if event:
                            break
                    if not event and not parsed and opened_id and not fetched and (opened_id, False) not in requests.values():
                        # A cached navigation may not issue a new event request.
                        fetched = True
                        budget = 3000 if slug == "esports" else SOFA_PAGE_TIMEOUT_MS
                        response = page.request.get(f"{SOFA_HOME}api/v1/event/{opened_id}",
                                                    timeout=_sofa_wait_ms(until, budget))
                        try:
                            event = read_event(response, opened_id)
                        finally:
                            response.dispose()
                except (SofaBrowserError, Error, concurrent.futures.TimeoutError) as exc:
                    if slug != "esports" or _is_target_closed_error(exc):
                        raise
                    api_error = exc
                finally:
                    pending.clear()
                if is_match_page(page.url):
                    if event and (events := _parse_sofa({"events": [event]}, slug)):
                        parsed = events[0]
                    if parsed and (slug != "esports" or parsed["void"] or parsed["postponed"]):
                        return [dict(parsed, match_url=page.url)]
                    if slug == "esports":
                        if result is None or not result["start"] or not _has_esports_series_score(result):
                            if parsed and parsed["start"] and _has_esports_series_score(parsed):
                                result = parsed
                            else:
                                result = read_visible_result(opened_id or response_id, until, parsed) or parsed
                        if result:
                            result["match_url"] = page.url
                        if result and result["start"] and _has_esports_series_score(result):
                            result_id = str(result["event_id"])
                            result.update(read_captured_map_results(result_id, result))
                            if (not has_requested_maps(result) and not map_api_forbidden
                                    and time.monotonic() >= next_map_fetch
                                    and (result_id, True) not in requests.values()):
                                result.update(_sofa_map_results(page, result, until, read_games=read_games))
                                next_map_fetch = time.monotonic() + 1
                            if (next_map_fetch or map_api_forbidden) and not has_requested_maps(result):
                                if visible := read_match_text(until):
                                    maps = _visible_esports_maps(visible, result)
                                    score_evidence("HTML map results", maps)
                                    result.update(_esports_map_fallback(result, maps))
                            if has_requested_maps(result):
                                log.info("[Debug] Read esports score: %s:%s; map winners=%s; map scores=%s",
                                         result["home_score"], result["away_score"],
                                         result.get("map_winners", {}), result.get("map_scores", {}))
                                return [result]
            page.wait_for_timeout(_sofa_wait_ms(until, 250))
    except (BrowserTimeout, concurrent.futures.TimeoutError) as exc:
        wanted = ("finished series header with both teams, a non-zero map count and a verified kickoff"
                  if slug == "esports" else "match event")
        if result and result["start"] and _has_esports_series_score(result):
            missing = []
            if map_number and map_number not in result.get("map_winners", {}):
                missing.append(f"winner of map {map_number}")
            if map_score_number and map_score_number not in result.get("map_scores", {}):
                missing.append(f"score of map {map_score_number}")
            wanted = " and ".join(missing)
        log.warning("[Debug] Timeout waiting for score element: expected %s; found %r; API error=%s; URL=%s",
                    wanted, evidence, api_error, page.url)
        if result and is_match_page(page.url):
            return [result]
        if not _sofa_time_left(deadline):
            raise concurrent.futures.TimeoutError from exc
        if isinstance(api_error, SofaBrowserError):
            raise api_error from exc
        raise SofaBrowserError("Истёк лимит загрузки страницы результата SofaScore (10 секунд).") from exc
    finally:
        page.remove_listener("request", on_request)
        page.remove_listener("requestfinished", on_finished)
        page.remove_listener("requestfailed", on_failed)


def _search_sofa(sport, home, away, aliases, today, event_id, *, post_day=None, start_day=None, now=None,
                 map_number=None, map_score_number=None):
    deadline = time.monotonic() + SOFA_SEARCH_SECONDS
    # Reserve a second for diagnostics and clearing the input before the caller moves on.
    future = _pw_ex.submit(_search_sofa_page_with_recovery, sport, home, away, aliases, today, event_id, deadline - 1,
                           post_day=post_day, start_day=start_day, now=now, map_number=map_number,
                           map_score_number=map_score_number)
    try:
        return future.result(timeout=_sofa_time_left(deadline))
    except concurrent.futures.TimeoutError as exc:
        future.cancel()
        message = "SofaScore lookup unresolved: 60-second search limit reached."
        logging.getLogger("tips").warning("%s", message)
        raise SofaBrowserError(message) from exc
    except SofaBrowserError:
        raise
    except Exception as exc:
        future.cancel()
        raise SofaBrowserError(f"Ошибка поиска SofaScore ({type(exc).__name__}).") from exc


def _search_sofa_page_with_recovery(sport, home, away, aliases, today, event_id, deadline, **kwargs):
    args = (sport, home, away, aliases, today, event_id, deadline)
    try:
        return _search_sofa_page(*args, **kwargs)
    except Exception as exc:
        if not _is_target_closed_error(exc):
            raise
        if not _sofa_time_left(deadline):
            raise concurrent.futures.TimeoutError from exc
        logging.getLogger("tips").warning("SofaScore page closed unexpectedly; reopening and retrying once.")
        _close_browser_on_worker()
        if not _sofa_time_left(deadline):
            raise concurrent.futures.TimeoutError from exc
        return _search_sofa_page(*args, **kwargs)


def lookup_sofascore(sport, home, away, start_ts=None, now=None, aliases=None, *, time_assumed=False, event_id=None,
                     post_ts=None, map_number=None, map_score_number=None):
    """Look up a fixture for settlement. A weak, one-team or ambiguous match is never enough.

    The fixture must start within SOFA_DATE_WINDOW_DAYS of the Telegram post date (post_ts)."""
    now = int(now or time.time())
    sport = _sofa_sport_name(sport) or _known_fixture_sport(home, away, aliases)
    today = _local_day(now)
    base = {"status": "unresolved", "checked_at": now, "source": None}
    if not (home and away):
        return dict(base, status="Unknown", detail="Для поиска матча нужно распознать обе команды или обоих участников.")
    start_day = _local_day(start_ts) if start_ts and not time_assumed else None
    # Without a post date, fall back to the stated kickoff, then to an assumed one, then to today.
    anchor = (_local_day(post_ts) if post_ts else None) or start_day or (
        min(_local_day(start_ts), today) if start_ts else today)

    def participant_ranks(candidate):
        category = candidate.get("sport") or sport
        def rank(first, second):
            left = _sofa_event_names(home, candidate[first], aliases, candidate["women"], category)
            right = _sofa_event_names(away, candidate[second], aliases, candidate["women"], category)
            return _sofa_pair_rank((left[0], right[0]), (left[1], right[1]), sport=category)
        return rank("home", "away"), rank("away", "home")

    def matches_date(candidate, *, allow_historical=False):
        start = candidate.get("start")
        if not start:
            return False
        day = _local_day(start)
        if _sofa_day_allowed(day, anchor, _SOFA_EXACT_TEAM, known_event=event_id is not None):
            return True
        if not allow_historical or not candidate.get("_sofa_historical_fallback"):
            return False
        direct, reverse = participant_ranks(candidate)
        return (direct != reverse and max(direct, reverse) == _SOFA_EXACT_TEAM
                and _sofa_historical_finished_event(candidate, anchor))

    pair = tuple(sorted((_sofa_name(home, aliases, sport), _sofa_name(away, aliases, sport))))
    key = (sport, pair)
    clock = time.monotonic()
    for expired in [k for k, (until, _) in _sofa_cache.items() if until <= clock]:
        del _sofa_cache[expired]
    cached = _sofa_cache.get(key)
    candidates = (entry for (_, cached_pair), entry in _sofa_cache.items() if cached_pair == pair) if sport is None else (
        [cached] if cached else [])
    by_id = {}
    for _, item in candidates:
        if event_id is not None and str(item["event_id"]) != str(event_id):
            continue
        if map_number and item["status"] == "Finished" and map_number not in item.get("map_winners", {}):
            continue
        if (map_score_number and item["status"] == "Finished"
                and map_score_number not in item.get("map_scores", {})):
            continue
        direct, reverse = participant_ranks(item)
        if direct != reverse and matches_date(item):
            by_id[str(item["event_id"])] = item
    event = next(iter(by_id.values())) if len(by_id) == 1 else None
    hit = event is not None
    if not hit:
        try:
            extra = {key: value for key, value in (("map_number", map_number),
                                                   ("map_score_number", map_score_number)) if value}
            events = _search_sofa(sport, home, away, aliases, today, event_id, post_day=anchor,
                                  start_day=start_day, now=int(post_ts or now), **extra)
        except SofaBrowserError as exc:
            return dict(base, detail=str(exc))
        if len(events) != 1:
            return dict(base, detail="Не удалось однозначно найти матч SofaScore по обеим командам и дате.")
        event, = events
    if not event.get("event_id") or (event_id is not None and str(event["event_id"]) != str(event_id)):
        return dict(base, detail="Не удалось сверить идентификатор матча на SofaScore.")
    direct, reverse = participant_ranks(event)
    if direct == reverse:
        return dict(base, detail="Участники открытого матча на SofaScore не совпадают с прогнозом.")
    if not matches_date(event, allow_historical=True):
        if not event.get("start"):
            return dict(base, detail="SofaScore не указал дату начала открытого матча.")
        return dict(base, detail=f"Открытый матч SofaScore начался {_local_day(event['start']):%d.%m.%Y}: вне окна "
                                 f"{_sofa_window(anchor)} (±{SOFA_DATE_WINDOW_DAYS} дня от даты поста).")
    result = dict(event, swapped=reverse > direct, match_score=1.0)
    missing_final = result["status"] == "Finished" and not result.get("void") and (
        not _has_esports_series_score(result) if result["sport"] == "esports"
        else None in (result.get("home_score"), result.get("away_score")))
    if missing_final:
        result["detail"] = "Матч завершён, но SofaScore пока не опубликовал итоговый счёт."
    elif result["status"] == "Unknown":
        result["detail"] = ("Матч перенесён; жду обновления SofaScore." if result.get("postponed")
                            else "SofaScore не присвоил матчу итоговый статус.")
    if not hit:
        event = dict(event, checked_at=now)
        ttl = _SOFA_CACHE_TTL.get(event["status"], 0)
        if event["status"] == "Upcoming":
            ttl = min(ttl, event["start"] - now)
        if missing_final:
            ttl = 0
        if ttl > 0:
            entry = (time.monotonic() + ttl, event)
            _sofa_cache[key] = entry
            if sport is None and event.get("sport"):
                _sofa_cache[event["sport"], pair] = entry
    return dict(result, checked_at=event["checked_at"], fixture_verified=True)


def lookup(sport, home, away, start_ts=None, now=None, aliases=None):
    """Look up an event using the sole configured source, SofaScore."""
    return lookup_sofascore(sport, home, away, start_ts, now, aliases)