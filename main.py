"""
breakout_scanner.py - سكانر اختراقات قمة اليوم (نفس منطق قناة الصاروخ)

الفكرة:
1) ناخذ الأسهم المتحركة اليوم (Movers) من مصدر البيانات.
2) نفلترها بالفري فلوت (افتراضيًا من 500 ألف إلى 25 مليون).
3) لكل سهم نجيب شموع الدقيقة لليوم، ونحسب:
   - المقاومة = قمة اليوم قبل آخر شمعة
   - عدد مرات اختبارها
   - تنبيه مبكر "اختراق قريب" أو "اختراق مؤكد" مع الوقف والأهداف
4) نرجع رسائل جاهزة ترسلها من البوت حقك (تيليجرام أو غيره).

طريقة الربط مع البوت:
    scanner = BreakoutScanner(provider=MyProvider(), float_lookup=my_float_func)
    # كل 30-60 ثانية:
    for msg in scanner.scan():
        bot.send(msg)

لازم تعطيه مصدر بيانات (provider) فيه دالتين: get_movers و get_minute_bars،
ودالة ترجع الفري فلوت للسهم. تحت فيه مثال جاهز لـ Polygon.
"""

from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional


# ======================= الإعدادات =======================
@dataclass
class Config:
    float_min: float = 500_000          # أدنى فري فلوت
    float_max: float = 25_000_000       # أعلى فري فلوت
    min_price: float = 0.2
    max_price: float = 20.0
    min_change_pct: float = 10.0        # أدنى ارتفاع اليوم عشان يدخل الفحص (خففه أو ارفعه)
    min_rvol: float = 0.0               # 0 = بدون شرط حجم نسبي لليوم
    test_tol_pct: float = 0.5           # مسافة اعتبار الشمعة "اختبار" للمقاومة
    min_tests_for_near: int = 2         # كم مرة لازم تنختبر المقاومة قبل التنبيه المبكر
    near_pct: float = 2.0               # التنبيه المبكر لما يقرب السعر هالنسبة من المقاومة
    confirm_bars: int = 1               # كم شمعة دقيقة لازم تقفل فوق المقاومة للتأكيد
    max_bars_since_break: int = 3       # يتجاهل الاختراقات الأقدم من كذا شمعة
    min_bar_vol_x: float = 1.5          # حجم الدقيقة مقابل متوسط آخر 20 دقيقة
    late_pct: float = 3.0               # فوق كذا من الاختراق = دخول متأخر
    stop_pct: float = 6.0               # الوقف تحت الاختراق
    t1_r: float = 1.4                   # الهدف الأول (x المخاطرة)
    t2_r: float = 3.0                   # الهدف الثاني (x المخاطرة)
    max_symbols: int = 60               # أقصى عدد أسهم يفحصها كل دورة
    allow_unknown_float: bool = True    # لو ما توفر الفلوت يرسله ويكتب "غير متاح"
    max_stocks_per_day: int = 10        # أقصى عدد أسهم مختلفة يرسل عنها في اليوم
                                        # (السهم اللي دخل القائمة تكمل تنبيهاته: قريب ثم مؤكد)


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
    day_volume: float
    avg_volume: Optional[float] = None   # متوسط الحجم اليومي (لحساب RVOL) إن توفر


@dataclass
class Signal:
    kind: str            # "near" أو "breakout"
    symbol: str
    level: float
    price: float
    tests: int
    bar_vol_x: float
    inflow5: float
    change_pct: float
    rvol: Optional[float]
    float_shares: Optional[float]
    late: bool = False
    stop: float = 0.0
    t1: float = 0.0
    t2: float = 0.0
    strength: str = ""
    score: int = 0


# ======================= المنطق =======================
def _avg(xs: List[float]) -> float:
    return sum(xs) / len(xs) if xs else 0.0


