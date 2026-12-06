# Betting tips monitor (personal, read-only, $0)

Reads your 5 Telegram channels (public and private) with your own account, finds betting tips in text
and images, writes them in Russian, checks whether the event is upcoming/live/finished, sends them to
you through your own bot, checks the result about 5 hours later and keeps per-channel statistics.
It never posts in channels, never joins anything, never publishes the bot and never places bets.

## What it costs: $0 (limits checked 18.11.2026)
| Part | Service | Why it is free | Limit that matters |
|---|---|---|---|
| Reading channels | Telegram API + Telethon (MIT) | Telegram API is free for personal apps | Read-only use; a spare account is safest |
| Sending to you | Telegram Bot API (@BotFather) | Free | Messages to one chat: far below limits |
| Image reading | Tesseract OCR (Apache 2.0), on your PC | Open source | Accuracy depends on image quality |
| Translation | Argos Translate (MIT), on your PC, optional | Open source, offline | Large download (models + libraries) |
| Event status / results | SofaScore in Playwright Chromium | No key, no account | Pages may require user verification |
| Storage | SQLite file on your PC | Built into Python | None |
| Backups | Encrypted files on your PC + your bot chat | Free | Bot files up to 50 MB (the DB is far smaller) |
No account with a card, no trial and no paid plan is used anywhere.

## Setup (Windows; on macOS/Linux use python3)
1. Install **Python 3.12+** from python.org (tick "Add to PATH").
2. Install **Tesseract**: Windows installer from the UB Mannheim build (github.com/UB-Mannheim/tesseract/wiki);
   tick the Russian language pack. Add its folder to PATH.
3. Install **Google Chrome**. In this folder, run `python -m pip install -r requirements.txt`,
   then `python -m playwright install chromium`. Installing Playwright's Chromium alone is not enough:
   if the monitor cannot attach to a running Chrome session via CDP, it checks for Playwright's Chromium
   binary and launches Google Chrome itself before connecting to Telegram.
   The browser the monitor launches is headless by default. Set `show_browser = true` in `config.toml` to make it visible.
   Visible mode saves its own Chromium profile in `./chrome_profile` by default. Set `chrome_profile_path`
   to change it; relative paths are based on the repository folder. Headless mode keeps a separate profile.
   On Linux, visible mode needs a graphical session.
4. Optional translation: `pip install -r requirements-translate.txt`, then `python monitor.py models`.
   Without it, tips are still shown in Russian (structured fields), only the free-text translation is skipped.
5. https://my.telegram.org > API development tools: create an app, then `python monitor.py setup`.
6. `python monitor.py list` logs in once (phone, code, 2FA typed only in your terminal) and lists channel ids.
7. Copy `config.example.toml` to `config.toml`, put your 5 channels in it.
8. `python monitor.py check` -> expect `5/5 channels readable`.
9. Create a bot with @BotFather, then `python monitor.py bot-setup`. You get a test message.
10. `python monitor.py backup-key` and write the recovery key down (paper or password manager).
11. `python monitor.py run`. Keep the window open. To start it with Windows: Task Scheduler >
    Create Basic Task > "When I log on" > program `python`, argument `monitor.py run`, start in this folder.

In your bot chat: `/stats` (all channels), `/pending` (tips waiting for a result).
Press **Ctrl+C** to stop. To stop and restart in the same Windows terminal, run `python monitor.py run`
directly rather than running Python inside a batch job.
`Start.bat` opens a dedicated Chrome session, then launches the monitor. `start_bot.bat` starts just the
monitor in a separate console; use `start_bot.bat pair` to pair notifications.
The console puts an empty line between posts: each post or result check is one block with its SofaScore
search details. `data/monitor.log` keeps one line per message.

## How a post is handled
1. New or edited posts without photos are skipped. OCR reads the teams, market and odds from the photo.
   If a compact esports result table has no readable highlight, a caption like `Team V @ 1.52` can
   select a row only when the team and odds both match the same photo tile.
   For a basketball Main Bets handicap table, a caption like `-10.5` can select one of two confirmed opposite lines.
2. Duplicates: an edit updates the same tip; the same content again within 48 h is a repost and is ignored.
3. If OCR cannot identify both teams and the bet, the monitor skips the SofaScore search and sends one
   Telegram alert per post, with a link when available. It does not reprocess the same unchanged post after delivery.
4. Extracted: sport, teams, date/time, market and selection, odds, stake, conditions, channel.
   Anything missing or unclear (OCR confidence < 70%) is shown as "\u043d\u0435\u0438\u0437\u0432\u0435\u0441\u0442\u043d\u043e"; nothing is guessed.
   A time without a date is placed on the next occurrence and labelled "\u0434\u0430\u0442\u0430 \u043f\u0440\u0435\u0434\u043f\u043e\u043b\u043e\u0436\u0435\u043d\u0430".
