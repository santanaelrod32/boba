"""Reads tip images with Tesseract OCR (free, open-source, runs on your PC).
Words Tesseract is not confident about are replaced by [?], so they end up as unknown, never guessed."""
from contextlib import contextmanager
from contextvars import ContextVar


_observer = ContextVar("ocr_observer", default=None)


@contextmanager
def observe_ocr(callback):
    """Collect diagnostics from this OCR call, without affecting other workers."""
    token = _observer.set(callback)
    try:
        yield
    finally:
        _observer.reset(token)


def _trace(kind, **fields):
    if (observer := _observer.get()) is not None:
        observer(dict(kind=kind, **fields))


def _accepted_tile(box, marker):
    _trace("accepted", box=box, marker=marker)
    return [marker]

def rebuild(d, min_conf=70):
    lines, order = {}, []
    for i, word in enumerate(d.get("text", [])):
        try:
            conf = float(d["conf"][i])
        except (TypeError, ValueError):
            conf = -1
        if not (word or "").strip() or conf < 0:
            continue
        key = (d["block_num"][i], d["par_num"][i], d["line_num"][i])
        if key not in lines:
            lines[key] = []
            order.append(key)
        lines[key].append(word if conf >= min_conf else "[?]")
    return "\n".join(" ".join(lines[k]) for k in order)

import re as _re
from difflib import SequenceMatcher as _SequenceMatcher

_NUM = _re.compile(r"^(\d{1,2}[.,]\d{1,2}|[1-9]\d{2})$")

def _odds_tokens(d, scale, width, height):
    out = []
    for i, w in enumerate(d.get("text", [])):
        w = (w or "").strip()
        try:
            conf = float(d["conf"][i])
        except (TypeError, ValueError):
            conf = -1
        if conf < 40 or not _NUM.match(w):
            continue
        x, y = d["left"][i] / scale, d["top"][i] / scale
        if y < height * 0.5:
            continue  # odds sit in the lower half of a bookmaker screenshot
        v = w.replace(",", ".")
        if "." not in v:
            v = v[0] + "." + v[1:]
        out.append((x + d["width"][i] / scale / 2, float(v), "." in w))
    return out

def odds_pair(gray):
    """Left and right odds (e.g. P1 / P2) read from both polarities, because light buttons and dark panels need different OCR."""
    from PIL import ImageOps
    import pytesseract
    toks = []
    inv = ImageOps.invert(gray)
    for img, psm, scale in ((inv, 11, 2), (inv, 12, 2), (gray, 12, 2), (gray, 12, 3), (gray, 6, 2)):
        try:
            big = img.resize((img.width * scale, img.height * scale))
            d = pytesseract.image_to_data(big, lang="eng", config=f"--psm {psm}", output_type=pytesseract.Output.DICT)
            toks += _odds_tokens(d, scale, gray.width, gray.height)
        except Exception:
            continue
    left = [t for t in toks if t[0] < gray.width * 0.5 and 1.01 <= t[1] <= 30]
    right = [t for t in toks if t[0] >= gray.width * 0.5 and 1.01 <= t[1] <= 30]
    pick = lambda L: (sorted(L, key=lambda t: (not t[2]))[0][1] if L else None)  # prefer values that had a dot
    return pick(left), pick(right)


