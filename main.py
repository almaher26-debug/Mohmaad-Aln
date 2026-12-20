"""
بوت اختراق كيو - سكانر زخم واختراقات لحظي يرسل بطاقات على تيليجرام.

الشروط (تتغير من متغيرات Railway بدون تعديل الكود):
  PRICE_MIN / PRICE_MAX     السعر من 1 إلى 5 دولار
  FLOAT_MIN / FLOAT_MAX     الفري فلوت من 500 ألف إلى 25 مليون
  MIN_CHANGE                أدنى ارتفاع اليوم % (افتراضي 20)
  MIN_RVOL                  أدنى حجم نسبي لليوم مقابل متوسط 20 يوم (افتراضي 5)
  MAX_STOCKS                أقصى عدد أسهم في اليوم (افتراضي 10)

ثلاث بطاقات لكل سهم (مثل قناة الزخم):
  1) دخول سيولة  : سهم زخم جديد + الخطة (الدخول، الوقف، الأهداف، الدعم، VWAP)
  2) اختراق قريب : السعر يقترب من قمة اليوم واختُبرت أكثر من مرة
  3) اختراق مؤكد : ثبات فوق قمة اليوم مع حجم، أو "دخول متأخر" إذا ابتعد السعر
"""

import os
import time
import datetime as dt
from dataclasses import dataclass, field
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

import requests

ET = ZoneInfo("America/New_York")
KSA = ZoneInfo("Asia/Riyadh")


def env_f(name, default):
    try:
        return float(os.getenv(name, default))
    except ValueError:
        return float(default)


# ======================= الإعدادات =======================
@dataclass
class Config:
    price_min: float = env_f("PRICE_MIN", 1.0)
    price_max: float = env_f("PRICE_MAX", 5.0)
    float_min: float = env_f("FLOAT_MIN", 500_000)
    float_max: float = env_f("FLOAT_MAX", 25_000_000)
    allow_unknown_float: bool = os.getenv("ALLOW_UNKNOWN_FLOAT", "1") == "1"
    min_change_pct: float = env_f("MIN_CHANGE", 20)
    min_rvol: float = env_f("MIN_RVOL", 5)
    max_stocks_per_day: int = int(env_f("MAX_STOCKS", 10))
    test_tol_pct: float = 0.5
    min_tests_for_near: int = 2
    near_pct: float = 2.0
    confirm_bars: int = 1
    max_bars_since_break: int = 3
    min_bar_vol_x: float = 1.5
    late_pct: float = 3.0
    stop_pct: float = 6.0
    t1_r: float = 1.4
    t2_r: float = 3.0
    max_symbols: int = 50


@dataclass
class Bar:
    o: float
    h: float
    l: float
    c: float
    v: float


@dataclass
class Mover:
    symbol: str
    price: float
    change_pct: float


@dataclass
class Card:
    kind: str                 # momentum / near / breakout
    symbol: str
    price: float
    change_pct: float
    level: float              # نقطة الاختراق = قمة اليوم
    stop: float
    t1: float
    t2: float
    vol_x: float              # حجم آخر 5 دقائق مقابل متوسط دقيقة اليوم
    rvol: Optional[float]
    float_shares: Optional[float]
    vwap: float
    support: float
    day_high: float
    tests: int
    inflow5: float
    score: int
    late: bool = False


# ======================= الحسابات =======================
def _avg(xs):
    return sum(xs) / len(xs) if xs else 0.0


