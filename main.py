"""
بوت اختراق كيو - سكانر اختراق المقاومة اليومية، يرسل بطاقات على تيليجرام.

الفكرة:
  1) قبل الجلسة يرسم مقاومة كل سهم من الشارت اليومي (قمة اختُبرت يومين أو أكثر وما قدر السهم يقفل فوقها).
  2) من افتتاح البري إلى نهاية الأفتر (4 ص - 8 م نيويورك) يراقب الأسعار.
  3) يرسل البطاقة لما يثبت السعر فوق المقاومة 5 دقائق متواصلة مع حجم، وقبل ما يبتعد عنها.

الشروط (تتغير من متغيرات Railway بدون تعديل الكود):
  PRICE_MIN / PRICE_MAX   السعر (0.5 إلى 10 دولار)
  FLOAT_MIN / FLOAT_MAX   الفلوت (500 ألف إلى 30 مليون)
  MAX_STOCKS              أقصى عدد أسهم في اليوم (0 = بدون حد)
  MIN_RVOL                أدنى حجم نسبي مقارنة بالمعتاد لنفس الوقت من اليوم (3)
  MIN_SCORE               أدنى درجة قوة لإرسال البطاقة (55)
  MAX_EXT                 أقصى ابتعاد عن المقاومة % (15) - بعده ما يرسل لأن الدخول متأخر
  MIN_DOLLAR_5M           أدنى سيولة بالدولار في آخر 5 دقائق (50 ألف)
  MIN_BUY_PCT             أدنى نسبة من هالسيولة في شموع صاعدة % (60)
  HOLD_MIN                دقائق الثبات فوق المقاومة قبل التنبيه (5)
  NEAR_DAYS               مقاومة قريبة = قمة آخر كم يوم، للأسهم المرتدة بعد هبوط قوي (2، و0 = إيقاف)
  NEAR_DROP               أدنى هبوط من قمة 20 يوم عشان ينحسب ارتداد % (40)
  STOP_PCT                الوقف تحت المقاومة % (7) - للقسمين
  T1_PCT / T2_PCT / T3_PCT  الأهداف الثلاثة % من سعر التنبيه (15 / 30 / 50)

القسم الثاني 📌 ثبات فوق قمة أمس: السهم يثبت فوق قمة اليوم السابق 20 دقيقة متواصلة
  HOLD2                   1 = شغال، 0 = مطفي
  HOLD2_MIN               دقائق الثبات (20)
  HOLD2_FLOAT_MIN / HOLD2_FLOAT_MAX   الفلوت (مليون إلى 30 مليون)
  الباقي مشترك مع القسم الأول: السعر، MIN_RVOL، MIN_DOLLAR_5M، MAX_EXT، الوقف، والأهداف

  FMP_API_KEY             اختياري: فلوت دقيق. بدونه يستخدم عدد الأسهم القائمة من SEC
"""

import os
import time
import datetime as dt
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple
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
FEED = os.getenv("ALPACA_FEED", "sip").strip() or "sip"


@dataclass
class Config:
    price_min: float = env_f("PRICE_MIN", 0.5)
    price_max: float = env_f("PRICE_MAX", 10.0)
    float_min: float = env_f("FLOAT_MIN", 500_000)
    float_max: float = env_f("FLOAT_MAX", 30_000_000)
    max_stocks_per_day: int = int(env_f("MAX_STOCKS", 0))   # 0 = بدون حد
    min_rvol: float = env_f("MIN_RVOL", 3)
    min_score: float = env_f("MIN_SCORE", 55)
    max_ext_pct: float = env_f("MAX_EXT", 15)
    late_pct: float = 3.0
    hold_min: int = int(env_f("HOLD_MIN", 5))
    near_days: int = int(env_f("NEAR_DAYS", 2))
    near_drop_pct: float = env_f("NEAR_DROP", 40)
    stop_pct: float = env_f("STOP_PCT", 7)
    t1_pct: float = env_f("T1_PCT", 15)        # الأهداف % من السعر وقت التنبيه
    t2_pct: float = env_f("T2_PCT", 30)
    t3_pct: float = env_f("T3_PCT", 50)
    lookbacks: Tuple[int, ...] = (5, 10, 20)   # أيام التداول اللي نرسم منها المقاومة
    test_tol_pct: float = 2.5                  # لمسة = قمة يوم ضمن هذي المسافة من المقاومة
    min_tests: int = 2
    # تغطية IEX جزء بسيط من حجم السوق، فالحد أقل
    min_dollar_5m: float = env_f("MIN_DOLLAR_5M", 2_500 if FEED == "iex" else 50_000)
    min_buy_pct: float = env_f("MIN_BUY_PCT", 60)
    base_pct: float = 15.0                     # التجميع: آخر 3 إقفالات ضمن هذي المسافة تحت المقاومة
    max_bar_age_min: float = 3.0
    # القسم الثاني: ثبات فوق قمة أمس
    hold2_on: bool = os.getenv("HOLD2", "1").strip() != "0"
    hold2_min: int = int(env_f("HOLD2_MIN", 20))
    hold2_float_min: float = env_f("HOLD2_FLOAT_MIN", 1_000_000)
    hold2_float_max: float = env_f("HOLD2_FLOAT_MAX", 30_000_000)
    hold2_every_sec: int = 60                  # يفحص كل دقيقة (الأسهم فوق قمة أمس كثيرة)