def analyze_bars(bars: List[Bar], cfg: Config) -> Optional[dict]:
    """يحلل شموع الدقيقة لليوم ويرجع حالة السهم مقابل قمة اليوم."""
    if len(bars) < 5:
        return None

    # القمة المتراكمة قبل كل شمعة
    running_high_before = []
    hi = None
    for b in bars:
        running_high_before.append(hi)
        hi = b.h if hi is None else max(hi, b.h)

    last = bars[-1]
    vols = [b.v for b in bars]
    base = vols[-21:-1] if len(vols) > 1 else vols
    bar_vol_x = last.v / _avg(base) if _avg(base) > 0 else 0.0
    inflow5 = sum(b.v * b.c for b in bars[-5:] if b.c > b.o)

    # آخر اختراق: شمعة قفلت فوق القمة السابقة والشمعة اللي قبلها كانت تحتها
    brk_idx = None
    for i in range(1, len(bars)):
        lvl = running_high_before[i]
        if lvl is not None and bars[i].c > lvl and bars[i - 1].c <= lvl:
            brk_idx = i

    # عدد اختبارات المستوى (قبل الاختراق أو للقمة الحالية)
    def count_tests(level: float, upto: int) -> int:
        tests, in_test = 0, False
        for b in bars[:upto]:
            touching = b.h >= level * (1 - cfg.test_tol_pct / 100) and b.c < level
            if touching and not in_test:
                tests += 1
            in_test = touching
        return tests

    result = {"bar_vol_x": bar_vol_x, "inflow5": inflow5, "price": last.c}

    n = len(bars)
    if brk_idx is not None and (n - 1 - brk_idx) <= cfg.max_bars_since_break:
        level = running_high_before[brk_idx]
        held = all(b.c > level for b in bars[brk_idx:brk_idx + cfg.confirm_bars])
        enough = (n - brk_idx) >= cfg.confirm_bars
        if held and enough and last.c > level:
            brk_vol_x = max(b.v for b in bars[brk_idx:]) / _avg(base) if _avg(base) > 0 else 0.0
            result.update(kind="breakout", level=level,
                          tests=count_tests(level, brk_idx), brk_vol_x=brk_vol_x)
            return result

    # ما فيه اختراق: هل السعر يقرب من قمة اليوم؟
    level = running_high_before[-1]
    if level and last.c < level and last.c >= level * (1 - cfg.near_pct / 100):
        result.update(kind="near", level=level, tests=count_tests(level, n))
        return result
    return None


def build_signal(m: Mover, a: dict, fl: Optional[float], cfg: Config) -> Optional[Signal]:
    rvol = (m.day_volume / m.avg_volume) if m.avg_volume else None
    if a["kind"] == "near":
        if a["tests"] < cfg.min_tests_for_near or a["bar_vol_x"] < cfg.min_bar_vol_x:
            return None
    else:
        if a.get("brk_vol_x", 0) < cfg.min_bar_vol_x:
            return None

    s = Signal(kind=a["kind"], symbol=m.symbol, level=a["level"], price=a["price"],
               tests=a["tests"], bar_vol_x=a["bar_vol_x"], inflow5=a["inflow5"],
               change_pct=m.change_pct, rvol=rvol, float_shares=fl)

    score = (min(max(m.change_pct, 0), 100) / 100 * 40
             + (min(rvol, 20) / 20 * 30 if rvol else 15)
             + min(a["bar_vol_x"], 5) / 5 * 30)
    s.score = round(score)
    s.strength = "قوي" if s.score >= 70 else "متوسط" if s.score >= 50 else "ضعيف"

    if s.kind == "breakout":
        s.stop = s.level * (1 - cfg.stop_pct / 100)
        risk = s.level - s.stop
        s.t1 = s.level + risk * cfg.t1_r
        s.t2 = s.level + risk * cfg.t2_r
        s.late = s.price > s.level * (1 + cfg.late_pct / 100)
    return s


def _p(x: float) -> str:
    return f"{x:.4f}" if x < 1 else f"{x:.2f}"