5. Status check before sending: Upcoming / Live / Finished / Unknown, with check time and source.
   Verified fixture data supplies the sport and kickoff. Odds come from the screenshot,
   not the current market price. A finished match is sent as an outcome, not a current tip. A verified live or upcoming match
   is announced when found or when its status changes, including when rechecking saved tips on startup.
   Each verified fixture is announced once per status. Distinct verified esports series/map bets can each
   send a result alert. If automatic settlement is unsupported or the final result cannot be confirmed
   after retries, the bot records Unknown and sends a manual-review warning with the original post link if available.
6. Message to you: Russian selection, event, odds, stake, status, channel, translation, original text
   (links removed, no link to the post), channel statistics.

## Result checks
- During normal monitoring, a tip entering Pending for the first time sends a Telegram alert with the
  teams, channel, kickoff or match status, and the scheduled check time. Later checks do not repeat it.
- First check 5 h after the tip arrives.
- If the event has not started yet (tip posted early), the check moves to start + match length; no retry used.
- If a matched event is still live or its result is not yet published: retries at +1.5 h, +3 h, +7 h, +19 h
  after the first check. Then Unknown.
- SofaScore opens once and opens its search overlay with Ctrl+K, falling back to the search icon or label.
  It uses both teams and the sport when known. Matches normally must be within two days of the Telegram
  post date ("Yesterday" and "Today" count from the day of the search). If no match meets that window,
  one finished esports fixture up to seven days before the post can qualify when both teams match exactly
  and the opened event confirms the date and final score. Among eligible rematches, it prefers
  the closest calendar day, then the kickoff closest to the post time. Exact ties and
  undated results use dropdown order; an already verified match is still checked by its event ID.
  Undated rows need both full team names and must confirm the normal date window after opening.
  Every rejected dropdown row is logged with its reason, and the warning for an unmatched post says how many
  rows failed on teams, sport or date. Each lookup is limited to 60 seconds;
  if the search bar is missing, see `debug_no_searchbar.png`.
  Verified SofaScore results are reused for one hour when finished, one minute when live, and up to five
  minutes before kickoff. Notification scores come from the opened match, not the search dropdown.
- If SofaScore fails to load, times out, or cannot identify the event, the event is saved as `unresolved`
  and is not searched again automatically. The monitor sends one warning per affected post, with a link
  when available. Other tips can still be checked.
- Once the lookup works again, stop the monitor and run `Reset.bat` on Windows (or run
  `python monitor.py reset-unresolved`). This checks saved unresolved tips immediately and queues
  unparsed posts for the next monitor startup, even if they're older than the normal startup scan.
  It keeps the check history and confirmed outcomes.
- To check saved tips immediately, stop the monitor and double-click `CheckNow.bat` on Windows or run
  `python monitor.py check-now`. The Windows launcher opens the same dedicated Chrome session as
  `Start.bat` and uses the same Python interpreter. The command signs in to Telegram like `run` but
  does not scan channels or listen for posts. It logs the number of active pending and unresolved
  tips, checks them once without waiting for their scheduled times, and exits. Both manual commands
  send newly settled results to the paired Telegram chat. `check-now` does not reprocess photos.
- Postponed and still not played after the retries: Void. Cancelled/abandoned: Void.
- Every check is stored with time, source and status (status-change history).

## Statistics rules
- Win rate = wins / (wins + losses) x 100%. Void, Push, Unknown and pending are excluded and shown apart.
- Push = stake back because the result landed exactly on the line (e.g. Over 3.0 with 3 goals, DNB draw).
- Void = event cancelled or postponed.
- Quarter lines (2.25, -0.75): half the stake on each neighbouring line. Half win counts 0.5 win,
  half loss counts 0.5 loss (the other half was refunded and is not counted).
- Accumulator = one tip. Any lost leg = loss. Void/push legs drop out (odds recalculated).
  With half results inside, the bookmaker payout decides: above the stake = win, below = loss, equal = push.
- Settled automatically: 1X2, double chance, draw no bet, totals, Asian handicaps, both teams to score,
  for football, hockey, basketball, American football, baseball.
- Football first- and second-half totals and 1X2 use SofaScore's halftime and end-of-regulation scores.
  Second-half goals are the difference between those scores. Missing scores are retried without guessing.
- Football first-half three-way handicaps use the halftime score. An adjusted draw loses a team pick
  rather than refunding it.
- Football full-time 1X2, totals and handicaps use 90 minutes plus stoppage time, excluding extra
  time and penalties. “No nth goal” wins if the confirmed regulation total is below n.