@dataclass
class Bar:
    o: float
    h: float
    l: float
    c: float
    v: float
    t: Optional[dt.datetime] = None


@dataclass
class Level:
    price: float
    tests: int
    near: bool = False                         # قمة قريبة بعد هبوط قوي


@dataclass
class Watch:
    symbol: str
    levels: List[Level]
    prev_close: float
    avg_vol: float


@dataclass
class Card:
    symbol: str
    price: float
    change_pct: float
    level: float
    stop: float
    t1: float
    t2: float
    t3: float
    vol_x: float
    rvol: float
    float_shares: float
    float_exact: bool
    tests: int
    score: int
    inflow5: float
    buy_pct: float
    late: bool = False
    near: bool = False


# ======================= الحسابات =======================
def find_levels(days: List[Bar], cfg: Config) -> List[Level]:
    """مقاومات يومية من الأيام السابقة فقط (بدون شمعة اليوم)."""
    out: Dict[float, Level] = {}
    for n in cfg.lookbacks:
        if len(days) < n:
            continue
        w = days[-n:]
        lvl = max(b.h for b in w)
        top = max(i for i, b in enumerate(w) if b.h == lvl)
        if top == n - 1:                       # القمة أمس: ما فيه يوم بعدها أثبت المقاومة
            continue
        if any(b.c >= lvl for b in w[top + 1:]) or w[-1].c >= lvl:
            continue
        # تجميع: إقفالات قريبة من المقاومة، وقيعان آخر 3 أيام أعلى من قاع الفترة
        if min(b.c for b in w[-3:]) < lvl * (1 - cfg.base_pct / 100):
            continue
        if min(b.l for b in w[-3:]) <= min(b.l for b in w[:-3]):
            continue
        tests = sum(b.h >= lvl * (1 - cfg.test_tol_pct / 100) for b in w)
        if tests >= cfg.min_tests:
            old = out.get(lvl)
            if old is None or tests > old.tests:
                out[lvl] = Level(lvl, tests)
    # ارتداد بعد هبوط قوي: المقاومة القديمة بعيدة، فنستخدم قمة آخر يومين
    if cfg.near_days > 0 and len(days) >= 10:
        peak = max(b.h for b in days[-20:])
        if min(b.c for b in days[-5:]) <= peak * (1 - cfg.near_drop_pct / 100):
            lvl = max(b.h for b in days[-cfg.near_days:])
            out.setdefault(lvl, Level(lvl, 1, near=True))
    return sorted(out.values(), key=lambda x: x.price)


def held_above(bars: List[Bar], lvl: float, now: dt.datetime, minutes: int) -> bool:
    """كل إقفالات الدقائق الأخيرة فوق المقاومة، وأولها بدأ قبل المدة المطلوبة."""
    start = None
    for b in reversed(bars):
        if b.c <= lvl:
            break
        start = b.t
    return start is not None and now - start >= dt.timedelta(minutes=minutes)