def _float_txt(fl: Optional[float]) -> str:
    if fl is None:
        return "غير متاح"
    return f"{fl/1e6:.2f} مليون" if fl >= 1e6 else f"{fl/1e3:.0f} ألف"


def format_message(s: Signal) -> str:
    rv = f"{s.rvol:.1f}x" if s.rvol else "غير متاح"
    if s.kind == "near":
        return (f"🔔 تنبيه اختراق قريب · {s.symbol}\n"
                f"📍 نقطة الاختراق: ${_p(s.level)} · اختُبرت {s.tests} مرات اليوم\n"
                f"💵 السعر الآن: ${_p(s.price)} · +{s.change_pct:.1f}% اليوم\n"
                f"📊 حجم الدقيقة: {s.bar_vol_x:.1f}x من المعتاد · RVOL {rv}\n"
                f"💰 سيولة داخلة آخر 5 د: ${s.inflow5/1000:.0f}K\n"
                f"🧮 الفري فلوت: {_float_txt(s.float_shares)}\n"
                f"⏱ لا تدخل قبل ثبات السعر فوق ${_p(s.level)} مع حجم جيد")
    head = "✅ اختراق مؤكد" + (" · 🟠 السعر ابتعد · دخول متأخر" if s.late else "")
    return (f"{head} · {s.symbol}\n"
            f"📶 قوة الاختراق: {s.strength} ({s.score})\n"
            f"💵 السعر الآن: ${_p(s.price)} · +{s.change_pct:.1f}% اليوم\n"
            f"📍 نقطة الاختراق: ${_p(s.level)} · اختُبرت {s.tests} مرات\n"
            f"🛑 الوقف: ${_p(s.stop)}\n"
            f"🎯 الأهداف: ${_p(s.t1)} · ${_p(s.t2)}\n"
            f"📊 RVOL {rv} · الفري فلوت: {_float_txt(s.float_shares)}")


# ======================= السكانر =======================
@dataclass
class BreakoutScanner:
    provider: object                                   # فيه get_movers() و get_minute_bars(symbol)
    float_lookup: Callable[[str], Optional[float]]     # يرجع الفري فلوت أو None
    cfg: Config = field(default_factory=Config)
    _sent: Dict[tuple, bool] = field(default_factory=dict)
    _float_cache: Dict[str, Optional[float]] = field(default_factory=dict)
    _today_stocks: set = field(default_factory=set)

    def _float(self, sym: str) -> Optional[float]:
        if sym not in self._float_cache:
            try:
                self._float_cache[sym] = self.float_lookup(sym)
            except Exception:
                self._float_cache[sym] = None
        return self._float_cache[sym]

    def reset_day(self):
        """ناديها مرة كل يوم قبل البري ماركت."""
        self._sent.clear()
        self._today_stocks.clear()

    def scan(self) -> List[str]:
        cfg = self.cfg
        movers = [m for m in self.provider.get_movers()
                  if cfg.min_price <= m.price <= cfg.max_price
                  and m.change_pct >= cfg.min_change_pct
                  and (cfg.min_rvol <= 0 or (m.avg_volume and m.day_volume / m.avg_volume >= cfg.min_rvol))]
        movers.sort(key=lambda m: m.change_pct, reverse=True)

        found: List[Signal] = []
        for m in movers[:cfg.max_symbols]:
            fl = self._float(m.symbol)
            if fl is None:
                if not cfg.allow_unknown_float:
                    continue
            elif not (cfg.float_min <= fl <= cfg.float_max):
                continue
            try:
                bars = self.provider.get_minute_bars(m.symbol)
            except Exception:
                continue
            a = analyze_bars(bars, cfg)
            if not a:
                continue
            s = build_signal(m, a, fl, cfg)
            if not s:
                continue
            found.append(s)

        # الأقوى أولًا، وبحد أقصى 10 أسهم مختلفة في اليوم
        found.sort(key=lambda s: s.score, reverse=True)
        out = []
        for s in found:
            key = (s.symbol, s.kind, round(s.level, 4))
            if key in self._sent:
                continue
            if s.symbol not in self._today_stocks:
                if len(self._today_stocks) >= cfg.max_stocks_per_day:
                    continue
                self._today_stocks.add(s.symbol)
            self._sent[key] = True
            out.append(format_message(s))
        return out