- Basketball quarter handicaps use the selected quarter's score, not the running or final match score.
- Match handball handicaps use the confirmed final score. Table-tennis handicaps are settled only when
  the selection explicitly uses match sets, not when the handicap unit is unclear.
- Volleyball match winner uses the final sets won; set winner uses the final points for the selected set.
  Other volleyball markets are not settled automatically.
- Esports match winner, total maps and series map handicaps use the series score. Numbered map winners
  and round handicaps use the confirmed winner or round score of that map, never the series score.
  If SofaScore's API does not provide map data, the monitor uses explicitly numbered results on the
  opened match page. A series score alone cannot confirm a map pick.
- Unknown on purpose: next-goal picks whose scoring team cannot be determined from the final score,
  esports round totals and kills, a match-winner bet on a drawn esports series, other period markets,
  corners, cards, team totals,
  other European handicaps, tennis, MMA. Other full-match football markets and hockey bets remain unknown
  if the final score includes extra time or a shootout.

## Data and backups
- `data/tips.db`: tips, outcomes, check history, settings, processed post ids. Survives restarts.
- Daily: encrypted, compressed copy in `backups/` (last 14 kept) and, if enabled, sent to your bot chat.
- Restore: stop the monitor, then `python monitor.py restore backups\\tips-YYYYMMDD-HHMMSS.db.gz.enc`.
  On a new PC: install, run `setup`, then `restore FILE` and paste the recovery key when asked.
  The current database is kept as `data/tips.before-restore-*.db`; the backup is integrity-checked first.
- Images are not backed up (their text is already stored).

## Security
- api_hash, Telegram session, bot token and backup key are stored only in the OS keychain.
- Logs mask these secrets and phone numbers. Backups are encrypted (Fernet, AES-128 + HMAC).
- The bot answers only your chat. `python monitor.py logout` removes the session; also end it in
  Telegram > Settings > Devices. Never share `data/`, `backups/` with the key, or screenshots of login.

## Troubleshooting
- For an unreadable screenshot, run `python debug_ocr.py "path/to/image.png"`. This runs local OCR only.
  It saves the monitor's full preprocessed input to `data/debug_processed.png`, cropped slips to
  `data/debug_slip_processed.png`, and accepted white tile inputs to `data/debug_selected.png`.
  It prints unfiltered Tesseract text, the candidate
  and accepted boxes in original pixels, individual crop reads, and the text passed to the parser.
  Use `--langs eng+rus` to override the configured languages for a comparison.
- `ZoneInfoNotFoundError: No time zone found with key Europe/Minsk`: run `pip install tzdata`.
- SofaScore lookups use Chrome over the DevTools Protocol (CDP) at `localhost:9222` when an instance is
  available. On Windows, run `Start.bat` to open Chrome with the dedicated debug profile and then start the bot;
  `start_bot.bat` starts only the bot and expects Chrome to be available separately. You can also start Chrome
  yourself with remote debugging enabled on port 9222. SofaScore may still ask you to verify in the browser.
- To inspect search without the monitor running, run
  `python debug_sofa.py --profile ./chrome_profile "South Korea Kazakhstan"`. Without `--profile` it uses the
  configured visible profile. It prints the dropdown text and leaves the dropdown open for the screenshot.
  It also prints the page URL and saves `debug_search.png`.
- Use a new or empty directory, or one already created by this app. Don't point the monitor at your personal
  Chrome profile or commit the dedicated profile to Git. Close any other instance using the dedicated profile
  before starting the monitor or a helper; your everyday Chrome can stay open.
- During a lookup, visible mode waits up to 45 seconds for verification. Headless mode reports the block
  and leaves the fixture unresolved.

## Known limits
- Works only while your PC is on; on start it catches up on the last 30 posts per channel
  (only those newer than 6 h are sent to you).
- Tip detection is rule-based (English and Russian betting notation). Unusual formats may be missed or
  partly unknown: send me examples and I will extend the rules.
- Team names in other alphabets are transliterated; add `[aliases]` in config.toml when a match is missed.
  Tolerated without an alias when the other team and the date agree: a club form ("68 Aksaray Belediyespor" for
  "68 Aksarayspor"), a final "s" ("Katokopia" for "Katokopias"), an l read for a capital I ("lroni"), and a
  missing affiliation or extra place name ("Hapoel Beit Shean Mesilot" for "Beit Shean"). Hapoel and Maccabi
  clubs of the same town stay different teams.
- Match status and scores come from SofaScore; pages may require browser verification and some events may remain unknown.

## Tests
`python -m unittest discover tests` (no network or Telegram needed).