def day_fraction(now: dt.datetime) -> float:
    """النسبة التقريبية من حجم اليوم المتوقعة حتى هذا الوقت."""
    m = now.hour * 60 + now.minute
    if m < 570:                                # البري
        return max(0.01, 0.05 * (m - 240) / 330)
    if m < 960:                                # الجلسة الرسمية
        return 0.05 + 0.90 * (m - 570) / 390
    return min(1.0, 0.95 + 0.05 * (m - 960) / 240)


def breakout_score(rvol, vol_x, tests, ext_pct, above_vwap, cfg) -> int:
    return round(min(rvol, 10) / 10 * 35
                 + min(vol_x, 10) / 10 * 25
                 + min(tests, 4) / 4 * 15
                 + (1 - min(max(ext_pct, 0) / cfg.max_ext_pct, 1)) * 10
                 + (15 if above_vwap else 0))


def check_breakout(w: Watch, bars: List[Bar], now: dt.datetime, cfg: Config,
                   live: Optional[float] = None) -> Optional[dict]:
    """bars = شموع دقيقة مكتملة من بداية البري اليوم (للحجم). live = آخر سعر تنفيذ (للاختراق)."""
    if not bars or not w.avg_vol:
        return None
    last = bars[-1]
    if (now - last.t).total_seconds() / 60 > cfg.max_bar_age_min + 1:
        return None
    price = live or last.c
    if not cfg.price_min <= price <= cfg.price_max:
        return None
    crossed = [l for l in w.levels if price > l.price and held_above(bars, l.price, now, cfg.hold_min)]
    if not crossed:
        return None
    lvl = crossed[-1]                          # أعلى مقاومة انكسرت وثبت فوقها
    ext = (price / lvl.price - 1) * 100
    if ext > cfg.max_ext_pct:
        return None

    day_vol = sum(b.v for b in bars)
    recent = [b for b in bars if (now - b.t).total_seconds() <= 6 * 60]
    vol5 = sum(b.v for b in recent)
    inflow5 = sum(b.v * b.c for b in recent)
    if not inflow5 or inflow5 < cfg.min_dollar_5m:
        return None
    buy_pct = sum(b.v * b.c for b in recent if b.c > b.o) / inflow5 * 100
    if buy_pct < cfg.min_buy_pct:
        return None
    rvol = day_vol / (w.avg_vol * day_fraction(now))
    if rvol < cfg.min_rvol:
        return None
    vol_x = (vol5 / 5) / (w.avg_vol / 390)
    vwap = sum((b.h + b.l + b.c) / 3 * b.v for b in bars) / day_vol
    score = breakout_score(rvol, vol_x, lvl.tests, ext, price >= vwap, cfg)
    if score < cfg.min_score:
        return None
    return dict(price=price, level=lvl.price, tests=lvl.tests, rvol=rvol, vol_x=vol_x,
                score=score, inflow5=inflow5, buy_pct=buy_pct, late=ext > cfg.late_pct, near=lvl.near)


def check_hold(w: Watch, bars: List[Bar], now: dt.datetime, cfg: Config, live: float) -> bool:
    """ثابت فوق قمة أمس (w.levels[0]) كل المدة، والتداول مستمر وفيه سيولة. bars = شموع دقيقة مكتملة."""
    lvl = w.levels[0].price
    if not bars or live <= lvl or (now - bars[-1].t).total_seconds() / 60 > cfg.max_bar_age_min + 1:
        return False
    if not held_above(bars, lvl, now, cfg.hold2_min):
        return False
    window = [b for b in bars if now - b.t <= dt.timedelta(minutes=cfg.hold2_min + 1)]
    if len(window) < cfg.hold2_min / 2:        # شموع قليلة = تداول متقطع، ما ينحسب ثبات
        return False
    return sum(b.v * b.c for b in bars if (now - b.t).total_seconds() <= 6 * 60) >= cfg.min_dollar_5m


# ======================= البطاقة =======================
def strength_txt(score):
    if score >= 85:
        return "🔥🔥 زخم قوي جدًا"
    if score >= 70:
        return "🔥 زخم قوي"
    return "⚡ زخم متوسط"


def p(x):
    return f"${x:.4f}" if x < 1 else f"${x:.2f}"


def x_txt(v):
    return ">100×" if v >= 100 else f"{v:.1f}×"


def float_txt(fl, exact):
    n = f"{fl/1e6:.2f} مليون" if fl >= 1e6 else f"{fl/1e3:.0f} ألف"
    return n if exact else f"{n} كحد أقصى (الأسهم القائمة)"


