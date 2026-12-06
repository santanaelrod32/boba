"""Stage 4: per-channel statistics.
Win rate = wins / (wins + losses) x 100%. Void, Push, Unknown and pending are excluded and shown apart.
A half win counts 0.5 win (the other half was refunded); a half loss counts 0.5 loss."""
from collections import OrderedDict

RU = {"win": "\u0412\u044b\u0438\u0433\u0440\u044b\u0448", "loss": "\u041f\u0440\u043e\u0438\u0433\u0440\u044b\u0448",
      "half_win": "\u041f\u043e\u043b\u043e\u0432\u0438\u043d\u0430 \u0432\u044b\u0438\u0433\u0440\u044b\u0448\u0430",
      "half_loss": "\u041f\u043e\u043b\u043e\u0432\u0438\u043d\u0430 \u043f\u0440\u043e\u0438\u0433\u0440\u044b\u0448\u0430",
      "void": "Void (\u0432\u043e\u0437\u0432\u0440\u0430\u0442)", "push": "Push (\u0432\u043e\u0437\u0432\u0440\u0430\u0442)",
      "pending": "\u041e\u0436\u0438\u0434\u0430\u0435\u0442", "unknown": "Unknown (\u043d\u0435 \u043f\u043e\u0434\u0442\u0432\u0435\u0440\u0436\u0434\u0435\u043d\u043e)"}

def channel_stats(rows, channels=()):
    out = OrderedDict((c, None) for c in channels)
    for r in rows:
        s = out.get(r["channel_name"]) or {k: 0 for k in ("total", "win", "loss", "half_win", "half_loss", "void", "push", "pending", "unknown")}
        s["total"] += 1
        s[r["outcome"]] = s.get(r["outcome"], 0) + 1
        out[r["channel_name"]] = s
    for c, s in out.items():
        if s is None:
            s = out[c] = {k: 0 for k in ("total", "win", "loss", "half_win", "half_loss", "void", "push", "pending", "unknown")}
        w = s["win"] + 0.5 * s["half_win"]
        l = s["loss"] + 0.5 * s["half_loss"]
        s["wins"], s["losses"] = w, l
        s["win_rate"] = round(w / (w + l) * 100, 1) if w + l else None
    return out

def _n(x):
    return str(int(x)) if float(x).is_integer() else f"{x:.1f}"

def format_channel(name, s, show_name=True):
    import html
    wr = s["win_rate"]
    rate = f"<b>{wr:.1f}%</b>" if wr is not None else "<b>\u2014</b> (\u043d\u0435\u0442 \u0440\u0430\u0441\u0441\u0447\u0438\u0442\u0430\u043d\u043d\u044b\u0445)"
    bar = ""
    if wr is not None:
        n = max(0, min(10, round(wr / 10)))
        bar = "\n" + "\U0001f7e9" * n + "\u2b1c" * (10 - n)
    title = "\U0001f4c8 <b>\u0421\u0442\u0430\u0442\u0438\u0441\u0442\u0438\u043a\u0430 \u043a\u0430\u043d\u0430\u043b\u0430</b>" + (f" \u00b7 {html.escape(name)}" if show_name else "")
    halves = f"\n\u00bd-\u0438\u0441\u0445\u043e\u0434\u044b: +{s['half_win']} / \u2212{s['half_loss']}" if s["half_win"] or s["half_loss"] else ""
    body = (f"\U0001f4cb \u0412\u0441\u0435\u0433\u043e \u043f\u0440\u043e\u0433\u043d\u043e\u0437\u043e\u0432: <b>{s['total']}</b>\n"
            f"\u2705 \u0412\u044b\u0438\u0433\u0440\u0430\u043d\u043e: <b>{_n(s['wins'])}</b>\n"
            f"\u274c \u041f\u0440\u043e\u0438\u0433\u0440\u0430\u043d\u043e: <b>{_n(s['losses'])}</b>\n"
            f"\u23f3 \u0412 \u043e\u0436\u0438\u0434\u0430\u043d\u0438\u0438: <b>{s['pending']}</b>\n"
            f"\u21a9\ufe0f \u0412\u043e\u0437\u0432\u0440\u0430\u0442: <b>{s['void'] + s['push']}</b>\n"
            f"\u2753 \u041d\u0435 \u043e\u043f\u0440\u0435\u0434\u0435\u043b\u0435\u043d\u043e: <b>{s['unknown']}</b>\n"
            f"\U0001f3af \u041f\u0440\u043e\u0445\u043e\u0434\u0438\u043c\u043e\u0441\u0442\u044c: {rate}{bar}{halves}")
    return f"{title}\n<blockquote>{body}</blockquote>"

def format_all(stats):
    return "\n\n".join(format_channel(n, s) for n, s in stats.items())
