"""Pretend-money stock trader: real prices, no broker, no real orders. Standard library only.

Two AIs (ai.py) each run their own account: "careful" has safety rules it cannot break, "wild" has none.
They choose every buy and sell. This program keeps the account, checks the AI's answer against
the rules, fills its orders at the live price, and serves the dashboard. Compared with just owning SPY.
"""
import concurrent.futures, datetime, http.server, ipaddress, json, os, re, signal, sys, threading, time, urllib.request
from zoneinfo import ZoneInfo

START = 1000.0
MARKET = "SPY"                    # what we compare against: an S&P 500 fund
WATCH = ("SGOV BIL USFR SPY QQQ SCHD VYM VIG VTI IWM XLE XLV XLF GLD TLT AAPL MSFT NVDA GOOGL AMZN META TSLA AVGO JPM V UNH JNJ PG KO COST WMT XOM CAT").split()
WILD_WATCH = "TQQQ SQQQ SOXL TSLL UVXY IBIT ETHA COIN MSTR".split()      # only the wild AI is shown these
MAX_EACH, MAX_STOCKS = 30, 10     # the rules: most % in one stock, most stocks at once
SAFE = {"SGOV", "BIL", "SHV", "TBIL", "USFR", "TFLO"}      # funds of very short US Treasury bills
MAX_RISKY = 40                    # most % in everything else, so at least 60% stays safe
STOP = 0.08                       # sell a stock that falls this far from its high since we bought it
KEEP = 0.95                       # sell all stocks if the account falls to this share of its best value
SMALLEST = 0.02                   # ignore changes smaller than 2% of the account
FEE, SLIP = 0.0, 0.0              # e.g. 0.0005 would be 0.05% on every buy and sell
PORT = int(os.environ.get("PORT", "8080"))
NY = ZoneInfo("America/New_York")
FEED = "https://query1.finance.yahoo.com/v8/finance/chart/%s?range=1y&interval=1d&events=div,split"
CANDLES = "https://query1.finance.yahoo.com/v8/finance/chart/%s?range=2d&interval=15m"
HERE = os.path.dirname(os.path.abspath(__file__))


def day(ts):
    return datetime.datetime.fromtimestamp(ts, NY).date().isoformat()


def parse(raw):
    """Pull out what we need from the feed's reply; raises if it doesn't look right."""
    r = json.loads(raw)["chart"]["result"][0]
    m, ev = r["meta"], r.get("events", {})
    reg = m["currentTradingPeriod"]["regular"]
    price = float(m["regularMarketPrice"])
    if not price > 0 or m.get("currency") != "USD":
        raise ValueError("bad price")
    closes = [(day(t), c) for t, c in zip(r["timestamp"], r["indicators"]["quote"][0]["close"]) if c]
    k = r["indicators"]["quote"][0]
    daily = [[day(t)[5:]] + [round(v, 2) for v in row] for t, *row in zip(r["timestamp"], k["open"], k["high"], k["low"], k["close"]) if None not in row]
    return {"daily": daily[-12:], "price": price, "at": m["regularMarketTime"], "open": reg["start"], "close": reg["end"], "closes": closes,
            "dividends": sorted((int(d["date"]), float(d["amount"])) for d in ev.get("dividends", {}).values()),
            "name": m.get("shortName") or m.get("symbol", ""), "type": m.get("instrumentType"),
            "splits": sorted((int(d["date"]), d["numerator"] / d["denominator"]) for d in ev.get("splits", {}).values())}