def format_card(c: Card, card_no: int) -> str:
    now = dt.datetime.now(KSA)
    t = now.strftime("%I:%M").lstrip("0") + (" م" if now.hour >= 12 else " ص")
    head = f"✅ اختراق مؤكد · {c.symbol}"
    if c.late:
        head += "\n🟠 السعر بدأ يبتعد · انتبه للدخول المتأخر"

    wall = ("مقاومة قريبة: قمة الأيام الأخيرة (ارتداد بعد هبوط قوي)" if c.near
            else f"مقاومة يومية اختُبرت {c.tests} أيام")

    def pct(v):
        return f"{(v / c.price - 1) * 100:+.1f}%"
    return (f"{head}\n📶 قوة الاختراق: {strength_txt(c.score)} ({c.score})\n\n"
            f"💵 السعر الآن: {p(c.price)} ({c.change_pct:+.1f}% اليوم)\n"
            f"📍 نقطة الاختراق: {p(c.level)} ({(c.price / c.level - 1) * 100:+.1f}%)\n"
            f"🧱 {wall}\n"
            f"🛑 الوقف: {p(c.stop)} ({pct(c.stop)})\n"
            f"🎯 الهدف 1: {p(c.t1)} ({pct(c.t1)} من السعر الحالي)\n"
            f"🎯 الهدف 2: {p(c.t2)} ({pct(c.t2)} من السعر الحالي)\n"
            f"🎯 الهدف 3: {p(c.t3)} ({pct(c.t3)} من السعر الحالي)\n"
            f"📊 الحجم {x_txt(c.vol_x)} المعتاد · RVOL {x_txt(c.rvol)}\n"
            f"💰 سيولة ${c.inflow5/1000:.0f}K آخر 5 د · {c.buy_pct:.0f}% منها في شموع صاعدة\n"
            f"🧮 الفلوت {float_txt(c.float_shares, c.float_exact)}\n"
            f"🔁 البطاقة رقم {card_no} اليوم\n🕒 {t}")


def format_hold_card(sym, price, change_pct, level, cfg: Config, card_no: int) -> str:
    """بطاقة القسم الثاني: السعر والاختراق والوقف والأهداف بس."""
    now = dt.datetime.now(KSA)
    t = now.strftime("%I:%M").lstrip("0") + (" م" if now.hour >= 12 else " ص")
    stop = level * (1 - cfg.stop_pct / 100)
    goals = "\n".join(f"🎯 الهدف {i}: {p(price * (1 + g / 100))} ({g:+.0f}%)"
                      for i, g in enumerate((cfg.t1_pct, cfg.t2_pct, cfg.t3_pct), 1))
    return (f"📌 ثبات فوق قمة أمس · {sym}\n\n"
            f"💵 السعر الآن: {p(price)} ({change_pct:+.1f}% اليوم)\n"
            f"📍 نقطة الاختراق: {p(level)}\n"
            f"🛑 الوقف: {p(stop)} ({(stop / price - 1) * 100:+.1f}%)\n"
            f"{goals}\n"
            f"🔁 البطاقة رقم {card_no} اليوم\n🕒 {t}")