# ======================= مثال مصدر بيانات: Polygon =======================
class PolygonProvider:
    """
    مثال لمصدر بيانات Polygon (يحتاج اشتراك بيانات لحظية).
    إذا البوت حقك يستخدم مصدر ثاني، اكتب كلاس بنفس الدالتين.
    """
    BASE = "https://api.polygon.io"

    def __init__(self, api_key: str):
        import requests
        self.s = requests.Session()
        self.key = api_key

    def get_movers(self) -> List[Mover]:
        r = self.s.get(f"{self.BASE}/v2/snapshot/locale/us/markets/stocks/gainers",
                       params={"apiKey": self.key}, timeout=10)
        r.raise_for_status()
        out = []
        for t in r.json().get("tickers", []):
            day = t.get("day") or {}
            last = (t.get("lastTrade") or {}).get("p") or day.get("c") or 0
            out.append(Mover(symbol=t["ticker"], price=float(last),
                             change_pct=float(t.get("todaysChangePerc") or 0),
                             day_volume=float(day.get("v") or 0)))
        return out

    def get_minute_bars(self, symbol: str) -> List[Bar]:
        import datetime as dt
        from zoneinfo import ZoneInfo
        today = dt.datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
        r = self.s.get(f"{self.BASE}/v2/aggs/ticker/{symbol}/range/1/minute/{today}/{today}",
                       params={"apiKey": self.key, "adjusted": "true", "sort": "asc", "limit": 5000},
                       timeout=10)
        r.raise_for_status()
        return [Bar(b["o"], b["h"], b["l"], b["c"], b["v"]) for b in r.json().get("results", [])]