def fetch(sym):
    req = urllib.request.Request(FEED % sym, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return parse(r.read(2_000_000))


EXTRA_LOOKS = 6                   # early wake-ups each AI may use per day, on top of its three regular decisions


def raw_candles(sym):
    """15-minute candles as [start time, open, high, low, close, volume]."""
    req = urllib.request.Request(CANDLES % sym, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        d = json.loads(r.read(2_000_000))["chart"]["result"][0]
    k = d["indicators"]["quote"][0]
    return [[t, *row] for t, *row in zip(d["timestamp"], k["open"], k["high"], k["low"], k["close"], k["volume"]) if None not in row]


def candles(sym):
    return [[datetime.datetime.fromtimestamp(t, NY).strftime("%d %H:%M")] + [round(v, 2) for v in row[:4]] + [row[4]]
            for t, *row in raw_candles(sym)[-30:]]


def signals(rows, now):
    """Plain descriptions of anything unusual in the latest candles."""
    if not rows:
        return []
    price, done = rows[-1][4], [r for r in rows if r[0] % 900 == 0 and r[0] + 900 <= now]
    if len(done) < 12:
        return []
    last, before, out = done[-1], done[-27:-1], []
    usual = sum(abs(r[4] / r[1] - 1) for r in before) / len(before)
    move = price / last[1] - 1
    if abs(move) > max(.006, 3 * usual):
        out.append(f"{'jumped' if move > 0 else 'dropped'} {abs(move):.1%} quickly")
    if price > max(r[2] for r in done[-27:]) * 1.001:
        out.append("broke above its recent high")
    elif price < min(r[3] for r in done[-27:]) * .999:
        out.append("broke below its recent low")
    start = datetime.datetime.fromtimestamp(last[0], NY)
    if (start.hour, start.minute) >= (10, 0) and last[5] > 2.5 * sum(r[5] for r in before) / len(before) > 0:
        out.append("is trading much more than usual")
    return out


def yearly(q, now):
    """Dollars a share pays in a year, judged from the last year's payments and how often they come."""
    paid = [(at, a) for at, a in q["dividends"] if now - 372 * 86400 < at <= now]
    if len(paid) < 2:
        return sum(a for _, a in paid)
    gaps = sorted(b[0] - a[0] for a, b in zip(paid, paid[1:]))
    gap = gaps[len(gaps) // 2] / 86400
    if gap < 25:                       # irregular: just add up the last year
        return sum(a for at, a in paid if at > now - 365 * 86400)
    times = min((12, 4, 2, 1), key=lambda n: abs(365 / n - gap))
    return sum(a for _, a in paid) / len(paid) * times


def summary(sym, q, today):
    """The numbers the AI sees for one stock."""
    c = [p for d, p in q["closes"] if d < today]
    now = q["price"]
    def since(n):
        return round((now / c[-n] - 1) * 100, 1) if len(c) >= n else None
    moves = [b / a - 1 for a, b in zip(c[-21:], c[-20:])]
    return {"symbol": sym, "name": q["name"], "price": round(now, 2), "change_%": {"1d": since(1), "5d": since(5), "20d": since(20), "60d": since(60)},
            "daily_swing_%": round((sum(m * m for m in moves) / len(moves)) ** .5 * 100, 2) if moves else None,
            "below_6mo_high_%": round((1 - now / max(c[-126:] + [now])) * 100, 1),
            "dividend_%_per_year": round(yearly(q, time.time()) / now * 100, 2), "safe": sym in SAFE,
            "daily_candles_[day,open,high,low,close]": q.get("daily", [])}


def check(answer, most=MAX_RISKY, blocked=(), rules=True):
    """Turn the AI's answer into {symbol: (percent, reason)}; raises ValueError if it breaks the rules."""
    if not isinstance(answer, dict) or not isinstance(answer.get("portfolio"), list) or not isinstance(answer.get("summary"), str):
        raise ValueError("wrong shape")
    want, later = {}, answer.get("waiting") or []
    if not isinstance(later, list) or not isinstance(answer.get("lessons") or [], list) or not isinstance(answer.get("wake_me_on") or [], list):
        raise ValueError("wrong shape")
    for row in answer["portfolio"] + later:
        sym, pct = str(row["symbol"]).upper().strip().replace(".", "-"), float(row["percent"])
        if not re.fullmatch(r"[A-Z]{1,5}(-[A-Z])?", sym) or sym in want:
            raise ValueError(f"bad or repeated symbol {sym[:12]!r}")
        if sym in blocked and pct:
            raise ValueError(f"{sym} was just sold by a safety rule and can't be bought back for a week")
        if not 0 <= pct <= (100 if sym in SAFE or not rules else MAX_EACH):
            raise ValueError(f"{sym} at {pct}% is over the {MAX_EACH}% limit")
        if pct:
            want[sym] = (pct, str(row.get("reason", ""))[:200])
    if len(want) > (MAX_STOCKS if rules else 30) or sum(p for p, _ in want.values()) > 100.01:
        raise ValueError("too many stocks or more than 100% in total")
    risky = sum(p for k, (p, _) in want.items() if k not in SAFE)
    if rules and risky > most + .01:
        raise ValueError(f"{risky:g}% is outside the safe Treasury funds and cash; the most allowed right now is {most}%")
    return want


def level(row, key):
    v = row.get(key)
    if v is None:
        return None
    v = float(v)
    if not 0 < v < 1e7:
        raise ValueError(f"bad {key} price")
    return v


class Account:
    def __init__(self, path=None, now=time.time, rules=True):
        self.rules, self.odd, self.deciding, self.seen, self.woken_by = rules, {}, False, {}, ""
        self.path, self.now, self.lock = path, now, threading.RLock()
        self.quotes, self.errors, self.last_ok, self.market = {}, {}, 0, None
        self.ai_error = ""
        self.brief = None                      # the question waiting for the AI
        self.s = {"version": 1, "started": now(), "cash": START, "positions": {}, "trades": [], "dividends": 0.0, "costs": 0.0,
                  "hold": None, "slots": {}, "decisions": [], "yearly": {}, "peak": START, "safe_only": False, "blocked": {}, "names": {}, "waiting": [], "lessons": [], "plan": {}, "extras": {}, "events": [], "prices": {}, "history": []}
        if path and os.path.exists(path):
            with open(path) as f:              # a damaged file stops the service rather than silently starting over
                self.s.update(json.load(f))

    def save(self):
        if self.path:
            with open(self.path + ".tmp", "w") as f:
                json.dump(self.s, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(self.path + ".tmp", self.path)

    def log(self, kind, sym, shares, price, amount, why, profit=None):
        self.s["trades"].append({"t": self.now(), "kind": kind, "sym": sym, "shares": shares, "price": price,
                                 "amount": amount, "why": why, "profit": profit})
        del self.s["trades"][:-500]
        print(f"{kind} {sym} {shares:.4f} @ {price:.2f} = {amount:.2f} ({why})", flush=True)

    def value(self):
        s = self.s
        return s["cash"] + sum(p["shares"] * s["prices"].get(k, p["cost"]) for k, p in s["positions"].items())

    def hold_value(self):
        h = self.s["hold"]
        return h["cash"] + sum(n * self.s["prices"][k] for k, n in h["shares"].items()) if h else START

    def happenings(self, sym, q):
        """Splits and dividends since we started, each applied exactly once."""
        s, h = self.s, self.s["hold"]
        pos = s["positions"].get(sym)
        for kind in ("split",):
            for at, amount in q["splits"]:
                key = f"{sym} {kind} {day(at)}"
                if at < s["started"] or at > self.now() or key in s["events"]:
                    continue
                s["events"].append(key)
                mine = pos if pos and pos["opened"] < at else None
                theirs = h and sym in h["shares"] and h["at"] < at
                if kind == "split":
                    if mine:
                        mine["shares"] *= amount
                        mine["cost"] /= amount
                        for k in ("stop", "target"):
                            if mine.get(k):
                                mine[k] /= amount
                        mine["high"] = mine.get("high", 0) / amount
                    if theirs:
                        h["shares"][sym] *= amount
                    if sym in s["prices"]:
                        s["prices"][sym] /= amount

    def pay_dividends(self, today):
        """Each holding's yearly dividends, paid as a small amount every day it is held."""
        s, h, n, total = self.s, self.s["hold"], datetime.date.fromisoformat(today).toordinal(), 0
        for sym, p in s["positions"].items():
            due = n - p.setdefault("paid_day", datetime.date.fromisoformat(day(p["opened"])).toordinal())
            if due > 0 and sym in s["yearly"]:
                cash = p["shares"] * s["yearly"][sym] / 365 * due
                p["paid_day"] = n
                p["dividends"] = p.get("dividends", 0) + cash
                total += cash
        if total:
            s["cash"] += total
            s["dividends"] += total
            self.log("DIVIDEND", "all", 0, 0, total, "Daily share of the yearly dividends")
        if h and MARKET in s["yearly"]:
            due = n - h.setdefault("paid_day", datetime.date.fromisoformat(day(h["at"])).toordinal())
            if due > 0:
                h["cash"] += h["shares"][MARKET] * s["yearly"][MARKET] / 365 * due
                h["paid_day"] = n

    def floor(self):
        return self.s["peak"] * KEEP

    def protect(self, ready):
        """The safety rules, checked every minute. The AI can't switch these off."""
        if not self.rules:
            return
        s, sold = self.s, False
        for sym, p in list(s["positions"].items()):
            p["high"] = max(p.get("high", 0), s["prices"].get(sym, 0))
            if sym in ready and sym not in SAFE and s["prices"][sym] <= p["high"] * (1 - STOP):
                self.sell(sym, s["prices"][sym], 1, f"Safety rule: fell {STOP:.0%} from its high")
                s["blocked"][sym], sold = self.now(), True
        worth = self.value()
        s["peak"] = max(s["peak"], worth)
        if worth <= self.floor():
            s["safe_only"] = True
        elif s["safe_only"] and worth >= self.floor() * 1.02:
            s["safe_only"] = False
        if s["safe_only"]:
            for sym in [k for k in s["positions"] if k in ready and k not in SAFE]:
                self.sell(sym, s["prices"][sym], 1, "Safety rule: account reached its floor")
                sold = True
        s["blocked"] = {k: t for k, t in s["blocked"].items() if self.now() - t < 7 * 86400}
        if sold:
            self.save()

    def act_on_prices(self, ready):
        """The AI's own price triggers, checked every minute between its decisions. Fills at the live price."""
        s, today, did = self.s, day(self.now()), False
        for sym, p in list(s["positions"].items()):
            if sym not in ready:
                continue
            price, stop, target = s["prices"][sym], p.get("stop"), p.get("target")
            if stop and price <= stop or target and price >= target:
                self.sell(sym, price, 1, f"Hit the AI's stop-loss (${stop:,.2f})" if stop and price <= stop else f"Hit the AI's profit target (${target:,.2f})")
                did = True
        keep = []
        for w in s["waiting"]:
            sym = w["symbol"]
            if w["day"] != today:
                did = True                 # only good for the day it was made
                continue
            price = s["prices"].get(sym)
            if sym not in ready or not (w["below"] and price <= w["below"] or w["above"] and price >= w["above"]):
                keep.append(w)
                continue
            did, worth, budget = True, self.value(), 0
            if sym not in s["positions"] and sym not in s["blocked"]:
                budget = w["percent"] / 100 * worth
                if self.rules and sym not in SAFE:         # the 60% safe rule still holds
                    risky = sum(p["shares"] * s["prices"][k] for k, p in s["positions"].items() if k not in SAFE)
                    budget = min(budget, self.most_stocks() / 100 * worth - risky)
            if budget > 1:
                self.buy(sym, price, budget, w["reason"])
                if sym in s["positions"]:
                    s["positions"][sym].update(stop=w["stop"], target=w["target"])
        s["waiting"] = keep
        if did:
            self.save()

    def most_stocks(self):
        return 0 if self.s["safe_only"] else MAX_RISKY

    def buy(self, sym, price, budget, why):
        s, fill = self.s, price * (1 + SLIP)
        budget = min(budget, s["cash"])
        if budget < 1:
            return
        shares = budget / (fill * (1 + FEE))
        s["cash"] -= budget
        s["costs"] += shares * fill * FEE + shares * (fill - price)
        p = s["positions"].setdefault(sym, {"shares": 0, "cost": 0, "opened": self.now(), "high": price, "paid_day": datetime.date.fromisoformat(day(self.now())).toordinal()})
        p["cost"] = (p["shares"] * p["cost"] + budget) / (p["shares"] + shares)
        p["shares"] += shares
        s["prices"][sym] = price
        self.log("BUY", sym, shares, fill, budget, why)

    def sell(self, sym, price, part, why):
        """Sell a part (0 to 1) of what we own."""
        s, p, fill = self.s, self.s["positions"][sym], price * (1 - SLIP)
        shares, paid = p["shares"] * part, p.get("dividends", 0) * part
        got = shares * fill * (1 - FEE)
        s["cash"] += got
        s["costs"] += shares * fill * FEE + shares * (price - fill)
        p["shares"] -= shares
        p["dividends"] = p.get("dividends", 0) - paid
        if part >= 1:
            del s["positions"][sym]
        self.log("SELL", sym, shares, fill, got, why, got - shares * p["cost"] + paid)

    def slot(self):
        """Which decision is due now: 30 minutes after the open, halfway through, and an hour before the close."""
        q, now = self.market, self.now()
        if not q or not self.usable(q) or not self.s["hold"]:
            return None
        name = "pm" if now >= q["close"] - 3600 else "mid" if now >= (q["open"] + q["close"]) / 2 else "am" if now >= q["open"] + 1800 else None
        key = name and f"{day(now)} {name}"
        if key and key not in self.s["slots"]:
            self.woken_by = "Regular look"
            return key
        if self.brief and self.brief["slot"][-3] == ":":          # an early wake-up already waiting for its answer
            return self.brief["slot"]
        return self.early_look(now, q) if key else None

    def early_look(self, now, q):
        """An extra decision the AI asked for: at a set time, or when a stock it's watching does something."""
        plan, used = self.s["plan"], self.s["extras"]
        n = used.get("n", 0) if used.get("day") == day(now) else 0
        last = max(used.get("at", 0), self.s["decisions"][-1]["t"] if self.s["decisions"] else 0)
        if plan.get("day") != day(now) or n >= EXTRA_LOOKS or now > q["close"] - 900 or now - last < 900:
            return None
        news = [f"{k} {what}" for k, (at, what) in self.seen.items() if k in plan["watch"] and at > last]
        if news:
            self.woken_by = "; ".join(news)[:160]
        elif plan["at"] and now >= plan["at"]:
            self.woken_by = "It asked to look again now"
        else:
            return None
        return f"{day(now)} {datetime.datetime.fromtimestamp(now, NY):%H:%M}"

    def notice(self, sym, found):
        """Remember a candle signal, at most once an hour for the same thing."""
        for what in found[:1]:
            old = self.seen.get(sym)
            if not old or old[1].split()[0] != what.split()[0] or self.now() - old[0] > 3600:
                self.seen[sym] = (self.now(), what)

    def make_brief(self, slot, quotes, short=None):
        """Everything the AI is told."""
        with self.lock:
            s, today, worth = self.s, day(self.now()), self.value()
            used = s["extras"].get("n", 0) if s["extras"].get("day") == today else 0
            if slot[-3] == ":":
                used += 1
                s["extras"] = {"day": today, "n": used, "at": self.now()}
                self.save()
            self.brief = {"slot": slot, "made": self.now(), "why_now": self.woken_by, "early_looks_left_today": EXTRA_LOOKS - used, "date": today, "account_value": round(worth, 2), "cash": round(s["cash"], 2),
                          "started_with": START,
                          "safety": not self.rules or {"most_%_in_stocks_now": self.most_stocks(), "safe_funds": sorted(SAFE), "floor": round(self.floor(), 2),
                                     "cannot_buy_this_week": sorted(s["blocked"])}, "same_money_in_SPY": round(self.hold_value(), 2),
                          "holdings": [{"symbol": k, "percent": round(p["shares"] * s["prices"][k] / worth * 100, 1), "paid": round(p["cost"], 2),
                                        "price": s["prices"][k], "since": day(p["opened"]),
                                        "stop": p.get("stop"), "target": p.get("target"), "profit_%": round((s["prices"][k] / p["cost"] - 1) * 100, 1)} for k, p in s["positions"].items()],
                          "your_recent_notes": [{"when": d["slot"], "note": d["summary"]} for d in s["decisions"][-6:]],
                          "your_lessons_so_far": s["lessons"],
                          "your_finished_trades": [{"when": day(t["t"]), "symbol": t["sym"], "profit_$": round(t["profit"], 2), "why_sold": t["why"]}
                                                   for t in [t for t in s["trades"] if t["kind"] == "SELL"][-20:]],
                          "stocks": [summary(k, q, today) for k, q in quotes.items() if not self.rules or k not in WILD_WATCH],
                          "15_minute_candles_[day time,open,high,low,close,volume]": {k: c for k, c in (short or {}).items() if not self.rules or k not in WILD_WATCH}}

    def decide(self, slot, answer, model, look=None):
        """Check the AI's answer, then trade towards it. Raises ValueError without trading if anything is wrong."""
        want = check(answer, self.most_stocks(), self.s["blocked"], self.rules)
        look, fresh = look or fetch, {}
        later = {str(w["symbol"]).upper().strip().replace(".", "-"): w for w in answer.get("waiting") or []}
        rows = {str(w["symbol"]).upper().strip().replace(".", "-"): w for w in answer["portfolio"]}
        for sym in sorted(set(want) | set(later) | set(self.s["positions"])):
            try:
                fresh[sym] = look(sym)
            except Exception as e:
                raise ValueError(f"no price for {sym} ({type(e).__name__})")
            q = fresh[sym]
            if not self.usable(q):
                raise ValueError(f"no fresh price for {sym}")
            row = later.get(sym) or rows.get(sym) or {}
            stop, target, below, above = (level(row, k) for k in ("stop", "target", "buy_below", "buy_above"))
            start = below or above or q["price"]
            if sym in later and bool(below) == bool(above):
                raise ValueError(f"a waiting order for {sym} needs either buy_below or buy_above")
            if below and below >= q["price"] or above and above <= q["price"]:
                raise ValueError(f"{sym} is already past that waiting price (it is {q['price']:.2f} now)")
            if stop and stop >= start or target and target <= start:
                raise ValueError(f"{sym}: the stop must be below {start:.2f} and the target above it")
            if (sym in want or sym in later) and sym not in self.s["positions"] and (q["type"] not in ("EQUITY", "ETF") or self.rules and q["price"] < 5):
                raise ValueError(f"{sym} isn't allowed (needs to be a US stock or fund, over $5 for the careful account)")
        with self.lock:
            s = self.s
            if not self.brief or self.brief["slot"] != slot or slot in s["slots"]:
                raise ValueError("that decision isn't open any more")
            self.deciding = True           # this answer replaces the old price triggers
            try:
                self.step(fresh)
            finally:
                self.deciding = False
            if any(k in self.errors for k in fresh):
                raise ValueError("a price looked wrong")
            if any(k in s["blocked"] for k in want) or (s["safe_only"] and any(k not in SAFE for k in want)):
                raise ValueError("a safety rule just sold something, so please choose again")
            worth, made = self.value(), 0
            for k, q in fresh.items():
                s["names"][k] = q["name"]
            want = {k: v for k, v in want.items() if k not in later}
            gap = {k: want.get(k, (0, ""))[0] / 100 * worth - (s["positions"][k]["shares"] * fresh[k]["price"] if k in s["positions"] else 0) for k in fresh}
            for k, g in gap.items():
                if k not in s["positions"] and g <= 0:
                    continue
                if k not in want:
                    made += 1
                    self.sell(k, fresh[k]["price"], 1, str(answer.get("sold", {}).get(k) or "AI no longer wants it")[:200])
                elif g < -SMALLEST * worth:
                    made += 1
                    self.sell(k, fresh[k]["price"], -g / (s["positions"][k]["shares"] * fresh[k]["price"]), want[k][1])
            for k, g in sorted(gap.items(), key=lambda x: -x[1]):
                if g > SMALLEST * worth:
                    made += 1
                    self.buy(k, fresh[k]["price"], g, want[k][1])
            for k, p in s["positions"].items():
                p["stop"], p["target"] = level(rows.get(k, {}), "stop"), level(rows.get(k, {}), "target")
            s["waiting"] = [{"symbol": k, "percent": float(w["percent"]), "below": level(w, "buy_below"), "above": level(w, "buy_above"),
                             "stop": level(w, "stop"), "target": level(w, "target"), "reason": str(w.get("reason", ""))[:200], "day": day(self.now())}
                            for k, w in later.items() if float(w["percent"]) > 0]
            again, watch = answer.get("look_again_minutes"), answer.get("wake_me_on") or []
            s["plan"] = {"day": day(self.now()), "at": self.now() + max(15, min(400, float(again))) * 60 if again else None,
                         "watch": [w for w in (str(x).upper().strip().replace(".", "-") for x in watch[:8]) if re.fullmatch(r"[A-Z]{1,5}(-[A-Z])?", w)]}
            if answer.get("lessons"):
                s["lessons"] = [str(x)[:220] for x in answer["lessons"][:8]]
            s["slots"] = {k: v for k, v in s["slots"].items() if k[:10] == slot[:10]} | {slot: "done"}
            s["decisions"].append({"t": self.now(), "slot": slot, "model": str(model)[:60], "summary": answer["summary"][:700], "trades": made, "why_now": self.woken_by})
            del s["decisions"][:-200]
            self.brief, self.ai_error = None, ""
            self.save()
            return made

    def usable(self, q):
        """Only trade on a fresh price while the market is properly open."""
        now = self.now()
        return q["open"] + 300 <= now < q["close"] - 60 and -120 < now - q["at"] < 900

    def step(self, quotes):
        """Take in a round of prices and act on them."""
        with self.lock:
            s, now = self.s, self.now()
            good = {}
            for sym, q in quotes.items():
                self.happenings(sym, q)
                old = s["prices"].get(sym)
                self.odd[sym] = self.odd.get(sym, 0) + 1 if old and not .6 < q["price"] / old < 1.67 else 0
                if 0 < self.odd[sym] < 5:              # a glitch goes away; a real jump is still there 5 looks later
                    self.errors[sym] = f"ignored odd price {q['price']}"
                    print(sym, self.errors[sym], flush=True)
                    continue
                s["prices"][sym] = q["price"]
                good[sym] = self.quotes[sym] = q
                s["yearly"][sym] = yearly(q, now)
                self.errors.pop(sym, None)
            if good:
                self.last_ok = now
            self.pay_dividends(day(now))
            fresh = {k for k, q in good.items() if self.usable(q)}
            self.protect(fresh)
            if not self.deciding:
                self.act_on_prices(fresh)
            spy = good.get(MARKET)
            if spy:
                self.market = spy
                if not s["hold"] and self.usable(spy):             # the comparison: all of it in the S&P 500, same costs
                    s["hold"] = {"at": now, "cash": 0.0, "shares": {MARKET: START / (spy["price"] * (1 + SLIP) * (1 + FEE))}}
                    self.save()
            self.record(good)

    def record(self, good):
        """Account value every 5 minutes while open; older than 10 days is thinned to one point a day."""
        s, now = self.s, self.now()
        if not s["hold"] or not any(self.usable(q) or q["open"] <= now < q["close"] + 120 for q in good.values()):
            return
        h = s["history"]
        if h and now - h[-1][0] < 295:
            return
        h.append([round(now), round(self.value(), 2), round(self.hold_value(), 2)])
        if len(h) > 1000:
            recent = [p for p in h if p[0] > now - 10 * 86400]
            daily = {day(p[0]): p for p in h if p[0] <= now - 10 * 86400}
            s["history"] = [h[0]] + [p for p in daily.values() if p is not h[0]] + [p for p in recent if p is not h[0]]
        self.save()

    def report(self):
        with self.lock:
            s, now, today = self.s, self.now(), day(self.now())
            q0 = self.market
            is_open = bool(q0 and q0["open"] <= now < q0["close"])
            value, hold = self.value(), self.hold_value()
            before = [p for p in s["history"] if day(p[0]) < today]
            base = before[-1][1] if before else START
            rows = []
            for sym, p in s["positions"].items():
                price = s["prices"].get(sym, p["cost"])
                rows.append({"sym": sym, "name": s["names"].get(sym, ""), "price": price, "shares": p["shares"], "cost": p["cost"],
                             "value": p["shares"] * price, "opened": p["opened"], "dividends": p.get("dividends", 0), "stop": p.get("stop"), "target": p.get("target"),
                             "profit": p["shares"] * (price - p["cost"]) + p.get("dividends", 0)})
            rows.sort(key=lambda r: -r["value"])
            return {"now": now, "started": s["started"], "start": START, "value": value, "cash": s["cash"], "profit": value - START,
                    "today": value - base, "hold": hold if s["hold"] else None, "dividends": s["dividends"], "costs": s["costs"], "floor": self.floor() if self.rules else None,
                    "safe_only": s["safe_only"], "safe": s["cash"] + sum(p["shares"] * s["prices"].get(k, p["cost"]) for k, p in s["positions"].items() if k in SAFE),
                    "open": is_open, "opens": q0 and q0["open"], "closes": q0 and q0["close"], "priced": self.last_ok or None,
                    "ok": bool(self.last_ok and now - self.last_ok < (600 if is_open else 7200)), "errors": dict(self.errors),
                    "stocks": rows, "trades": s["trades"][-40:][::-1], "decisions": s["decisions"][-10:][::-1],
                    "waiting": s["waiting"], "lessons": s["lessons"], "thinking": bool(self.brief), "invested": value - s["cash"], "plan": s["plan"] if s["plan"].get("day") == today else {}, "ai_error": self.ai_error,
                    "history": s["history"] + ([[round(now), round(value, 2), round(hold, 2)]] if s["hold"] and is_open else [])}


def merged(accts):
    """One chart line per account plus the S&P 500, on shared times."""
    times, last = {}, {k: START for k in accts}
    for k, a in accts.items():
        for t, value, hold in a.s["history"]:
            times.setdefault(t // 300, {"t": t})[k] = value
            if k == "wild":
                times[t // 300]["spy"] = hold
    last["spy"], out = START, []
    for _, row in sorted(times.items()):
        last.update({k: v for k, v in row.items() if k != "t"})
        out.append([row["t"], last["careful"], last["wild"], last["spy"]])
    return out


def everything(accts):
    for a in accts.values():
        a.lock.acquire()
    try:
        each = {k: a.report() for k, a in accts.items()}
        for r in each.values():
            r.pop("history")
        first = each["wild"]                       # it started first, so its S&P 500 comparison is the shared one
        out = {k: first[k] for k in ("now", "started", "start", "open", "opens", "closes", "priced", "ok", "hold")}
        out["accounts"], out["history"] = each, merged(accts)
        if out["open"] and out["hold"] is not None:
            out["history"].append([round(out["now"]), each["careful"]["value"], each["wild"]["value"], out["hold"]])
        return out
    finally:
        for a in accts.values():
            a.lock.release()


def together(job, syms, errors=None):
    """Run a download for several stocks, four at a time. Failures are left out."""
    out = {}
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        for sym, f in [(k, pool.submit(job, k)) for k in syms]:
            try:
                out[sym] = f.result()
            except Exception as e:
                if errors is not None:
                    errors[sym] = f"no price: {type(e).__name__}"
    return out


def gather(acct, syms):
    return together(fetch, syms, acct.errors)


def run(accts):
    """Prices every minute while the market is open, every half hour otherwise."""
    fails, looked = 0, 0
    while True:
        both, acct = list(accts.values()), accts["wild"]
        syms = list(dict.fromkeys([MARKET] + [k for a in both for k in list(a.s["positions"]) + [w["symbol"] for w in a.s["waiting"]]]))
        quotes = gather(acct, syms)
        if quotes:
            for a in both:
                a.step(quotes)
        if len(quotes) < len(syms):
            fails += 1
            if fails in (1, 10) or fails % 100 == 0:
                print("price problem:", acct.errors, flush=True)
            time.sleep(min(1800, 60 * 2 ** min(fails, 5)))
            continue
        fails, now, q = 0, time.time(), quotes[MARKET]
        if q["open"] + 1800 <= now < q["close"] - 900 and now - looked >= 300:       # watch the candles they asked about
            looked = now
            watch = sorted({k for a in both if a.s["plan"].get("day") == day(now) for k in a.s["plan"]["watch"]})
            for k, rows in together(raw_candles, watch).items():
                for a in both:
                    a.notice(k, signals(rows, now))
        due = []
        for a in both:
            slot = a.slot()
            if a.brief and slot != a.brief["slot"]:
                a.brief = None                         # too late for that one
            if a.brief and slot[-3] == ":":
                if now - a.brief["made"] > 600:
                    a.brief = None                     # no answer to an early wake-up: let it go
                continue
            if slot and (not a.brief or now - a.brief["made"] > 900):
                due.append((a, slot))
        if due:                                        # both AIs get the same numbers
            numbers = gather(acct, list(dict.fromkeys(WATCH + WILD_WATCH + syms)))
            movers = sorted(numbers, key=lambda k: -abs(numbers[k]["price"] / numbers[k]["closes"][-2][1] - 1) if len(numbers[k]["closes"]) > 1 else 0)
            watched = [k for a in both for k in a.s["plan"].get("watch", [])]
            short = together(candles, list(dict.fromkeys(["SPY", "QQQ"] + [k for k in syms + watched if k not in SAFE] + movers))[:20])
            for a, slot in due:
                a.make_brief(slot, numbers, short)
        if q["open"] <= now < q["close"] + 60:
            time.sleep(55)
        else:
            time.sleep(max(20, min(1800, q["open"] + 5 - now if q["open"] > now else 1800)))


class Web(http.server.BaseHTTPRequestHandler):
    timeout = 15

    def do_GET(self):
        ip = ipaddress.ip_address(self.client_address[0])
        if not (ip.is_private or ip.is_loopback):          # home network only
            return self.send_error(403)
        if self.path == "/api/brief" and ip.is_loopback:       # only ai.py, on this Pi
            body, kind = json.dumps({k: a.brief for k, a in self.server.accts.items()}).encode(), "application/json"
        elif self.path == "/api/status":
            body, kind = json.dumps(everything(self.server.accts)).encode(), "application/json"
        elif self.path == "/":
            with open(os.path.join(HERE, "page.html"), "rb") as f:
                body, kind = f.read(), "text/html; charset=utf-8"
        else:
            return self.send_error(404)
        self.send_response(200)
        for k, v in (("Content-Type", kind), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"),
                     ("X-Content-Type-Options", "nosniff"), ("X-Frame-Options", "DENY")):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        acct, code, out = None, 200, {}
        if self.client_address[0] != "127.0.0.1" or self.path != "/api/decision" or self.headers.get("X-Paper-Trader") != "ai":
            return self.send_error(403)
        try:
            d = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 100_000)))
            acct = self.server.accts[d["who"]]
            if "failed" in d:
                acct.ai_error = str(d["failed"])[:200]
            else:
                out = {"trades": acct.decide(d["slot"], d["answer"], d.get("model", "AI"))}
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            code, out = 400, {"error": str(e)[:300]}
            if acct:
                acct.ai_error = "Its answer broke the rules: " + str(e)[:160]
            print("AI answer refused:", str(e)[:200], flush=True)
        body = json.dumps(out).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):         # keep the logs small
        pass


def stop(*_):
    raise SystemExit(0)


def main():
    signal.signal(signal.SIGTERM, stop)
    folder = os.environ["STATE_DIRECTORY"]
    accts = {"careful": Account(folder + "/careful.json"), "wild": Account(folder + "/account.json", rules=False)}
    web = http.server.ThreadingHTTPServer(("0.0.0.0", PORT), Web)
    web.accts, web.daemon_threads = accts, True
    threading.Thread(target=web.serve_forever, daemon=True).start()
    print(f"dashboard on port {PORT}, careful ${accts['careful'].value():.2f}, wild ${accts['wild'].value():.2f}", flush=True)
    try:
        run(accts)
    finally:
        for a in accts.values():
            with a.lock:
                a.save()


if __name__ == "__main__":
    main()