# ======================= السكانر =======================
@dataclass
class Scanner:
    provider: object
    float_lookup: object                       # sym -> (shares, exact) أو None
    cfg: Config = field(default_factory=Config)
    watch: Dict[str, Watch] = field(default_factory=dict)
    ready: bool = False
    sent: set = field(default_factory=set)
    today_stocks: set = field(default_factory=set)
    card_no: int = 0
    float_cache: Dict[str, Optional[tuple]] = field(default_factory=dict)
    pdh: Dict[str, Watch] = field(default_factory=dict)      # القسم الثاني: السهم وقمة أمس
    hold_sent: set = field(default_factory=set)
    hold_next: float = 0.0

    def reset_day(self):
        self.watch = {}
        self.ready = False
        self.sent.clear()
        self.today_stocks.clear()
        self.float_cache.clear()
        self.card_no = 0
        self.pdh = {}
        self.hold_sent.clear()
        self.hold_next = 0.0

    def build_watchlist(self):
        cfg = self.cfg
        symbols = self.provider.get_symbols()
        prices = self.provider.get_prices(symbols)
        # هامش بسيط: المقاومة ممكن تكون فوق السعر الحالي
        pool = [s for s, px in prices.items() if cfg.price_min * 0.7 <= px <= cfg.price_max]
        watch, pdh = {}, {}
        daily = self.provider.get_daily_bars(pool)
        last_day = max((d[-1].t.date() for d in daily.values() if d and d[-1].t), default=None)
        for s, days in daily.items():
            v20 = [b.v for b in days[-20:]]
            # آخر شمعة لازم تكون آخر يوم تداول، وإلا القمة مو قمة أمس
            if cfg.hold2_on and sum(v20) and (not days[-1].t or days[-1].t.date() == last_day):
                pdh[s] = Watch(s, [Level(days[-1].h, 1)], days[-1].c, sum(v20) / len(v20))
            levels = [l for l in find_levels(days, cfg) if cfg.price_min <= l.price <= cfg.price_max]
            vols = [b.v for b in days[-20:]]
            if levels and sum(vols):
                watch[s] = Watch(s, levels, days[-1].c, sum(vols) / len(vols))
        self.watch, self.pdh, self.ready = watch, pdh, True
        print(f"watchlist ready: {len(symbols)} symbols, {len(pool)} in price range, "
              f"{len(watch)} with resistance, {len(pdh)} with previous-day high", flush=True)

    def is_full(self):
        return 0 < self.cfg.max_stocks_per_day <= len(self.today_stocks)

    def _float(self, s):
        if s not in self.float_cache:
            self.float_cache[s] = self.float_lookup(s)   # لو فشل الاتصال نعيد المحاولة في الفحص الجاي
        return self.float_cache[s]

    def scan(self, now=None) -> List[str]:
        cfg = self.cfg
        now = now or dt.datetime.now(ET)
        full = self.is_full()
        syms = [s for s in self.watch if not full or s in self.today_stocks]
        if not syms:
            return []
        prices = self.provider.get_prices(syms)
        hot = [s for s in syms if s in prices and any(
            l.price < prices[s] <= l.price * (1 + cfg.max_ext_pct / 100) for l in self.watch[s].levels)]
        if not hot:
            return []
        minute = self.provider.get_minute_bars(hot, now)

        cards: List[Card] = []
        for s in hot:
            w = self.watch[s]
            r = check_breakout(w, minute.get(s, []), now, cfg, prices[s])
            if not r or (s, r["level"]) in self.sent:
                continue
            try:
                fl = self._float(s)
            except Exception as e:
                print("float error:", s, type(e).__name__, flush=True)
                continue
            if fl is None or not cfg.float_min <= fl[0] <= cfg.float_max:
                continue
            stop = r["level"] * (1 - cfg.stop_pct / 100)
            cards.append(Card(symbol=s, price=r["price"], change_pct=(r["price"] / w.prev_close - 1) * 100,
                              level=r["level"], stop=stop, t1=r["price"] * (1 + cfg.t1_pct / 100),
                              t2=r["price"] * (1 + cfg.t2_pct / 100),
                              t3=r["price"] * (1 + cfg.t3_pct / 100), vol_x=r["vol_x"], rvol=r["rvol"],
                              float_shares=fl[0], float_exact=fl[1], tests=r["tests"],
                              score=r["score"], inflow5=r["inflow5"], buy_pct=r["buy_pct"], late=r["late"], near=r["near"]))

        out = []
        for c in sorted(cards, key=lambda c: -c.score):    # الأقوى أولًا
            if c.symbol not in self.today_stocks:
                if self.is_full():
                    continue
                self.today_stocks.add(c.symbol)
            self.sent.add((c.symbol, c.level))
            self.card_no += 1
            out.append(format_card(c, self.card_no))
        return out

    def scan_hold(self, now=None) -> List[str]:
        """القسم الثاني: ثبات فوق قمة أمس. بطاقة وحدة لكل سهم باليوم."""
        cfg = self.cfg
        if not cfg.hold2_on or time.time() < self.hold_next:
            return []
        self.hold_next = time.time() + cfg.hold2_every_sec
        now = now or dt.datetime.now(ET)
        full = self.is_full()
        syms = [s for s in self.pdh if s not in self.hold_sent and (not full or s in self.today_stocks)]
        if not syms:
            return []
        prices = self.provider.get_prices(syms)
        hot = [s for s in syms if s in prices and cfg.price_min <= prices[s] <= cfg.price_max
               and 0 < prices[s] / self.pdh[s].levels[0].price - 1 <= cfg.max_ext_pct / 100]
        if not hot:
            return []
        # أول شي آخر نص ساعة بس (خفيف)، وبعدها شموع اليوم كامل للي ثبت
        recent = self.provider.get_minute_bars(hot, now, now - dt.timedelta(minutes=cfg.hold2_min + 10))
        held = [s for s in hot if check_hold(self.pdh[s], recent.get(s, []), now, cfg, prices[s])]
        if not held:
            return []
        minute = self.provider.get_minute_bars(held, now)
        found = []
        for s in held:
            w = self.pdh[s]
            rvol = sum(b.v for b in minute.get(s, [])) / (w.avg_vol * day_fraction(now))
            if rvol < cfg.min_rvol:
                continue
            try:
                fl = self._float(s)
            except Exception as e:
                print("float error:", s, type(e).__name__, flush=True)
                continue
            if fl and cfg.hold2_float_min <= fl[0] <= cfg.hold2_float_max:
                found.append((rvol, s))
        out = []
        for _, s in sorted(found, reverse=True):       # الأعلى حجم نسبي أولًا
            if s not in self.today_stocks:
                if self.is_full():
                    continue
                self.today_stocks.add(s)
            self.hold_sent.add(s)
            self.card_no += 1
            w = self.pdh[s]
            out.append(format_hold_card(s, prices[s], (prices[s] / w.prev_close - 1) * 100,
                                        w.levels[0].price, cfg, self.card_no))
        return out