def analyze(bars: List[Bar], cfg: Config) -> Optional[dict]:
    if len(bars) < 10:
        return None
    hi_before, hi = [], None
    for b in bars:
        hi_before.append(hi)
        hi = b.h if hi is None else max(hi, b.h)
    day_high = hi
    last = bars[-1]

    pv = sum((b.h + b.l + b.c) / 3 * b.v for b in bars)
    tv = sum(b.v for b in bars)
    vwap = pv / tv if tv else last.c
    avg_min_vol = tv / len(bars)
    vol_x = (_avg([b.v for b in bars[-5:]]) / avg_min_vol) if avg_min_vol else 0.0
    base = [b.v for b in bars[-21:-1]]
    bar_vol_x = last.v / _avg(base) if _avg(base) else 0.0
    inflow5 = sum(b.v * b.c for b in bars[-5:] if b.c > b.o)

    def count_tests(level, upto):
        tests, inside = 0, False
        for b in bars[:upto]:
            touch = b.h >= level * (1 - cfg.test_tol_pct / 100) and b.c < level
            if touch and not inside:
                tests += 1
            inside = touch
        return tests

    res = dict(price=last.c, vwap=vwap, day_high=day_high, vol_x=vol_x,
               bar_vol_x=bar_vol_x, inflow5=inflow5, day_volume=tv)

    # آخر اختراق لقمة اليوم
    brk = None
    for i in range(1, len(bars)):
        lvl = hi_before[i]
        if lvl is not None and bars[i].c > lvl and bars[i - 1].c <= lvl:
            brk = i
    n = len(bars)
    if brk is not None and n - 1 - brk <= cfg.max_bars_since_break and n - brk >= cfg.confirm_bars:
        level = hi_before[brk]
        if all(b.c > level for b in bars[brk:brk + cfg.confirm_bars]) and last.c > level:
            brk_vol_x = max(b.v for b in bars[brk:]) / _avg(base) if _avg(base) else 0.0
            res.update(state="breakout", level=level, tests=count_tests(level, brk), brk_vol_x=brk_vol_x,
                       support=min(b.l for b in bars[max(0, brk - 15):brk]))
            return res

    level = hi_before[-1]
    res.update(level=level, tests=count_tests(level, n),
               support=min(b.l for b in bars[-15:]))
    if level and last.c < level and last.c >= level * (1 - cfg.near_pct / 100):
        res["state"] = "near"
    else:
        res["state"] = "watch"
    return res


def momentum_score(change_pct, rvol, vol_x, above_vwap) -> int:
    s = (min(max(change_pct, 0), 100) / 100 * 40
         + (min(rvol, 20) / 20 * 30 if rvol else 10)
         + min(vol_x, 5) / 5 * 15
         + (15 if above_vwap else 0))
    return round(s)


def strength_txt(score):
    if score >= 85:
        return "🔥🔥 زخم قوي جدًا"
    if score >= 70:
        return "🔥 زخم قوي"
    if score >= 50:
        return "⚡ زخم متوسط"
    return "▫️ زخم ضعيف"


def p(x):
    return f"${x:.4f}" if x < 1 else f"${x:.2f}"


def float_txt(fl):
    if fl is None:
        return "غير متاح"
    return f"{fl/1e6:.2f} مليون" if fl >= 1e6 else f"{fl/1e3:.0f} ألف"


def rvol_txt(rv):
    if rv is None:
        return "غير متاح"
    return ">100×" if rv >= 100 else f"{rv:.1f}×"