def find_marks(rgb):
    """Cyan hand-drawn marks (circle / tick) that channels add over a bet: returns [(cx, cy, w, h)] in image pixels."""
    w, h = rgb.size
    sc = 2 if w <= 700 else 3
    small = rgb.resize((max(1, w // sc), max(1, h // sc)))
    px = small.convert("HSV").load()
    W, H = small.size
    mask = [[False] * W for _ in range(H)]
    for y in range(H):
        for x in range(W):
            hh, ss, vv = px[x, y]
            if 114 <= hh <= 140 and ss >= 110 and vv >= 130:
                mask[y][x] = True
    seen = [[False] * W for _ in range(H)]
    out = []
    for y in range(H):
        for x in range(W):
            if mask[y][x] and not seen[y][x]:
                st, pts = [(x, y)], []
                seen[y][x] = True
                while st:
                    a, b = st.pop()
                    pts.append((a, b))
                    for da in (-1, 0, 1):
                        for db in (-1, 0, 1):
                            na, nb = a + da, b + db
                            if 0 <= na < W and 0 <= nb < H and mask[nb][na] and not seen[nb][na]:
                                seen[nb][na] = True
                                st.append((na, nb))
                if len(pts) >= 60:
                    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
                    x0, x1, y0, y1 = min(xs) * sc, max(xs) * sc, min(ys) * sc, max(ys) * sc
                    out.append(((x0 + x1) / 2, (y0 + y1) / 2, x1 - x0, y1 - y0))
    return out


def _green_mark_boxes(rgb):
    """Find saturated green marks in the bottom 30%, where the bet slip lives."""
    from PIL import Image

    w, h = rgb.size
    scale = 2 if w <= 1400 else 3
    resampling = getattr(Image, "Resampling", Image).BOX
    small = rgb.resize((max(1, w // scale), max(1, h // scale)), resampling)
    W, H = small.size
    top = H * 7 // 10
    pixels = small.convert("HSV").load()
    mask = bytearray(W * H)
    for y in range(top, H):
        for x in range(W):
            hue, saturation, value = pixels[x, y]
            if 40 <= hue <= 115 and saturation >= 120 and value >= 100:
                mask[y * W + x] = 1

    seen = bytearray(W * H)
    boxes = []
    for start in range(top * W, W * H):
        if not mask[start] or seen[start]:
            continue
        stack = [start]
        seen[start] = 1
        area = 0
        xmin, ymin, xmax, ymax = W, H, 0, top
        while stack:
            index = stack.pop()
            y, x = divmod(index, W)
            area += 1
            xmin, xmax = min(xmin, x), max(xmax, x)
            ymin, ymax = min(ymin, y), max(ymax, y)
            for ny in range(max(top, y - 1), min(H, y + 2)):
                for nx in range(max(0, x - 1), min(W, x + 2)):
                    neighbor = ny * W + nx
                    if mask[neighbor] and not seen[neighbor]:
                        seen[neighbor] = 1
                        stack.append(neighbor)

        box_width = (xmax - xmin + 1) * scale
        box_height = (ymax - ymin + 1) * scale
        if (area >= 60 and box_width >= max(20, int(w * 0.025))
                and box_height >= max(20, int(h * 0.02))
                and 0.4 <= box_width / box_height <= 2.8):
            boxes.append((xmin * scale, ymin * scale,
                          min(w, (xmax + 1) * scale), min(h, (ymax + 1) * scale)))
    return boxes


def _marked_handicap_grid(rgb, data, scale, pytesseract):
    from tipparse import valid_team

    w, h = rgb.size
    words = [(word.strip(), data["left"][i] / scale, data["top"][i] / scale, data["height"][i] / scale)
             for i, word in enumerate(data.get("text", [])) if word.strip() and data["top"][i] >= .65 * h * scale]
    marks = _green_mark_boxes(rgb)
    if len(marks) != 1:
        return []
    x, y, right, bottom = marks[0]
    center = (x + right) / 2
    if x < w / 2 < right:
        return []
    column = int(center > w / 2)
    headings = [(top, height) for word, _, top, height in words if word.casefold() == "additional"]
    if len(headings) != 1:
        return []
    head, size = headings[0]
    if not any(word.casefold() == "handicap" and abs(top - head) < size for word, _, top, _ in words):
        return []
    row = [[], []]
    for word, left, top, height in words:
        if y <= top + height / 2 <= bottom and _re.fullmatch(r"[+-]?\d{1,3}[.,]\d{1,3}", word):
            row[int(left >= w / 2)].append((left, word.replace(",", "."), top, height))
    if any(len(col) != 2 for col in row):
        return []
    row = [sorted(col) for col in row]
    centers = [top + height / 2 for col in row for _, _, top, height in col]
    if max(centers) - min(centers) > max(height for col in row for _, _, _, height in col) / 2:
        return []
    lines = [float(col[0][1]) for col in row]
    prices = [col[1][1] for col in row]
    if lines[0] + lines[1] != 0 or not all(1.01 <= float(price) <= 30 for price in prices):
        return []
    selection = row[column]
    if not selection[0][0] < center < selection[1][0]:
        return []
    # Read the column labels between the market title and the first priced row.
    limit = min((top for word, _, top, _ in words
                 if top > head + 2 * size and _re.fullmatch(r"[+-]?\d+[.,]\d+", word)), default=0)
    top = int(head + size * 1.8)
    if not top < limit < y:
        return []
    bottom_label = int((top + limit) / 2 + (limit - top) / 4)
    teams = [" ".join(_read_region(rgb, box, pytesseract, 7).split())
             for box in ((w // 13, top, w // 2 - 3, bottom_label),
                         (w // 2 + 3, top, w - w // 16, bottom_label))]
    if not all(map(valid_team, teams)) or teams[0].casefold() == teams[1].casefold():
        return []
    marker = f"BUTTON: odds={prices[column]} selection={column + 1} line={lines[column]:+g}"
    return [f"SCORE_TEAMS: {' | '.join(teams)}", "Handicap", *_accepted_tile(marks[0], marker)]


def _annotated_handicap_grid(rgb, data, scale, pytesseract):
    from tipparse import valid_team

    w, h = rgb.size
    words = [(word.strip(), data["left"][i] / scale, data["top"][i] / scale, data["height"][i] / scale)
             for i, word in enumerate(data.get("text", [])) if word.strip()]
    if not _re.search(r"\bmain\s+bets\b", " ".join(word for word, *_ in words), _re.I):
        return []
    headers = [(x, y, size) for word, x, y, size in words if word.casefold() == "handicap" and y > .65 * h]
    header_pairs = [(max(y, other_y), max(size, other_size))
                    for x, y, size in headers for other_x, other_y, other_size in headers
                    if x < w / 2 <= other_x and abs(y - other_y) < max(size, other_size)]
    if len(header_pairs) != 1:
        return []
    y, size = header_pairs[0]
    price_words = [(x, top, height) for word, x, top, height in words
                   if y + 2 * size <= top <= y + 7 * size and _DEC.fullmatch(word)]
    if len(price_words) != 2 or (price_words[0][0] < w / 2) == (price_words[1][0] < w / 2):
        return []
    if abs(price_words[0][1] - price_words[1][1]) > size:
        return []
    top = max(0, int(y - .8 * size))
    prices_bottom = max(top + height for _, top, height in price_words)
    bottom = min(h, int(prices_bottom + 1.4 * size))
    picks = []
    for left, right in ((w // 24, w // 2 - 2), (w // 2 + 2, w - w // 24)):
        raw = " ".join(_read_region(rgb, (left, top, right, bottom), pytesseract).split())
        match = _re.fullmatch(r"Handicap\s+(.+?)\s*\(([+-]?\d{1,3}[.,]\d{1,2})\)\s+(\d{1,2}[.,]\d{1,3})", raw, _re.I)
        if not match or not valid_team(match[1]) or not 1.01 <= float(match[3].replace(",", ".")) <= 30:
            return []
        picks.append((match[1], float(match[2].replace(",", ".")), match[3].replace(",", ".")))
    if picks[0][1] != -picks[1][1] or not picks[0][1] or picks[0][0].casefold() == picks[1][0].casefold():
        return []
    teams = f"SCORE_TEAMS: {picks[0][0]} | {picks[1][0]}"
    # A signed note after the priced row is separate from the bookmaker's price changes.
    footer = [word.replace(",", ".") for word, x, top, _ in words
              if top >= bottom and x < w * .25 and _re.fullmatch(r"[+-]\d{1,3}[.,]\d{1,2}", word)]
    if not footer:
        return [teams, "HANDICAP_TABLE: " + " | ".join(f"{line:+g} @ {price}" for _, line, price in picks)]
    sides = [i for i, (_, line, _) in enumerate(picks) if len(footer) == 1 and line == float(footer[0])]
    if len(sides) != 1:
        return []
    side = sides[0]
    _, line, price = picks[side]
    return [teams, "Handicap", f"BUTTON: odds={price} selection={side + 1} line={line:+g}"]


_DEC = _re.compile(r"^\d{1,2}[.,]\d{1,3}$")

def mark_lines(path, d, scale):
    """Turns each mark into a cell hint using table headings and team rows."""
    from PIL import Image, ImageOps
    import pytesseract

    rgb = Image.open(path).convert("RGB")
    marks = find_marks(rgb)
    if not marks:
        return []
    words = []
    for i, wd in enumerate(d.get("text", [])):
        wd = (wd or "").strip()
        try:
            conf = float(d["conf"][i])
        except (TypeError, ValueError):
            conf = -1
        if wd and conf >= 30:
            words.append((wd, (d["left"][i] + d["width"][i] / 2) / scale,
                          (d["top"][i] + d["height"][i] / 2) / scale))

    totals = {}
    for cx, cy, mw, mh in marks:
        x0 = max(0, int(cx - mw / 2 - 22))
        y0 = max(0, int(cy - mh / 2 - 20))
        x1 = min(rgb.width, int(cx + mw / 2 + 22))
        y1 = min(rgb.height, int(cy + mh / 2 + 20))
        _trace("candidate", color="cyan mark crop", box=(x0, y0, x1, y1))
        crop = ImageOps.autocontrast(ImageOps.grayscale(rgb.crop((x0, y0, x1, y1))))
        crop = crop.resize((crop.width * 3, crop.height * 3))
        try:
            local = pytesseract.image_to_data(
                crop, lang="eng+rus", config="--psm 11", output_type=pytesseract.Output.DICT
            )
        except Exception:
            continue
        for i, text in enumerate(local.get("text", [])):
            text = (text or "").strip()
            try:
                conf = float(local["conf"][i])
            except (TypeError, ValueError):
                conf = -1
            if text and conf >= 30:
                x = x0 + (local["left"][i] + local["width"][i] / 2) / 3
                y = y0 + (local["top"][i] + local["height"][i] / 2) / 3
                words.append((text, x, y))
                if conf >= 70 and _re.fullmatch(r"\d{2,3}[.,][05]", text) and abs(y - cy) <= mh / 3:
                    totals.setdefault((cx, cy), []).append((text, x, y, local["height"][i] / 3))

    heads = [(w.lower(), x, y) for w, x, y in words
             if w.lower() in ("spread", "total", "money", "handicap", "moneyline", "1x2", "winner")]
    hy = sum(y for _, _, y in heads) / len(heads) if heads else None
    rows = sorted({round(y / 10) * 10: y for w, x, y in words if hy and y > hy + 15
                   and x < rgb.width * 0.3 and sum(c.isalpha() for c in w) >= 4}.values())
    lines = []
    for cx, cy, mw, mh in marks:
        if hy is not None and cy < hy:
            continue
        parts = []
        col = min(heads, key=lambda t: abs(t[1] - cx)) if heads else None
        if col:
            parts.append("col=" + col[0].capitalize())
        if len(rows) >= 2:
            parts.append("row=" + str(1 + min(range(len(rows)), key=lambda k: abs(rows[k] - cy))))
        if col and col[0] == "winner" and len(rows) >= 2:
            labels = []
            for row_y in rows[:2]:
                tokens = sorted(
                    ((x, _re.sub(r"^[^\w]+|[^\w]+$", "", text)) for text, x, y in words
                     if x < rgb.width * 0.48 and abs(y - row_y) <= 18
                     and sum(char.isalpha() for char in text) >= 2),
                    key=lambda item: item[0],
                )
                label = " ".join(word for _, word in tokens if word)
                labels.append(label)
            if all(_valid_team_label(label) for label in labels) and labels[0].casefold() != labels[1].casefold():
                lines.append("SCORE_TEAMS: " + " | ".join(labels))
        # A mark can cover a trailing digit, so keep only fully read decimal prices.
        near = [(abs(x - cx) + abs(y - cy), w) for w, x, y in words
                if _DEC.match(w) and len(w.replace(",", ".").partition(".")[2]) >= 2
                and 1.01 <= float(w.replace(",", ".")) <= 30
                and abs(x - cx) <= mw / 2 + 25 and abs(y - cy) <= mh / 2 + 25]
        total = totals.get((cx, cy), [])
        if col and col[0] == "total" and len(total) == 1:
            value, _, y, h = total[0]
            parts.append("line=" + value.replace(",", "."))
            if not near:
                # Read the price on its own line; the circle can clip its last digit in a wider crop.
                x = col[1]
                price = ImageOps.grayscale(rgb.crop((int(x - 2.2 * h), int(y + 0.8 * h),
                                                     int(x + 2.2 * h), int(y + 2.8 * h))))
                price = price.resize((price.width * 5, price.height * 5))
                price = ImageOps.expand(ImageOps.invert(ImageOps.autocontrast(price)), border=12, fill=255)
                odds = pytesseract.image_to_string(price, lang="eng", config=(
                    "--psm 7 -c tessedit_char_whitelist=0123456789.,"
                )).strip()
                if _re.fullmatch(r"\d{1,2}[.,]\d{2}", odds) and 1.01 <= float(odds.replace(",", ".")) <= 30:
                    near.append((0, odds))
        if near:
            parts.append("odds=" + sorted(near)[0][1].replace(",", "."))
        if parts:
            lines.append("MARK: " + " ".join(parts))
    return lines

def find_blue_buttons(rgb, *, min_value=140):
    """Filled blue buttons (the outcome a bookmaker site highlights as selected): [(x0, y0, x1, y1)] in pixels."""
    w, h = rgb.size
    sc = 2 if w <= 1200 else 3
    small = rgb.resize((max(1, w // sc), max(1, h // sc)))
    px = small.convert("HSV").load()
    W, H = small.size
    mask = [[False] * W for _ in range(H)]
    for y in range(H):
        for x in range(W):
            hh, ss, vv = px[x, y]
            if 142 <= hh <= 165 and ss >= 100 and vv >= min_value:
                mask[y][x] = True
    seen = [[False] * W for _ in range(H)]
    out = []
    for y in range(H):
        for x in range(W):
            if mask[y][x] and not seen[y][x]:
                st, pts = [(x, y)], []
                seen[y][x] = True
                while st:
                    a, b = st.pop()
                    pts.append((a, b))
                    for da, db in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                        na, nb = a + da, b + db
                        if 0 <= na < W and 0 <= nb < H and mask[nb][na] and not seen[nb][na]:
                            seen[nb][na] = True
                            st.append((na, nb))
                xs, ys = [p[0] for p in pts], [p[1] for p in pts]
                bw, bh = max(xs) - min(xs) + 1, max(ys) - min(ys) + 1
                if len(pts) >= 250 and len(pts) / (bw * bh) >= 0.6 and bw >= 8 and bh >= 8:
                    out.append((min(xs) * sc, min(ys) * sc, (max(xs) + 1) * sc, (max(ys) + 1) * sc))
    return sorted(out, key=lambda b: -(b[2] - b[0]) * (b[3] - b[1]))

def _named_esports_winner(rgb, box, teams, pytesseract):
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    label_box = (x0 + max(2, w // 100), y0, x0 + int(w * 0.69), y1)
    name = _read_region(rgb, label_box, pytesseract, psm=7).strip(" \t\r\n;|").casefold()
    sides = [i for i, team in enumerate(teams) if name == team.casefold()]
    if len(sides) != 1:
        return None
    side = sides[0]
    left = max(0, x0 - w * side)
    heading_box = (left + w // 60, max(0, y0 - h - 3), min(rgb.width, left + 3 * w // 2), y0 - 5)
    if heading_box[1] >= heading_box[3]:
        return None
    for lang, title in (("eng", "winner"), ("rus", "победитель")):
        heading = _read_region(rgb, heading_box, pytesseract, psm=7, langs=lang)
        if _re.fullmatch(rf"{title}[^\w]*", heading.strip(), _re.I):
            return str(side + 1)
    return None


_SELECTION_GLYPHS = {"z": "2", "f": "1", "|": "1"}
_LEADING_SELECTION_GLYPH = _re.compile(r"^[Zz|fF](?=\s*\(|\s+(?:\d{1,2}[.,]\d{1,3}|\d{3})$)")


def _blue_map_number(rgb, box, pytesseract):
    from tipparse import esports_heading

    x, y, right, bottom = box
    h = bottom - y
    left = max(0, x - (right - x)) if x > rgb.width // 3 else x
    if y < 3 * h:
        return None
    title_box = (left, y - h * 5 // 4, rgb.width * 3 // 5, y - h // 8)
    if left >= title_box[2]:
        return None
    title = _read_region(rgb, title_box, pytesseract, 7)
    heading = esports_heading(title)
    if heading and heading[0] == "map_result":
        return heading[1]
    if heading != ("result", None):
        return None
    tabs = _read_region(rgb, (rgb.width // 6, y - h * 51 // 20,
                              rgb.width * 5 // 6, y - h * 32 // 25), pytesseract, 7)
    # The Popular panel can show a bare Result heading for the current map.
    if match := _re.search(r"\bPopular\s+Match\s+([1-9]\d*)(?:st|nd|rd|th)\s*map\b", tabs, _re.I):
        return int(match[1])
    return None


def _blue_selection(rgb, box, pytesseract, *, esports):
    from PIL import ImageOps

    x, y, right, bottom = box
    w, h = right - x, bottom - y
    wide_box = (x, y, x + int(w * .45), bottom)
    narrow_box = (x, y + h // 6, x + w // 7, bottom - h // 6)
    for crop in (narrow_box, wide_box) if esports else (wide_box,):
        label = rgb.crop(crop)
        if crop == narrow_box:
            label = _prepare_region(label)
        else:
            label = ImageOps.invert(ImageOps.grayscale(label)).resize((label.width * 6, label.height * 6))
        reads = []
        for psm in (10, 7):
            raw = _read_prepared(label, crop, pytesseract, psm, "eng", allow="12XxZzfF|").strip().lower()
            reads.append(_SELECTION_GLYPHS.get(raw, raw.upper()))
        if reads[0] == reads[1] and reads[0] in ("1", "2", "X"):
            return reads[0]
    return None


def blue_lines(path, *, esports=False, esports_teams=None):
    from collections import Counter
    from PIL import Image, ImageOps
    import pytesseract

    rgb = Image.open(path).convert("RGB")
    lines = []
    for x0, y0, x1, y1 in find_blue_buttons(rgb)[:2]:
        _trace("candidate", color="blue", box=(x0, y0, x1, y1))
        button = rgb.crop((x0, y0, x1, y1))
        width, height = button.size
        box = (x0, y0, x1, y1)
        selection = _blue_selection(rgb, box, pytesseract, esports=esports)

        price = button.crop((int(width * 0.68), 0, width, height))
        price = ImageOps.grayscale(price).resize((price.width * 5, price.height * 5))
        odds = []
        for psm in (7, 8, 10, 13):
            raw = pytesseract.image_to_string(
                price, lang="eng", config=f"--psm {psm} -c tessedit_char_whitelist=0123456789.,"
            )
            _trace("read", box=(x0 + int(width * 0.68), y0, x1, y1), lang="eng", psm=psm, raw=raw)
            found = _re.findall(r"(?<!\d)(\d{1,2}\.\d{1,3})(?!\d)", raw.replace(",", "."))
            odds.extend(value for value in found if 1.01 <= float(value) <= 30)

        odds_counts = Counter(odds)
        price, count = odds_counts.most_common(1)[0] if odds_counts else (None, 0)
        if not price or count < 2:
            continue
        if esports_teams and (side := _named_esports_winner(rgb, box, esports_teams, pytesseract)):
            lines.extend(_accepted_tile(box, _esports_marker("result", side, price)))
            break
        if selection:
            number = _blue_map_number(rgb, box, pytesseract) if esports and selection in ("1", "2") else None
            marker = (_esports_marker("map_result", selection, price, number=number) if number
                      else f"BLUE: odds={price} selection={selection}")
            lines.extend(_accepted_tile(box, marker))
            break
    return lines

def _polymarket_tile(rgb, box, pytesseract):
    from PIL import Image, ImageOps, ImageStat

    x0, y0, x1, y1 = box
    dx, dy = (x1 - x0) // 8, (y1 - y0) // 6
    crop = (x0 + dx, y0 + dy, x1 - dx, y1 - dy)
    gray = ImageOps.grayscale(rgb.crop(crop))
    shade = ImageStat.Stat(gray).median[0]
    # Keep light lettering as black ink on a white background.
    ink = gray.point(lambda pixel: 0 if pixel > shade + 35 else 255)
    ink = ImageOps.expand(ink.resize((ink.width * 3, ink.height * 3), Image.Resampling.LANCZOS),
                          border=12, fill=255)
    _trace("tile_input", box=box, image=ink)
    reads = set()
    for psm in (6, 7):
        raw = _read_prepared(ink, crop, pytesseract, psm, "eng")
        m = _re.fullmatch(r"([A-Z]{2,4})\s+(\d{1,2}[,.]\d{2})", raw.strip())
        if not m:
            return None
        reads.add((m[1], m[2].replace(",", ".")))
    if len(reads) == 1:
        code, price = reads.pop()
        if 1.01 <= float(price) <= 30:
            return code, price, shade
    return None


def _polymarket_teams(rgb, codes, pytesseract):
    from tipparse import valid_team

    w, h = rgb.size
    # The chart has full team names; the header may truncate them.
    chart_box = (int(w * .61), int(h * .25), int(w * .835), int(h * .46))
    chart = _read_region(rgb.getchannel("B"), chart_box, pytesseract).strip().splitlines()
    teams = []
    for index, (code, (left, right)) in enumerate(zip(codes, ((.02, .36), (.66, .98)))):
        box = (int(w * left), int(h * .10), int(w * right), int(h * .19))
        rows = _read_region(rgb, box, pytesseract).strip().splitlines()
        header = next((row.strip() for row in rows
                       if row.strip().casefold().startswith(code.casefold())
                       and _re.fullmatch(r"[^\W\d_][^\d$%|]*", row.strip())), "")
        name = header.rstrip(". …")
        for j, row in enumerate(chart):
            if not row.strip().casefold().startswith(code.casefold()):
                continue
            continuation = chart[j + 1].strip() if j + 1 < len(chart) else ""
            if (_re.fullmatch(r"[A-Za-z][A-Za-z .'-]+", continuation)
                    and not continuation.upper().startswith(codes[1 - index])):
                row += " " + continuation
            if name and row.strip().casefold().startswith(name.casefold()) and valid_team(row.strip()):
                name = row.strip()
                break
        else:
            if header.endswith(("...", "…")):
                return []
        if not valid_team(name):
            return []
        teams.append(name)
    return teams


def _polymarket_lines(rgb, pytesseract):
    boxes = sorted(find_blue_buttons(rgb, min_value=100))
    for i, left in enumerate(boxes):
        x0, y0, x1, y1 = left
        for right in boxes[i + 1:]:
            rx, ry, rr, rb = right
            bottom = min(y1, rb)
            h = bottom - max(y0, ry)
            if not (0 <= rx - x1 <= h / 2 and abs(y0 - ry) <= h / 5
                    and .8 <= (rr - rx) / (x1 - x0) <= 1.2):
                continue
            title = (max(0, x0 - h // 8), max(0, y0 - int(h * 1.3)), x1, y0 - h // 3)
            if title[1] >= title[3] or not _re.search(
                    r"(?im)^ *moneyline *$", _read_region(rgb, title, pytesseract)):
                continue
            # A footer can extend the connected color region below one tile.
            left_box, right_box = (x0, y0, x1, bottom), (rx, ry, rr, bottom)
            _trace("candidate", color="blue", box=left_box)
            _trace("candidate", color="blue", box=right_box)
            a = _polymarket_tile(rgb, left_box, pytesseract)
            b = _polymarket_tile(rgb, right_box, pytesseract)
            if not a or not b or a[0] == b[0] or abs(a[2] - b[2]) < 20:
                continue
            teams = _polymarket_teams(rgb, (a[0], b[0]), pytesseract)
            if not teams:
                continue
            side, box, price = (1, left_box, a[1]) if a[2] > b[2] else (2, right_box, b[1])
            return [f"SCORE_TEAMS: {teams[0]} | {teams[1]}", "Winner",
                    *_accepted_tile(box, f"BUTTON: odds={price} selection={side}")]
    return []


def _light_blue_market_tile(rgb, box):
    from PIL import ImageStat

    red, green, blue = ImageStat.Stat(rgb.crop(box)).median
    return red >= 180 and green >= 180 and blue - red >= 8


def _blue_market_row(rgb, selected):
    x0, y0, x1, y1 = selected
    width, height = x1 - x0, y1 - y0
    for selected_column in range(3):
        for gap in range(9):
            start = x0 - selected_column * (width + gap)
            row = [(start + column * (width + gap), y0,
                    start + column * (width + gap) + width, y1) for column in range(3)]
            if start < 0 or row[-1][2] > rgb.width:
                continue
            peers = [box for column, box in enumerate(row) if column != selected_column]
            if all(_light_blue_market_tile(rgb, box) for box in peers):
                return row, selected_column
    return None


def _blue_market_teams(rgb, pytesseract):
    from tipparse import valid_team

    w, h = rgb.size
    boxes = ((int(w * .02), int(h * .10), int(w * .43), int(h * .22)),
             (int(w * .56), int(h * .10), int(w * .98), int(h * .22)))
    teams = []
    for box in boxes:
        raw = _read_region(rgb, box, pytesseract, psm=6)
        words = _re.findall(r"[A-Za-z][A-Za-z.'’-]*", raw)
        team = " ".join(words)
        if not valid_team(team):
            return []
        teams.append(team)
    if teams[0].casefold() == teams[1].casefold():
        return []
    return teams


def _tile_team_label(raw):
    rows = []
    for line in raw.splitlines():
        line = _re.sub(r"(?<!\d)\d{1,2}[,.]\d{2,3}(?!\d)", " ", line)
        words = _re.findall(r"[A-Za-z][A-Za-z.'’-]*", line)
        if len(words) >= 2 and sum(map(len, words)) >= 8:
            rows.append((sum(map(len, words)), line.strip()))
    return max(rows, default=(0, ""))[1]


def _tile_matches_team(label, team):
    tokens = _re.findall(r"[a-z]+", label.casefold())
    expected = _re.findall(r"[a-z]+", team.casefold())
    if len(tokens) < 2 or len(tokens) > len(expected):
        return False
    for index, token in enumerate(tokens):
        if index == len(tokens) - 1 and expected[index].startswith(token) and len(token) >= 3:
            continue
        if token != expected[index]:
            return False
    return True


def _blue_double_chance_lines(rgb, pytesseract):
    w, h = rgb.size
    blue_boxes = find_blue_buttons(rgb)
    tiles = []
    for box in blue_boxes:
        x0, y0, x1, y1 = box
        width, height = x1 - x0, y1 - y0
        ratio = width / height if height else 0
        if (y0 >= h * .70 and .20 * w <= width <= .38 * w
                and .05 * h <= height <= .13 * h and 2 <= ratio <= 3.8):
            tiles.append(box)

    for selected in sorted(tiles, key=lambda box: -box[1]):
        row_info = _blue_market_row(rgb, selected)
        if not row_info:
            continue
        x0, y0, x1, y1 = selected
        context_box = (0, max(0, y0 - int(h * .29)), w, max(0, y0 - 8))
        context = _read_region(rgb, context_box, pytesseract, psm=6)
        if (not _re.search(r"\bmatch\s+result\b", context, _re.I)
                or not _re.search(r"\bdouble\s+chance\b", context, _re.I)):
            continue

        row, selected_column = row_info
        # Both the first and last tile can show the same clipped home-team label.
        if selected_column == 2:
            continue
        tab_found = False
        for tab in tiles:
            if tab == selected:
                continue
            tab_y1 = tab[3]
            if not (0 <= y0 - tab_y1 <= (y1 - y0) * 1.6):
                continue
            label = _read_region(rgb, tab, pytesseract, psm=6)
            if not _re.search(r"\bdouble\s+chance\b", label, _re.I):
                left, top, right, bottom = tab
                inset = max(2, (bottom - top) // 6)
                label = _read_region(rgb, (left + inset, top + inset, right - inset, bottom - inset),
                                     pytesseract, psm=7)
            if _re.search(r"\bdouble\s+chance\b", label, _re.I):
                tab_found = True
                break
        if not tab_found:
            continue

        teams = _blue_market_teams(rgb, pytesseract)
        if len(teams) != 2:
            continue
        raw_tiles = [_read_region(rgb, box, pytesseract, psm=6) for box in row]
        prices = []
        valid_row = True
        for raw in raw_tiles:
            found = _re.findall(r"(?<![\d.])(\d{1,2}[,.]\d{2,3})(?!\d)", raw)
            if len(found) != 1 or not 1.01 <= float(found[0].replace(",", ".")) <= 30:
                valid_row = False
                break
            prices.append(found[0].replace(",", "."))
        if not valid_row:
            continue

        label = _tile_team_label(raw_tiles[selected_column])
        matches = [index for index, team in enumerate(teams) if _tile_matches_team(label, team)]
        if matches != [selected_column]:
            continue
        side = "1X" if selected_column == 0 else "X2"
        marker = f"DOUBLE_CHANCE_BUTTON: odds={prices[selected_column]} selection={side}"
        return [f"SCORE_TEAMS: {teams[0]} | {teams[1]}", "Double Chance",
                *_accepted_tile(selected, marker)]
    return []


_FULLTIME_GRID_TITLE = _re.compile(r"(?:full[ -]*time|match)\s+result", _re.I)


def _red_marked_column(rgb, row):
    from PIL import Image

    coverage = []
    for box in row:
        sample = rgb.crop(box).resize((48, 24), Image.Resampling.BOX)
        red, green, blue = (channel.tobytes() for channel in sample.split())
        coverage.append(sum(r >= 32 and r - max(g, b) >= 22 for r, g, b in zip(red, green, blue)))
    ranked = sorted(range(len(row)), key=coverage.__getitem__, reverse=True)
    best, second = ranked[:2]
    return best if coverage[best] >= 48 * 24 * .05 and coverage[best] > 2 * coverage[second] else None


def _fulltime_result_grid(rgb, data, scale):
    """Read the three-way bottom row, requiring a visible annotation to pick a column."""
    from tipparse import valid_team

    w, h = rgb.size
    lines = {}
    for i, raw in enumerate(data.get("text", [])):
        top = data["top"][i] / scale
        if not raw.strip() or top < h * .70:
            continue
        key = tuple(data[k][i] for k in ("block_num", "par_num", "line_num"))
        height = data["height"][i] / scale
        center = (data["left"][i] + data["width"][i] / 2) / scale
        lines.setdefault(key, []).append((raw.strip(), center, top, height))

    rows = sorted((sorted(line, key=lambda word: word[1]) for line in lines.values()),
                  key=lambda line: min(word[2] for word in line))
    candidates = []
    for title, names, prices in zip(rows, rows[1:], rows[2:]):
        heading = " ".join(word[0] for word in title).strip(" ^⌃")
        if not _FULLTIME_GRID_TITLE.fullmatch(heading) or len(prices) != 3:
            continue
        if not all(_DEC.fullmatch(price[0]) for price in prices):
            continue
        odds = [price[0].replace(",", ".") for price in prices]
        if not all(1.01 <= float(price) <= 30 for price in odds):
            continue
        centers = [price[1] for price in prices]
        if not all(abs(x / w - (2 * i + 1) / 6) < .09 for i, x in enumerate(centers)):
            continue
        limits = (0, int((centers[0] + centers[1]) / 2), int((centers[1] + centers[2]) / 2), w)
        labels = [" ".join(word[0] for word in names if left <= word[1] < right)
                  for left, right in zip(limits, limits[1:])]
        home, draw, away = labels
        if draw.casefold() != "draw" or home.casefold() == away.casefold() or not all(map(valid_team, (home, away))):
            continue
        top = min(word[2] for word in names)
        bottom = max(word[2] + word[3] for word in prices)
        if bottom - top > h * .12 or top - max(word[2] + word[3] for word in title) > h * .12:
            continue
        row = [(left, int(top), right, min(h, int(bottom)))
               for left, right in zip(limits, limits[1:])]
        candidates.append((row, labels, odds))

    if len(candidates) != 1:
        return []
    row, labels, odds = candidates[0]
    fixture = f"{labels[0]} v {labels[2]}"
    teams = f"SCORE_TEAMS: {labels[0]} | {labels[2]}"
    side = _red_marked_column(rgb, row)
    if side is None:
        return [teams]
    selection = f"SLIP: {labels[side]} {odds[side]}"
    return [*_accepted_tile(row[side], selection), "Full Time Result", fixture, teams]


def find_white_buttons(rgb, *, orange=False, compact=False):
    """Return broad, light selected-market tiles as (x0, y0, x1, y1) boxes."""
    from PIL import Image

    w, h = rgb.size
    sc = 2 if w <= 1200 else 3
    resampling = getattr(Image, "Resampling", Image).BOX
    small = rgb.resize((max(1, w // sc), max(1, h // sc)), resampling)
    W, H = small.size
    px = small.convert("RGB").load()
    mask = bytearray(W * H)
    for y in range(H):
        for x in range(W):
            r, g, b = px[x, y]
            if (r >= 210 and 55 <= g <= 160 and b <= 65 and r - g >= 75 if orange
                    else min(r, g, b) >= 205 and max(r, g, b) - min(r, g, b) <= 35):
                mask[y * W + x] = 1

    seen = bytearray(W * H)
    out = []
    for start, light in enumerate(mask):
        if not light or seen[start]:
            continue
        stack = [start]
        seen[start] = 1
        area = 0
        xmin, ymin, xmax, ymax = W, H, 0, 0
        while stack:
            index = stack.pop()
            y, x = divmod(index, W)
            area += 1
            xmin, xmax = min(xmin, x), max(xmax, x)
            ymin, ymax = min(ymin, y), max(ymax, y)
            for neighbor in (index - W, index + W, index - 1, index + 1):
                if neighbor < 0 or neighbor >= W * H or seen[neighbor] or not mask[neighbor]:
                    continue
                if abs(neighbor - index) == 1 and neighbor // W != y:
                    continue
                seen[neighbor] = 1
                stack.append(neighbor)

        bw, bh = (xmax - xmin + 1) * sc, (ymax - ymin + 1) * sc
        density = area / ((xmax - xmin + 1) * (ymax - ymin + 1))
        min_width = max(45, int(w * 0.055)) if orange else max(80, int(w * 0.2))
        min_height = max(18, int(w * 0.016)) if orange or compact else max(18, int(w * 0.045))
        min_ratio = 2.3 if orange else 2.5
        if (area >= (100 if orange else 250) and bw >= min_width and bh >= min_height
                and bw / bh >= min_ratio and density >= 0.65):
            out.append((xmin * sc, ymin * sc, (xmax + 1) * sc, (ymax + 1) * sc))
    return sorted(out, key=lambda box: -(box[2] - box[0]) * (box[3] - box[1]))

def _dark_button_surface(rgb, box):
    from PIL import Image, ImageStat

    x0, y0, x1, y1 = box
    if x0 < 0 or y0 < 0 or x1 > rgb.width or y1 > rgb.height:
        return False
    w, h = x1 - x0, y1 - y0
    if w < 20 or h < 10:
        return False
    inset = rgb.crop((x0 + int(w * 0.1), y0 + int(h * 0.2),
                      x1 - int(w * 0.1), y1 - int(h * 0.2)))
    resampling = getattr(Image, "Resampling", Image).BOX
    inset = inset.resize((min(40, inset.width), min(16, inset.height)), resampling)
    means = ImageStat.Stat(inset).mean[:3]
    return sum(means) / 3 < 145 and max(means) - min(means) < 40

def _parse_button_text(raw):
    text = " ".join(raw.replace("−", "-").split())
    text = _LEADING_SELECTION_GLYPH.sub(lambda m: _SELECTION_GLYPHS[m[0].lower()], text)
    text = text.strip("| ")
    # In a map handicap grid the column supplies the team, not the signed line.
    text = _re.sub(r"^([+-]\d+(?:[.,]\d+)?)(?=\s)", r"Hcap (\1)", text)
    text = _re.sub(r"^(?:[пp]|[\[\|]1)\s*(?=[12]\b)", "", text, flags=_re.I)
    match = _re.fullmatch(
        r"([12X]|over|under|больше|меньше|hcap|нсар|фора)(?:\s*\(\s*([+-]?)\s*(\d+(?:[.,]\d+)?)\s*\))?\s+(\d{1,2}[.,]\d{1,3}|\d{3})",
        text, _re.I,
    )
    if not match:
        return None
    selection, sign, line_value, odds = match.groups()
    explicit_odds = not odds.isdigit()
    odds = odds.replace(",", ".")
    if odds.isdigit():
        odds = f"{odds[0]}.{odds[1:]}"
    if not 1.01 <= float(odds) <= 30:
        return None
    selection = selection.upper()
    selection = {"БОЛЬШЕ": "OVER", "МЕНЬШЕ": "UNDER", "НСАР": "HCAP", "ФОРА": "HCAP"}.get(selection, selection)
    if line_value and ((selection in ("OVER", "UNDER")) == bool(sign)):
        return None
    line = (sign + line_value.replace(",", ".")) if line_value else None
    return selection, odds, line, explicit_odds


def _prepare_region(region):
    from PIL import Image, ImageOps, ImageStat

    gray = ImageOps.grayscale(region)
    if ImageStat.Stat(gray).mean[0] < 128:
        gray = ImageOps.invert(gray)
    gray = gray.resize((gray.width * 3, gray.height * 3), Image.Resampling.LANCZOS)
    return ImageOps.expand(ImageOps.autocontrast(gray), border=12, fill=255)


def _read_region(rgb, box, pytesseract, psm=6, langs="eng"):
    return _read_prepared(_prepare_region(rgb.crop(box)), box, pytesseract, psm, langs)


def _read_prepared(image, box, pytesseract, psm, langs, *, allow=None):
    config = f"--psm {psm}"
    if allow:
        config += f" -c tessedit_char_whitelist={allow}"
    raw = pytesseract.image_to_string(image, lang=langs, config=config)
    _trace("read", box=box, lang=langs, psm=psm, raw=raw, allow=allow)
    return raw


def _read_button_tile(rgb, box, pytesseract, langs="eng", *, highlighted=False):
    x0, y0, x1, y1 = box
    if x1 - x0 < 30 or y1 - y0 < 15:
        return None
    inset_x = max(4, (y1 - y0) // 14)
    inset_y = max(3, (y1 - y0) // 16)
    crop = (x0 + inset_x, y0 + inset_y, x1 - inset_x, y1 - inset_y)
    image = _prepare_region(rgb.crop(crop))
    if highlighted:
        _trace("tile_input", box=box, image=image)
    reads = []
    corrected_selection = False
    for psm in (6, 7):
        raw = _read_prepared(image, crop, pytesseract, psm, langs)
        parsed = _parse_button_text(raw)
        if parsed is None:
            return None
        corrected_selection |= bool(_LEADING_SELECTION_GLYPH.match(" ".join(raw.split())))
        reads.append(parsed)
    if reads[0][:3] != reads[1][:3]:
        return None
    side, price, line, _ = reads[0]
    explicit = any(read[3] for read in reads)
    if highlighted and (corrected_selection or (not explicit and side in ("OVER", "UNDER"))):
        focused_price = _read_tile_price(rgb, box, pytesseract)
        if focused_price:
            return side, focused_price, line
    return (side, price, line) if explicit else None


def _tile_field_reads(rgb, box, pytesseract, *, odds=False, langs="eng", set_winner=False):
    x, y, right, bottom = box
    w, h = right - x, bottom - y
    if w < 30 or h < 15:
        return
    # Keep result stripes and neighboring columns outside the OCR input.
    inset = max(2, int(h * .18))
    left, end = (x + int(w * .67), right - int(w * .025)) if odds else (x + int(w * .025), x + int(w * .52))
    crop = (left, y + inset, end, bottom - inset)
    image = _prepare_region(rgb.crop(crop))
    alphabet = "0123456789.," if odds else ("12" if set_winner else "0123456789+-.(),XxПпZzfF|")
    # Prefer a clean price glyph on set tiles; JPEG artifacts can make 7 look like 1.
    cutoffs = (200, None) if odds and set_winner else ((None, 200) if odds else (200, 185, None))
    for cutoff in cutoffs:
        prepared = image if cutoff is None else image.point(lambda pixel: 255 if pixel >= cutoff else 0)
        reads = [_read_prepared(prepared, crop, pytesseract, psm, langs, allow=alphabet).strip() for psm in (7, 10)]
        if reads[0] and reads[0] == reads[1]:
            yield reads[0]


def _split_tile_label(raw):
    label = "".join(raw.split()).replace("−", "-")
    if _re.fullmatch(r"\([+-]\d+(?:[.,]\d+)?\)", label):
        label = label[1:-1]
    return label


def _read_tile_price(rgb, box, pytesseract, *, set_winner=False):
    for raw in _tile_field_reads(rgb, box, pytesseract, odds=True, set_winner=set_winner):
        price = raw.replace(",", ".")
        if _re.fullmatch(r"\d{1,2}\.\d{1,3}", price) and 1.01 <= float(price) <= 30:
            return price
    return None


def _read_split_tile(rgb, box, pytesseract, langs, *, set_winner=False):
    price = _read_tile_price(rgb, box, pytesseract, set_winner=set_winner)
    if price is None:
        return None
    options = ("rus", "eng") if "rus" in langs.split("+") else ("eng",)
    for language in options:
        for raw in _tile_field_reads(rgb, box, pytesseract, langs=language, set_winner=set_winner):
            if set_winner and raw not in ("1", "2"):
                continue
            if parsed := _parse_button_text(f"{_split_tile_label(raw)} {price}"):
                return parsed[:3]
    return None


def _peer_has_label(rgb, box, pytesseract, langs, selection, line=None):
    language = "rus" if "rus" in langs.split("+") and line is None else "eng"
    for raw in _tile_field_reads(rgb, box, pytesseract, langs=language):
        # The peer confirms the selection; its odds are deliberately not used.
        parsed = _parse_button_text(f"{_split_tile_label(raw)} 2.00")
        if parsed and parsed[0] == selection:
            read_line = float(parsed[2]) if parsed[2] else None
            if read_line == line:
                return True
    return False


def _total_heading(rgb, box, pytesseract, langs="eng"):
    _, y, _, bottom = box
    span = max(int(rgb.height * 0.23), 4 * (bottom - y))
    if y <= 2:
        return None
    titles = _re.compile(
        r"(?im)^[ \t]*(?:[^\w\s]+[ \t]*|[a-z]{1,3}[ \t]+)?"
        r"((?:(?:half[ \t]+[12]|quarter[ \t]+[1-4]|set[ \t]+[1-7])[ \t]*:[ \t]*|team[ \t]+)?"
        r"total(?:[ \t]+(?:goals|points))?|тотал)\b[^\w\n]*(?:[av][ \t]*)?$",
    )
    # The title can be above several rows of alternate lines.
    for reach in dict.fromkeys((span, max(span, int(rgb.height * .48)))):
        context = _read_region(rgb, (0, max(0, y - reach), rgb.width, y - 2), pytesseract, langs=langs)
        if reach > span and not _re.search(r"\bover\b[^\n]*\bunder\b", context, _re.I):
            continue
        if headings := titles.findall(context):
            heading = headings[-1].casefold()
            if heading.startswith(("quarter", "set", "team")):
                return None
            period = _re.search(r"half\s+([12])", heading)
            return f" half={period[1]}" if period else ""
    return None


def _read_split_total(rgb, box, pytesseract, langs):
    x, y, right, bottom = box
    w = right - x
    inset = max(2, int((bottom - y) * .18))
    crop = (x + int(w * .025), y + inset, x + int(w * .52), bottom - inset)
    image = _prepare_region(rgb.crop(crop))
    labels = []
    for psm in (7, 10):
        raw = _read_prepared(image, crop, pytesseract, psm, langs)
        parsed = _parse_button_text(f"{' '.join(raw.split())} 2.00")
        if not parsed or parsed[0] not in ("OVER", "UNDER"):
            return None
        labels.append((parsed[0], parsed[2]))
    if labels[0] == labels[1] and (price := _read_tile_price(rgb, box, pytesseract)):
        return labels[0][0], price, labels[0][1]
    return None


def _set_winner_number(rgb, box, pytesseract):
    _, y, _, bottom = box
    above = (rgb.width // 5, max(0, y - (bottom - y) * 5 // 4), rgb.width * 4 // 5, y - 2)
    if above[1] >= above[3]:
        return None
    heading = _read_region(rgb, above, pytesseract, psm=7)
    match = _re.fullmatch(r"set[ \t]+([1-7])[ \t]*:?[ \t]+winner", heading.strip(), _re.I)
    return match[1] if match else None


def _selected_total(rgb, box, other_box, selected, heading, pytesseract):
    side, price, line = selected
    x0, y0, x1, y1 = box
    if line is None:
        # Some totals put the shared line in a separate badge above the Over/Under tiles.
        h = y1 - y0
        left = min(x0, other_box[0])
        badge = (left, max(0, y0 - int(h * 0.9)), left + int((x1 - x0) * 0.22), y0 - int(h * 0.28))
        if badge[3] <= badge[1]:
            return None
        outlined = _outlined_total_line(rgb, left, y0, x1 - x0, h, pytesseract)
        if outlined is not None:
            return f"TOTAL_BUTTON: odds={price} selection={side} line={outlined}{heading}" if outlined else None
        x, y, right, bottom = badge
        inset = max(2, (bottom - y) // 8)
        for crop in (badge, (x + inset, y + inset, right - inset, bottom - inset)):
            raw = _read_region(rgb, crop, pytesseract, 7).strip()
            match = _re.fullmatch(r"\(?(\d{1,3}[.,]\d{1,2})\)?", raw)
            if match:
                line = match[1].replace(",", ".")
                break
        else:
            return None

    return f"TOTAL_BUTTON: odds={price} selection={side} line={line}{heading}"


def _outlined_total_line(rgb, left, y, width, height, pytesseract):
    """Return None for no outline, or an empty string when its line is unreadable."""
    top, bottom = max(0, y - height), y - 2
    if top >= bottom:
        return None
    region = rgb.crop((left, top, left + width, bottom))
    pixels = region.load()
    strokes = []
    for j in range(region.height):
        xs = []
        for i in range(region.width):
            red, green, blue = pixels[i, j]
            if red >= 70 and green - red >= 13 and blue - green >= 13:
                xs.append(i)
        if len(xs) >= width * .12 and xs[-1] - xs[0] <= width * .4:
            strokes.append((j, xs[0], xs[-1]))
    if not strokes:
        return None
    y0, x0, x1 = strokes[0]
    y1, left2, right2 = strokes[-1]
    if not .4 * height <= y1 - y0 <= height or max(abs(x0 - left2), abs(x1 - right2)) > width * .04:
        return None
    dx, dy = (x1 - x0) // 6, (y1 - y0) // 6
    crop = (left + x0 + dx, top + y0 + dy, left + x1 - dx, top + y1 - dy)
    image = _prepare_region(rgb.crop(crop)).point(lambda value: 255 if value >= 140 else 0)
    reads = {_read_prepared(image, crop, pytesseract, mode, "eng", allow="0123456789.,").strip().replace(",", ".")
             for mode in (7, 10)}
    if len(reads) == 1 and _DEC.fullmatch(line := reads.pop()):
        return line
    return ""


def _green_marked_total(rgb, pytesseract):
    """Read a marked Over/Under tile from the full lower 30% of the image."""
    marks = _green_mark_boxes(rgb)
    if not marks:
        return []

    top = rgb.height * 7 // 10
    region = rgb.crop((0, top, rgb.width, rgb.height))
    data = pytesseract.image_to_data(
        region, lang="eng", config="--psm 6", output_type=pytesseract.Output.DICT
    )
    rows = {}
    for index, raw in enumerate(data.get("text", [])):
        text = (raw or "").strip()
        if not text:
            continue
        try:
            confidence = float(data["conf"][index])
        except (TypeError, ValueError):
            confidence = -1
        if confidence < 25:
            continue
        key = tuple(data[field][index] for field in ("block_num", "par_num", "line_num"))
        rows.setdefault(key, []).append({
            "text": text,
            "x": data["left"][index],
            "right": data["left"][index] + data["width"][index],
            "top": data["top"][index] + top,
            "bottom": data["top"][index] + data["height"][index] + top,
        })

    pairs = []
    for words in rows.values():
        words.sort(key=lambda word: word["x"])
        options = []
        for index, word in enumerate(words):
            match = _re.fullmatch(r"[^a-z]*(over|under)[^a-z]*", word["text"], _re.I)
            if not match:
                continue
            for line_word in words[index + 1:index + 4]:
                if _re.fullmatch(r"[^a-z]*(?:over|under)[^a-z]*", line_word["text"], _re.I):
                    break
                line_match = _re.search(r"(?<![\d.,])(\d{1,3}[.,]\d{1,2})(?![\d.,])", line_word["text"])
                if line_match:
                    options.append({
                        "side": match[1].upper(),
                        "line": line_match[1].replace(",", "."),
                        "left": word["x"],
                        "right": line_word["right"],
                        "top": min(word["top"], line_word["top"]),
                        "bottom": max(word["bottom"], line_word["bottom"]),
                    })
                    break
        over = [option for option in options if option["side"] == "OVER"]
        under = [option for option in options if option["side"] == "UNDER"]
        if len(over) == len(under) == 1 and over[0]["line"] == under[0]["line"]:
            pairs.append((over[0], under[0]))

    accepted = []
    for mark in marks:
        _trace("candidate", color="green", box=mark)
        mark_x, mark_y, mark_right, mark_bottom = mark
        mark_width = mark_right - mark_x
        mark_cy = (mark_y + mark_bottom) / 2
        for pair in pairs:
            row_top = min(option["top"] for option in pair)
            row_bottom = max(option["bottom"] for option in pair)
            row_height = row_bottom - row_top
            if abs(mark_cy - (row_top + row_bottom) / 2) > max(36, row_height * 1.8):
                continue
            nearby = [option for option in pair if
                      -max(4, int(row_height * 0.1)) <= mark_x - option["right"]
                      <= max(mark_width * 2, int(rgb.width * 0.22))]
            if len(nearby) != 1:
                continue
            option = nearby[0]
            label_box = (
                max(0, option["left"] - max(8, int(rgb.width * 0.025))),
                max(top, row_top - max(10, row_height // 2)),
                max(option["right"] + 4, mark_x - max(3, mark_width // 24)),
                min(rgb.height, row_bottom + max(10, int(row_height * 0.4))),
            )
            label = " ".join(_read_region(rgb, label_box, pytesseract, 7).split())
            label_match = _re.fullmatch(
                r"(?i)(over|under)\s*\(?\s*(\d{1,3}[.,]\d{1,2})\s*\)?", label
            )
            if (not label_match or label_match[1].upper() != option["side"]
                    or label_match[2].replace(",", ".") != option["line"]):
                continue

            price_left = min(rgb.width - 1, mark_right + 1)
            price_box = (
                price_left,
                max(top, row_top - max(10, row_height // 2)),
                min(rgb.width, price_left + max(60, mark_width * 3 // 2, int(rgb.width * 0.12))),
                min(rgb.height, row_bottom + max(10, row_height // 2)),
            )
            price_raw = " ".join(_read_region(rgb, price_box, pytesseract, 7).split())
            price_match = _re.fullmatch(r"(\d{1,2}[.,]\d{1,3})", price_raw)
            if not price_match:
                continue
            price = price_match[1].replace(",", ".")
            if not 1.01 <= float(price) <= 30:
                continue
            tile = (max(0, option["left"] - int(rgb.width * 0.045)), row_top,
                    price_box[2], row_bottom)
            heading = _total_heading(rgb, tile, pytesseract)
            if heading is not None:
                accepted.append((tile, f"TOTAL_BUTTON: odds={price} selection={option['side']} line={option['line']}{heading}"))

    return _accepted_tile(*accepted[0]) if len(accepted) == 1 else []


def _esports_button(rgb, box, other_box, selected, other, pytesseract, langs, *, tile_lang=None):
    from tipparse import esports_heading

    side, price, line = selected
    _, y, _, bottom = box
    if y <= 2:
        return None
    region = (0, max(0, y - 3 * (bottom - y)), rgb.width, y - 2)
    heading = esports_heading(_read_region(rgb, region, pytesseract, langs=langs))
    if not heading:
        return None
    market, number = heading
    if market in ("map_handicap", "round_handicap") and side == "HCAP" and line is not None:
        opposite_line = -float(line)
        if not (other and other[0] == "HCAP" and other[2] and float(other[2]) == opposite_line
                or _peer_has_label(rgb, other_box, pytesseract, langs, "HCAP", opposite_line)):
            return None
        side = "1" if box[0] < other_box[0] else "2"
    elif market in ("map_total", "round_total") and side in ("OVER", "UNDER") and line:
        opposite = "UNDER" if side == "OVER" else "OVER"
        if not other or other[0] != opposite or other[2] is None or float(other[2]) != float(line):
            return None
    elif market in ("map_result", "result") and side in ("1", "2") and line is None:
        opposite = "2" if side == "1" else "1"
        if not other:
            x, top, right, end = other_box
            raw = _read_region(rgb, (x + 4, top + 4, (x + right) // 2, end - 4), pytesseract, 7, tile_lang or langs)
            glyph = "[2z]" if opposite == "2" else "1"
            if (not _re.fullmatch(rf"\W*(?:п|p|\[1)?\s*{glyph}\W*", raw.strip(), _re.I)
                    and not _peer_has_label(rgb, other_box, pytesseract, langs, opposite)):
                return None
        elif (other[0] != opposite or other[2]) and not _peer_has_label(rgb, other_box, pytesseract, langs, opposite):
            return None
    else:
        return None
    return _esports_marker(market, side, price, line, number)


def _esports_marker(market, side, price, line=None, number=None):
    fields = f"ESPORTS_BUTTON: market={market} odds={price} selection={side}"
    if line is not None:
        fields += f" line={line}"
    if number is not None:
        fields += f" map={number}"
    return fields


def _named_result_choice(text):
    from tipparse import valid_team

    match = _re.fullmatch(r"(.+?)\s+(\d{1,2}[.,]\d{1,3})", " ".join(text.split()).strip(" |"))
    if not match:
        return None
    label = match[1].strip(" |")
    price = match[2].replace(",", ".")
    return (label, price) if valid_team(label) and 1.01 <= float(price) <= 30 else None


def _named_result_tile(rgb, box, pytesseract):
    reads = []
    for psm in (6, 7):
        raw = _read_region(rgb, box, pytesseract, psm, "eng")
        candidates = [pair for line in raw.splitlines() if (pair := _named_result_choice(line))]
        if len(candidates) != 1:
            return None
        reads.append(candidates[0])
    if reads[0][0].casefold() == reads[1][0].casefold() and reads[0][1] == reads[1][1]:
        return reads[0]
    return None


def _named_esports_result_row(rgb, pytesseract, langs, *, blue=False):
    if rgb.width < 2 * rgb.height:
        return []
    from PIL import ImageStat
    from tipparse import esports_heading

    accepted = []
    boxes = find_blue_buttons(rgb) if blue else find_white_buttons(rgb, compact=True)
    panel = rgb.width // 2 if blue else rgb.width
    for box in boxes:
        x, y, right, bottom = box
        w, h = right - x, bottom - y
        if y < rgb.height * .65 or right > panel or not (.35 * panel <= w <= .50 * panel and w >= 7 * h):
            continue
        column = 0 if x < panel // 4 else 1
        direction = 1 if column == 0 else -1
        for gap in (5, 4, 6, 3, 7, 2, 8, 9, 10, 11, 12):
            left = x + direction * (w + gap)
            peer = (left, y, left + w, bottom)
            if left < 0 or left + w > panel:
                continue
            peer_matches = (min(ImageStat.Stat(rgb.crop(peer)).median) >= 180 if blue
                            else _dark_button_surface(rgb, peer))
            if peer_matches:
                break
        else:
            continue
        title = _read_region(rgb, (0, max(0, y - h * 2), panel * (4 if blue else 2) // 5, y - 2),
                             pytesseract, 6, langs)
        heading = esports_heading(title)
        if not heading or heading[0] not in ("result", "map_result"):
            continue
        row = (box, peer) if column == 0 else (peer, box)
        if blue:
            inset = max(2, h // 7)
            row = [(a + inset, b + inset, c - inset, d - inset) for a, b, c, d in row]
        reads = [_named_result_tile(rgb, tile, pytesseract) for tile in row]
        if not blue and reads[column] and not reads[1 - column]:
            # Include the dark peer's border when the initial crop has too little contrast.
            a, b, c, d = peer
            pad = max(2, h // 8)
            wider = (a + pad // 2, max(0, b - pad), min(panel, c + 3 * pad), min(rgb.height, d + pad))
            reads[1 - column] = _named_result_tile(rgb, wider, pytesseract)
        first, second = reads
        if not first or not second or first[0].casefold() == second[0].casefold():
            continue
        price = (first, second)[column][1]
        market, map_no = heading
        accepted.append((box, _esports_marker(market, str(column + 1), price, number=map_no), (first[0], second[0])))
    if len(accepted) != 1:
        return []
    box, marker, labels = accepted[0]
    return [f"SCORE_TEAMS: {' | '.join(labels)}", *_accepted_tile(box, marker)]


def _esports_receipt(text):
    from tipparse import ACCA, _sport, valid_team

    if not _re.search(r"\bординар\b", text, _re.I) or ACCA.search(text):
        return []
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    headers = [i for i, line in enumerate(lines) if _re.fullmatch(r"событие\s+1", line, _re.I)]
    if len(headers) != 1:
        return []
    event = lines[headers[0] + 1:]
    if len(event) < 4 or _sport(event[0]) != "esports":
        return []
    teams = [_re.sub(r"(?:\s+\d{1,2}){1,2}$", "", team).strip() for team in event[1:3]]
    if not all(map(valid_team, teams)) or teams[0].casefold() == teams[1].casefold():
        return []
    selection = _re.compile(
        r"^(?:карта|kapta|map)\s+([1-9]\d*)\s*[:.\-–—]\s*(?:победитель|winner)\s*[,\-–—:]\s*"
        r"(.+?)\s+(\d{1,2}[.,]\d{1,3})$", _re.I,
    )
    picks = [match for row in event[3:] if (match := selection.fullmatch(row))]
    if len(picks) != 1:
        return []
    number, name, price = picks[0].groups()
    chosen = [i for i, team in enumerate(teams, 1) if team.casefold() == name.casefold()]
    price = price.replace(",", ".")
    if len(chosen) != 1 or not 1.01 <= float(price) <= 30:
        return []
    return [f"SCORE_TEAMS: {' | '.join(teams)}",
            _esports_marker("map_result", str(chosen[0]), price, number=number)]


def _compact_result_table(rgb, data, scale, pytesseract, langs):
    if rgb.width < 2 * rgb.height:
        return []
    from PIL import ImageStat
    from tipparse import esports_heading

    w, h = rgb.size
    titles, price_rows = [], []
    for i, raw in enumerate(data.get("text", [])):
        word = raw.strip()
        x, y = data["left"][i] / scale, data["top"][i] / scale
        height = data["height"][i] / scale
        if not word or not (.65 * h <= y < h) or height < 4:
            continue
        if x < .35 * w and esports_heading(word) == ("result", None):
            titles.append((y, height))
        elif (.32 * w <= x < .5 * w or x >= .82 * w) and _re.fullmatch(r"\d{1,2}[.,]\d{1,3}", word):
            if not 1.01 <= float(word.replace(",", ".")) <= 30:
                continue
            if not any(abs(y - top) <= min(height, size) for top, size in price_rows):
                price_rows.append((y, height))
    if len(titles) != 1 or len(price_rows) != 1:
        return []
    (title, title_height), (y, height) = titles[0], price_rows[0]
    if not title + title_height < y <= title + .20 * h:
        return []
    heading = _read_region(rgb, (0, max(0, int(title - title_height / 2)), w * 2 // 5,
                                 int(title + title_height * 1.4)), pytesseract, 6, langs)
    if esports_heading(heading) != ("result", None):
        return []
    top, bottom = int(y - height), min(h, int(y + height * 2))
    margin = w // 75
    boxes = [(margin, top, w // 2 - margin // 2, bottom), (w // 2 + margin // 2, top, w - margin, bottom)]
    tiles = [_named_result_tile(rgb, box, pytesseract) for box in boxes]
    if not all(tiles):
        words = [[], []]
        for i, (raw, confidence) in enumerate(zip(data["text"], data.get("conf", []))):
            if raw.strip(" |") and abs(data["top"][i] / scale - y) <= height / 2:
                x = data["left"][i] / scale
                words[int(x >= w / 2)].append((x, raw, float(confidence)))
        for i, row in enumerate(words):
            if not tiles[i] and row and all(conf >= 70 for _, _, conf in row):
                tiles[i] = _named_result_choice(" ".join(raw for _, raw, _ in sorted(row)))
    first, second = tiles
    if not first or not second or first[0].casefold() == second[0].casefold():
        return []
    colors = [ImageStat.Stat(rgb.crop(box)).median for box in boxes]
    teams = f"SCORE_TEAMS: {first[0]} | {second[0]}"
    for i in range(2):
        if min(colors[i]) >= 205 and max(colors[i]) - min(colors[i]) <= 35 and max(colors[1 - i]) <= 145:
            return [teams, *_accepted_tile(boxes[i], _esports_marker("result", str(i + 1), tiles[i][1]))]
    return [teams, f"ESPORTS_RESULT_TABLE: {first[0]} @ {first[1]} | {second[0]} @ {second[1]}"]


def _cs2_result_label(rgb, box, expected, pytesseract):
    x, y, right, bottom = box
    w, h = right - x, bottom - y
    crop = (x + w // 50, y + h // 6, x + w // 6, bottom - h // 6)
    image = _prepare_region(rgb.crop(crop))
    digits = [_read_prepared(image, crop, pytesseract, psm, "eng", allow="12").strip() for psm in (8, 13)]
    if digits == [expected, expected]:
        return True
    if any(digit in ("1", "2") and digit != expected for digit in digits):
        return False
    raw = _read_region(rgb, (x + w // 55, y + h // 14, right - w // 55, bottom - h // 14), pytesseract)
    if parsed := _parse_button_text(raw):
        return parsed[0] == expected and parsed[2] is None
    if label := _re.fullmatch(r"\[1?([12])\s+\d{1,2}[.,]\d{1,3}", raw.strip()):
        return label[1] == expected
    # Interpret Wat/Wal only as the left label in a confirmed match-result row.
    return expected == "1" and bool(_re.fullmatch(r"wa[tl]\s+\d{1,2}[.,]\d{1,3}", raw.strip(), _re.I))


def _cs2_match_result_button(rgb, box, peer, pytesseract, langs):
    x, y, _, bottom = box
    if y < rgb.height * .7:
        return None
    h, w = bottom - y, rgb.width
    # Read only the title between the flame and help icons.
    title_box = (w * 8 // 100, max(0, y - h * 10 // 7), w * 36 // 100, y - h * 2 // 3)
    if title_box[1] >= title_box[3]:
        return None
    title = _read_region(rgb, title_box, pytesseract, psm=7, langs="rus" if "rus" in langs.split("+") else "eng")
    if not _re.fullmatch(r"\W*(?:исход матча|match result)\W*", title.strip(), _re.I):
        return None
    side = "1" if x < peer[0] else "2"
    if not (_cs2_result_label(rgb, box, side, pytesseract) and _read_tile_price(rgb, peer, pytesseract)):
        return None
    if price := _read_tile_price(rgb, box, pytesseract):
        return _esports_marker("result", side, price)
    return None


def _russian_round_button(rgb, pytesseract, langs):
    from PIL import ImageOps

    matches = []
    for x, y, right, bottom in find_white_buttons(rgb, orange=True):
        _trace("candidate", color="orange", box=(x, y, right, bottom))
        w, h = right - x, bottom - y
        if x < 4 * w or y < rgb.height * 0.35:
            continue
        row_top, row_bottom = max(0, y - 2), min(rgb.height, bottom + 3)
        heading = _read_region(rgb, (max(0, x - 5 * w - w // 4), row_top, x - 2 * w, row_bottom),
                               pytesseract, langs=langs)
        match = _re.search(r"\b([1-9]\d*)\s+карта\s*[-–—]\s*фора\s+(?:по|no)\s+раундам\b", heading, _re.I)
        if not match:
            continue
        label = _read_region(rgb, (x - w - w // 5, row_top, x - 2, row_bottom), pytesseract, 7).strip()
        spread = _re.fullmatch(r"-\s*(\d+(?:[.,]\d+)?)\s*\+", label)
        if not spread:
            continue
        # The price is white on orange; the blue channel separates it from the fill.
        inset = max(2, h // 8)
        odds_crop = rgb.crop((x + inset, y + inset, right - inset, bottom - inset))
        gray = _prepare_region(ImageOps.invert(odds_crop.getchannel("B")))
        reads = set()
        for psm in (6, 7):
            raw = pytesseract.image_to_string(gray, lang="eng", config=f"--psm {psm}")
            _trace("read", box=(x + inset, y + inset, right - inset, bottom - inset), lang="eng", psm=psm, raw=raw)
            reads.add(raw.strip())
        if len(reads) == 1 and _re.fullmatch(r"\d{1,2}[.,]\d{1,3}", price := reads.pop()):
            matches.append(((x, y, right, bottom), _esports_marker("round_handicap", "2", price,
                                                                  "+" + spread[1].replace(",", "."), int(match[1]))))
    return _accepted_tile(*matches[0]) if len(matches) == 1 else []


def _orange_map_winner(rgb, pytesseract, langs):
    from tipparse import esports_heading, valid_team

    rows = []
    for box in find_white_buttons(rgb, orange=True):
        x, y, right, bottom = box
        w, h = right - x, bottom - y
        if y < .65 * rgb.height or w < .70 * rgb.width or y < 3 * h:
            continue
        peer = (x, y - h * 13 // 10, right, y - h * 3 // 10)
        if not _dark_button_surface(rgb, peer):
            continue
        title = _read_region(rgb, (x, y - h * 5 // 2, x + w * 3 // 5, peer[1] - 2), pytesseract, 6, langs)
        heading = esports_heading(title)
        if not heading or heading[0] != "map_result":
            continue
        opposing = _named_result_tile(rgb, peer, pytesseract)
        label = _read_region(rgb, (x + 4, y + h // 6, x + w // 2, bottom - h // 6), pytesseract, 7)
        name = " ".join(label.split())
        if not opposing or not valid_team(name) or name.casefold() == opposing[0].casefold():
            continue
        price_box = (right - w // 8, y + h // 6, right - w // 50, bottom - h // 9)
        image = _prepare_region(rgb.crop(price_box).getchannel("B"))
        prices = {_read_prepared(image, price_box, pytesseract, psm, "eng", allow="0123456789.,").strip()
                  .replace(",", ".") for psm in (7, 10)}
        if len(prices) == 1 and (price := prices.pop()) and _DEC.fullmatch(price) and 1.01 <= float(price) <= 30:
            rows.append((box, f"SCORE_TEAMS: {opposing[0]} | {name}",
                         _esports_marker("map_result", "2", price, number=heading[1])))
    if len(rows) != 1:
        return []
    box, teams, marker = rows[0]
    return [teams, *_accepted_tile(box, marker)]


def button_lines(path, *, esports=False, langs="eng", cs2=False):
    """Read a light selected tile in a row of market buttons."""
    from PIL import Image
    import pytesseract

    rgb = Image.open(path).convert("RGB")
    for x0, y0, x1, y1 in find_white_buttons(rgb):
        box = (x0, y0, x1, y1)
        _trace("candidate", color="white", box=box)
        w = x1 - x0
        read_selected = False
        split_selected = False
        tile_lang = langs if esports else "eng"
        heading = None
        set_no = None
        for direction in (-1, 1):
            for gap in (5, 4, 6, 3, 7, 2, 8, 9, 10, 11, 12):
                if direction < 0:
                    other_box = (x0 - gap - w, y0, x0 - gap, y1)
                else:
                    other_box = (x1 + gap, y0, x1 + gap + w, y1)
                if not _dark_button_surface(rgb, other_box):
                    continue
                _trace("pair", box=box, peer=other_box)
                if not read_selected:
                    if cs2 and (marker := _cs2_match_result_button(rgb, box, other_box, pytesseract, langs)):
                        return _accepted_tile(box, marker)
                    selected = _read_button_tile(rgb, box, pytesseract, tile_lang, highlighted=True)
                    if selected is None and esports and "rus" in langs.split("+") and tile_lang != "rus":
                        # Mixed-language OCR can turn a small Cyrillic П2 into Latin M2.
                        selected = _read_button_tile(rgb, box, pytesseract, "rus", highlighted=True)
                        if selected:
                            tile_lang = "rus"
                    if not esports and (selected is None or (selected[0] in ("1", "2") and selected[2] is None)):
                        set_no = _set_winner_number(rgb, box, pytesseract)
                    if set_no:
                        selected = _read_split_tile(rgb, box, pytesseract, "eng", set_winner=True)
                    elif selected is None:
                        selected = _read_split_tile(rgb, box, pytesseract, langs if esports else "eng")
                        split_selected = selected is not None
                    read_selected = True
                    if selected and selected[0] in ("OVER", "UNDER"):
                        heading = _total_heading(rgb, box, pytesseract, langs)
                    elif selected is None and (heading := _total_heading(rgb, box, pytesseract, langs)) is not None:
                        selected = _read_split_total(rgb, box, pytesseract, tile_lang)
                if not selected:
                    break
                if set_no or (selected[0] in ("1", "2") and (not selected[2] or split_selected)):
                    expected_side = "1" if x0 < other_box[0] else "2"
                    if selected[0] != expected_side:
                        continue
                if set_no:
                    return _accepted_tile(box, f"SET_WINNER_BUTTON: odds={selected[1]} selection={selected[0]} set={set_no}")
                if esports and selected[0] in ("1", "2", "HCAP", "OVER", "UNDER"):
                    other = _read_button_tile(rgb, other_box, pytesseract, tile_lang)
                    marker = _esports_button(rgb, box, other_box, selected, other, pytesseract, langs, tile_lang=tile_lang)
                    if marker:
                        return _accepted_tile(box, marker)
                    if selected[0] not in ("OVER", "UNDER"):
                        continue
                if selected[0] in ("OVER", "UNDER"):
                    if heading is None:
                        break
                    total = _selected_total(rgb, box, other_box, selected, heading, pytesseract)
                    if total:
                        return _accepted_tile(box, total)
                    continue
                if not split_selected and selected[0] in ("1", "2") and selected[2] is None:
                    return _accepted_tile(box, f"BUTTON: odds={selected[1]} selection={selected[0]}")
                other = _read_button_tile(rgb, other_box, pytesseract)
                if selected[0] in ("1", "2") and selected[2] and not (
                        other and other[0] in ("1", "2") and other[0] != selected[0]
                        and other[2] and float(other[2]) == -float(selected[2])):
                    opposite = "2" if selected[0] == "1" else "1"
                    if _peer_has_label(rgb, other_box, pytesseract, "eng", opposite, -float(selected[2])):
                        return _accepted_tile(box, f"BUTTON: odds={selected[1]} selection={selected[0]} line={selected[2]}")
                if other and other[0] in ("1", "2", "X") and selected[0] != other[0]:
                    if selected[2] or other[2]:
                        if ({selected[0], other[0]} != {"1", "2"} or not selected[2] or not other[2]
                                or float(selected[2]) != -float(other[2])):
                            continue
                    line = f"BUTTON: odds={selected[1]} selection={selected[0]}"
                    if selected[2]:
                        line += f" line={selected[2]}"
                    return _accepted_tile(box, line)
    return _russian_round_button(rgb, pytesseract, langs) if esports and "rus" in langs else []


def _cs2_scoreboard_teams(rgb, pytesseract):
    from tipparse import valid_team

    w, h = rgb.size

    def read(left, top, right, bottom, psm=6):
        box = (int(w * left), int(h * top), int(w * right), int(h * bottom))
        return _read_region(rgb, box, pytesseract, psm=psm).strip()

    for score, sides, psm in (
        ((.379, .140, .628, .213), ((.142, .255, .282, .298), (.76, .255, .900, .298)), 7),
        ((.37, .192, .62, .273), ((.045, .282, .32, .354), (.70, .297, .96, .341)), 6),
        ((.36, .213, .58, .303), ((.095, .225, .40, .297), (.65, .225, .89, .297)), 7),
    ):
        if not _re.fullmatch(r"[0-9o]\s*:\s*[0-9o]", read(*score, psm=7), _re.I):
            continue
        names = [_re.sub(r"^[\W_]+|[\W_]+$", "", " ".join(read(*box, psm=psm).split())) for box in sides]
        if all(map(valid_team, names)) and names[0].casefold() != names[1].casefold():
            return [f"SCORE_TEAMS: {' | '.join(names)}"]
    return []


def _cs2_role_header(rgb, pytesseract):
    from tipparse import valid_team

    w, h = rgb.size
    def read(left, top, right, bottom, psm):
        box = (int(w * left), int(h * top), int(w * right), int(h * bottom))
        return _read_region(rgb, box, pytesseract, psm, "eng").strip()

    if not _re.fullmatch(r"[0-9o]\s*:\s*[0-9o]", read(.44, .23, .56, .30, 7), _re.I):
        return []
    teams = []
    for left, right in ((.108, .325), (.598, .88)):
        first, second = (read(left, .231, right, .275, psm) for psm in (6, 7))
        if first != second or "\n" in first or not valid_team(first):
            return []
        teams.append(first)
    return [f"SCORE_TEAMS: {' | '.join(teams)}"] if teams[0].casefold() != teams[1].casefold() else []


def _stacked_esports_teams(rgb, pytesseract):
    from tipparse import valid_team

    w, h = rgb.size
    top, bottom = int(h * .335), int(h * .535)
    names = _read_region(rgb, (int(w * .093), top, int(w * .605), bottom), pytesseract)
    teams = [line.strip() for line in names.splitlines() if line.strip()]
    if len(teams) != 2 or not all(map(valid_team, teams)) or teams[0].casefold() == teams[1].casefold():
        return []
    scores = _read_region(rgb, (int(w * .785), top, int(w * .912), bottom), pytesseract)
    rows = [line.strip() for line in scores.splitlines() if line.strip()]
    if len(rows) == 2 and all(_re.fullmatch(r"[0-9Oo]+\s+[0-9Oo]+\W*", row) for row in rows):
        return [f"SCORE_TEAMS: {' | '.join(teams)}"]
    return []


def _esports_header(rgb, pytesseract, buttons, candidate, *, counter_strike=False):
    w, h = rgb.size
    if any("market=round_handicap" in button for button in buttons) and w > 2 * h:
        raw = _read_region(rgb, (int(w * .105), int(h * .145), int(w * .32), int(h * .31)), pytesseract)
        parts = [_re.sub(r"^[^\w]+|[^\w]+$", "", name) for name in _re.split(r"[|\n]", raw)]
        names = [name for name in parts if _re.fullmatch(r"[\w-]{3,24}", name)]
        if len(names) == 2 and names[0].casefold() != names[1].casefold():
            return [f"SCORE_TEAMS: {names[0]} | {names[1]}"]
    if len(candidate) == 1 and any("market=result " in button for button in buttons):
        home, _, away = candidate[0].partition("|")
        home = _re.sub(r"(?i)\bавт(?=\s+esports\b)", "ABT", home)
        raw = _read_region(rgb, (int(w * .59), int(h * .232), int(w * .88), int(h * .293)), pytesseract, 7).strip()
        truncated = _re.fullmatch(r"([\w' .-]{6,45})(?:\.{3}|…)", raw)
        if truncated and away.strip().casefold().startswith(truncated[1].lower().rstrip(".")):
            return [f"{home}| {raw}"]
    pair = candidate[0].partition(":")[2].split("|") if len(candidate) == 1 else []
    map_market = any("market=map_handicap " in tag or "market=map_result " in tag for tag in buttons)
    valid_pair = len(pair) == 2 and all(_valid_team_label(s) for s in pair)
    if map_market:
        if counter_strike and not valid_pair:
            if stacked := _stacked_esports_teams(rgb, pytesseract):
                return stacked
        compact = _dota_side_labels(rgb, pytesseract)
        if compact and not valid_pair:
            return compact
        if compact and valid_pair:
            compact_pair = compact[0].partition(":")[2].split("|")
            if len(compact_pair) == 2 and all(_valid_team_label(s) for s in compact_pair):
                def without_team(name):
                    return _re.sub(r"(?i)^team\s+", "", name.strip()).casefold()

                restored_prefix = any(
                    _re.match(r"(?i)^team\s+", full.strip())
                    and not _re.match(r"(?i)^team\s+", short.strip())
                    for short, full in zip(pair, compact_pair)
                )
                if restored_prefix and all(
                    without_team(short) == without_team(full)
                    for short, full in zip(pair, compact_pair)
                ):
                    return compact
    return candidate


def _dota_side_labels(rgb, pytesseract):
    from PIL import Image, ImageOps

    w, h = rgb.size
    def read(left, right, top, bottom):
        region = rgb.crop((int(w * left), int(h * top), int(w * right), int(h * bottom)))
        gray = ImageOps.autocontrast(ImageOps.grayscale(region))
        return pytesseract.image_to_string(gray.resize((gray.width * 3, gray.height * 3), Image.Resampling.LANCZOS),
                                           lang="eng", config="--psm 6")

    for top, bottom in ((.245, .315), (.20, .34)):
        sides = []
        roles = []
        for left, right in ((.03, .45), (.57, .97)):
            raw = read(left, right, top, bottom)
            lines = [_re.sub(r"^[^\w]+|[^\w]+$", "", row.strip()) for row in raw.splitlines()]
            role = next((s.lower() for s in lines if s.lower() in ("dire", "radiant")), None)
            roles.append(role)
            label = " ".join(s for s in lines if s and s.lower() not in ("dire", "radiant"))
            if not _re.fullmatch(r"[\w.' -]{2,45}", label) or not _valid_team_label(label):
                break
            sides.append(label)
        if len(sides) != 2 or sides[0].casefold() == sides[1].casefold():
            continue
        # A Dota side badge or the live clock between the labels anchors this row.
        if set(roles) != {"dire", "radiant"}:
            center = read(.425, .56, top, bottom)
            if not _re.search(r"(?m)^\s*\d{1,2}:\d{2}\s*$", center):
                continue
        return [f"SCORE_TEAMS: {sides[0]} | {sides[1]}"]
    return []


def _scoreboard_subtitle(rgb, pytesseract, *, counter_strike=False):
    from PIL import Image
    from tipparse import esports_status_teams

    w, h = rgb.size
    sample = rgb.crop((0, 0, w, int(h * 0.45))).resize((32, int(h * 0.45)), Image.Resampling.BOX)
    bands = []
    for y in range(sample.height):
        if sum(max(pixel) - min(pixel) >= 65 for pixel in (sample.getpixel((x, y)) for x in range(32))) < 22:
            continue
        if bands and y - bands[-1][1] <= h * .01:
            bands[-1][1] = y + 1
        else:
            bands.append([y, y + 1])
    margin = max(1, round(w * 0.024))
    panels = [(top, bottom - top) for top, bottom in sorted(bands, key=lambda band: band[0] - band[1])
              if bottom - top >= h * .08]
    regions = [(margin, top + 3, w - margin, top + height - 3, 6) for top, height in panels]
    # A pre-match panel puts the title above the team names and kickoff.
    regions += [(w // 8, top + height // 14, w * 7 // 8, top + height * 2 // 5, 7)
                for top, height in panels]
    if panels:
        regions.append((int(w * .21), int(h * .173), int(w * .79), int(h * .224), 7))
    # A large scoreboard can extend past the color scan or contain two shades of the same color.
    regions.append((margin, int(h * 0.12), w - margin, int(h * 0.5), 6))
    if bands:
        regions.append((int(w * .07), int(h * .225), int(w * .93), int(h * .28), 7))
    def teams_from_subtitle(raw):
        match = _re.search(r"(?im)^\s*bet on match\s+([^\n]+?)\s*[-–—]\s*([^\n]+?)\s*$", raw)
        if not match:
            return []
        teams = [name.strip() for name in match.groups()]
        if any(not name or not name[0].isalnum() for name in teams):
            return []
        if any(_re.fullmatch(r"\d{1,2}\s*(?::|\s)\s*\d{1,2}", name) for name in teams):
            return []
        if all(_valid_team_label(team) for team in teams):
            return [f"SCORE_TEAMS: {teams[0]} | {teams[1]}"]
        return []

    for left, top, right, bottom, psm in regions:
        if top >= bottom:
            continue
        raw = _read_region(rgb, (left, top, right, bottom), pytesseract, psm)
        found = teams_from_subtitle(raw)
        if found:
            return found
        if counter_strike and (teams := esports_status_teams(raw)):
            return [f"SCORE_TEAMS: {' | '.join(teams)}"]

    # Keep the match title separate from the score and team-label row below it.
    focused = (int(w * .05), int(h * .18), int(w * .95), int(h * .25))
    raw = _read_region(rgb, focused, pytesseract, 7)
    found = teams_from_subtitle(raw)
    if found:
        return found
    return []


_GOAL_LINE_CARD = _re.compile(
    r"(?im)^[ \t]*(?:[x×]+[ \t]+)?((?:over|under)[ \t]+\d+(?:[.,]\d+)?[ \t]+\d+[.,]\d+)[ \t]*\n"
    r"[ \t]*(goal line|(?:1st|2nd|first|second)[ \t]+half[ \t]+goals)[ \t]*\n[ \t]*(.+)$"
)
_FIXTURE_PAIR = _re.compile(r"^(.+?)\s+v(?:s\.?)?\s+(.+?)(?:\s+[v∨])?$", _re.I)
# The price is optional: a card that names the bet outranks the market grid even when its odds are unread.
_RESULT_CARD = _re.compile(
    r"(?im)^[ \t]*(?:[x×✕х]+[ \t]+)?([^\n]+?)(?:[ \t]+(\d+[.,]\d+))?[ \t]*\n"
    r"[ \t]*(full[ \t-]*time[ \t]+result|match[ \t]+(?:result|winner)|double[ \t]+chance|next[ \t]+goal)"
    r"[ \t]*\n[ \t]*(.+)$"
)
_HANDICAP_CARD = _re.compile(
    r"(?im)^[ \t]*(?:[x×✕хХ]+[ \t]+)?(?P<selection>[^\n]+?)[ \t]+(?P<odds>\d+[.,]\d+)[ \t]*\n"
    r"[ \t]*(?P<label>(?:(?:(?:1st|2nd|first|second)[ \t]+half[ \t]+)?3[- ]way[ \t]+handicap|"
    r"asian[ \t]+handicap[ \t]+in[- ]play))[ \t]*\n[ \t]*(?P<fixture>.+)$"
)


def _selection_slip(rgb, pytesseract):
    """Read the selection, market and teams from the white bet-slip card."""
    w, h = rgb.size
    for x0, y0, x1, y1 in find_white_buttons(rgb):
        if x1 - x0 < w * 0.7 or y0 < h * 0.5:
            continue
        _trace("candidate", color="white slip", box=(x0, y0, x1, y1))
        raw = _read_region(rgb, (x0 + 4, y0 + 3, x1 - 4, y1 - 5), pytesseract)
        slip = _GOAL_LINE_CARD.search(raw)
        if slip:
            selection, label, fixture = slip.groups()
        elif slip := _RESULT_CARD.search(raw):
            selection, label, fixture = " ".join(filter(None, slip.group(1, 2))), slip[3], slip[4]
        elif slip := _HANDICAP_CARD.search(raw):
            selection = f"{slip['selection'].strip()} {slip['odds']}"
            label, fixture = slip["label"], slip["fixture"]
        pair = _FIXTURE_PAIR.fullmatch(fixture.strip()) if slip else None
        if not pair or not all(_valid_team_label(team) for team in pair.groups()):
            continue
        header = _read_region(rgb, (0, int(h * 0.045), w, int(h * 0.44)), pytesseract)
        teams = pair.groups()
        for row in header.splitlines():
            candidate = _FIXTURE_PAIR.fullmatch(row.strip())
            if candidate and _header_team_pairs_match(
                ["SCORE_TEAMS: " + " | ".join(teams)], ["SCORE_TEAMS: " + " | ".join(candidate.groups())]
            ):
                teams = candidate.groups()
                break
        return f"SLIP: {selection}\n{label}\n{' v '.join(teams)}"
    return ""

_TEAM_UI_WORDS = {
    "live", "sport", "sports", "football", "soccer", "basketball", "tennis",
    "volleyball", "hockey", "esports", "dota", "league", "qualifier",
    "match", "summary", "popular", "main", "markets", "total", "points",
    "map", "half", "quarter", "period", "result", "winner", "handicap",
    "over", "under", "hcap", "today", "at", "ancient", "bet", "on", "overview", "team", "dire", "radiant",
}


def _valid_team_label(text):
    if _re.match(r"\s*bet on match\b", text, _re.I):
        return False
    words = [_re.sub(r"[^a-zа-яё0-9]", "", word.lower()) for word in text.split()]
    words = [word for word in words if word]
    return bool(words) and sum(c.isalpha() for word in words for c in word) >= 3 and not all(
        word in _TEAM_UI_WORDS for word in words
    )


# Known misreads in small scoreboard fonts.
_HEADER_TEAM_NAME_CORRECTIONS = {
    "arukiila": "Aruküla",
    "arukila": "Aruküla",
    "arukula": "Aruküla",
    "lroni": "Ironi",
    "eaospor": "Egospor",
    "bevlikduzu": "Beylikduzu",
}


def _normalize_header_teams(lines):
    normalized = []
    for line in lines:
        prefix, separator, pair = line.partition(":")
        if not separator or prefix.strip() != "SCORE_TEAMS":
            normalized.append(line)
            continue
        names = pair.split("|")
        if len(names) != 2:
            normalized.append(line)
            continue
        corrected = []
        for name in names:
            words = name.split()
            label = " ".join(
                _HEADER_TEAM_NAME_CORRECTIONS.get(
                    _re.sub(r"[^a-z]", "", word.lower()), word
                )
                for word in words
            )
            corrected.append(_re.sub(r"\bAlba lulia\b", "Alba Iulia", label))
        normalized.append(f"{prefix}: {corrected[0]} | {corrected[1]}")
    return normalized


def _header_team_pairs_match(first, second):
    def pair(lines):
        for line in lines:
            prefix, separator, names = line.partition(":")
            sides = names.split("|")
            if separator and prefix.strip() == "SCORE_TEAMS" and len(sides) == 2:
                return tuple(
                    _re.sub(r"[^a-z0-9]", "", side.lower()) for side in sides
                )
        return None

    left, right = pair(first), pair(second)
    if not left or not right:
        return False
    return all(
        _SequenceMatcher(None, left_name, right_name).ratio() >= 0.82
        for left_name, right_name in zip(left, right)
    )


def _header_teams_from_words(words, W, H):
    """Find team labels supported by a central match score or two side scores."""
    y_min, y_max = 0.15 * H, 0.48 * H
    row_tolerance = max(8, 0.012 * H)
    usable = []
    for text, conf, x0, y0, x1, y1 in words:
        text = (text or "").strip()
        if conf < 35 or not text:
            continue
        cy = (y0 + y1) / 2
        if not y_min <= cy <= y_max:
            continue
        usable.append((text, x0, y0, x1, y1, cy))
    usable.sort(key=lambda word: word[5])

    rows = []
    for word in usable:
        if not rows or word[5] - rows[-1]["y"] > row_tolerance:
            rows.append({"y": word[5], "words": [word]})
        else:
            row = rows[-1]
            row["words"].append(word)
            row["y"] = sum(item[5] for item in row["words"]) / len(row["words"])

    def names_in(row, x_min, x_max):
        words_in_run = [
            word for word in row["words"]
            if x_min <= (word[1] + word[3]) / 2 < x_max
            and sum(char.isalpha() for char in word[0]) >= 2
        ]
        words_in_run.sort(key=lambda word: word[1])
        runs, current = [], []
        max_gap = max(18, 0.045 * W)
        for word in words_in_run:
            if current and word[1] - current[-1][3] > max_gap:
                runs.append(current)
                current = []
            current.append(word)
        if current:
            runs.append(current)
        candidates = []
        for run in runs:
            label = " ".join(word[0] for word in run)
            if _valid_team_label(label):
                center = (run[0][1] + run[-1][3]) / 2
                candidates.append((label, center))
        return max(candidates, key=lambda item: len(item[0]), default=None)

    def numbers(word):
        if any(char.isalpha() for char in word[0]):
            return []
        return _re.findall(r"(?<![\d.,])\d{1,3}(?![\d.,])", word[0])

    central_scores = [
        (word[5], (word[1] + word[3]) / 2)
        for word in usable
        if 0.38 * W <= (word[1] + word[3]) / 2 <= 0.62 * W and numbers(word)
    ]

    # Team labels can flank a central score (e.g. esports) even when OCR reads
    # the score a few pixels above the names.
    side_pairs = []
    for row in rows:
        left = names_in(row, 0, 0.42 * W)
        right = names_in(row, 0.58 * W, W)
        if not left or not right or right[1] - left[1] < 0.35 * W:
            continue
        if any(abs(score_y - row["y"]) <= max(18, 0.05 * H) for score_y, _ in central_scores):
            side_pairs.append((left[0], right[0]))
    if side_pairs:
        left, right = side_pairs[0]
        return [f"SCORE_TEAMS: {left} | {right}"]

    # Some scoreboards stack both teams on the left and align their scores on
    # the right; require two independently scored rows before accepting them.
    scored_rows = []
    for row in rows:
        label = names_in(row, 0, 0.58 * W)
        has_score = any(
            (word[1] + word[3]) / 2 >= 0.64 * W and numbers(word)
            for word in row["words"]
        )
        if label and has_score:
            scored_rows.append((row["y"], label))
    pairs = []
    for index, (y_a, team_a) in enumerate(scored_rows):
        for y_b, team_b in scored_rows[index + 1:]:
            gap = y_b - y_a
            if max(18, 0.025 * H) <= gap <= 0.18 * H and abs(team_a[1] - team_b[1]) <= 0.18 * W:
                pairs.append((gap, team_a[0], team_b[0]))
    if pairs:
        _, first, second = min(pairs, key=lambda pair: pair[0])
        return [f"SCORE_TEAMS: {first} | {second}"]

    unscored_rows = []
    for row in rows:
        label = names_in(row, 0, 0.58 * W)
        has_score = any(
            (word[1] + word[3]) / 2 >= 0.64 * W and numbers(word)
            for word in row["words"]
        )
        if label and not has_score:
            unscored_rows.append((row["y"], label))
    if len(unscored_rows) == 2:
        (y_a, first), (y_b, second) = unscored_rows
        gap = y_b - y_a
        if max(18, 0.025 * H) <= gap <= 0.18 * H and abs(first[1] - second[1]) <= 0.18 * W:
            return [f"SCORE_TEAMS: {first[0]} | {second[0]}"]
    return []


def _centered_fixture_title(image, pytesseract, langs):
    W, H = image.size
    title_box = (int(W * 0.08), int(H * 0.18), int(W * 0.92), int(H * 0.26))
    title = " ".join(_read_region(image, title_box, pytesseract, 7, langs).split())
    names = _re.split(r"\s+[-–—]\s+", title)
    if len(names) == 2 and names[0].casefold() != names[1].casefold() and all(map(_valid_team_label, names)):
        return [f"SCORE_TEAMS: {names[0]} | {names[1]}"]
    return []


def _header_teams_from_image(image, langs="eng+rus"):
    """Read scoreboard labels from a narrow header band, then focused side crops."""
    import pytesseract
    from PIL import Image, ImageOps

    W, H = image.size
    top, bottom = int(0.12 * H), int(0.48 * H)
    crop = ImageOps.autocontrast(ImageOps.grayscale(image.crop((0, top, W, bottom))))
    resampling = getattr(Image, "Resampling", Image).LANCZOS
    scale = 2
    data = pytesseract.image_to_data(
        crop.resize((crop.width * scale, crop.height * scale)), lang=langs,
        config="--psm 6", output_type=pytesseract.Output.DICT
    )
    words = []
    for index, text in enumerate(data.get("text", [])):
        try:
            conf = float(data["conf"][index])
        except (TypeError, ValueError):
            conf = -1
        words.append((
            text, conf,
            data["left"][index] / scale,
            data["top"][index] / scale + top,
            (data["left"][index] + data["width"][index]) / scale,
            (data["top"][index] + data["height"][index]) / scale + top,
        ))
    found = _header_teams_from_words(words, W, H)

    def read_boxes(boxes, psm, scale, language=langs, threshold=None, autocontrast=True):
        found_words = []
        for x0, y0, x1, y1 in boxes:
            crop = ImageOps.grayscale(image.crop((x0, y0, x1, y1)))
            if threshold is not None:
                crop = crop.point(lambda pixel: 255 if pixel > threshold else 0)
            elif autocontrast:
                crop = ImageOps.autocontrast(crop)
            crop = crop.resize((crop.width * scale, crop.height * scale), resampling)
            data = pytesseract.image_to_data(
                crop, lang=language, config=f"--psm {psm}", output_type=pytesseract.Output.DICT
            )
            for index, text in enumerate(data.get("text", [])):
                try:
                    conf = float(data["conf"][index])
                except (TypeError, ValueError):
                    conf = -1
                found_words.append((
                    text, conf,
                    x0 + data["left"][index] / scale,
                    y0 + data["top"][index] / scale,
                    x0 + (data["left"][index] + data["width"][index]) / scale,
                    y0 + (data["top"][index] + data["height"][index]) / scale,
                ))
        return found_words

    def refine_sport_row(candidate):
        sport_top, sport_bottom = int(0.34 * H), int(0.43 * H)
        sport_row = read_boxes((
            (int(0.04 * W), sport_top, int(0.42 * W), sport_bottom),
            (int(0.63 * W), sport_top, int(0.95 * W), sport_bottom),
            (int(0.42 * W), sport_top, int(0.59 * W), sport_bottom),
        ), psm=6, scale=6, language="eng", autocontrast=False)
        refined = _header_teams_from_words(sport_row, W, H)
        return _normalize_header_teams(
            refined if refined and _header_team_pairs_match(candidate, refined) else candidate
        )

    if found:
        return refine_sport_row(found)

    row_top, row_bottom = int(0.21 * H), int(0.32 * H)
    horizontal = read_boxes((
        (int(0.08 * W), row_top, int(0.47 * W), row_bottom),
        (int(0.66 * W), row_top, int(0.96 * W), row_bottom),
    ), psm=7, scale=4)
    score_box = (int(0.43 * W), int(0.22 * H), int(0.58 * W), int(0.29 * H))
    score_words = read_boxes((score_box,), psm=7, scale=4, language="eng")
    focused = horizontal + score_words
    found = _header_teams_from_words(focused, W, H)
    if found:
        return refine_sport_row(found)

    chip_top, chip_bottom = int(0.20 * H), int(0.35 * H)
    chip_words = read_boxes((
        (int(0.04 * W), chip_top, int(0.43 * W), chip_bottom),
        (int(0.60 * W), chip_top, int(0.96 * W), chip_bottom),
    ), psm=6, scale=4, language="eng", threshold=120)
    chip_score = read_boxes((
        (int(0.42 * W), chip_top, int(0.59 * W), chip_bottom),
    ), psm=6, scale=4, language="eng", autocontrast=False)
    found = _header_teams_from_words(chip_words + chip_score, W, H)
    if found:
        return _normalize_header_teams(found)

    stacked = read_boxes(((0, int(0.21 * H), int(0.58 * W), int(0.42 * H)),), psm=6, scale=3)
    return _normalize_header_teams(_header_teams_from_words(stacked, W, H))


def _marked_header_teams(image, pytesseract):
    """Read the two scoreboard labels when a marked-market screenshot has a weak header pass."""
    from PIL import ImageOps

    w, h = image.size
    labels = []
    for left, right in ((0.16, 0.45), (0.55, 0.90)):
        box = (int(left * w), int(0.12 * h), int(right * w), int(0.20 * h))
        crop = ImageOps.autocontrast(ImageOps.grayscale(image.crop(box)))
        crop = crop.resize((crop.width * 4, crop.height * 4))
        raw = pytesseract.image_to_string(crop, lang="eng", config="--psm 7")
        label = _re.sub(r"^[^\w]+|[^\w]+$", "", " ".join(raw.split()))
        if not _valid_team_label(label):
            return []
        labels.append(label)
    if labels[0].casefold() == labels[1].casefold():
        return []
    return _normalize_header_teams(["SCORE_TEAMS: " + " | ".join(labels)])

def _stacked_scoreboard_teams(rgb, pytesseract):
    """Read a compact scoreboard whose lower team falls outside the header crop."""
    w, h = rgb.size
    top, bottom = int(h * .35), int(h * .535)
    scores = _read_region(rgb, (int(w * .82), top, int(w * .97), bottom), pytesseract).strip().splitlines()
    if len(scores) != 2 or not all(_re.fullmatch(r"[0-9OoОо]+(?: +[0-9OoОо]+)*", score.strip()) for score in scores):
        return []
    names = _read_region(rgb, (int(w * .10), top, int(w * .63), bottom), pytesseract).strip().splitlines()
    names = [_re.sub(r"^[^\w]+", "", name).strip() for name in names]
    if len(names) == 2 and names[0].casefold() != names[1].casefold() and all(map(_valid_team_label, names)):
        return _normalize_header_teams([f"SCORE_TEAMS: {names[0]} | {names[1]}"])
    return []


def header_teams(d, scale, W, H):
    """Team names printed left and right at the top of a match screen (logo + name on each side)."""
    ws = []
    for i, t in enumerate(d.get("text", [])):
        t = (t or "").strip()
        try:
            conf = float(d["conf"][i])
        except (TypeError, ValueError):
            conf = -1
        if conf < 35 or sum(c.isalpha() for c in t) < 2:
            continue
        x0 = d["left"][i] / scale
        y = (d["top"][i] + d["height"][i] / 2) / scale
        if y > 0.4 * H or y < 0.07 * H:  # not the page title at the very top, not the odds area
            continue
        ws.append((x0, x0 + d["width"][i] / scale, y, t))
    ws.sort(key=lambda w: (round(w[2] / 14), w[0]))
    runs, cur = [], []
    for w_ in sorted(ws, key=lambda w: (w[2], w[0])):
        if cur and (abs(w_[2] - cur[-1][2]) > 14 or w_[0] - cur[-1][1] > 0.05 * W):
            runs.append(cur)
            cur = []
        cur.append(w_)
    if cur:
        runs.append(cur)
    items = [((r[0][0] + r[-1][1]) / 2, sum(w[2] for w in r) / len(r), " ".join(w[3] for w in r)) for r in runs]
    best = None
    for a in items:
        for b in items:
            if a[0] < 0.42 * W and b[0] > 0.58 * W and abs(a[1] - b[1]) <= 14:
                if best is None or b[0] - a[0] > best[1][0] - best[0][0]:
                    best = (a, b)
    if best and _valid_team_label(best[0][2]) and _valid_team_label(best[1][2]):
        return [f"TEAMS: {best[0][2]} | {best[1][2]}"]
    return []

def _bet_slip_box(image):
    from PIL import ImageOps
    gray = ImageOps.grayscale(image)
    width, height = gray.size
    start_scan = int(height * 0.55)
    min_run = max(8, int(height * 0.06))
    start = None
    for y in range(start_scan, height):
        bright = sum(gray.crop((0, y, width, y + 1)).histogram()[205:]) / width
        if bright >= 0.58:
            if start is None:
                start = y
        elif start is not None:
            if y - start >= min_run:
                margin = max(3, int(height * 0.015))
                return 0, max(start_scan, start - margin), width, height
            start = None
    if start is not None and height - start >= min_run:
        margin = max(3, int(height * 0.015))
        return 0, max(start_scan, start - margin), width, height
    return None

def _prepare_image(image):
    from PIL import Image, ImageOps, ImageStat
    gray = ImageOps.grayscale(image)
    if ImageStat.Stat(gray.resize((1, 1))).mean[0] < 110:
        gray = ImageOps.invert(gray)
    resampling = getattr(Image, "Resampling", Image).LANCZOS
    gray = gray.resize((gray.width * 2, gray.height * 2), resampling)
    return gray.point(lambda pixel: 255 if pixel >= 170 else 0)

def _prefer_latin_esports_teams(teams, text, prepared, original, pytesseract):
    if len(teams) != 1 or not _re.search(r"[А-Яа-яЁё]", teams[0]):
        return teams
    tag, _, labels = teams[0].partition(":")
    sides = [label.strip() for label in labels.split("|")]
    if len(sides) != 2:
        return teams
    data = pytesseract.image_to_data(prepared, lang="eng", output_type=pytesseract.Output.DICT)
    derived = header_teams(data, prepared.width / original.width, original.width, original.height)
    if not derived:
        return teams
    latin = [label.strip() for label in derived[0].partition(":")[2].split("|")]
    for i, (mixed, english) in enumerate(zip(sides, latin)):
        # Require the same opponent and an independent read of the Latin spelling.
        if (_re.search(r"[А-Яа-яЁё]", mixed) and english.isascii()
                and sides[1 - i].casefold() == latin[1 - i].casefold()
                and _re.search(rf"(?<!\w){_re.escape(english)}(?!\w)", text, _re.I)):
            sides[i] = english
    return [f"{tag}: {' | '.join(sides)}"]


def ocr_image(path, langs="eng+rus", min_conf=70):
    """Returns (text or None, note)."""
    try:
        import pytesseract
        from PIL import Image, ImageOps
    except ImportError:
        return None, "OCR not installed (see README)"
    try:
        original = Image.open(path).convert("RGB")
        crop_box = _bet_slip_box(original)
        _trace("source", size=original.size, slip=crop_box)
        slip_text = ""
        if crop_box:
            try:
                slip_img = _prepare_image(original.crop(crop_box))
                _trace("prepared", name="slip", image=slip_img, lang=langs)
                slip_data = pytesseract.image_to_data(slip_img, lang=langs, output_type=pytesseract.Output.DICT)
                slip_text = rebuild(slip_data, min_conf)
            except Exception as e:
                _trace("error", stage="slip", error=str(e))
        img = _prepare_image(original)
        _trace("prepared", name="full", image=img, lang=langs)
        d = pytesseract.image_to_data(img, lang=langs, output_type=pytesseract.Output.DICT)
    except Exception as e:
        _trace("error", stage="full image", error=str(e))
        return None, f"OCR failed: {type(e).__name__}"
    full_text = rebuild(d, min_conf)
    if _re.search(r"\bPolymarket\b", full_text, _re.I):
        try:
            lines = _polymarket_lines(original, pytesseract)
        except Exception as e:
            _trace("error", stage="Polymarket buttons", error=str(e))
            lines = []
        if lines:
            return "\n".join(lines), "Polymarket moneyline"
        return None, "No confirmed moneyline selection"
    crop_lines = slip_text.splitlines()
    full_lines = full_text.splitlines()
    for line in crop_lines:
        if line in full_lines:
            full_lines.remove(line)
    text = "\n".join(crop_lines + full_lines)
    if receipt := _esports_receipt(text):
        text = "\n".join(receipt + [text])
        return text, f"Tesseract, {text.count('[?]')} unclear word(s)"
    marked_lines = []
    try:  # grey match title on a light slip is read with low confidence: keep a second, more tolerant copy of that line
        for l in rebuild(d, 35).splitlines():
            if _re.search(r"\s[-\u2013\u2014]\s", l) and _re.search(r"\d{1,3}\s*:\s*\d{1,3}", l) and "[?]" not in l:
                text += "\nHDR: " + l
    except Exception as e:
        _trace("error", stage="header text", error=str(e))
    try:
        scale = img.width / original.width
        marked_lines = mark_lines(path, d, scale)
        text += "".join("\n" + ml for ml in marked_lines)
    except Exception as e:
        _trace("error", stage="marks", error=str(e))
    try:
        slip = _selection_slip(original, pytesseract)
        if slip:
            text = slip + "\n" + text
    except Exception as e:
        _trace("error", stage="bet slip card", error=str(e))
    from tipparse import _sport
    cs2 = bool(_re.search(r"(?im)^[^\w\n]*[cс][sѕ$]2\b", text))
    sport = _sport(text)
    esports = cs2 or sport == "esports"
    counter_strike = cs2 or (esports and bool(_re.search(r"\bcounter[ -]strike\b", text, _re.I)))
    try:
        if esports:
            market = _orange_map_winner(original, pytesseract, langs)
        elif sport == "basketball" and not _re.search(r"(?m)^SLIP:", text):
            scale = img.width / original.width
            market = (_marked_handicap_grid(original, d, scale, pytesseract)
                      or _annotated_handicap_grid(original, d, scale, pytesseract))
        else:
            market = []
        if market:
            text = "\n".join(market + [text])
            return text, f"Tesseract, {text.count('[?]')} unclear word(s)"
    except Exception as e:
        _trace("error", stage="highlighted market table", error=str(e))
    try:
        marked_total = _green_marked_total(original, pytesseract) if not esports else []
    except Exception as e:
        _trace("error", stage="green-marked total", error=str(e))
        marked_total = []
    try:
        tile_langs = langs if _re.search(r"\b(?:исход|карта[мх]?|фора|раундам|тотал)\b", text, _re.I) else "eng"
        buttons = marked_total or button_lines(path, esports=esports, langs=langs if cs2 else tile_langs, cs2=cs2)
    except Exception as e:
        _trace("error", stage="buttons", error=str(e))
        buttons = []
    try:
        try:
            teams = _centered_fixture_title(original, pytesseract, langs) if marked_total else []
            if cs2 and any(
                "market=result " in marker for marker in buttons
            ):
                teams = _cs2_scoreboard_teams(original, pytesseract)
            if counter_strike and any("market=map_result " in marker for marker in buttons):
                teams = teams or _cs2_role_header(original, pytesseract) or _cs2_scoreboard_teams(original, pytesseract)
            teams = (teams or (_scoreboard_subtitle(original, pytesseract, counter_strike=counter_strike) if buttons else [])
                     or _header_teams_from_image(original, langs))
        except Exception as e:
            _trace("error", stage="scoreboard header", error=str(e))
            teams = []
        if not teams:
            if not esports and any(tag.startswith(("BUTTON:", "SET_WINNER_BUTTON:")) for tag in buttons):
                teams = _stacked_scoreboard_teams(original, pytesseract)
            teams = teams or header_teams(d, img.width / original.width, original.width, original.height)
        if not teams and marked_lines:
            try:
                teams = _marked_header_teams(original, pytesseract)
            except Exception as e:
                _trace("error", stage="marked-market teams", error=str(e))
        if esports and buttons:
            teams = _esports_header(original, pytesseract, buttons, teams, counter_strike=counter_strike)
        if esports and "eng" in langs.split("+") and langs != "eng":
            teams = _prefer_latin_esports_teams(teams, text, img, original, pytesseract)
        names = []
        if esports and not buttons and len(teams) == 1:
            names = [name.strip() for name in teams[0].partition(":")[2].split("|")]
        blue = [] if marked_total else blue_lines(
            path, esports=esports, esports_teams=names if len(names) == 2 and all(map(_valid_team_label, names)) else None
        )
        if any(line.startswith("ESPORTS_BUTTON:") for line in blue):
            if not teams and any("market=map_result " in line for line in blue):
                teams = _cs2_scoreboard_teams(original, pytesseract)
            elif len(names) == 2:
                teams = [f"SCORE_TEAMS: {' | '.join(names)}"]
        text += "".join("\n" + ln for ln in _normalize_header_teams(teams))
        text += "".join("\n" + ln for ln in blue)
    except Exception as e:
        _trace("error", stage="teams / blue buttons", error=str(e))
    text += "".join("\n" + ln for ln in buttons)
    try:
        market = []
        if not buttons and not _re.search(r"(?m)^SLIP:", text):
            if esports and not _re.search(r"(?m)^(?:BLUE|ESPORTS_BUTTON):", text):
                market = _named_esports_result_row(original, pytesseract, tile_langs)
                if not market:
                    market = _named_esports_result_row(original, pytesseract, tile_langs, blue=True)
                if not market and not marked_lines:
                    market = _compact_result_table(original, d, img.width / original.width, pytesseract, tile_langs)
            if (not market and _re.search(r"\bmatch\s+result\b", text, _re.I)
                    and _re.search(r"\bdouble\s+chance\b", text, _re.I)):
                market = _blue_double_chance_lines(original, pytesseract)
            if not market and not esports and not _re.search(r"(?m)^(?:BLUE|MARK|ESPORTS_BUTTON):", text):
                market = _fulltime_result_grid(original, d, img.width / original.width)
        if market:
            text = _re.sub(r"(?m)^SCORE_TEAMS:.*(?:\n|$)", "", text)
            text = "\n".join(market) + "\n" + text
    except Exception as e:
        _trace("error", stage="result market grid", error=str(e))
    try:
        g = ImageOps.grayscale(original)
        l, r = odds_pair(g)
        if l or r:
            text += f"\nODDS: {l if l else '?'} | {r if r else '?'}"
    except Exception as e:
        _trace("error", stage="odds", error=str(e))
    unclear = text.count("[?]")
    return text, f"Tesseract, {unclear} unclear word(s)"