# ======================= مصدر البيانات: Alpaca =======================
def _chunks(xs, n):
    for i in range(0, len(xs), n):
        yield xs[i:i + n]


def _ts(s):
    return dt.datetime.fromisoformat(s[:19] + "+00:00").astimezone(ET)


class AlpacaProvider:
    DATA = "https://data.alpaca.markets"
    TRADING = ("https://paper-api.alpaca.markets", "https://api.alpaca.markets")
    SKIP = (" etf", " etn", "warrant", " right", " unit", "preferred", " fund", "notes due", "depositary shares")

    def __init__(self, key, secret, feed="sip"):
        self.s = requests.Session()
        self.s.headers.update({"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret})
        self.feed = feed

    def _get(self, url, params):
        for attempt in range(3):
            r = self.s.get(url, params=params, timeout=30)
            if r.status_code != 429:
                break
            time.sleep(5 * (attempt + 1))
        if not r.ok:
            raise RuntimeError(f"Alpaca {r.status_code}: {r.text[:200]}")
        return r.json()

    def get_symbols(self) -> List[str]:
        err = None
        for base in self.TRADING:              # مفتاح تجريبي أو حقيقي
            try:
                rows = self._get(f"{base}/v2/assets", {"status": "active", "asset_class": "us_equity"})
                break
            except RuntimeError as e:
                err = e
        else:
            raise err
        return [a["symbol"] for a in rows
                if a.get("tradable") and a.get("exchange") in ("NASDAQ", "NYSE", "AMEX")
                and a["symbol"].isalpha()
                and not any(k in (a.get("name") or "").lower() for k in self.SKIP)]

    def get_prices(self, symbols) -> Dict[str, float]:
        out = {}
        for ch in _chunks(symbols, 500):
            d = self._get(f"{self.DATA}/v2/stocks/snapshots", {"symbols": ",".join(ch), "feed": self.feed})
            for s, snap in d.items():
                snap = snap or {}
                px = (snap.get("latestTrade") or {}).get("p") or (
                    snap.get("minuteBar") or snap.get("dailyBar") or {}).get("c")
                if px:
                    out[s] = float(px)
        return out

    def _bars(self, symbols, **params) -> Dict[str, list]:
        out: Dict[str, list] = {}
        for ch in _chunks(symbols, 200):
            q = dict(params, symbols=",".join(ch), limit=10000, feed=self.feed)
            while True:
                d = self._get(f"{self.DATA}/v2/stocks/bars", q)
                for s, rows in (d.get("bars") or {}).items():
                    out.setdefault(s, []).extend(rows)
                if not d.get("next_page_token"):
                    break
                q["page_token"] = d["next_page_token"]
        return out

    def get_daily_bars(self, symbols) -> Dict[str, List[Bar]]:
        today = dt.datetime.now(ET).date()
        # split: عشان التقسيم العكسي ما يخرب المقاومات
        raw = self._bars(symbols, timeframe="1Day", adjustment="split",
                         start=(today - dt.timedelta(days=75)).isoformat(),
                         end=(today - dt.timedelta(days=1)).isoformat())
        return {s: [Bar(b["o"], b["h"], b["l"], b["c"], b["v"], _ts(b["t"])) for b in rows if b["t"][:10] < today.isoformat()]
                for s, rows in raw.items()}

    def get_minute_bars(self, symbols, now, start=None) -> Dict[str, List[Bar]]:
        start = start or now.replace(hour=4, minute=0, second=0, microsecond=0)
        raw = self._bars(symbols, timeframe="1Min", adjustment="raw", start=start.isoformat())
        out = {}
        for s, rows in raw.items():
            bars = [Bar(b["o"], b["h"], b["l"], b["c"], b["v"], _ts(b["t"])) for b in rows]
            out[s] = [b for b in bars if b.t + dt.timedelta(minutes=1) <= now]   # المكتملة فقط
        return out


# ======================= الفلوت =======================
class FloatSource:
    """FMP إذا فيه مفتاح (فلوت دقيق)، وإلا الأسهم القائمة من SEC (الفلوت أقل منها أو يساويها)."""

    def __init__(self, fmp_key=""):
        self.key = fmp_key
        self.ciks = None
        self.ua = {"User-Agent": os.getenv("SEC_USER_AGENT", "BreakoutQ bot github.com/almaher26-debug")}

    def __call__(self, sym):
        if self.key:
            try:
                v = self._fmp(sym)
                if v:
                    return v, True
            except Exception as e:
                print("fmp float error:", sym, type(e).__name__, flush=True)
        v = self._sec(sym)
        return (v, False) if v else None

    def _fmp(self, sym):
        r = requests.get("https://financialmodelingprep.com/stable/shares-float",
                         params={"symbol": sym, "apikey": self.key}, timeout=10)
        r.raise_for_status()
        d = r.json()
        return float(d[0].get("floatShares") or 0) if isinstance(d, list) and d else None

    def _sec(self, sym):
        if self.ciks is None:
            r = requests.get("https://www.sec.gov/files/company_tickers.json", headers=self.ua, timeout=20)
            r.raise_for_status()
            self.ciks = {x["ticker"]: x["cik_str"] for x in r.json().values()}
        cik = self.ciks.get(sym)
        if not cik:
            return None
        r = requests.get(f"https://data.sec.gov/api/xbrl/companyconcept/CIK{int(cik):010d}"
                         "/dei/EntityCommonStockSharesOutstanding.json", headers=self.ua, timeout=20)
        if r.status_code == 404:
            return None
        r.raise_for_status()
        rows = r.json().get("units", {}).get("shares", [])
        if not rows:
            return None
        last = max(rows, key=lambda x: (x["end"], x.get("filed", "")))
        if (dt.date.today() - dt.date.fromisoformat(last["end"])).days > 200:
            return None                        # رقم قديم ما ينوثق فيه
        return float(last["val"])


# ======================= تيليجرام =======================
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
ALPACA_KEY = os.getenv("ALPACA_API_KEY", "").strip()
ALPACA_SECRET = os.getenv("ALPACA_SECRET_KEY", "").strip()
FMP_KEY = os.getenv("FMP_API_KEY", "").strip()
INTERVAL = int(env_f("SCAN_INTERVAL", 10))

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
        print("telegram send error:", type(e).__name__, flush=True)


def limit_txt(cfg):
    return f"{cfg.max_stocks_per_day} أسهم باليوم" if cfg.max_stocks_per_day > 0 else "عدد الأسهم بدون حد"


def broadcast(text):
    for c in list(chats):
        tg_send(c, text)


def market_open_now(now=None):
    """من افتتاح البري إلى نهاية الأفتر: 12 ظهرًا - 4 فجرًا بالرياض شتاءً (11 - 3 صيفًا)."""
    now = now or dt.datetime.now(ET)
    return now.weekday() < 5 and dt.time(4, 0) <= now.time() < dt.time(20, 0)


def sample_card():
    c = Card(symbol="TEST", price=0.79, change_pct=11, level=0.775, stop=0.7208, t1=0.9085, t2=1.027, t3=1.185,
             vol_x=12.4, rvol=6.8, float_shares=2_640_000, float_exact=True, tests=3, score=84, inflow5=186_000, buy_pct=78)
    return "🧪 بطاقة تجريبية (مو سهم حقيقي)\n\n" + format_card(c, 1)


def sample_hold_card(cfg):
    return "🧪 بطاقة تجريبية (مو سهم حقيقي)\n\n" + format_hold_card("TEST", 2.10, 14.0, 2.00, cfg, 2)


def poll_commands(scanner):
    global _offset
    try:
        r = requests.get(API + "/getUpdates", params={"timeout": 0, "offset": _offset}, timeout=10).json()
    except Exception as e:
        print("telegram poll error:", type(e).__name__, flush=True)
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
            if scanner.cfg.hold2_on:
                tg_send(chat, sample_hold_card(scanner.cfg))
        elif text.startswith("/status"):
            c = scanner.cfg
            tg_send(chat, f"📡 البوت شغال · السوق {'مفتوح ✅' if market_open_now() else 'مغلق ⏸'}\n"
                          f"أسهم تحت المراقبة: {len(scanner.watch) if scanner.ready else 'لم تجهز بعد'}\n"
                          f"📌 ثبات فوق قمة أمس: {f'شغال ({c.hold2_min} دقيقة)' if c.hold2_on else 'مطفي'}\n"
                          f"بطاقات اليوم: {scanner.card_no} · أسهم اليوم: {len(scanner.today_stocks)} · {limit_txt(c)}\n"
                          f"السعر: ${c.price_min:g} إلى ${c.price_max:g} · الفلوت: {c.float_min/1e6:g} إلى {c.float_max/1e6:g} مليون\n"
                          f"أدنى RVOL: {c.min_rvol:g}× · أدنى درجة: {c.min_score:g}\n"
                          f"مصدر الفلوت: {'FMP' if FMP_KEY else 'SEC (الأسهم القائمة)'}")


def main():
    missing = [n for n, v in (("TELEGRAM_BOT_TOKEN", TOKEN), ("ALPACA_API_KEY", ALPACA_KEY),
                              ("ALPACA_SECRET_KEY", ALPACA_SECRET)) if not v]
    if missing:
        print("ناقص متغيرات في Railway:", ", ".join(missing), flush=True)
        while True:
            time.sleep(60)

    scanner = Scanner(provider=AlpacaProvider(ALPACA_KEY, ALPACA_SECRET, FEED), float_lookup=FloatSource(FMP_KEY))
    c = scanner.cfg
    print("Breakout Q bot started (daily resistance), feed:", FEED, flush=True)
    broadcast("✅ بوت اختراق كيو اشتغل · سكنر المقاومة اليومية\n"
              + (f"📌 القسم الثاني: ثبات {c.hold2_min} دقيقة فوق قمة أمس\n" if c.hold2_on else "") +
              f"السعر ${c.price_min:g}-${c.price_max:g} · الفلوت {c.float_min/1e6:g}-{c.float_max/1e6:g} مليون · "
              f"{limit_txt(c)}\n"
              "الأوامر: /test بطاقة تجريبية · /status حالة البوت")

    current_day, next_try, warned = None, 0.0, False
    while True:
        poll_commands(scanner)
        today = dt.datetime.now(ET).date()
        if today != current_day:
            scanner.reset_day()
            current_day, warned = today, False
        if market_open_now() and chats and time.time() >= next_try:
            next_try = time.time() + INTERVAL
            try:
                if not scanner.ready:
                    scanner.build_watchlist()
                for msg in scanner.scan():
                    broadcast(msg)
                for msg in scanner.scan_hold():
                    broadcast(msg)
            except Exception as e:
                print("scan error:", e, flush=True)
                if not scanner.ready:
                    next_try = time.time() + 120
                    if not warned:
                        warned = True
                        broadcast("⚠️ ما قدرت أجهز قائمة المراقبة، أعيد المحاولة كل دقيقتين. التفاصيل في سجل Railway")
        time.sleep(2)


if __name__ == "__main__":
    main()