def format_card(c: Card, card_no: int) -> str:
    now = dt.datetime.now(KSA)
    t = now.strftime("%I:%M").lstrip("0") + (" م" if now.hour >= 12 else " ص")
    plan = (f"📋 الخطة\n"
            f"🎯 الدخول بعد تأكيد الاختراق فوق {p(c.level)} · 🛑 الوقف {p(c.stop)}\n"
            f"🎯 الأهداف {p(c.t1)} · {p(c.t2)}\n"
            f"🔴 إذا نزل السعر تحت {p(c.stop)} اخرج فورًا ولا تنتظر\n"
            f"📌 بعد الدخول ضع أمر وقف عند {p(c.stop)} · وخفّف الكمية حسب مسافة الوقف\n\n"
            f"🛡 الدعم {p(c.support)} · قمة اليوم {p(c.day_high)} · VWAP {p(c.vwap)}")
    stats = (f"📊 الحجم {c.vol_x:.1f}× المعتاد · RVOL {rvol_txt(c.rvol)} · الفلوت {float_txt(c.float_shares)}")
    footer = f"\n🔁 البطاقة رقم {card_no} اليوم\n🕒 {t}"

    if c.kind == "momentum":
        return (f"🚀 {c.symbol} 🇺🇸 · 💥 دخول سيولة\n"
                f"💵 {p(c.price)} · +{c.change_pct:.0f}% اليوم · {strength_txt(c.score)} ({c.score})\n"
                f"{stats}\n\n{plan}\n{footer}")
    if c.kind == "near":
        return (f"🔔 تنبيه اختراق قريب · {c.symbol}\n"
                f"📍 السعر يقترب من نقطة الاختراق: {p(c.level)} · اختُبرت {c.tests} مرات اليوم\n"
                f"💵 السعر الآن: {p(c.price)} · +{c.change_pct:.0f}% اليوم\n"
                f"💰 سيولة داخلة: ${c.inflow5/1000:.0f}K آخر 5 د\n"
                f"⏱ لا تدخل على لمسة سريعة · تأكد من ثبات السعر فوق {p(c.level)} لمدة 30 ثانية إلى دقيقة مع حجم جيد\n"
                f"🛑 وقف الخسارة: {p(c.stop)}\n🎯 الأهداف: {p(c.t1)} · {p(c.t2)}{footer}")
    up = (c.price / c.level - 1) * 100
    head = f"✅ اختراق مؤكد · {c.symbol}"
    if c.late:
        head += "\n🟠 السعر ابتعد · دخول متأخر"
    return (f"{head}\n📶 قوة الاختراق: {strength_txt(c.score)} ({c.score})\n\n"
            f"💵 السعر الآن: {p(c.price)}\n"
            f"📍 نقطة الاختراق: {p(c.level)} (+{up:.1f}%)\n"
            f"🛑 الوقف: {p(c.stop)} ({(c.stop/c.price-1)*100:.1f}%)\n"
            f"🎯 الهدف 1: {p(c.t1)} (+{(c.t1/c.price-1)*100:.1f}% من السعر الحالي)\n"
            f"🎯 الهدف 2: {p(c.t2)} (+{(c.t2/c.price-1)*100:.1f}% من السعر الحالي)\n"
            f"{stats}{footer}")


# ======================= السكانر =======================
@dataclass
class Scanner:
    provider: object
    float_lookup: object
    cfg: Config = field(default_factory=Config)
    sent: Dict[tuple, bool] = field(default_factory=dict)
    today_stocks: set = field(default_factory=set)
    card_no: int = 0
    float_cache: Dict[str, Optional[float]] = field(default_factory=dict)
    avgvol_cache: Dict[str, Optional[float]] = field(default_factory=dict)

    def reset_day(self):
        self.sent.clear()
        self.today_stocks.clear()
        self.card_no = 0
        self.float_cache.clear()
        self.avgvol_cache.clear()

    def _float(self, s):
        if s not in self.float_cache:
            try:
                self.float_cache[s] = self.float_lookup(s)
            except Exception:
                self.float_cache[s] = None
        return self.float_cache[s]

    def _avgvol(self, s):
        if s not in self.avgvol_cache:
            try:
                self.avgvol_cache[s] = self.provider.get_avg_daily_volume(s)
            except Exception:
                self.avgvol_cache[s] = None
        return self.avgvol_cache[s]

    def scan(self) -> List[str]:
        cfg = self.cfg
        movers = [m for m in self.provider.get_movers()
                  if cfg.price_min <= m.price <= cfg.price_max and m.change_pct >= cfg.min_change_pct]
        movers.sort(key=lambda m: m.change_pct, reverse=True)

        cards: List[Card] = []
        for m in movers[:cfg.max_symbols]:
            fl = self._float(m.symbol)
            if fl is None and not cfg.allow_unknown_float:
                continue
            if fl is not None and not (cfg.float_min <= fl <= cfg.float_max):
                continue
            try:
                bars = self.provider.get_minute_bars(m.symbol)
            except Exception as e:
                print("bars error:", m.symbol, e, flush=True)
                continue
            a = analyze(bars, cfg)
            if not a:
                continue
            av = self._avgvol(m.symbol)
            rvol = a["day_volume"] / av if av else None
            if cfg.min_rvol > 0 and rvol is not None and rvol < cfg.min_rvol:
                continue
            score = momentum_score(m.change_pct, rvol, a["vol_x"], a["price"] > a["vwap"])
            level = a["level"]
            stop = level * (1 - cfg.stop_pct / 100)
            risk = level - stop
            base = dict(symbol=m.symbol, price=a["price"], change_pct=m.change_pct, level=level, stop=stop,
                        t1=level + risk * cfg.t1_r, t2=level + risk * cfg.t2_r, vol_x=a["vol_x"], rvol=rvol,
                        float_shares=fl, vwap=a["vwap"], support=a["support"], day_high=a["day_high"],
                        tests=a["tests"], inflow5=a["inflow5"], score=score)

            if (m.symbol, "momentum") not in self.sent and a["price"] > a["vwap"]:
                cards.append(Card(kind="momentum", **base))
            if a["state"] == "near" and a["tests"] >= cfg.min_tests_for_near and a["bar_vol_x"] >= cfg.min_bar_vol_x:
                cards.append(Card(kind="near", **base))
            if a["state"] == "breakout" and a.get("brk_vol_x", 0) >= cfg.min_bar_vol_x:
                cards.append(Card(kind="breakout", late=a["price"] > level * (1 + cfg.late_pct / 100), **base))

        order = {"momentum": 0, "near": 1, "breakout": 2}
        cards.sort(key=lambda c: (-c.score, order[c.kind]))
        out = []
        for c in cards:
            key = (c.symbol, "momentum") if c.kind == "momentum" else (c.symbol, c.kind, round(c.level, 4))
            if key in self.sent:
                continue
            if c.symbol not in self.today_stocks:
                if len(self.today_stocks) >= cfg.max_stocks_per_day:
                    continue
                self.today_stocks.add(c.symbol)
            self.sent[key] = True
            self.card_no += 1
            out.append(format_card(c, self.card_no))
        return out