# ======================= مصدر البيانات: Alpaca =======================
class AlpacaProvider:
    """أسعار لحظية من Alpaca. feed=iex للحساب المجاني، sip للاشتراك المدفوع."""
    DATA = "https://data.alpaca.markets"

    def __init__(self, key: str, secret: str, feed: str = "iex"):
        import requests
        self.s = requests.Session()
        self.s.headers.update({"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret})
        self.feed = feed

    def get_movers(self) -> List[Mover]:
        r = self.s.get(f"{self.DATA}/v1beta1/screener/stocks/movers", params={"top": 50}, timeout=10)
        r.raise_for_status()
        out = []
        for t in r.json().get("gainers", []):
            out.append(Mover(symbol=t["symbol"], price=float(t.get("price") or 0),
                             change_pct=float(t.get("percent_change") or 0), day_volume=0.0))
        return out

    def get_minute_bars(self, symbol: str) -> List[Bar]:
        import datetime as dt
        from zoneinfo import ZoneInfo
        et = ZoneInfo("America/New_York")
        start = dt.datetime.now(et).replace(hour=4, minute=0, second=0, microsecond=0)
        r = self.s.get(f"{self.DATA}/v2/stocks/{symbol}/bars",
                       params={"timeframe": "1Min", "start": start.isoformat(), "limit": 10000,
                               "feed": self.feed, "adjustment": "raw"}, timeout=10)
        r.raise_for_status()
        return [Bar(b["o"], b["h"], b["l"], b["c"], b["v"]) for b in (r.json().get("bars") or [])]


# ======================= بوت تيليجرام =======================
import os
import time
import datetime as dt
from zoneinfo import ZoneInfo

import requests

ET = ZoneInfo("America/New_York")

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
ALPACA_KEY = os.getenv("ALPACA_API_KEY", "").strip()
ALPACA_SECRET = os.getenv("ALPACA_SECRET_KEY", "").strip()
ALPACA_FEED = os.getenv("ALPACA_FEED", "iex").strip()
FMP_KEY = os.getenv("FMP_API_KEY", "").strip()
INTERVAL = int(os.getenv("SCAN_INTERVAL", "30"))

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


def market_open_now() -> bool:
    now = dt.datetime.now(ET)
    if now.weekday() >= 5:
        return False
    return dt.time(4, 0) <= now.time() < dt.time(20, 0)   # بري ماركت + السوق + بعد الإغلاق


def poll_commands(scanner):
    """يستقبل أوامر /start و /status من تيليجرام."""
    global _offset
    try:
        r = requests.get(API + "/getUpdates", params={"timeout": 0, "offset": _offset}, timeout=10).json()
    except Exception as e:
        print("telegram poll error:", e, flush=True)
        return
    for u in r.get("result", []):
        _offset = u["update_id"] + 1
        msg = u.get("message") or {}
        text = (msg.get("text") or "").strip()
        chat = (msg.get("chat") or {}).get("id")
        if not chat:
            continue
        if text.startswith("/start"):
            chats.add(str(chat))
            tg_send(chat, "✅ تم تشغيل سكانر الاختراقات\n"
                          f"رقم محادثتك: {chat}\n"
                          "حطه في Railway في متغير اسمه TELEGRAM_CHAT_ID عشان يبقى محفوظ بعد أي إعادة تشغيل.")
        elif text.startswith("/test"):
            tg_send(chat, sample_alert())
        elif text.startswith("/status"):
            state = "مفتوح ✅" if market_open_now() else "مغلق ⏸"
            tg_send(chat, f"📡 السكانر شغال\nالسوق الآن: {state}\n"
                          f"أسهم اليوم: {len(scanner._today_stocks)} من {scanner.cfg.max_stocks_per_day}\n"
                          f"الفري فلوت: {scanner.cfg.float_min/1e6:g} إلى {scanner.cfg.float_max/1e6:g} مليون")


def sample_alert() -> str:
    """تنبيه تجريبي بنفس شكل التنبيه الحقيقي."""
    s = Signal(kind="breakout", symbol="TEST", level=1.00, price=1.02, tests=3, bar_vol_x=3.8,
               inflow5=63000, change_pct=35.0, rvol=20.0, float_shares=3_000_000,
               stop=0.94, t1=1.084, t2=1.18, strength="متوسط", score=56)
    return "🧪 تنبيه تجريبي (مو سهم حقيقي)\n\n" + format_message(s)


def float_lookup(sym):
    """الفري فلوت من FMP (إذا حطيت FMP_API_KEY). Alpaca ما يعطي الفلوت."""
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
    missing = [n for n, v in (("TELEGRAM_BOT_TOKEN", TOKEN), ("ALPACA_API_KEY", ALPACA_KEY), ("ALPACA_SECRET_KEY", ALPACA_SECRET)) if not v]
    if missing:
        print("ناقص متغيرات في Railway:", ", ".join(missing), flush=True)
        while True:
            time.sleep(60)

    scanner = BreakoutScanner(provider=AlpacaProvider(ALPACA_KEY, ALPACA_SECRET, ALPACA_FEED), float_lookup=float_lookup)
    current_day = None
    last_scan = 0.0
    print("Breakout scanner bot started", flush=True)
    broadcast("✅ بوت الاختراقات اشتغل\nيفحص السوق كل " + str(INTERVAL) + " ثانية من البري ماركت لين بعد الإغلاق.\n"
              "الأوامر: /test تنبيه تجريبي · /status حالة البوت")
    broadcast(sample_alert())
    if not FMP_KEY:
        print("تنبيه: ما فيه FMP_API_KEY، فالفلوت بيطلع غير متاح وما راح يتفلتر", flush=True)

    while True:
        poll_commands(scanner)

        today = dt.datetime.now(ET).date()
        if today != current_day:
            scanner.reset_day()
            scanner._float_cache.clear()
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