# ======================= مصدر البيانات: Alpaca =======================
class AlpacaProvider:
    DATA = "https://data.alpaca.markets"

    def __init__(self, key, secret, feed="sip"):
        self.s = requests.Session()
        self.s.headers.update({"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret})
        self.feed = feed

    def get_movers(self) -> List[Mover]:
        r = self.s.get(f"{self.DATA}/v1beta1/screener/stocks/movers", params={"top": 50}, timeout=10)
        r.raise_for_status()
        return [Mover(t["symbol"], float(t.get("price") or 0), float(t.get("percent_change") or 0))
                for t in r.json().get("gainers", [])]

    def get_minute_bars(self, symbol) -> List[Bar]:
        start = dt.datetime.now(ET).replace(hour=4, minute=0, second=0, microsecond=0)
        r = self.s.get(f"{self.DATA}/v2/stocks/{symbol}/bars",
                       params={"timeframe": "1Min", "start": start.isoformat(), "limit": 10000,
                               "feed": self.feed, "adjustment": "raw"}, timeout=10)
        r.raise_for_status()
        return [Bar(b["o"], b["h"], b["l"], b["c"], b["v"]) for b in (r.json().get("bars") or [])]

    def get_avg_daily_volume(self, symbol) -> Optional[float]:
        today = dt.datetime.now(ET).date()
        start = (today - dt.timedelta(days=40)).isoformat()
        r = self.s.get(f"{self.DATA}/v2/stocks/{symbol}/bars",
                       params={"timeframe": "1Day", "start": start, "limit": 60,
                               "feed": self.feed, "adjustment": "raw"}, timeout=10)
        r.raise_for_status()
        vols = [b["v"] for b in (r.json().get("bars") or []) if b["t"][:10] < today.isoformat()]
        vols = vols[-20:]
        return sum(vols) / len(vols) if vols else None


# ======================= تيليجرام =======================
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
ALPACA_KEY = os.getenv("ALPACA_API_KEY", "").strip()
ALPACA_SECRET = os.getenv("ALPACA_SECRET_KEY", "").strip()
ALPACA_FEED = os.getenv("ALPACA_FEED", "sip").strip()
FMP_KEY = os.getenv("FMP_API_KEY", "").strip()
INTERVAL = int(env_f("SCAN_INTERVAL", 30))

API = f"https://api.telegram.org/bot{TOKEN}"
chats = {CHAT_ID} if CHAT_ID else set()
_offset = None


def tg_send(chat, text):
    try:
        r = requests.post(API + "/sendMessage", json={"chat_id": chat, "text": text}, timeout=10)
        if r.ok:
            print("telegram sent to", chat, flush=True)
        else:
            print("telegram error:", chat, r.status_code, r.text[:300], flush=True)
    except Exception as e:
        print("telegram send error:", e, flush=True)


def broadcast(text):
    for c in list(chats):
        tg_send(c, text)


def market_open_now():
    now = dt.datetime.now(ET)
    return now.weekday() < 5 and dt.time(4, 0) <= now.time() < dt.time(20, 0)


def sample_card():
    c = Card(kind="momentum", symbol="TEST", price=3.12, change_pct=46, level=3.16, stop=2.97,
             t1=3.43, t2=3.73, vol_x=6.1, rvol=120, float_shares=4_200_000, vwap=2.66,
             support=2.73, day_high=3.16, tests=3, inflow5=206000, score=81)
    return "🧪 بطاقة تجريبية (مو سهم حقيقي)\n\n" + format_card(c, 1)


def poll_commands(scanner):
    global _offset
    try:
        r = requests.get(API + "/getUpdates", params={"timeout": 0, "offset": _offset}, timeout=10).json()
    except Exception as e:
        print("telegram poll error:", e, flush=True)
        return
    for u in r.get("result", []):
        _offset = u["update_id"] + 1
        msg = u.get("message") or u.get("channel_post") or {}
        text = (msg.get("text") or "").strip()
        chat = (msg.get("chat") or {}).get("id")
        if not chat:
            continue
        if text.startswith("/start"):
            chats.add(str(chat))
            tg_send(chat, f"✅ تم تشغيل بوت اختراق كيو\nرقم المحادثة: {chat}")
        elif text.startswith("/test"):
            tg_send(chat, sample_card())
        elif text.startswith("/status"):
            c = scanner.cfg
            tg_send(chat, f"📡 البوت شغال · السوق {'مفتوح ✅' if market_open_now() else 'مغلق ⏸'}\n"
                          f"بطاقات اليوم: {scanner.card_no} · أسهم اليوم: {len(scanner.today_stocks)} من {c.max_stocks_per_day}\n"
                          f"السعر: ${c.price_min:g} إلى ${c.price_max:g} · الفلوت: {c.float_min/1e6:g} إلى {c.float_max/1e6:g} مليون\n"
                          f"أدنى ارتفاع: {c.min_change_pct:g}% · أدنى RVOL: {c.min_rvol:g}×")


def float_lookup(sym):
    if not FMP_KEY:
        return None
    try:
        d = requests.get("https://financialmodelingprep.com/api/v4/shares_float",
                         params={"symbol": sym, "apikey": FMP_KEY}, timeout=10).json()
        if isinstance(d, list) and d and d[0].get("floatShares"):
            return float(d[0]["floatShares"])
    except Exception as e:
        print("fmp float error:", sym, e, flush=True)
    return None


def main():
    missing = [n for n, v in (("TELEGRAM_BOT_TOKEN", TOKEN), ("ALPACA_API_KEY", ALPACA_KEY),
                              ("ALPACA_SECRET_KEY", ALPACA_SECRET)) if not v]
    if missing:
        print("ناقص متغيرات في Railway:", ", ".join(missing), flush=True)
        while True:
            time.sleep(60)

    scanner = Scanner(provider=AlpacaProvider(ALPACA_KEY, ALPACA_SECRET, ALPACA_FEED), float_lookup=float_lookup)
    print("Breakout Q bot started", flush=True)
    if not FMP_KEY:
        print("تنبيه: ما فيه FMP_API_KEY، فالفلوت بيطلع غير متاح وما راح يتفلتر", flush=True)
    broadcast("✅ بوت اختراق كيو اشتغل\n"
              f"السعر ${scanner.cfg.price_min:g}-${scanner.cfg.price_max:g} · الفلوت "
              f"{scanner.cfg.float_min/1e6:g}-{scanner.cfg.float_max/1e6:g} مليون · {scanner.cfg.max_stocks_per_day} أسهم باليوم\n"
              "الأوامر: /test بطاقة تجريبية · /status حالة البوت")

    current_day, last_scan = None, 0.0
    while True:
        poll_commands(scanner)
        today = dt.datetime.now(ET).date()
        if today != current_day:
            scanner.reset_day()
            current_day = today
        if market_open_now() and chats and time.time() - last_scan >= INTERVAL:
            last_scan = time.time()
            try:
                for msg in scanner.scan():
                    broadcast(msg)
            except Exception as e:
                print("scan error:", e, flush=True)
        time.sleep(2)


if __name__ == "__main__":
    main()
