import storage_boot
storage_boot.start()
"""
KITE ALGO DESK PRO  -  F&O stock-option breakout desk for Zerodha Kite Connect
Paper / Real  |  Auto / Manual  |  fully configurable  |  live dashboard

Run:  pip install -r requirements.txt
      streamlit run kite_algo_desk.py          (see README.md for the always-on server setup)

Optional settings (environment variables or .streamlit/secrets.toml):
      KITE_API_KEY, KITE_API_SECRET   -> one-click "Login with Zerodha" (no typing, no request_token pasting)
      APP_PASSWORD                    -> password in front of the page (set it whenever the page is on the internet)
      ALGO_DATA_DIR                   -> folder that keeps your journal / settings / session (use a persistent disk)
      DEFAULT_MODE=PAPER|REAL, AUTO_RESUME=1

NOTE: the "accuracy" score is a rule-match heuristic (how cleanly a setup fits your
rules). It is NOT a probability of profit. Test in PAPER mode first.
"""
import math, os, json, pickle, time, threading, traceback, hmac, datetime as dt
from urllib.parse import quote
from concurrent.futures import ThreadPoolExecutor
import numpy as np, pandas as pd

try:
    from kiteconnect import KiteConnect
except Exception:                      # lets the engine be imported/tested without the SDK
    KiteConnect = None

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
DATA_DIR = os.environ.get("ALGO_DATA_DIR", ".")
try: os.makedirs(DATA_DIR, exist_ok=True)
except Exception: DATA_DIR = "."
def P(name): return os.path.join(DATA_DIR, name)
SETTINGS_FILE, JOURNAL_FILE = P("algo_settings.json"), P("trade_journal_v2.csv")
STATE_FILE, SIGNAL_LOG, SESSION_FILE = P("state.json"), P("signal_log.csv"), P("session.json")
def _js(o):
    try: return o.item()
    except Exception: return str(o)
INDICES = {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50"}
TICK = 0.05
HCOLS = ["date", "time", "stock", "symbol", "side", "qty", "entry", "exit_px", "gross", "charges", "net",
         "entry_time", "reason", "accuracy", "prio", "prime", "mode"]

# ----------------------------------------------------------------------------- settings
DEFAULTS = dict(
    CFG_VER=13,
    # capital & limits
    PAPER_CAPITAL=50000, MIN_REAL_FUNDS=5000, LOTS=1, MAX_POSITIONS=4, MAX_TRADES_DAY=4,
    MAX_CAPITAL_PER_TRADE=0, MAX_LOT_VALUE=30000, RECHECK_BEFORE_BUY=True, ALLOW_REENTRY=False,
    TRADE_SIDE="ALL",                                   # CE / PE / ALL
    EXEC_MODE="AUTO",                                   # AUTO = algo places entries, MANUAL = you click BUY
    # P&L guards / display
    MAX_DAILY_LOSS=5000, DAILY_PROFIT_LOCK=0, WEEKLY_LOSS_LIMIT=0, PNL_BASIS="Net",
    # timing
    ENTRY_START="09:25", LAST_ENTRY="14:45", SQUARE_OFF="15:15", SCAN_DELAY=3, SCAN_EVERY_MIN=3, IGNORE_TIME=False,
    # indicators (all computed on the OPTION contract's 5-min chart)
    MA_TYPE="SMA", MA1=9, MA2=13, MA3=21, MA4=37,
    # signal filters
    MAX_PRIO=3, ONE_PER_STOCK=True, R12_PENALTY_ON=True, R12_TIER_PENALTY=1, R12_ACC_PENALTY=8, PS1_PENALTY_ON=False, PR1_PENALTY_ON=False, PAIR_TIER_PENALTY=1, PAIR_ACC_PENALTY=8, TG_N=25, TRACK_BOTH_SIDES=True, SCAN_ALL=True, SWEEP_BUDGET_SEC=50, TG_MIN_PRICE=2.0, TG_SORT="Change vs yesterday close", MIN_TODAY_CANDLES=2, TOUCH_RED_REJECT=True, BIG_RED_BODY_PCT=0.0, STRIKES_PER_SIDE=3, PAPER_WEEKLY_RESET=False,
    MIN_ACCURACY=60, STRICT_PRIORITY=True, NEAR_PCT=5.0, REJECT_R3=True,
    MAX_BREAKOUT_AGE=3, BREAKOUT_RULE="Close above R1", REQ_GREEN=True,
    ENTRY_TRIGGER="Day high break", REF_MODE="Chart high when armed (fixed until cancelled)", REF_EARLY_CANDLES=2, GAP_ENTRY=True, ENTRY_CHASE_PCT=1.0, REQUIRE_PREV_LINES=True, DAYHIGH_TOL_PCT=0.5, BEST_BONUS=5, MAX_EXTENSION_PCT=20.0, PREFILTER_PCT=3.0, TOUCH_TOL_PCT=0.3, MAX_SCAN_CANDIDATES=400, SCAN_BUDGET_SEC=140,
    # entry price = breakout-candle HIGH + gap (9 -> 9.5, 14 -> 15, 21 -> 23)
    GAP_U10=0.5, GAP_10_20=1.0, GAP_20_50=2.0, GAP_50_100=4.0, GAP_O100_PCT=4.0,
    # execution
    EXIT_GAP_PCT=3.0, PAPER_SLIPPAGE_PCT=0.5, ENTRY_TIMEOUT=20, EXIT_REPRICE_SEC=6,
    MIN_PREMIUM=2.0, MAX_PREMIUM=500.0, MAX_SPREAD_PCT=8.0, ROLL_DAYS=1,
    # exits & risk
    EXIT_ON_MA=True, EXIT_MA=13, EXIT_MA_TYPE="Same as entry", EXIT_CONDITION="Close below MA", EXIT_CONFIRM=1,
    EXIT_BUFFER_PCT=0.0, SL_PCT=35.0, TARGET_PCT=0.0, TRAIL_ON_PCT=0.0, TRAIL_GAP_PCT=15.0, CLOSE_GRACE_SEC=5, LATE_ENTRY_PCT=15.0, USE_WEBSOCKET=True,
    R1_TOUCH_RULE="Both R1s (today's AND yesterday's)", R1_TOUCH_TOL_PCT=0.3, NO_BUY_ABOVE_R3=False,
    VOL_GATE=True, VOL_MIN_X=1.0, BOOK_GATE=False, BOOK_MIN_RATIO=1.0,
    # prime (A+) pattern: flat base + bunched MAs -> strong early breakout -> MAs fanning out
    PRIME_ENABLED=True, PRIME_ONLY=False, PRIME_BONUS=10, PRIME_MIN_CRITERIA=4, PRIME_BASE_BARS=12,
    PRIME_BASE_MAX_PCT=7.0, PRIME_SQUEEZE_PCT=8.0, PRIME_FAN_MULT=1.2, PRIME_BODY_Q=0.7, PRIME_MAX_BARS=40, PRIME_EXPAND_X=1.5, PRIME_EXT_PCT=40.0,
    # accuracy weights
    W_PRIO=35, W_TOUCH=20, W_MA=15, W_SPREAD=7, W_SLOPE=6, W_CPR=4, W_FRESH=7, W_CANDLE=6, W_VOL=10,
)
PRESETS = {
    "Conservative": dict(MAX_PRIO=2, MIN_ACCURACY=75, MAX_POSITIONS=2, MAX_TRADES_DAY=3, SL_PCT=25.0, MAX_BREAKOUT_AGE=0,
                         MAX_EXTENSION_PCT=10.0, MAX_SPREAD_PCT=4.0, TARGET_PCT=50.0),
    "Balanced": dict(MAX_PRIO=3, MIN_ACCURACY=60, MAX_POSITIONS=4, MAX_TRADES_DAY=4, SL_PCT=35.0, MAX_BREAKOUT_AGE=3,
                     MAX_EXTENSION_PCT=20.0, MAX_SPREAD_PCT=8.0, TARGET_PCT=0.0),
    "Aggressive": dict(MAX_PRIO=3, MIN_ACCURACY=50, MAX_POSITIONS=5, MAX_TRADES_DAY=8, SL_PCT=40.0, MAX_BREAKOUT_AGE=3,
                       MAX_EXTENSION_PCT=35.0, MAX_SPREAD_PCT=10.0, TARGET_PCT=0.0),
}


def load_cfg():
    cfg = dict(DEFAULTS)
    try:
        with open(SETTINGS_FILE) as f:
            saved = json.load(f)
        sv = saved.get("CFG_VER")
        if sv in range(2, DEFAULTS["CFG_VER"] + 1):              # older settings are migrated
            drop = set()
            if sv < 4: drop |= {k for k in DEFAULTS if k.startswith("W_")}      # new scoring weights
            if sv < 5: drop.add("TOUCH_TIER_PENALTY")                           # touch rule relaxed (today's lines only)
            if sv < 13: drop |= {"R1_TOUCH_RULE"}                                   # new default: the chart must reach BOTH today's and yesterday's R1
            if sv < 12: drop |= {k for k in DEFAULTS if k.startswith("PRIME_") and k not in ("PRIME_ENABLED", "PRIME_ONLY")}     # prime rules re-tuned on real prime charts
            if sv < 11: drop |= {"ENTRY_CHASE_PCT"}                               # limit price = buy price (max 1% above if the price already moved)
            if sv < 10: drop |= {"NEAR_PCT"}                                   # 'very near' R1 band widened 2% -> 5% (option premiums move a lot day to day)
            if sv < 9: drop |= {"BREAKOUT_RULE"}                                   # breakout = a 5-min candle that CLOSES above R1 (wick alone never counts)
            if sv < 8: drop |= {"REF_MODE"}                                       # new default: chart high when armed
            if sv < 7: drop |= {"MAX_SCAN_CANDIDATES"}                           # scan every chart that reached R1 (new default 400)
            if sv < 6: drop |= {"BREAKOUT_RULE", "BIG_RED_BODY_PCT"}            # breakout = body CLOSE above R1; any red candle
            cfg.update({k: v for k, v in saved.items() if k in DEFAULTS and k not in drop})
            if sv != DEFAULTS["CFG_VER"]:
                cfg["CFG_VER"] = DEFAULTS["CFG_VER"]
                if saved.get("CFG_VER") == 2 and cfg["MAX_BREAKOUT_AGE"] == 1: cfg["MAX_BREAKOUT_AGE"] = 3
            cfg["MAX_PRIO"] = min(int(cfg["MAX_PRIO"]), 3)                      # only P1 / P2 / P3 exist
    except Exception:
        pass
    return cfg


def save_cfg(cfg):
    try:
        with open(SETTINGS_FILE, "w") as f:
            json.dump(cfg, f, indent=2)
    except Exception:
        pass


# ----------------------------------------------------------------------------- helpers
def T(s):
    h, m = str(s).split(":")[:2]
    return dt.time(int(h), int(m))


def tick_up(x):   return round(math.ceil(x / TICK - 1e-9) * TICK, 2)
def tick_down(x): return round(math.floor(x / TICK + 1e-9) * TICK, 2)
def now_ist():    return dt.datetime.now(IST)


def est_charges(buy_px, sell_px, qty):
    """Approximate Zerodha F&O option charges (brokerage, STT, exchange, GST, stamp). Estimate only."""
    b, s = buy_px * qty, sell_px * qty
    brok = min(20, 0.0003 * b) + min(20, 0.0003 * s)
    txn = 0.0003503 * (b + s)
    return round(brok + txn + 0.18 * (brok + txn) + 0.001 * s + 0.00003 * b, 2)


def pivots(h, l, c):
    p = (h + l + c) / 3
    bc, tc = (h + l) / 2, 2 * p - (h + l) / 2
    return dict(P=p, R1=2 * p - l, R2=p + h - l, R3=p + 2 * (h - l),
                S1=2 * p - h, S2=p - (h - l), S3=p - 2 * (h - l), BC=min(bc, tc), TC=max(bc, tc))


def add_mas(df, cfg):
    s = df["close"]
    for n in {cfg["MA1"], cfg["MA2"], cfg["MA3"], cfg["MA4"]}:
        df[f"ma{n}"] = s.ewm(span=n, adjust=False).mean() if cfg["MA_TYPE"] == "EMA" else s.rolling(n).mean()
    xt = cfg["MA_TYPE"] if cfg["EXIT_MA_TYPE"] == "Same as entry" else cfg["EXIT_MA_TYPE"]
    n = int(cfg["EXIT_MA"])
    df["xma"] = s.ewm(span=n, adjust=False).mean() if xt == "EMA" else s.rolling(n).mean()      # exit MA (any length you type)
    return df


def exit_signal(df, cfg):
    """True when the option's last closed 5-min candle(s) break the exit MA (length/type/condition from Settings)."""
    nb = max(1, int(cfg["EXIT_CONFIRM"]))
    if len(df) < nb: return False
    x = df.tail(nb)
    if x["xma"].isna().any(): return False
    lim = x["xma"] * (1 - cfg["EXIT_BUFFER_PCT"] / 100)
    if cfg["EXIT_CONDITION"] == "Low below MA": ok = x["low"] < lim
    elif cfg["EXIT_CONDITION"] == "Whole body below MA": ok = x[["open", "close"]].max(axis=1) < lim
    else: ok = x["close"] < lim
    return bool(ok.all())


# ----------------------------------------------------------------------------- strategy
def gap_for(h, cfg):
    """Entry limit = breakout-candle HIGH + gap (9 -> 9.5, 14 -> 15, 21 -> 23)."""
    if h < 10:   g = cfg["GAP_U10"]
    elif h < 20: g = cfg["GAP_10_20"]
    elif h < 50: g = cfg["GAP_20_50"]
    elif h < 100: g = cfg["GAP_50_100"]
    else: return tick_up(h * (1 + cfg["GAP_O100_PCT"] / 100))
    return tick_up(h + g)


def evaluate(df, lv, cfg):
    """Score an OPTION contract's 5-min chart. A long option is always bought, so CE and PE
    use the same rules on their own charts: 9>13>21>37 and a 5-min close above the option's R1."""
    n = len(df)
    if n < 8:
        return None
    ids = [cfg["MA1"], cfg["MA2"], cfg["MA3"], cfg["MA4"]]
    last = df.iloc[-1]
    m = [last[f"ma{i}"] for i in ids]
    if any(pd.isna(m)):
        return None
    t, pv = lv["today"], lv["prev"]
    cl, hi, lo, op = (df[c].values for c in ("close", "high", "low", "open"))
    lvl, close = t["R1"], float(last["close"])
    c_ma = [m[0] > m[1], m[1] > m[2], m[2] > m[3]]
    # BREAKOUT = a candle whose BODY CLOSES above R1. A wick poking above R1 (or a body only partly above R1) is NOT a breakout.
    above = (np.maximum(op, cl) > lvl) if cfg["BREAKOUT_RULE"] == "Body above R1" else (cl > lvl)
    c_lvl = bool(above[-1] and cl[-1] > lvl)               # the last CLOSED candle must CLOSE above R1 - always

    # ---- PIVOT PRIORITY (all on the option's own pivots, today's vs previous day's)
    #  P1: no R2 line (today's or previous day's) lies between today's R1 and prev R1  (no percentage rule)
    #  P2: today R1 above prev R1 AND prev R2 (prev R2 sits between the two R1 lines)
    #  P3: today R1 AND today R2 both below prev R1
    #  REJECT: today R3 below prev R1 (strictly never traded)
    r1t, r1p, r2t, r2p, r3t, r3p = t["R1"], pv["R1"], t["R2"], pv["R2"], t["R3"], pv["R3"]
    lo_r, hi_r = min(r1t, r1p), max(r1t, r1p)
    between = [nm for nm, v_ in (("today R2", r2t), ("prev R2", r2p)) if lo_r < v_ < hi_r]
    rejected = False
    if r3t < r1p:                                       # HARD RULE
        rejected, prio, pf, rel_txt = True, 9, 0.0, "Today R3 below prev R1 (rejected)"
    elif r1t > r3p and cfg["REJECT_R3"]:
        rejected, prio, pf, rel_txt = True, 9, 0.0, "Today R1 above prev R3 (rejected)"
    elif not between: prio, pf, rel_txt = 1, 1.0, f"P1: no R2 between today R1 {r1t:.2f} and prev R1 {r1p:.2f}"
    elif r1t > r1p and r1t > r2p: prio, pf, rel_txt = 2, 0.8, "P2: today R1 above prev R1 & R2"
    elif r1t < r1p and r2t < r1p: prio, pf, rel_txt = 3, 0.55, "P3: today R1 & R2 below prev R1"
    else: prio, pf, rel_txt = 8, 0.0, f"No priority case: today R1 {r1t:.2f}, prev R1 {r1p:.2f}, today R2 {r2t:.2f}, prev R2 {r2p:.2f}"
    prio_ok = rejected or (prio <= 3 and prio <= cfg["MAX_PRIO"])

    # ---- breakout candle = first bar of the current run above R1 (today's bars only)
    day = df["date"].dt.date
    today_mask = (day == day.iloc[-1]).values
    n_today = int(today_mask.sum())                  # closed candles this contract's chart has formed today
    wait_ok = n_today >= int(cfg["MIN_TODAY_CANDLES"])          # RULE: wait for the first 2 candles -> entries only from the 3rd candle of THIS chart
    fresh_day = bool(day.iloc[-1] == now_ist().date() or cfg["IGNORE_TIME"])
    days_ = {str(d_) for d_ in day.unique()}
    miss_ = [d_ for d_ in (lv.get("y_date"), lv.get("p_date")) if d_ and d_ not in days_]
    prev_ok = (not cfg["REQUIRE_PREV_LINES"]) or not miss_      # RULE: no previous-day lines on the chart -> never traded   # never trade yesterday's candles
    first = int(np.argmax(today_mask))
    i = n - 1
    while i > first and above[i - 1]:
        i -= 1
    if cfg["REQ_GREEN"] and not cl[i] > op[i]:                      # the run started with a red/doji candle (gap-up open): the breakout is the first GREEN close above R1 after it
        g_ = next((j for j in range(i + 1, n) if above[j] and cl[j] > op[j]), None)
        if g_ is not None: i = g_
    idx, age = i, n - 1 - i
    fresh_ok_ = age <= cfg["MAX_BREAKOUT_AGE"]
    bo_green = (not cfg["REQ_GREEN"]) or bool(cl[idx] > op[idx])
    # initial 10-minute high (09:15 + 09:20 candles) and the running day high of the OPTION chart
    early = np.zeros(n, dtype=bool)                                   # the chart's first N candles of today (N=2 -> the first 10 minutes)
    early[np.flatnonzero(today_mask)[:max(1, int(cfg["REF_EARLY_CANDLES"]))]] = True
    high10 = float(hi[early].max()) if early.any() else float("nan")
    day_high = float(hi[today_mask].max())
    tol = cfg["TOUCH_TOL_PCT"] / 100
    today_lines = {"pivot": t["P"], "CPR top": t["TC"], "CPR bottom": t["BC"], "R2": r2t}   # TODAY's own lines only - yesterday's are never used here

    def touched(j):                                   # does candle j (wick included) touch R1? which of today's other lines?
        a_, b_ = lo[j] * (1 - tol), hi[j] * (1 + tol)
        return bool(a_ <= lvl <= b_), [nm for nm, v_ in today_lines.items() if a_ <= v_ <= b_]

    def red_both(j):                                  # RED candle touching R1 + another of today's lines
        r_, o_ = touched(j)
        body = (op[j] - cl[j]) / op[j] * 100 if op[j] else 0.0
        return bool(cl[j] < op[j] and body >= cfg["BIG_RED_BODY_PCT"] and r_ and o_)

    t_lvl, others = touched(idx)
    t_other = bool(others)
    r12 = ps1 = pr1 = False; pen_at = ""
    for j_ in range(max(first, idx - 1), n):          # the candle before the breakout, the breakout candle and every candle since
        if not cl[j_] > op[j_]: continue              # penalties are for GREEN candles (a red one is rejected by its own rule)
        tl_, ot_ = touched(j_)
        aj_, bj_ = lo[j_] * (1 - tol), hi[j_] * (1 + tol)
        f12 = bool(cfg["R12_PENALTY_ON"] and tl_ and "R2" in ot_)                                             # ONE candle touching BOTH R1 and R2
        fs1 = bool(cfg["PS1_PENALTY_ON"] and aj_ <= t["S1"] <= bj_ and aj_ <= t["P"] <= bj_)               # ONE candle touching BOTH S1 and the pivot
        fr1 = bool(cfg["PR1_PENALTY_ON"] and tl_ and "pivot" in ot_)                                         # ONE candle touching BOTH the pivot and R1
        if (f12 or fs1 or fr1) and not pen_at: pen_at = f"{df['date'].iloc[j_]:%H:%M}"
        r12, ps1, pr1 = r12 or f12, ps1 or fs1, pr1 or fr1
    pair = ps1 or pr1
    touch_both = r12 or pair                           # (R1 + pivot is fine unless you switched the P+R1 penalty ON)
    rj = next((j for j in dict.fromkeys((idx, n - 1)) if cfg["TOUCH_RED_REJECT"] and red_both(j)), None)
    red_reject = rj is not None                        # checked on the breakout candle AND the latest closed candle
    nm_ = " + ".join(others)
    if red_reject: touch_txt, tf, trank = f"RED candle touches R1 + today's {' + '.join(touched(rj)[1])} -> ignored", -1.0, 4
    elif r12:      touch_txt, tf, trank = f"Green candle ({pen_at}) touches R1 + R2 - priority lowered, accuracy reduced", 0.0, 3
    elif pr1:      touch_txt, tf, trank = f"Green candle ({pen_at}) touches P + R1 - priority lowered, accuracy reduced", 0.0, 3
    elif ps1:      touch_txt, tf, trank = f"Green candle ({pen_at}) touches S1 + P - priority lowered, accuracy reduced", 0.0, 3
    elif t_lvl and t_other: touch_txt, tf, trank = f"Touches R1 + today's {nm_} (fine)", 0.85, 0
    elif t_lvl:    touch_txt, tf, trank = "Touches R1 only (best)", 1.0, 0
    elif t_other:  touch_txt, tf, trank = f"Touches today's {nm_}, not R1", 0.4, 2
    else:          touch_txt, tf, trank = "Clear of today's lines", 0.6, 1
    pen_name = "R1+R2" if r12 else "P+R1" if pr1 else "S1+P"
    tier = prio + ((cfg["R12_TIER_PENALTY"] if r12 else 0) + (cfg["PAIR_TIER_PENALTY"] if pair else 0) if not rejected else 0)          # R1 + R2 in one candle = lower priority tier

    prio_ok = bool(rejected or (prio <= 3 and tier <= cfg["MAX_PRIO"]))          # the double-touch penalty lowers the priority: P1 -> P2, P2 -> P3 ...
    ext = (close - lvl) / lvl * 100
    cpr_ok = close > t["TC"]
    spread = abs(m[0] - m[3]) / close * 100
    s13 = df[f"ma{ids[1]}"].values
    slope = (s13[-1] - s13[-4]) / s13[-4] * 100 if n > 4 and s13[-4] and not np.isnan(s13[-4]) else 0
    rng = hi[-1] - lo[-1]
    if rng <= 0: q = 0.3
    else:
        q = 0.5 * (cl[-1] - lo[-1]) / rng + 0.5 * min(1, abs(cl[-1] - op[-1]) / rng / 0.6)
        if cl[-1] < op[-1]: q *= 0.5
    fresh = 1.0 if age <= 1 else 0.6 if age <= 3 else 0.3 if age <= 6 else 0.1

    # ---- VOLUME on the option chart itself: breakout volume vs normal, who is buying (green-candle volume share), is volume still building
    rvol = upshare = vtrend = float("nan"); vscore = 0.5
    if "volume" in df.columns:
        vv = pd.to_numeric(df["volume"], errors="coerce").fillna(0).values.astype(float)
        base_v = vv[max(0, idx - 12):idx]; base_v = base_v[base_v > 0]
        if len(base_v) >= 3 and np.median(base_v) > 0:
            rvol = float(vv[idx:].max() / np.median(base_v))
        tv_ = vv[today_mask]; tg_ = (cl > op)[today_mask]
        if tv_.sum() > 0: upshare = float(tv_[tg_].sum() / tv_.sum())
        if n >= 8 and vv[-6:-3].mean() > 0: vtrend = float(vv[-3:].mean() / vv[-6:-3].mean())
        if not np.isnan(rvol):
            vscore = 0.55 * float(np.clip((rvol - 0.5) / 2.5, 0, 1)) + 0.30 * float(np.clip(((0.5 if np.isnan(upshare) else upshare) - 0.4) / 0.4, 0, 1)) + 0.15 * float(np.clip((1.0 if np.isnan(vtrend) else vtrend) / 1.5, 0, 1))
    vol_ok = bool((not cfg["VOL_GATE"]) or np.isnan(rvol) or rvol >= cfg["VOL_MIN_X"])
    parts = {
        "Pivot priority": (cfg["W_PRIO"], pf),
        "Candle touch": (cfg["W_TOUCH"], tf),
        "MA order": (cfg["W_MA"], 1.0 if all(c_ma) else 0.3 * sum(c_ma)),
        "MA spread": (cfg["W_SPREAD"], min(1, spread / 3.0)),
        "MA slope": (cfg["W_SLOPE"], float(np.clip(slope / 0.6, 0, 1))),
        "CPR position": (cfg["W_CPR"], 1.0 if cpr_ok else 0.0),
        "Breakout freshness": (cfg["W_FRESH"], fresh),
        "Candle strength": (cfg["W_CANDLE"], q),
    }
    if not np.isnan(rvol): parts["Volume"] = (cfg["W_VOL"], vscore)
    tw = sum(w for w, _ in parts.values()) or 1
    score = max(0, min(100, sum(w * f for w, f in parts.values()) / tw * 100))
    if not rejected: score = max(0, score - (cfg["R12_ACC_PENALTY"] if r12 else 0) - (cfg["PAIR_ACC_PENALTY"] if pair else 0))      # extra accuracy cut for the R1 + R2 double touch

    # ---- PRIME (A+) pattern: flat base + bunched MAs -> strong early breakout candle -> MAs fanning out
    def q_at(j):
        r = hi[j] - lo[j]
        if r <= 0: return 0.0
        v = 0.5 * (cl[j] - lo[j]) / r + 0.5 * min(1, abs(cl[j] - op[j]) / r / 0.6)
        return v * (0.5 if cl[j] < op[j] else 1)
    ma_arr = {i: df[f"ma{i}"].values for i in ids}
    prime_checks, prime_n = {}, 0
    if cfg["PRIME_ENABLED"] and idx >= 8:
        b0 = max(0, idx - int(cfg["PRIME_BASE_BARS"]))            # the quiet bars BEFORE the thrust (the thrust itself is not part of the base)
        rr_ = (hi[b0:idx] - lo[b0:idx]) / np.maximum(cl[b0:idx], 1e-9) * 100
        base_med = float(np.median(rr_))
        brk_rng = (hi[idx] - lo[idx]) / max(cl[idx - 1], 1e-9) * 100
        expand = brk_rng / max(base_med, 0.5)
        sp_prev = abs(ma_arr[ids[0]][idx - 1] - ma_arr[ids[3]][idx - 1]) / cl[idx - 1] * 100
        sp_prev = 99 if np.isnan(sp_prev) else sp_prev
        prime_checks = {
            f"Quiet base before the thrust (median candle {base_med:.1f}%)": bool(base_med <= cfg["PRIME_BASE_MAX_PCT"]),
            f"MAs bunched before breakout ({sp_prev:.1f}%)": bool(sp_prev <= cfg["PRIME_SQUEEZE_PCT"]),
            f"MAs fanning out ({spread / max(sp_prev, 0.3):.1f}x)": bool(spread / max(sp_prev, 0.3) >= cfg["PRIME_FAN_MULT"]),
            f"Strong expanding breakout candle (q {q_at(idx):.2f}, {expand:.1f}x base)": bool(q_at(idx) >= cfg["PRIME_BODY_Q"] and cl[idx] > op[idx] and expand >= cfg["PRIME_EXPAND_X"]),
            f"Early in session (bar {idx - first + 1})": bool(idx - first + 1 <= cfg["PRIME_MAX_BARS"]),
        }
        prime_n = sum(prime_checks.values())
    prime_core = bool(prime_n >= cfg["PRIME_MIN_CRITERIA"] and all(c_ma) and c_lvl and not rejected and fresh_ok_)
    prime = bool(prime_core and (cfg["PRIME_EXT_PCT"] == 0 or ext <= cfg["PRIME_EXT_PCT"]))          # a real prime thrust may run further above R1 than an ordinary breakout
    ext_ok_eff = bool(cfg["MAX_EXTENSION_PCT"] == 0 or ext <= cfg["MAX_EXTENSION_PCT"] or prime)
    if prime: score = min(100, score + cfg["PRIME_BONUS"])
    bo_high = float(hi[idx])
    h10_ = 0.0 if np.isnan(high10) else high10
    if cfg["REF_MODE"].startswith(("Running", "Chart high")): trigger = max(day_high, h10_)   # the chart's real high so far (frozen later, when armed)
    elif cfg["REF_MODE"].startswith("First 10 min only"): trigger = h10_ or bo_high  # fixed at 09:25
    else: trigger = max(h10_, bo_high)                                              # fixed once the R1 breakout candle has closed
    plan_px = gap_for(trigger, cfg)
    hi_day = float(hi[today_mask].max()); tt_ = cfg["R1_TOUCH_TOL_PCT"] / 100
    need_ = max(lvl, r1p) if cfg["R1_TOUCH_RULE"].startswith(("Both", "Higher")) else min(lvl, r1p)
    touch_line = f"chart high {hi_day:.2f} | today R1 {lvl:.2f} {'✔' if hi_day >= lvl * (1 - tt_) else '✘'} | yesterday R1 {r1p:.2f} {'✔' if hi_day >= r1p * (1 - tt_) else '✘'}"
    touch_ok = bool(cfg["R1_TOUCH_RULE"] == "Off" or hi_day >= need_ * (1 - tt_))           # the chart's price must have reached today's R1 or yesterday's R1
    r3_ok = bool((not cfg["NO_BUY_ABOVE_R3"]) or plan_px < r3t)                              # buying at/above today's R3 = chasing an extended move
    lot_value = gap_for(trigger, cfg) * lv["lot"]                                    # what ONE lot costs at the buy price
    lot_ok = (not cfg["MAX_LOT_VALUE"]) or lot_value <= cfg["MAX_LOT_VALUE"]
    elig = bool(lot_ok and prev_ok and wait_ok and fresh_day and all(c_ma) and c_lvl and bo_green and not rejected and not red_reject and prio_ok and fresh_ok_ and ext_ok_eff and touch_ok and r3_ok and vol_ok)
    # stars: 1 = valid breakout, +2 for P1 (+1 for P2), +1 clean candle (no double touch), +1 prime pattern  -> 5 = perfect
    stars = (1 + (2 if prio == 1 else 1 if prio == 2 else 0) + (0 if touch_both else 1) + (1 if prime else 0)) if elig else 0
    best = bool(stars == 5)
    if best: score = min(100, score + cfg["BEST_BONUS"])

    fresh_ok = age <= cfg["MAX_BREAKOUT_AGE"]
    ext_ok = ext_ok_eff
    conds = c_ma + [prev_ok, wait_ok, c_lvl, bo_green, not rejected, prio <= 2, not touch_both, not red_reject, bool(cpr_ok), fresh_ok, ext_ok, touch_ok, r3_ok, vol_ok]
    why = []
    if not lot_ok: why.append(f"1 lot costs Rs {lot_value:,.0f} - above your Rs {cfg['MAX_LOT_VALUE']:,.0f} per-lot limit")
    if not prev_ok: why.append("no previous-day lines (no trades on " + ", ".join(miss_) + ")")
    if not fresh_day: why.append("waiting for today's candles")
    elif not wait_ok: why.append(f"waiting for 3rd candle (only {n_today} closed today)")
    if not all(c_ma): why.append("MA order")
    if not c_lvl: why.append("candle body not above R1")
    if c_lvl and not bo_green: why.append("breakout candle not green")
    if rejected: why.append("today R3 below prev R1" if r3t < r1p else "R1 above prev R3")
    if not rejected and not prio_ok: why.append(("not a P1/P2/P3 case (" + rel_txt.replace("No priority case: ", "") + ")") if prio == 8 else (f"priority P{prio} lowered to P{tier} by the {pen_name} double touch at {pen_at} - you allow up to P{cfg['MAX_PRIO']}" if tier != prio else f"priority P{prio} not allowed"))
    if red_reject: why.append("red candle touched R1 + another of today's lines")
    if c_lvl and not fresh_ok: why.append(f"stale breakout ({age} bars)")
    if c_lvl and not ext_ok: why.append(f"extended {ext:.1f}%")
    if not touch_ok: why.append(f"chart never touched R1: highest {hi_day:.2f}, today R1 {lvl:.2f}, yesterday R1 {r1p:.2f} - needs {need_:.2f}")
    if not r3_ok: why.append(f"buy price {plan_px:.2f} is at/above today's R3 {r3t:.2f} (move already extended)")
    if not vol_ok: why.append(f"weak volume ({rvol:.1f}x normal, needs {cfg['VOL_MIN_X']:g}x)")
    return dict(lot=int(lv["lot"]), lot_value=round(gap_for(trigger, cfg) * lv["lot"]), lot_ok=lot_ok, prev_ok=prev_ok, n_today=n_today, r12=r12, ps1=ps1, pr1=pr1, prio=prio, tier=tier, touch_rank=trank, stars=stars, best=best, prime=prime, high10=round(high10, 2) if not np.isnan(high10) else None,
                day_high=round(day_high, 2), trigger=round(trigger, 2), prime_n=prime_n, prime_checks=prime_checks, rvol=None if np.isnan(rvol) else round(rvol, 2), upshare=None if np.isnan(upshare) else round(upshare, 2),
                vtrend=None if np.isnan(vtrend) else round(vtrend, 2), touch_ok=touch_ok, touch_line=touch_line, r3_ok=r3_ok, vol_ok=vol_ok, bo_time=f"{df['date'].iloc[idx]:%H:%M}", last_candle=f"{df['date'].iloc[-1]:%H:%M}", accuracy=round(score, 1), match=round(sum(conds) / len(conds) * 100),
                level=round(lvl, 2), prev_r1=round(r1p, 2), close=round(close, 2), rel=rel_txt, touch=touch_txt,
                age=age, ext=round(ext, 2), bo_high=round(bo_high, 2), plan_limit=gap_for(trigger, cfg),
                eligible=elig,
                note=", ".join(why), breakdown={k: (round(float(w * f), 1), w) for k, (w, f) in parts.items()})


# ----------------------------------------------------------------------------- engine
class Engine:
    def __init__(self):
        self.cfg = load_cfg(); self.cfg_ver = 0
        self.kite = None; self.mode = "PAPER"; self.user = ""
        self.lock = threading.RLock(); self._rl = threading.Lock(); self._last_call = 0.0
        self.connected = False; self.running = False; self.live_on = False
        self.halted = False; self.paused = False; self.status = "Idle"
        self.universe, self.levels, self.candles, self.last_eval, self.px = {}, {}, {}, {}, {}
        self.scan = pd.DataFrame(); self.positions = {}; self.closed = []; self.orders = []
        self.logs = []; self.traded = set(); self.alerted = set(); self._lastlog = {}
        self.real_funds = 0.0; self.real_start = 0.0; self.last_scan = None; self.day = None; self.opt = None
        self.trade_count = 0; self.hist = self.load_hist(); self.clock_hist = []; self.clock_ahead = 0.0; self._clock_ts = 0.0; self.flow = {}
        self.hist_dummy = None
        self.armed = {}; self._dirty = False; self._saved = self.read_state()
        self.zfunds = {}; self._fund_ts = 0.0; self.real_note = ""; self.sides_loaded = set(); self.levels_n = None; self.load_prog = None
        self.last_error = ""; self.cycles_done = 0; self.last_cycle_secs = 0.0; self.last_cands = 0; self.started_at = None
        self._thread = None; self._live_thread = None; self._cycling = False
        self._q_lock = threading.Lock(); self._q_last = 0.0; self.last_scan_ts = 0.0
        self._qh_lock = threading.Lock(); self._qh_last = 0.0; self._hot_shared_until = 0.0          # fast lane: its own price budget
        self._wake = threading.Event(); self.ws = None; self.ws_tokens = {}; self.ws_sub = set(); self.ws_last_tick = 0.0; self.ws_state = "off"
        self._bulk_thread = None; self._wd_thread = None; self._sr_t = 0.0; self._st_t = 0.0; self.api_key = None; self.access_token = None
        self.dh = {}; self.pc = {}; self._why = {}; self._info = {}; self.sweep_seen = {}; self._sweep_i = 0; self.sweep_last = (0, 0, 0); self.no_lines = set(); self.blocked = set(); self.overrides = {}; self.lots_override = {}; self._recheck = {}; self._gen = 0; self.scan_progress = 0.0; self._deferred = set(); self._setup_lock = threading.RLock(); self.levels_ts = ""; self.levels_day = None; self.preloading = False; self.last_universe = 0

    # ---- persistence: today's positions / trades survive restarts (use Google Drive in Colab)
    def read_state(self):
        try:
            with open(STATE_FILE) as f: d = json.load(f)
            return d if d.get("date") == str(now_ist().date()) else None
        except Exception:
            return None

    def save_state(self):
        try:
            with self.lock:
                d = dict(date=str(now_ist().date()), mode=self.mode, trade_count=self.trade_count, traded=sorted(self.traded),
                         alerted=sorted(self.alerted), blocked=sorted(self.blocked), overrides=self.overrides, lots_override=self.lots_override, positions=self.positions, closed=self.closed, orders=self.orders[-300:])
                txt = json.dumps(d, default=_js)
            with open(STATE_FILE + ".tmp", "w") as f: f.write(txt)
            os.replace(STATE_FILE + ".tmp", STATE_FILE)
        except Exception:
            pass

    def restore_state(self):
        d, self._saved = self._saved, None
        if d:
            self.blocked |= set(d.get("blocked", [])); self.overrides.update(d.get("overrides", {})); self.lots_override.update({k: int(v) for k, v in d.get("lots_override", {}).items()})
        if not d or self.positions or self.closed: return
        if d.get("mode") != self.mode:
            n = len([p for p in d["positions"].values() if p["status"] in ("OPEN", "PENDING", "EXITING")])
            if n: self.log(f"Found {n} open {d.get('mode')} position(s) from earlier today - reconnect in {d.get('mode')} mode to resume them")
            return
        self.positions, self.closed, self.orders = d["positions"], d["closed"], d["orders"]
        self.trade_count, self.traded, self.alerted = d["trade_count"], set(d["traded"]), set(d["alerted"])
        self.log(f"Restored today's session: {len(self.active())} open, {len(self.closed)} closed trades")

    # ---- journal / history
    def load_hist(self):
        try:
            h = pd.read_csv(JOURNAL_FILE)
            if "prime" not in h:
                h["prime"] = ""
                h = h.reindex(columns=HCOLS); h.to_csv(JOURNAL_FILE, index=False)   # upgrade old journal in place
            for c in HCOLS:
                if c not in h: h[c] = ""
            return h[HCOLS]
        except Exception:
            return pd.DataFrame(columns=HCOLS)

    def hist_mode(self):
        h = self.hist
        return h[h["mode"] == self.mode] if len(h) else h

    def week_start(self, d=None):
        """Start of the CURRENT trading week. On Sat/Sun it already points to the coming Monday, so 'this week' is 0."""
        d = d or now_ist().date()
        ws = d - dt.timedelta(days=d.weekday())
        return ws + dt.timedelta(days=7) if d.weekday() >= 5 else ws

    def period_net(self, since, until="9999-12-31"):
        h = self.hist_mode()
        if not len(h): return 0.0
        dd = h["date"].astype(str)
        return float(h[(dd >= str(since)) & (dd <= str(until))].net.sum())

    def base_capital(self):
        return self.cfg["PAPER_CAPITAL"] if self.mode == "PAPER" else (self.real_start or 1)

    # ---- utils
    def log(self, m):
        with self.lock:
            self.logs.insert(0, f"{now_ist():%H:%M:%S}  {m}"); self.logs = self.logs[:400]

    def err(self, where, e):
        """Remember the full error (shown on the dashboard) and log a short line."""
        self.last_error = f"{now_ist():%H:%M:%S}  {where}: {type(e).__name__}: {e}\n\n" + traceback.format_exc()
        self.log_once("err_" + where, f"ERROR in {where}: {type(e).__name__}: {e}", 15)

    http_timeout = 20

    def _with_timeout(self, f, secs=None):
        """Run a Zerodha call but never wait longer than `secs` for it - a stuck connection becomes a normal retry instead of a frozen scan."""
        secs, box = secs or self.http_timeout, {}

        def go():
            try: box["r"] = f()
            except BaseException as e: box["e"] = e
        t = threading.Thread(target=go, daemon=True); t.start(); t.join(secs)
        if t.is_alive(): raise TimeoutError(f"Zerodha did not answer within {secs:g} s (timed out)")
        if "e" in box: raise box["e"]
        return box["r"]

    def _q(self, fn, *a, **k):
        """Zerodha quote / ltp endpoints allow ~1 request per second. Every thread goes through here so calls never collide."""
        with self._q_lock:
            w = self._q_last + 1.05 - time.time()
            if w > 0: time.sleep(w)
            self._q_last = time.time()
        return self._with_timeout(lambda: fn(*a, **k), self.http_timeout + 10)

    def _qh(self, fn, *a, **k):
        """FAST lane for what matters this second (open positions, armed setups, the order book just before buying): it has its own request budget,
        so a big scan or the all-contracts refresh can never queue in front of it."""
        if time.time() < self._hot_shared_until: return self._q(fn, *a, **k)
        with self._qh_lock:
            w = self._qh_last + 1.05 - time.time()
            if w > 0: time.sleep(w)
            self._qh_last = time.time()
        try: return self._with_timeout(lambda: fn(*a, **k), self.http_timeout + 10)
        except Exception as e:
            if "too many" in str(e).lower() or "429" in str(e):
                self._hot_shared_until = time.time() + 120
                self.log_once("hot429", "Zerodha rate limit hit on the fast lane - sharing the normal lane for 2 minutes", 120)
            raise

    def log_once(self, key, m, secs=60):
        if time.time() - self._lastlog.get(key, 0) > secs:
            self._lastlog[key] = time.time(); self.log(m)

    def apply_cfg(self, new):
        new = dict(new)
        if "MAX_PRIO" in new: new["MAX_PRIO"] = min(int(new["MAX_PRIO"]), 3)          # only P1 / P2 / P3 exist
        with self.lock:
            self.cfg.update(new); self.cfg_ver += 1
        save_cfg(self.cfg); self.log("Settings updated")

    def load_sides(self):
        return ("CE", "PE") if self.cfg.get("TRACK_BOTH_SIDES", True) else self.allowed_sides()

    def allowed_sides(self):
        s = self.cfg["TRADE_SIDE"]
        return ("CE", "PE") if s == "ALL" else (s,)

    def market_open(self, now=None):
        now = now or now_ist()
        return now.weekday() < 5 and dt.time(9, 15) <= now.time() <= dt.time(15, 30)

    def entry_window(self, now=None):
        now = now or now_ist(); t = now.time()
        if self.market_open(now) and t < dt.time(9, 25): return False          # HARD RULE: no entries before 09:25
        if self.cfg["IGNORE_TIME"] and self.mode == "PAPER" and not self.market_open(now): return True   # off-hours paper testing only
        return now.weekday() < 5 and max(T(self.cfg["ENTRY_START"]), dt.time(9, 25)) <= t <= T(self.cfg["LAST_ENTRY"])

    rate_gap = 0.34                                      # Kite historical limit = 3 requests / second

    def _hist(self, tok, a, b, iv):
        for attempt in range(3):
            with self._rl:                               # space the START of calls; the calls themselves can overlap
                w = self._last_call + self.rate_gap - time.time()
                if w > 0: time.sleep(w)
                self._last_call = time.time()
            try:
                return self._with_timeout(lambda: self.kite.historical_data(tok, a, b, iv))
            except Exception as e:
                m = str(e).lower()
                if attempt == 2 or not any(k in m for k in ("too many", "429", "timeout", "timed out", "connection", "503", "502", "temporar")):
                    raise
                time.sleep(1.0 * (attempt + 1))          # throttled / network hiccup: back off and retry

    # ---- money
    def active(self): return [p for p in list(self.positions.values()) if p["status"] in ("OPEN", "PENDING", "EXITING")]
    def realised(self): return sum(c["net"] for c in self.closed)
    def unrealised(self): return sum((p["ltp"] - p["entry"]) * p["qty"] for p in self.active() if p["status"] in ("OPEN", "EXITING"))

    def funds(self):
        if self.mode == "PAPER":
            h = self.hist[self.hist["mode"] == "PAPER"]
            if self.cfg["PAPER_WEEKLY_RESET"] and len(h):                       # paper account restarts from capital every Monday
                h = h[h["date"].astype(str) >= str(self.week_start())]
            inv = sum(p["entry"] * p["qty"] for p in self.active())
            return self.cfg["PAPER_CAPITAL"] + float(h.net.sum() if len(h) else 0) - inv
        return self.real_funds

    def add_funds(self, amt):
        self.apply_cfg({"PAPER_CAPITAL": max(0, self.cfg["PAPER_CAPITAL"] + int(amt))})
        self.log(f"Paper funds {'added' if amt >= 0 else 'removed'}: Rs {abs(int(amt)):,}")

    def reset_paper(self, capital):
        try:
            if os.path.exists(JOURNAL_FILE): os.rename(JOURNAL_FILE, P(f"journal_archive_{now_ist():%Y%m%d_%H%M%S}.csv"))
        except Exception: pass
        self.hist = pd.DataFrame(columns=HCOLS); self.closed = []
        self.apply_cfg({"PAPER_CAPITAL": int(capital)}); self.log("Paper account reset")

    def entries_blocked(self):
        cfg = self.cfg
        if self.halted: return "Trading halted (daily loss kill-switch)"
        day = self.realised() + self.unrealised()
        if cfg["DAILY_PROFIT_LOCK"] and day >= cfg["DAILY_PROFIT_LOCK"]: return "Daily profit target reached - entries locked"
        if cfg["WEEKLY_LOSS_LIMIT"]:
            wk = self.period_net(self.week_start()) + self.unrealised()
            if wk <= -cfg["WEEKLY_LOSS_LIMIT"]: return "Weekly loss limit reached - entries locked"
        return ""

    # ---- connection / mode
    def connect(self, api_key, secret=None, request_token=None, access_token=None):
        self.kite = KiteConnect(api_key=api_key)
        if request_token:
            access_token = self.kite.generate_session(request_token, api_secret=secret)["access_token"]
        self.kite.set_access_token(access_token)
        self.api_key, self.access_token = api_key, access_token
        try:
            if self.ws is not None: self.ws.close()
        except Exception: pass
        self.ws, self.ws_state, self.ws_sub = None, "off", set()
        prof = self.kite.profile()
        self.connected, self.user = True, f"{prof.get('user_name')} ({prof.get('user_id')})"
        self.log(f"Connected to Zerodha as {self.user}")
        return access_token

    def fetch_funds(self):
        """Read the Zerodha equity margin. Always updates self.zfunds (live / cash / collateral / net / error)."""
        try:
            m = self.kite.margins()
            eq = m["equity"] if isinstance(m, dict) and "equity" in m else m
            av = eq.get("available", {}) or {}
            live = float(av.get("live_balance", 0) or 0)
            self.zfunds = dict(live=live, cash=float(av.get("cash", 0) or 0), collateral=float(av.get("collateral", 0) or 0),
                               net=float(eq.get("net", 0) or 0), enabled=bool(eq.get("enabled", True)), err="", ts=f"{now_ist():%H:%M:%S}")
            return live
        except Exception as e:
            self.zfunds = dict(self.zfunds or {}, err=str(e), ts=f"{now_ist():%H:%M:%S}")
            self.log_once("fundserr", f"Could not read Zerodha funds: {e}", 120)
            return None

    def maybe_refresh_funds(self, secs=20):
        if not self.connected or time.time() - self._fund_ts < secs: return
        self._fund_ts = time.time()
        v = self.fetch_funds()
        if v is not None and self.mode == "REAL": self.real_funds = v

    def set_mode(self, want):
        self.mode, self.real_note = "PAPER", ""
        if want == "REAL":
            v = self.fetch_funds()
            if v is None:
                self.real_note = f"REAL mode not started - could not read your Zerodha funds ({self.zfunds.get('err')}). Using PAPER."
            elif v < self.cfg["MIN_REAL_FUNDS"]:
                self.real_note = (f"REAL mode declined - Zerodha live balance is ₹{v:,.0f}, below the minimum ₹{self.cfg['MIN_REAL_FUNDS']:,} "
                                  f"(Settings → Capital & limits). Using PAPER.")
            else:
                self.real_funds = v
                self.mode, self.real_start = "REAL", v
        if self.real_note: self.log(self.real_note)
        self.log(f"Mode set: {self.mode}")
        self.restore_state()
        self.preload_bg()                                   # load every F&O stock's previous-day data right away
        return self.mode, self.real_note

    def switch_mode(self, want):
        """Change PAPER <-> REAL while connected (only when flat)."""
        if self.active(): return self.mode, "Close open positions before switching mode."
        if want == self.mode: self.fetch_funds(); return self.mode, ""
        self.closed, self.orders, self.positions = [], [], {}
        self._saved = None
        return self.set_mode(want)

    # ---- setup: stock list -> contracts (strike from previous-day stock high/low) -> OPTION pivots
    def load_universe(self):
        self.status = "Loading F&O universe..."
        nfo = pd.DataFrame(self.kite.instruments("NFO"))
        nfo = nfo[nfo.instrument_type.isin(["CE", "PE"]) & ~nfo.name.isin(INDICES)].copy()
        nfo["expiry"] = pd.to_datetime(nfo["expiry"]).dt.date
        nse = pd.DataFrame(self.kite.instruments("NSE"))
        nse = nse[nse.instrument_type == "EQ"].set_index("tradingsymbol")["instrument_token"]
        nfo = nfo[nfo.expiry >= now_ist().date()]
        self.opt = nfo
        names = [n for n in sorted(nfo.name.unique()) if n in nse.index]
        self.universe = {n: int(nse[n]) for n in names}
        self.log(f"{len(names)} F&O stocks in universe")

    def _daily(self, tok, today):
        d = pd.DataFrame(self._hist(tok, today - dt.timedelta(days=12), today, "day"))
        if d.empty: return d
        d["date"] = pd.to_datetime(d["date"]).dt.date
        return d[d.date < today].tail(2).reset_index(drop=True)

    def cache_path(self): return P(f"levels_cache_{now_ist().date()}_n{self.cfg['STRIKES_PER_SIDE']}_v2.pkl")

    def partial_path(self): return P(f"levels_partial_{now_ist().date()}_n{self.cfg['STRIKES_PER_SIDE']}_v2.pkl")

    def _load_stock(self, n, tok, sides, nst, today, roll):
        out = {}
        sd = self._daily(tok, today)                          # stock: ONLY used to pick the strikes
        if len(sd) < 2: return out
        sp = sd.iloc[1]
        o = self.opt[self.opt.name == n]
        exps = sorted(o.expiry.unique())
        exps = [e for e in exps if (e - today).days >= roll] or exps
        o = o[o.expiry == exps[0]]
        picks = {}
        extra = 3                                              # if a strike did not trade yesterday, fall back to the next one so no stock is missed
        if "CE" in sides: picks["CE"] = o[(o.instrument_type == "CE") & (o.strike > sp.high)].sort_values("strike").head(nst + extra)
        if "PE" in sides: picks["PE"] = o[(o.instrument_type == "PE") & (o.strike < sp.low)].sort_values("strike", ascending=False).head(nst + extra)
        for side, rows_ in picks.items():
            got = 0
            for _, r in rows_.iterrows():
                if got >= nst: break
                od = self._daily(int(r.instrument_token), today)   # OPTION's own previous two sessions
                if len(od) < 2: continue
                y, p = od.iloc[0], od.iloc[1]
                if p.date != sd.iloc[1].date or y.date != sd.iloc[0].date or p.high <= 0 or y.high <= 0: continue
                if self.cfg["REQUIRE_PREV_LINES"] and not (float(p.get("volume", 1) or 0) > 0 and float(y.get("volume", 1) or 0) > 0): continue   # a no-trade day draws no lines
                out[r.tradingsymbol] = dict(
                    stock=n, side=side, token=int(r.instrument_token), strike=float(r.strike), lot=int(r.lot_size),
                    expiry=str(exps[0]), today=pivots(p.high, p.low, p.close), prev=pivots(y.high, y.low, y.close),
                    pdh=float(p.high), pdl=float(p.low), p_date=str(p.date), y_date=str(y.date))
                got += 1
        return out

    def load_levels(self, sides=None, replace=False):
        """Load previous-day pivots for the nearest N strikes per side of EVERY F&O stock (3 requests in parallel = Kite's limit).
        Built off to the side and swapped in at the end (screens never see a half-built list), checkpointed to disk every 10 stocks
        (a restart resumes instead of starting over) and cached for the rest of the day."""
        sides = set(sides or self.load_sides()); nst = max(1, int(self.cfg["STRIKES_PER_SIDE"]))
        today, roll = now_ist().date(), self.cfg["ROLL_DAYS"]
        if self.opt is None: self.load_universe()
        self.levels_n = nst
        items = list(self.universe.items()); total, t0 = len(items), time.time()
        acc, done_set = {}, set()
        if replace:
            try: os.remove(self.partial_path())
            except Exception: pass
        else:
            try:
                with open(self.partial_path(), "rb") as f: pp = pickle.load(f)
                if pp.get("sides") == sorted(sides): acc, done_set = dict(pp["levels"]), set(pp["done"])
                if done_set: self.log(f"Resuming the option-data load: {len(done_set)} of {total} stocks were already done")
            except Exception: pass
        todo = [it for it in items if it[0] not in done_set]
        fails = []

        def job(it):
            try: return it[0], self._load_stock(it[0], it[1], sides, nst, today, roll), True
            except Exception as e:
                fails.append((it, f"{type(e).__name__}: {e}")); return it[0], {}, False

        def checkpoint():
            try:
                with open(self.partial_path() + ".tmp", "wb") as f: pickle.dump(dict(sides=sorted(sides), levels=dict(acc), done=sorted(done_set)), f)
                os.replace(self.partial_path() + ".tmp", self.partial_path())
            except Exception: pass
        base = len(done_set)
        with ThreadPoolExecutor(max_workers=3) as ex:
            for k, (n, res, ok) in enumerate(ex.map(job, todo), 1):
                acc.update(res)
                if ok: done_set.add(n)
                done = base + k; el = time.time() - t0; left = el / k * (len(todo) - k)
                self.load_prog = (done, total, left)
                self.status = f"Loading previous-day data {done}/{total} ({n}) - about {int(left // 60)} min {int(left % 60)} s left"
                if k % 10 == 0: checkpoint()
        for rnd in range(2):                                       # failed stocks: up to two more sequential tries
            if not fails: break
            again = list(fails); fails.clear()
            self.status = f"Retrying {len(again)} stock(s) that failed to load..."
            time.sleep(2)
            for it, _ in again:
                n, res, ok = job(it); acc.update(res)
                if ok: done_set.add(n)
        checkpoint()
        self.load_prog = None
        nfail = len(fails)
        self.levels = {**self.levels, **acc}                       # atomic swap
        self.levels_day, self.levels_ts = today, f"{now_ist():%H:%M}"
        self.sides_loaded |= sides
        self.log(f"Option pivots ready for {len(self.levels)} contracts / {len({v['stock'] for v in self.levels.values()})} stocks ({nst} strike(s) per side, sides {sorted(self.sides_loaded)}) in {int(time.time() - t0)}s"
                 + (f" - {nfail} stock(s) could not be loaded, e.g. {fails[0][0][0]}: {fails[0][1]}" if nfail else ""))
        if nfail > max(3, 0.1 * total) or not self.levels:
            self.log("Option data looks INCOMPLETE - using what loaded and retrying the missing stocks on the next scan.")
            self.sides_loaded -= sides                              # so the engine knows these sides still need loading
        else:
            try:
                with open(self.cache_path(), "wb") as f: pickle.dump(dict(universe=self.universe, levels=self.levels, sides=sorted(self.sides_loaded)), f)
                os.remove(self.partial_path())
            except Exception: pass

    def reload_levels(self):
        """Load today's previous-day option pivots again from Zerodha. The old data stays usable until the new data is ready."""
        if time.time() - getattr(self, "_last_reload", 0) < 600 and self.levels:
            raise RuntimeError("option data was reloaded less than 10 minutes ago - check the Log for 'level load failed' lines")
        self._last_reload = time.time()
        for fp in (self.cache_path(), self.partial_path()):
            try: os.remove(fp)
            except Exception: pass
        self.sides_loaded, self.opt = set(), None
        self.log("Reloading previous-day option data from Zerodha...")
        with self._setup_lock: self.load_levels(replace=True)
        al = self.allowed_sides()
        if not any(l["side"] in al for l in self.levels.values()):
            raise RuntimeError(f"previous-day option data could not be loaded for {'/'.join(al)} - see the Log tab for 'level load failed' lines")

    def reload_bg(self):
        try: self.reload_levels()
        except Exception as e: self.err("reload option data", e)

    def sync_clock(self, force=False):
        """How many seconds this computer's clock runs AHEAD of the exchange (from the index quote's exchange timestamp). A candle is only 'closed' on the exchange clock."""
        if not self.kite or (not force and time.time() - self._clock_ts < 30): return
        self._clock_ts = time.time()
        try:
            q = self._q(self.kite.quote, ["NSE:NIFTY 50"])["NSE:NIFTY 50"]
            ts = q.get("timestamp") or q.get("last_trade_time")
            if not ts: return
            ts = ts.replace(tzinfo=None) if getattr(ts, "tzinfo", None) is None else ts.astimezone(IST).replace(tzinfo=None)
            off = (now_ist().replace(tzinfo=None) - ts).total_seconds()
            if not (-60 < off < 120): return
            self.clock_hist = (self.clock_hist + [off])[-5:]
            self.clock_ahead = float(min(60.0, max(0.0, min(self.clock_hist) - 2.0)))
            if self.clock_ahead >= 4: self.log_once("clk", f"Clock check: this computer is {self.clock_ahead:.0f}s ahead of the exchange - candles are treated as closed only {self.clock_ahead + self.cfg['CLOSE_GRACE_SEC']:.0f}s after their end", 600)
        except Exception: pass

    def candles_for(self, sym, fresh=True):
        lv_ = self.levels.get(sym)
        if not lv_: raise RuntimeError("contract is not in the loaded list")
        tok = lv_["token"]
        for _ in range(2):
            now = now_ist()
            eff = now - dt.timedelta(seconds=self.clock_ahead + self.cfg["CLOSE_GRACE_SEC"])       # exchange-clock "now" minus a safety margin
            df = pd.DataFrame(self._hist(tok, now - dt.timedelta(days=9), now, "5minute"))
            if df.empty: raise RuntimeError("no candles")
            d = pd.to_datetime(df["date"])
            df["date"] = d.dt.tz_localize(IST) if d.dt.tz is None else d.dt.tz_convert(IST)
            df = df[df["date"] + pd.Timedelta(minutes=5) <= eff].reset_index(drop=True)   # closed candles only (a forming candle is never used)
            if not fresh or not self.market_open(now): break
            exp_last = eff.replace(second=0, microsecond=0) - dt.timedelta(minutes=eff.minute % 5 + 5)
            if len(df) and df["date"].iloc[-1] >= exp_last: break
            if len(df) and df["date"].iloc[-1] < exp_last - dt.timedelta(minutes=5): break          # did not trade for a while: nothing is "late"
            time.sleep(1.5)                                                                 # candle not published yet
        df = add_mas(df, self.cfg)
        self.candles[sym] = df
        return df

    # ---- prices (option contracts only)
    def _prices(self, chunk, hot=False):
        call = self._qh if hot else self._q
        try: return call(self.kite.ohlc, chunk)                  # last price AND today's high (used to find every chart that reached R1)
        except Exception as e:
            self.log_once("ohlcfail", f"price call with day-high failed ({type(e).__name__}) - using plain prices", 120)
            r = {}
            for j in range(0, len(chunk), 100): r.update(call(self.kite.ltp, chunk[j:j + 100]))
            return r

    def refresh_px(self, full=True):
        """full=True: every loaded contract (a few seconds).  full=False: only open positions + armed setups (fast, runs every ~2 s)."""
        al = self.load_sides()
        hot = {f"NFO:{p['symbol']}" for p in self.active()} | {f"NFO:{s}" for s in list(self.armed)}
        if full or not self.px: syms = list({f"NFO:{s}" for s, l in list(self.levels.items()) if l["side"] in al} | hot)
        else: syms = list(hot)
        if not syms:
            if full: raise RuntimeError(f"0 option contracts are loaded for {'/'.join(al)} - the previous-day option data is missing. Use the sidebar button 🔄 Reload option data.")
            return
        for k in range(0, len(syms), 500):
            for a, b in self._prices(syms[k:k + 500], hot=not full).items():
                lp = b.get("last_price")
                if lp is not None: self.px[a] = lp
                try:
                    hh = float(b["ohlc"]["high"])
                    if hh > 0: self.dh[a] = hh
                except Exception: pass
                try:
                    pc_ = float(b["ohlc"]["close"])                  # yesterday's close of the option (for the gainers list)
                    if pc_ > 0: self.pc[a] = pc_
                except Exception: pass
        if full and not any(x in self.px for x in syms[:50]):
            raise RuntimeError("Zerodha returned no prices for the option contracts (check Kite Connect market-data access and that the contract names are current).")

    def _note_flow(self, sym, q):
        try:
            b_, s_ = float(q.get("buy_quantity") or 0), float(q.get("sell_quantity") or 0)
            ratio = round(min(9.99, b_ / s_), 2) if s_ > 0 else (9.99 if b_ > 0 else None)
            self.flow[sym] = dict(ratio=ratio, buy=b_, sell=s_, vol=float(q.get("volume") or 0), oi=float(q.get("oi") or 0), ts=time.time())
        except Exception: pass

    def fetch_flow(self, syms):
        """Pending BUY vs SELL quantity (order book), day volume and open interest of the contracts that are READY - one quote call."""
        syms = list(dict.fromkeys(syms))[:300]
        if not syms or not self.kite: return
        try: q = self._q(self.kite.quote, [f"NFO:{x}" for x in syms])
        except Exception as e:
            self.log_once("flowq", f"order-book read failed: {type(e).__name__}", 300); return
        for x in syms:
            if q.get(f"NFO:{x}"): self._note_flow(x, q[f"NFO:{x}"])

    def book(self, sym):
        try:
            q = self._qh(self.kite.quote, [f"NFO:{sym}"])[f"NFO:{sym}"]
            self._note_flow(sym, q)
            return float(q["depth"]["buy"][0]["price"]), float(q["depth"]["sell"][0]["price"]), float(q.get("last_price", 0))
        except Exception:
            return 0.0, 0.0, 0.0

    # ---- trading
    def slots(self): return self.cfg["MAX_POSITIONS"] - len(self.active())

    def enter(self, sym, ev, lots=None, manual=False, ref_high=None, recheck=True):
        """Returns (ok, message). Buy price = reference high + gap."""
        cfg = self.cfg
        if not manual and recheck and cfg["RECHECK_BEFORE_BUY"]:        # the armed list can be a few minutes old: read this chart AGAIN before paying
            lv0 = self.levels.get(sym)
            if lv0:
                c_ = self._recheck.get(sym)
                if c_ and time.time() - c_[0] < 20: ok_, why_ = c_[1], c_[2]
                else:
                    try:
                        ev2 = evaluate(self.candles_for(sym), lv0, cfg)
                        self.sync_clock(True)
                        ok_ = bool(ev2 and ev2.get("eligible") and ev2["accuracy"] >= cfg["MIN_ACCURACY"] and ev2["close"] > ev2["level"]); why_ = (ev2 or {}).get("note") or "no data"
                    except Exception as e: ok_, why_ = None, f"{type(e).__name__}: {e}"
                    self._recheck[sym] = (time.time(), ok_, why_)
                if ok_ is None: return False, f"re-check could not read {sym}'s chart ({why_}) - will retry"
                if not ok_: return False, f"re-check failed: {sym} no longer qualifies on the latest closed candle ({why_})"
        with self.lock:
            lv = self.levels.get(sym)
            if not lv: return False, "Unknown contract"
            n = lv["stock"]
            if cfg["REQUIRE_PREV_LINES"] and sym in self.no_lines: return False, f"{sym} has no previous-day lines - not allowed"
            if not manual and n in self.blocked: return False, f"{n} was cancelled by you for today"
            if not self.entry_window(): return False, "Outside entry window (no entries before 09:25)"
            blk = self.entries_blocked()
            if blk: return False, blk
            if self.slots() <= 0: return False, "Max open positions reached"
            if self.trade_count >= cfg["MAX_TRADES_DAY"]: return False, f"Max {cfg['MAX_TRADES_DAY']} entries per day reached"
            if any(p["stock"] == n for p in self.active()): return False, f"{n} already active"
            if n in self.traded and not cfg["ALLOW_REENTRY"] and not manual: return False, f"{n} already traded today"
            if lv["side"] not in self.allowed_sides() and not manual: return False, f"{lv['side']} entries disabled"
            if not manual:
                nt = self.today_candle_count(sym)
                if nt is not None and nt < int(cfg["MIN_TODAY_CANDLES"]): return False, f"{sym} has only {nt} closed candle(s) today - entries start from the 3rd candle"
            bid, ask, qltp = self.book(sym)
            ltp = self.px.get(f"NFO:{sym}") or qltp
            if not ltp:
                ltp = self._q(self.kite.ltp, [f"NFO:{sym}"])[f"NFO:{sym}"]["last_price"]
            if not (cfg["MIN_PREMIUM"] <= ltp <= cfg["MAX_PREMIUM"]):
                return False, f"{sym} premium {ltp} outside {cfg['MIN_PREMIUM']}-{cfg['MAX_PREMIUM']}"
            base_ = ref_high or ev.get("trigger") or ev["bo_high"]
            if cfg["GAP_ENTRY"]:                      # buy-stop = day high + gap; the order may go a little above it, never chase further
                stop_ = gap_for(base_, cfg)
                room_ = max(cfg["ENTRY_CHASE_PCT"], cfg["LATE_ENTRY_PCT"]) if cfg["LATE_ENTRY_PCT"] else cfg["ENTRY_CHASE_PCT"]
                limit = min(tick_up(stop_ * (1 + room_ / 100)), max(tick_up(stop_), tick_up(ask or ltp)))     # the buy price itself - or, if the market already ran, the nearest price to it (max LATE_ENTRY_PCT above)
            else:
                stop_ = None; limit = gap_for(base_, cfg)
            ov_ = None if manual else self.overrides.get(sym)
            if ov_:                                   # the buy price YOU set for this contract
                stop_ = ov_; limit = min(tick_up(ov_ * (1 + cfg["ENTRY_CHASE_PCT"] / 100)), max(tick_up(ov_), tick_up(ask or ltp)))
            if not manual and cfg["MAX_LOT_VALUE"]:
                est_ = (stop_ if stop_ else ltp) * lv["lot"]
                if est_ > cfg["MAX_LOT_VALUE"]: return False, f"{sym} 1 lot costs Rs {est_:,.0f}, above your Rs {cfg['MAX_LOT_VALUE']:,.0f} per-lot limit"
            if not manual:
                if stop_ is not None and ltp < stop_ - 1e-9: return False, f"{sym} price {ltp} has not reached day high + gap ({stop_})"
                if cfg["PRIME_ONLY"] and not ev.get("prime"): return False, f"{sym} is not a PRIME setup (Prime-only is ON)"
                if ltp < ev["level"]: return False, f"{sym} fell back below R1"
                if ltp > limit: return False, f"{sym} price {ltp} already {((ltp / stop_ - 1) * 100) if stop_ else 0:.1f}% above the buy level - more than the {cfg['LATE_ENTRY_PCT']:g}% late-entry allowance"
                if ask > limit: return False, f"{sym} ask {ask} above entry limit {limit}"
                f_ = self.flow.get(sym)
                if cfg["BOOK_GATE"] and f_ and f_.get("ratio") is not None and time.time() - f_["ts"] < 30 and f_["ratio"] < cfg["BOOK_MIN_RATIO"]:
                    return False, f"{sym} order book: buyers {f_['buy']:,.0f} vs sellers {f_['sell']:,.0f} ({f_['ratio']}x) - below {cfg['BOOK_MIN_RATIO']:g}x, waiting"
                if bid > 0 and ask > 0 and (ask - bid) / ask * 100 > cfg["MAX_SPREAD_PCT"]:
                    return False, f"{sym} spread too wide ({(ask - bid) / ask * 100:.1f}%)"
            else:
                limit = max(limit, tick_up(max(ltp, ask) * 1.02))
            qty = lv["lot"] * (lots or self.lots_override.get(sym) or cfg["LOTS"])
            cost, funds = limit * qty, self.funds()
            if cost > funds: return False, f"Needs Rs {cost:,.0f}, funds Rs {funds:,.0f}"
            if cfg["MAX_CAPITAL_PER_TRADE"] and cost > cfg["MAX_CAPITAL_PER_TRADE"]:
                return False, f"Cost Rs {cost:,.0f} exceeds per-trade cap"
            pid = f"{sym}-{now_ist():%H%M%S}"
            pos = dict(id=pid, stock=n, symbol=sym, side=lv["side"], strike=lv["strike"], qty=qty, entry=limit,
                       ltp=ltp, peak=ltp, status="OPEN", entry_time=f"{now_ist():%H:%M:%S}", accuracy=ev["accuracy"],
                       prio=ev.get("prio", 0), prime=bool(ev.get("prime", False)), order_id=None, trigger=ev.get("trigger"), exit_order=None, exit_px=None, reason="", t0=time.time(),
                       cancel_sent=False, exit_t=0, exit_try=0, src="MANUAL" if manual else "AUTO", mode=self.mode)
            if self.mode == "PAPER":
                pos["entry"] = min(limit, tick_up((ask or ltp) * (1 + cfg["PAPER_SLIPPAGE_PCT"] / 100)))
            else:
                try:
                    pos["order_id"] = self.kite.place_order(variety="regular", exchange="NFO", tradingsymbol=sym,
                                                            transaction_type="BUY", quantity=qty, product="MIS",
                                                            order_type="LIMIT", price=limit)
                    pos["status"] = "PENDING"
                except Exception as e:
                    self.log(f"ORDER REJECTED {sym}: {e}"); return False, f"Order rejected: {e}"
            self.positions[pid] = pos; self.traded.add(n); self.trade_count += 1
            self.orders.append(dict(time=pos["entry_time"], symbol=sym, side="BUY", qty=qty, price=pos["entry"],
                                    limit=limit, mode=self.mode, status=pos["status"], src=pos["src"]))
            self._dirty = True; self.save_state()
            self.log(f"ENTRY {'BEST ' if ev.get('best') else 'PRIME ' if ev.get('prime') else ''}{sym} fill/limit {pos['entry']}/{limit} (fixed high {ref_high or ev.get('trigger') or ev['bo_high']}) qty {qty} P{ev.get('prio')} acc {ev['accuracy']}% [{self.mode}/{pos['src']}]")
            return True, f"Bought {sym} x{qty} @ {pos['entry']}"

    # ---- your safety switches: cancel armed / READY setups, or set your own buy price
    def _stock_of(self, sym):
        lv = self.levels.get(sym)
        return lv["stock"] if lv else sym

    def cancel_armed(self, sym):
        """Cancel one armed/READY setup AND skip that stock for the rest of the day (no other strike of it is armed either)."""
        self.armed.pop(sym, None); self.overrides.pop(sym, None); self.lots_override.pop(sym, None)
        self.blocked.add(self._stock_of(sym)); self.alerted.discard(sym)
        self.log(f"CANCELLED by you: {sym} - {self._stock_of(sym)} is skipped for today"); self.save_state()

    def cancel_all_armed(self, extra=()):
        syms = list(dict.fromkeys(list(self.armed) + list(extra)))
        for sm in syms: self.cancel_armed(sm)
        return len(syms)

    def set_lots(self, sym, n):
        """Number of lots for THIS contract only (overrides the default 'Lots per trade')."""
        n = max(1, min(100, int(n)))
        self.lots_override[sym] = n
        if sym in self.armed: self.armed[sym]["lots"] = n
        self.log(f"LOTS set by you: {sym} -> {n}"); self.save_state()
        return n

    def allow_all_again(self):
        self.blocked.clear(); self.log("Cancelled stocks are allowed again"); self.save_state()

    def set_buy_price(self, sym, price):
        """Use YOUR buy price for an armed setup (it stays until the setup is cancelled or bought)."""
        a = self.armed.get(sym)
        if not a: return False
        price = round(round(float(price) / 0.05) * 0.05, 2)
        self.overrides[sym] = price; a["stop"] = price; a["trigger"] = price; a["custom"] = True
        self.log(f"BUY PRICE set by you: {sym} -> {price}"); self.save_state()
        return True

    def today_candle_count(self, sym):
        df = self.candles.get(sym)
        if df is None or df.empty: return None
        return int((df["date"].dt.date == now_ist().date()).sum())

    def set_target(self, pid, px=None):
        """Your own target price for ONE open trade (default: only the MA exit). The MA exit and kill-switch stay active."""
        p = self.positions.get(pid)
        if not p or p["status"] != "OPEN": return "that trade is not open"
        if px is None:
            p.pop("tgt_px", None); self.save_state(); self.log(f"TARGET cleared {p['symbol']} - back to the MA exit"); return f"{p['symbol']}: target removed - the MA exit decides"
        px = tick_up(float(px)); p["tgt_px"] = px; self.save_state()
        self.log(f"TARGET set by you {p['symbol']}: exit at {px} ({(px / p['entry'] - 1) * 100:+.1f}% vs entry {p['entry']})")
        return f"{p['symbol']}: will exit when price reaches {px} ({(px / p['entry'] - 1) * 100:+.1f}%). The MA exit stays active too." + (" ⚠ price is already above it - exits on the next check." if p["ltp"] >= px else "")

    def exit(self, p, reason):
        with self.lock:
            if p["status"] != "OPEN": return
            bid, ask, _ = self.book(p["symbol"])
            ltp = self.px.get(f"NFO:{p['symbol']}", p["ltp"])
            p["reason"] = reason
            if self.mode == "PAPER":
                px = max(TICK, tick_down((bid or ltp) * (1 - self.cfg["PAPER_SLIPPAGE_PCT"] / 100)))
                self.close(p, px); status = "CLOSED"
            else:
                px = max(TICK, tick_down(ltp * (1 - self.cfg["EXIT_GAP_PCT"] / 100)))
                try:
                    p["exit_order"] = self.kite.place_order(variety="regular", exchange="NFO", tradingsymbol=p["symbol"],
                                                            transaction_type="SELL", quantity=p["qty"], product="MIS",
                                                            order_type="LIMIT", price=px)
                    p["status"], p["exit_t"], status = "EXITING", time.time(), "EXITING"
                except Exception as e:
                    self.log(f"EXIT ORDER FAILED {p['symbol']}: {e}"); return
            self.orders.append(dict(time=f"{now_ist():%H:%M:%S}", symbol=p["symbol"], side="SELL", qty=p["qty"], price=px,
                                    limit=px, mode=self.mode, status=status, src=reason))
            self.log(f"EXIT {p['symbol']} @ {px} ({reason})")

    def close(self, p, px):
        p["status"], p["exit_px"] = "CLOSED", px
        gross = round((px - p["entry"]) * p["qty"], 2)
        ch = est_charges(p["entry"], px, p["qty"])
        rec = dict(date=str(now_ist().date()), time=f"{now_ist():%H:%M:%S}", stock=p["stock"], symbol=p["symbol"], side=p["side"],
                   qty=p["qty"], entry=p["entry"], exit_px=px, gross=gross, charges=ch, net=round(gross - ch, 2),
                   entry_time=p["entry_time"], reason=p["reason"], accuracy=p["accuracy"], prio=p.get("prio", 0),
                   prime=bool(p.get("prime", False)), mode=p.get("mode", self.mode))
        self.closed.append(rec)
        self.hist = pd.concat([self.hist, pd.DataFrame([rec])[HCOLS]], ignore_index=True)
        try:
            pd.DataFrame([rec])[HCOLS].to_csv(JOURNAL_FILE, mode="a", header=not os.path.exists(JOURNAL_FILE), index=False)
        except Exception:
            pass
        self.save_state()

    def sync_real(self):
        if self.mode != "REAL": return
        try:
            od = {o["order_id"]: o for o in self.kite.orders()}
            self.maybe_refresh_funds(15)
        except Exception as e:
            self.log_once("sync", f"sync error: {e}"); return
        cfg = self.cfg
        for p in self.active():
            if p["status"] == "PENDING":
                o = od.get(p["order_id"], {}); st = o.get("status")
                if st == "COMPLETE":
                    p["status"], p["entry"] = "OPEN", o["average_price"]
                elif st in ("REJECTED", "CANCELLED"):
                    filled = int(o.get("filled_quantity", 0) or 0)
                    if filled > 0: p["status"], p["qty"], p["entry"] = "OPEN", filled, o["average_price"]
                    else: p["status"] = "CANCELLED"; self.log(f"Entry {p['symbol']} {st}: {o.get('status_message') or ''}")
                elif time.time() - p["t0"] > cfg["ENTRY_TIMEOUT"] and not p["cancel_sent"]:
                    try: self.kite.cancel_order("regular", p["order_id"]); p["cancel_sent"] = True; self.log(f"Entry {p['symbol']} timed out - cancelling")
                    except Exception as e: self.log_once("cx", f"cancel failed: {e}")
            elif p["status"] == "EXITING":
                o = od.get(p["exit_order"], {}); st = o.get("status")
                if st == "COMPLETE": self.close(p, o["average_price"])
                elif st in ("REJECTED", "CANCELLED"): p["status"] = "OPEN"; self.log(f"Exit {p['symbol']} {st} - will retry")
                elif time.time() - p["exit_t"] > cfg["EXIT_REPRICE_SEC"]:     # chase the price down until filled
                    p["exit_try"] += 1
                    gap = min(25, cfg["EXIT_GAP_PCT"] * (p["exit_try"] + 1))
                    newpx = max(TICK, tick_down(p["ltp"] * (1 - gap / 100)))
                    try: self.kite.modify_order(variety="regular", order_id=p["exit_order"], price=newpx); p["exit_t"] = time.time(); self.log(f"Re-priced exit {p['symbol']} -> {newpx}")
                    except Exception as e: self.log_once("mod", f"modify failed: {e}")

    # ---- loops
    def risk_checks(self):
        cfg = self.cfg; now = now_ist().time()
        for p in [p for p in self.active() if p["status"] == "OPEN"]:
            p["peak"] = max(p["peak"], p["ltp"])
            pnl_pct = (p["ltp"] / p["entry"] - 1) * 100
            if now >= T(cfg["SQUARE_OFF"]): self.exit(p, f"Square-off {cfg['SQUARE_OFF']}")
            elif p.get("tgt_px") and p["ltp"] >= p["tgt_px"]: self.exit(p, f"Your target {p['tgt_px']} reached")
            elif cfg["SL_PCT"] and pnl_pct <= -cfg["SL_PCT"]: self.exit(p, f"Kill-switch SL -{cfg['SL_PCT']:g}%")
            elif cfg["TARGET_PCT"] and pnl_pct >= cfg["TARGET_PCT"]: self.exit(p, f"Target {cfg['TARGET_PCT']}%")
            elif cfg["TRAIL_ON_PCT"] and (p["peak"] / p["entry"] - 1) * 100 >= cfg["TRAIL_ON_PCT"] \
                    and p["ltp"] <= p["peak"] * (1 - cfg["TRAIL_GAP_PCT"] / 100):
                self.exit(p, f"Trailing {cfg['TRAIL_GAP_PCT']}% from peak")
        if cfg["MAX_DAILY_LOSS"] and not self.halted and self.realised() + self.unrealised() <= -cfg["MAX_DAILY_LOSS"]:
            self.halted = True; self.log(f"KILL-SWITCH: daily loss limit Rs {cfg['MAX_DAILY_LOSS']} hit - squaring off")
            self.square_all("Daily loss kill-switch")

    def check_triggers(self):
        """AUTO: an armed setup is bought only when the option breaks ABOVE its day high (>= initial 10-min high)
        and is trading at that high - this confirms momentum before we pay up."""
        cfg = self.cfg
        if cfg["EXEC_MODE"] != "AUTO" or cfg["ENTRY_TRIGGER"] != "Day high break" or not self.armed or self.paused: return
        if not self.entry_window() or self.slots() <= 0 or self.trade_count >= cfg["MAX_TRADES_DAY"]: return
        gap_mode = bool(cfg["GAP_ENTRY"])
        if gap_mode: hit = [s for s, a in list(self.armed.items()) if (self.px.get(f"NFO:{s}") or 0) >= a.get("stop", a["trigger"]) > 0]
        else: hit = [s for s, a in list(self.armed.items()) if (self.px.get(f"NFO:{s}") or 0) > a["trigger"]]
        if not hit: return
        q = {}
        if not gap_mode:
            try:
                q = self._qh(self.kite.quote, [f"NFO:{s}" for s in hit])
            except Exception as e:
                self.log_once("trigq", f"trigger quote failed: {e}"); return
        for s in sorted(hit, key=lambda x: self.armed[x]["rank"]):
            if s not in self.armed or self.slots() <= 0: continue
            a, ltp = self.armed[s], self.px.get(f"NFO:{s}") or 0
            if gap_mode: ref = a.get("anchor", a["trigger"])                     # fixed reference high; buy level = this + gap
            elif not cfg["REF_MODE"].startswith("Running"): ref = a.get("anchor", a["trigger"])   # fixed reference, buy on its break
            else:
                try: live_high = float(q[f"NFO:{s}"]["ohlc"]["high"])
                except Exception: live_high = a["trigger"]
                ref = max(live_high, a["trigger"])
                if ltp < ref * (1 - cfg["DAYHIGH_TOL_PCT"] / 100): continue      # pulled back from the high - wait for a fresh high
            ok, msg = self.enter(s, a["ev"], ref_high=ref)
            if ok or "already active" in msg or "already traded" in msg: self.armed.pop(s, None)
            elif "re-check failed" in msg or "per-lot limit" in msg:
                self.armed.pop(s, None); self.log_once(f"dis{s}", f"DISARMED {s}: {msg}", 300)
            elif not any(x in msg for x in ("Max", "halted", "locked")):
                self.log_once(f"trg{s}", f"TRIGGER {s} @ {ltp} (day high {ref}) not taken: {msg}", 90)

    def live_loop(self):
        """The trading heartbeat: its own thread, never waits for the scanner or the screen. Live ticks (websocket) wake it instantly; otherwise it polls
        the few contracts that matter (open positions + armed setups) about once a second on the fast lane."""
        self.live_on = True
        while self.running or self.active():
            try:
                if self.levels or self.active():
                    if not self.px: self.refresh_px(full=True)
                    elif not self.ws_fresh(): self.refresh_px(full=False)
                for p in self.active(): p["ltp"] = self.px.get(f"NFO:{p['symbol']}", p["ltp"])
                if time.time() - self._sr_t > 1.5: self._sr_t = time.time(); self.sync_clock(); self.sync_real()
                self.risk_checks(); self.check_triggers()
                if self.positions and time.time() - self._st_t > 10: self._st_t = time.time(); self.save_state()
                self.ws_update_subs()
            except Exception as e:
                self.err("price/risk loop", e)
            self._wake.wait(1.0); self._wake.clear(); time.sleep(0.05)
        self.live_on = False

    def bulk_loop(self):
        """Keeps the prices / day-highs of ALL contracts fresh in its own thread, so this slower job can never delay a trigger or an exit."""
        while self.running or self.active():
            t0 = time.time()
            try:
                if self.levels and not self._cycling: self.refresh_px(full=True)
            except Exception as e:
                self.log_once("bulkpx", f"all-contracts price refresh: {type(e).__name__}: {str(e)[:100]}", 120)
            while time.time() - t0 < 10:
                if not (self.running or self.active()): return
                time.sleep(1)

    def start_watchdog(self):
        """Server-side guard: restarts a stopped engine thread even when nobody has the page open."""
        if self._wd_thread is not None and self._wd_thread.is_alive(): return
        def go():
            while True:
                time.sleep(15)
                try:
                    if self.running: self.ensure_alive()
                    elif self.active(): self.start_live()
                except Exception: pass
        self._wd_thread = threading.Thread(target=go, daemon=True); self._wd_thread.start()

    # ---- live ticks (Zerodha websocket): only for open positions + armed setups
    def ws_fresh(self): return self.ws is not None and self.ws_state == "connected" and time.time() - self.ws_last_tick < 4

    def _on_ticks(self, ws, ticks):
        for t in ticks:
            sym = self.ws_tokens.get(t.get("instrument_token"))
            if not sym: continue
            a = f"NFO:{sym}"
            lp = t.get("last_price")
            if lp: self.px[a] = lp
            try:
                hh = float(t["ohlc"]["high"])
                if hh > 0: self.dh[a] = hh
            except Exception: pass
        self.ws_last_tick = time.time(); self._wake.set()

    def ws_start(self):
        if not self.cfg.get("USE_WEBSOCKET", True) or self.ws is not None or not (self.api_key and self.access_token): return
        try:
            from kiteconnect import KiteTicker
            ws = KiteTicker(self.api_key, self.access_token)
            ws.on_ticks = self._on_ticks
            def on_connect(w, resp): self.ws_state = "connected"; self.ws_sub = set(); self.log_once("wsok", "Live price stream connected", 600)
            def on_close(w, code, reason): self.ws_state = "closed"
            def on_error(w, code, reason): self.ws_state = "error"; self.log_once("wserr", f"Live price stream error {code}: {reason} - polling instead", 300)
            ws.on_connect, ws.on_close, ws.on_error = on_connect, on_close, on_error
            ws.connect(threaded=True); self.ws = ws; self.ws_state = "connecting"
        except Exception as e:
            self.log_once("wsfail", f"Live price stream not started ({type(e).__name__}) - polling instead", 600)

    def ws_update_subs(self):
        if self.ws is None or self.ws_state != "connected": return
        want = {}
        for sym in [p["symbol"] for p in self.active()] + list(self.armed):
            lv = self.levels.get(sym)
            if lv: want[int(lv["token"])] = sym
        try:
            self.ws_tokens.update(want)
            new, old = set(want) - self.ws_sub, self.ws_sub - set(want)
            if new: self.ws.subscribe(list(new)); self.ws.set_mode(self.ws.MODE_QUOTE, list(new))
            if old: self.ws.unsubscribe(list(old))
            self.ws_sub = set(want)
        except Exception as e:
            self.log_once("wssub", f"stream subscribe: {type(e).__name__}", 300)

    def cycle(self, gen=None):
        cfg = self.cfg
        self.status = "Scan: checking open positions..."
        # 1) STRICT exit: option's 5m candle closed below its exit MA (13) -> sell immediately
        if cfg["EXIT_ON_MA"]:
            for p in [p for p in self.active() if p["status"] == "OPEN"]:
                for attempt in range(3):
                    try:
                        if exit_signal(self.candles_for(p["symbol"]), cfg):
                            xt = cfg["MA_TYPE"] if cfg["EXIT_MA_TYPE"] == "Same as entry" else cfg["EXIT_MA_TYPE"]
                            self.exit(p, f"5m {cfg['EXIT_CONDITION'].lower()} {cfg['EXIT_MA']} {xt}")
                        break
                    except Exception as e:
                        self.log(f"exit check {p['symbol']} (try {attempt + 1}): {e}"); time.sleep(1.5)
        # 2a) make sure every enabled side (and the chosen number of strikes) is loaded
        if self.levels_n is not None and self.levels_n != cfg["STRIKES_PER_SIDE"]:
            keep = {p["symbol"] for p in self.active()}
            self.levels = {k: v for k, v in self.levels.items() if k in keep}; self.sides_loaded = set(); self.px = {}
        miss = set(self.load_sides()) - self.sides_loaded
        if miss:
            try: self.load_levels(miss)
            except Exception as e: self.log(f"level load failed: {e}")
        if not any(l["side"] in self.allowed_sides() for l in self.levels.values()):
            self.reload_levels()                                       # nothing usable loaded (or a bad cache) - start fresh
        # 2) scan option charts. A contract can only break out above R1 if it has traded up to R1 today (day high) or is within
        #    PREFILTER_PCT of it, so every such chart is re-read on EVERY scan. Prices + day highs of ALL contracts come from 2-3 cheap calls.
        self.status = "Scan: reading option prices..."
        pxe = ""
        for attempt in range(3):
            try: self.refresh_px(full=True); pxe = ""; break
            except Exception as e:
                pxe = f"{type(e).__name__}: {e}"; self.err("price refresh", e); time.sleep(2)
        if pxe and not self.px: raise RuntimeError("could not read option prices - " + pxe)
        levels = self.levels                                          # replaced as a whole, never edited in place -> safe to read here
        pre, al = cfg["PREFILTER_PCT"] / 100, self.allowed_sides()
        sides_all = set(self.load_sides())
        hot = {p["symbol"] for p in self.active()} | set(self.armed)
        cands, reached_syms, rest = [], set(), []
        for sym, lv in levels.items():
            if lv["side"] not in sides_all or sym in self.no_lines: continue
            r1 = lv["today"]["R1"]; sp = self.px.get(f"NFO:{sym}"); dh = self.dh.get(f"NFO:{sym}", 0)
            reached = dh >= r1 * (1 - cfg["TOUCH_TOL_PCT"] / 100)
            if reached: reached_syms.add(sym)
            if lv["side"] in al and (sym in hot or reached or sp is None or sp >= r1 * (1 - pre)):
                cands.append((3 if sym in hot else 2 if sym in self._deferred else 1 if reached else 0, sp / r1 if sp else 9, sym))
            else: rest.append((reached, sym))                       # other side / far below R1: read after the priority charts (sweep)
        self.last_universe = sum(1 for v in levels.values() if v["side"] in sides_all)
        cands = [c[2] for c in sorted(cands, reverse=True)[:cfg["MAX_SCAN_CANDIDATES"]]]
        if cfg["MAX_LOT_VALUE"] and cfg["ONE_PER_STOCK"]:       # a strike that touched R1 may be too expensive per lot -> also read the stock's other strikes so the next one can take over
            keys_ = {(levels[x]["stock"], levels[x]["side"]) for x in cands if x in reached_syms}
            cs_ = set(cands)
            cands += [sy for sy, l_ in levels.items() if (l_["stock"], l_["side"]) in keys_ and sy not in cs_ and sy not in self.no_lines and l_["side"] in al]
        cs2_ = set(cands)
        sweep_hi = [sy for r_, sy in rest if r_ and sy not in cs2_]
        sweep_lo = [sy for r_, sy in rest if not r_ and sy not in cs2_]
        self.last_cands = len(cands)
        rows, cnt = [], [0]
        deadline = time.time() + max(30, cfg["SCAN_BUDGET_SEC"])

        def fetch(sym):
            if time.time() > deadline: return sym, None, "deferred"           # out of time: this chart goes FIRST in the next scan
            try: r = sym, self.candles_for(sym), None
            except Exception as e: r = sym, None, e
            cnt[0] += 1; self.scan_progress = time.time(); self.status = f"Scan: reading option charts {cnt[0]}/{len(cands)}..."
            return r
        with ThreadPoolExecutor(max_workers=3) as ex:
            fetched = list(ex.map(fetch, cands))
        if gen is not None and gen != self._gen: return False          # a newer scan took over - drop this one's results
        self._deferred = {sym for sym, _, err in fetched if err == "deferred"}
        if self._deferred: self.log_once("deferred", f"{len(self._deferred)} chart(s) did not fit in this scan's time budget - they are read first in the next scan", 120)
        n_fail, first_err = 0, ""
        for k, (sym, cdf, err) in enumerate(fetched):
            if err == "deferred": continue
            self.status = f"Scanning {sym} ({k + 1}/{len(cands)})"
            try:
                if err: raise err
                lv = levels[sym]
                ev = evaluate(cdf, lv, cfg)
                if ev and not ev.get("prev_ok", True):
                    self.no_lines.add(sym); self.last_eval.pop(sym, None)
                    self.log_once("noline_" + sym, f"{sym} ignored: {ev['note']}", 3600); continue
                if ev:
                    self.last_eval[sym] = ev
                    rows.append({**{k_: v for k_, v in ev.items() if k_ not in ("breakdown", "prime_checks")}, "contract": sym,
                                 "stock": lv["stock"], "side": lv["side"]})
            except Exception as e:
                n_fail += 1; first_err = first_err or f"{sym}: {e}"
                self.log_once(f"scan_{sym}", f"scan {sym}: {e}", 300)
        if cands and n_fail >= max(5, 0.5 * (len(cands) - len(self._deferred))):
            raise RuntimeError(f"{n_fail} of {len(cands)} option charts could not be read (e.g. {first_err}) - retrying in 10 s")
        df = pd.DataFrame(rows)
        if not df.empty:
            df["book_ratio"] = np.nan; df["day_vol"] = np.nan
            try:
                el_ = df[df.eligible.astype(bool)]
                if len(el_):
                    self.fetch_flow(list(el_.contract))
                    for i_, c_ in el_.contract.items():
                        f_ = self.flow.get(c_)
                        if f_ and f_.get("ratio") is not None: df.at[i_, "book_ratio"] = f_["ratio"]; df.at[i_, "day_vol"] = f_["vol"]
                if cfg["BOOK_GATE"]:
                    bad_ = df.eligible.astype(bool) & df.book_ratio.notna() & (df.book_ratio < cfg["BOOK_MIN_RATIO"])
                    if bad_.any():
                        df.loc[bad_, "eligible"] = False
                        df.loc[bad_, "note"] = (df.loc[bad_, "note"].astype(str) + ", order book: more sellers than buyers").str.strip(", ")
            except Exception as e_: self.log_once("flowdf", f"order-book step: {type(e_).__name__}: {e_}", 300)
            df["flow"] = (df.rvol.fillna(0) >= 1.5).astype(int) + (df.book_ratio.fillna(0) >= 1.2).astype(int) + (df.upshare.fillna(0) >= 0.6).astype(int)      # 0-3: volume surge, buyers in the book, buyers on the chart
            off_ = ~df.side.isin(self.allowed_sides())                       # contracts of the side you do not trade: shown for information only
            if off_.any():
                df.loc[off_, "eligible"] = False
                df.loc[off_, "note"] = (df.loc[off_, "note"].astype(str) + f", {cfg['TRADE_SIDE']}-only mode: this side is not traded").str.strip(", ")
            df["status"] = np.where(df.eligible & (df.accuracy >= cfg["MIN_ACCURACY"]), "READY", "WATCH")
            df["srank"] = df["contract"].map(self.strike_ranks()).fillna(9).astype(int)
            cnt_ = df.groupby("stock")["contract"].transform("count")
            df["alt"] = (cnt_ - 1).astype(int)
            df["strike_note"] = ""
            if cfg["ONE_PER_STOCK"]:       # a stock appears ONCE: valid setups first, then best accuracy with a small bonus for the nearest strike
                df["_pick"] = df["accuracy"] - 1.5 * df["srank"]
                if cfg["MAX_LOT_VALUE"] and "lot_ok" in df:      # nearer strike(s) too expensive per lot -> the next strike that passes every rule is used instead
                    bl_ = df[~df.lot_ok.astype(bool)].groupby("stock")["srank"].min()
                    nb_ = df.apply(lambda r_: r_["stock"] in bl_.index and r_["srank"] > bl_[r_["stock"]], axis=1)
                    df.loc[nb_, "strike_note"] = f"nearer strike costs over Rs {cfg['MAX_LOT_VALUE']:,.0f}/lot - next strike used"
                df = df.sort_values(["eligible", "_pick"], ascending=[False, False]).drop_duplicates("stock", keep="first").drop(columns="_pick")
            if cfg["STRICT_PRIORITY"]:       # perfect (5-star) first, then pivot tier (touching both lines = one tier lower), then accuracy
                df = df.sort_values(["eligible", "best", "tier", "touch_rank", "prime", "flow", "accuracy"], ascending=[False, False, True, True, False, False, False])
            else:
                df = df.sort_values(["eligible", "best", "accuracy"], ascending=False)
            df = df.reset_index(drop=True)
            if self.blocked:
                mb_ = df.stock.isin(self.blocked)
                df.loc[mb_, "status"] = "WATCH"; df.loc[mb_, "note"] = "Cancelled by you today"
        with self.lock: self.scan, self.last_scan = df, now_ist()
        # 3) entries: ARM the READY setups (AUTO buys when price breaks the day high), or signal (MANUAL)
        ready = df[df.status == "READY"] if not df.empty else df
        if not ready.empty and cfg["PRIME_ONLY"]: ready = ready[ready.prime]
        new_armed = {}
        if not ready.empty and self.entry_window() and not self.paused:
            for rank, (_, ev) in enumerate(ready.iterrows()):
                sym, evd = ev["contract"], ev.to_dict()
                if cfg["EXEC_MODE"] == "AUTO":
                    if cfg["ENTRY_TRIGGER"] == "Immediately":
                        if self.slots() <= 0 or self.trade_count >= cfg["MAX_TRADES_DAY"]: break
                        ok, msg = self.enter(sym, evd, recheck=False)
                        if not ok and "already" not in msg: self.log_once(f"skip{sym}", f"SKIP {sym}: {msg}", 120)
                    else:
                        prev_a = self.armed.get(sym)           # day high when first armed (live, incl. the forming candle); it only moves up with new CLOSED-candle highs
                        same_bo = bool(prev_a) and abs(float(prev_a["ev"].get("bo_high", 0)) - float(ev["bo_high"])) < 1e-9
                        if cfg["REF_MODE"].startswith("Chart high"):      # the chart's highest high at the moment of arming (live candle included) - frozen
                            anchor = prev_a["anchor"] if same_bo else max(float(ev["trigger"]), float(self.dh.get(f"NFO:{sym}", 0) or 0))
                        elif cfg["REF_MODE"].startswith("Running"):
                            anchor = max(float(ev["trigger"]), prev_a["anchor"] if prev_a else float(self.dh.get(f"NFO:{sym}", 0) or 0))
                        else:
                            anchor = float(ev["trigger"])         # FIXED: first-10-min high / R1 breakout-candle high - live prices never move it
                        stop = gap_for(anchor, cfg) if cfg["GAP_ENTRY"] else anchor
                        ov = self.overrides.get(sym)
                        if ov: stop = ov
                        new_armed[sym] = dict(ev=evd, trigger=(ov or float(ev["trigger"])), anchor=anchor, stop=stop, custom=bool(ov), rank=rank, since=self.armed.get(sym, {}).get("since", f"{now_ist():%H:%M:%S}"))
                        if sym not in self.armed:
                            self.log(f"ARMED {'BEST ' if ev['best'] else 'PRIME ' if ev['prime'] else ''}{sym} P{ev['prio']} acc {ev['accuracy']}% - fixed high {anchor:g} (R1 touch: {ev['touch_line']}; 10-min high {ev['high10']}, breakout candle {ev['bo_time']} closed above R1 {ev['level']}, last closed candle {ev['last_candle']}; volume {ev.get('rvol')}x normal, buy/sell book {ev.get('book_ratio')}) -> buys when price reaches {stop:g}" + (" (high + gap)" if cfg["GAP_ENTRY"] else ""))
                elif sym not in self.alerted:
                    self.alerted.add(sym); self.log(f"SIGNAL {'PRIME ' if ev['prime'] else ''}{sym} P{ev['prio']} acc {ev['accuracy']}% - waiting for manual BUY")
        self.armed = new_armed
        # signal log (eligible setups only) - for review / backtesting
        try:
            if not df.empty and df.eligible.any():
                lg = df[df.eligible][["contract", "stock", "side", "status", "stars", "best", "prime", "prime_n", "prio", "tier", "accuracy", "level", "prev_r1",
                                      "high10", "day_high", "trigger", "plan_limit", "close", "age", "ext", "rel", "touch", "rvol", "upshare", "vtrend", "book_ratio", "day_vol", "flow"]].copy()
                lg.insert(0, "time", f"{now_ist():%H:%M:%S}"); lg.insert(0, "date", str(now_ist().date()))
                lg.to_csv(SIGNAL_LOG, mode="a", header=not os.path.exists(SIGNAL_LOG), index=False)
        except Exception:
            pass
        sw_n = 0
        if cfg["SCAN_ALL"] and (sweep_hi or sweep_lo) and not (gen is not None and gen != self._gen):
            try: sw_n = self._sweep(sweep_hi, sweep_lo)
            except Exception as e_: self.log_once("sweep", f"sweep: {type(e_).__name__}: {e_}", 300)
        self.sweep_last = (len(cands), sw_n, len(sweep_hi) + len(sweep_lo))
        try: self.refresh_why(25)
        except Exception as e_: self.log_once("why", f"analysis: {type(e_).__name__}: {e_}", 300)
        self.status = f"Idle - last scan {self.last_scan:%H:%M:%S}, {len(cands)} priority + {sw_n} sweep option charts checked"
        self.log(f"Scan #{self.cycles_done + 1}: {len(cands)} option charts read (of {self.last_universe} contracts loaded) -> {len(df)} stock(s) listed, "
                 f"{int((df.status == 'READY').sum()) if not df.empty else 0} READY, {len(self.armed)} armed, {time.time() - self.last_scan_ts:.0f}s")

    def _sweep(self, hi, lo):
        """Re-read the option charts that were NOT in the priority list (other side / not near R1): charts that touched R1 first, then the rest in rotation."""
        cfg = self.cfg; deadline = time.time() + max(10, cfg["SWEEP_BUDGET_SEC"])
        lo = sorted(lo); k = self._sweep_i % len(lo) if lo else 0
        order = list(hi) + lo[k:] + lo[:k]; hi_set = set(hi); cnt = [0]

        def fetch(sym):
            if time.time() > deadline: return sym, None, "skip"
            try: r = sym, self.candles_for(sym, fresh=False), None
            except Exception as e: r = sym, None, e
            cnt[0] += 1; self.scan_progress = time.time(); self.status = f"Sweep: re-reading the other option charts {cnt[0]}/{len(order)}..."
            return r
        with ThreadPoolExecutor(max_workers=3) as ex: res = list(ex.map(fetch, order))
        n = lo_done = 0
        for sym, cdf, err in res:
            if err is not None: continue
            n += 1; lo_done += 0 if sym in hi_set else 1
            self.sweep_seen[sym] = time.time()
            try:
                ev = evaluate(cdf, self.levels[sym], cfg)
                if ev and ev.get("prev_ok", True): self.last_eval[sym] = ev
            except Exception: pass
        self._sweep_i = (k + lo_done) % max(1, len(lo))
        return n

    def refresh_why(self, budget=25):
        """Background analysis of every chart read today (cached per candle count): feeds Top Gainers and Missed Entries."""
        t0 = time.time()
        for sym in list(self.candles):
            if time.time() - t0 > budget: break
            try: self.replay_info(sym)
            except Exception: pass

    def replay(self, sym):
        i_ = self.replay_info(sym)
        return i_["msg"] if i_ else "Chart never read by the scanner today (it did not come near its R1 while scanning)"

    def replay_info(self, sym):
        """Replay today's chart candle by candle with the CURRENT rules. Returns the facts + the exact reason the algo did / did not enter."""
        df, lv = self.candles.get(sym), self.levels.get(sym)
        if df is None or lv is None or len(df) < 8: return None
        key = (sym, len(df), self.cfg_ver)
        hit = self._why.get(key)
        if hit: self._info[sym] = hit; return hit
        cfg, lvl = self.cfg, lv["today"]["R1"]
        day = df["date"].dt.date; today = day.iloc[-1]
        ks = [i for i in range(len(df)) if day.iloc[i] == today]
        hi_, dts = df["high"].values, df["date"]
        body = np.maximum(df["open"].values, df["close"].values) if cfg["BREAKOUT_RULE"] == "Body above R1" else df["close"].values
        first_cross = next((k for k in ks if body[k] > lvl), None)
        info = dict(sym=sym, p=None, rvol=None, stock=lv["stock"], side=lv["side"], first_cross=None, valid_at=None, buy=None, reached=False, reach_at=None, peak=None, gain=0.0, valid=False, msg="")
        if first_cross is None:
            info["msg"] = f"❌ No 5-min candle ever closed above R1 {lvl:.2f} (highest close {df['close'].values[ks].max():.2f})"
        else:
            first_ok, cross_ev, tally, p_best = None, None, {}, None
            for k in ks:
                if k < first_cross: continue
                try: ev = evaluate(df.iloc[:k + 1], lv, cfg)
                except Exception: continue
                if not ev: continue
                if k == first_cross: cross_ev = ev
                if ev["close"] > ev["level"]:
                    rk_ = (1 if ev["prime"] else 0, ev["prime_n"], ev["accuracy"])
                    if p_best is None or rk_[0] > p_best[1][0] or (rk_[0] == 0 == p_best[1][0] and rk_ > p_best[1]): p_best = (k, rk_, ev)
                if first_ok is None and ev["eligible"] and ev["accuracy"] >= cfg["MIN_ACCURACY"]: first_ok = (k, ev)
                if not ev["eligible"]:
                    for r_ in str(ev.get("note", "")).split(", "):
                        r_ = r_.split(" (")[0] if r_.startswith("not a P1") else "1 lot costs more than your per-lot limit" if r_.startswith("1 lot costs") else r_
                        if r_ and not r_.startswith(("stale breakout", "extended")): tally[r_] = tally.get(r_, 0) + 1
            tm = lambda k: f"{dts.iloc[k]:%H:%M}"
            info["first_cross"] = tm(first_cross)
            if p_best:
                kp, _, evp = p_best; bp = float(evp["plan_limit"])
                jp = next((j for j in range(kp + 1, len(df)) if hi_[j] >= bp), None)
                pk_ = float(hi_[jp:].max()) if jp is not None else None
                info["p"] = dict(at=tm(kp), n=int(evp["prime_n"]), prime=bool(evp["prime"]), acc=evp["accuracy"], prio=evp["prio"], tier=evp["tier"], stars=evp["stars"], elig=bool(evp["eligible"]),
                                 note=evp["note"], buy=bp, reached=jp is not None, reach_at=tm(jp) if jp is not None else None, peak=pk_, gain=round((pk_ / bp - 1) * 100, 1) if pk_ else 0.0,
                                 checks=dict(evp["prime_checks"]), touch=evp["touch"], rvol=evp.get("rvol"), upshare=evp.get("upshare"))
            k0, ev0 = first_ok if first_ok else (first_cross, cross_ev)
            if ev0:
                buy = float(ev0["plan_limit"]); info["buy"] = buy; info["rvol"] = ev0.get("rvol")
                jr = next((j for j in range(k0 + 1, len(df)) if hi_[j] >= buy), None)
                if jr is not None:
                    pk = float(hi_[jr:].max()); info.update(reached=True, reach_at=tm(jr), peak=pk, gain=round((pk / buy - 1) * 100, 1))
            if first_ok:
                k, ev = first_ok; info.update(valid=True, valid_at=tm(k))
                info["msg"] = f"✅ VALID setup from {tm(k)} (accuracy {ev['accuracy']}%, buy at {ev['plan_limit']}). " + (
                    f"Price reached the buy level at {info['reach_at']} and peaked {info['peak']:.2f} (+{info['gain']}%), so an entry was possible - check the Log for why it was not taken (algo stopped/paused, max positions or entries reached, or another strike of this stock)." if info["reached"]
                    else "Price never rose to the buy level, so no entry was triggered.")
            else:
                top = sorted(tally.items(), key=lambda kv: -kv[1])[:3]
                info["msg"] = (f"❌ Closed above R1 first at {tm(first_cross)}, but blocked: {cross_ev['note'] if cross_ev else 'not enough candles to score it yet'}"
                               + (f" | never fixed during the day: {', '.join(f'{r_} ({c_}x)' for r_, c_ in top)}" if top else "")
                               + (f" | it then reached {info['peak']:.2f} (+{info['gain']}% from the buy level)" if info["reached"] else ""))
        if len(self._why) > 4000: self._why.clear()
        self._why[key] = info; self._info[sym] = info
        return info

    def missed(self, side="All", min_gain=20.0, n=50):
        """Charts that gave a good move but were not bought, each with the exact reason."""
        bought = {o.get("symbol") for o in list(self.orders) if o.get("side") == "BUY"}
        rows = []
        for sym, i_ in list(self._info.items()):
            if not i_ or not i_.get("reached") or i_["gain"] < min_gain or sym in bought: continue
            if side != "All" and i_["side"] != side: continue
            lv = self.levels.get(sym) or {}
            if i_["valid"]:
                if i_["side"] not in self.allowed_sides(): why = f"Trade side is {self.cfg['TRADE_SIDE']} - {i_['side']} entries are switched off"
                elif i_["stock"] in self.traded: why = "Another strike of this stock was already traded today"
                else: why = i_["msg"].split(". ", 1)[-1] if ". " in i_["msg"] else i_["msg"]
            else: why = i_["msg"].replace("❌ ", "")
            rows.append({"Stock": i_["stock"], "Contract": sym, "Side": i_["side"], "Strike": lv.get("strike"), "Closed above R1 at": i_["first_cross"], "Valid from": i_["valid_at"] or "never",
                         "Buy level": round(i_["buy"], 2), "Reached at": i_["reach_at"], "Peak": round(i_["peak"], 2), "Potential gain %": i_["gain"], "Volume ×": i_.get("rvol"),
                         "1 lot ₹": round(i_["buy"] * lv.get("lot", 0)), "Exact reason it was missed": why})
        if not rows: return pd.DataFrame()
        d = pd.DataFrame(rows).sort_values("Potential gain %", ascending=False).head(int(n)).reset_index(drop=True)
        d.insert(0, "#", d.index + 1)
        return d

    def prime_today(self, side="All", level="Prime only", n=100, sort="Best first"):
        """Every chart that made a prime (or near-prime) breakout today - CE, PE or both - with what the algo did about it."""
        bought_ = {o.get("symbol") for o in list(self.orders) if o.get("side") == "BUY"}
        rows = []
        for sym, i_ in list(self._info.items()):
            p = (i_ or {}).get("p")
            if not p: continue
            if side != "All" and i_["side"] != side: continue
            if level.startswith("Prime") and not p["prime"]: continue
            if level.startswith("Near") and p["n"] < 3: continue
            lv = self.levels.get(sym) or {}
            if sym in bought_: st_ = "✅ BOUGHT"
            elif p["elig"]:
                if i_["side"] not in self.allowed_sides(): st_ = f"Valid - but {i_['side']} entries are switched off (Trade side = {self.cfg['TRADE_SIDE']})"
                elif i_["stock"] in self.traded: st_ = "Valid - another strike of this stock was traded"
                elif not p["reached"]: st_ = "Valid - price never rose to the buy level"
                else: st_ = "Valid - not taken (algo stopped/paused, limits reached or another entry took the slot) - see Log"
            else: st_ = "⛔ " + (p["note"] or "blocked")
            rows.append({"Stock": i_["stock"], "Contract": sym, "Side": i_["side"], "Strike": lv.get("strike"), "Prime": "⭐ PRIME" if p["prime"] else "near", "Criteria": f"{p['n']}/5",
                         "Priority": f"P{p['prio']}" + (f"→P{p['tier']}" if p["tier"] != p["prio"] else "") if p["prio"] in (1, 2, 3) else "–", "Stars": "⭐" * int(p["stars"]), "Accuracy %": p["acc"], "Prime at": p["at"],
                         "Buy level": round(p["buy"], 2), "Reached at": p["reach_at"], "Peak": round(p["peak"], 2) if p["peak"] else None, "Potential gain %": p["gain"], "Volume ×": p.get("rvol"), "Buying share": p.get("upshare"),
                         "1 lot ₹": round(p["buy"] * lv.get("lot", 0)), "Candle touch": p["touch"], "Passed": ", ".join(k.split(" (")[0] for k, v in p["checks"].items() if v) or "–",
                         "Missing": ", ".join(k.split(" (")[0] for k, v in p["checks"].items() if not v) or "–", "What the algo did": st_})
        if not rows: return pd.DataFrame()
        d = pd.DataFrame(rows)
        if sort == "Potential gain": d = d.sort_values("Potential gain %", ascending=False)
        elif sort == "Earliest": d = d.sort_values("Prime at")
        else:
            d["_p"] = (d.Prime == "⭐ PRIME").astype(int); d["_n"] = d.Criteria.str[0].astype(int)
            d = d.sort_values(["_p", "_n", "Accuracy %", "Potential gain %"], ascending=False).drop(columns=["_p", "_n"])
        d = d.head(int(n)).reset_index(drop=True)
        d.insert(0, "#", d.index + 1)
        return d

    def top_gainers(self, n=None, side="All"):
        """Top-N option contracts (CE and PE together) by % gain today, from the prices the engine already holds."""
        cfg, rows = self.cfg, []
        act = {p["symbol"] for p in self.active()}
        bought_ = {o.get("symbol") for o in list(self.orders) if o.get("side") == "BUY"}
        for sym, lv in list(self.levels.items()):
            a = f"NFO:{sym}"; px, pc, dh = self.px.get(a), self.pc.get(a), self.dh.get(a)
            if not px or not pc or pc < cfg["TG_MIN_PRICE"]: continue
            ev = self.last_eval.get(sym) or {}
            if side != "All" and lv["side"] != side: continue
            bought = sym in bought_
            i_ = self._info.get(sym)
            why = "✅ BOUGHT today" if bought else (i_["msg"] if i_ else "Chart not read by the scanner yet (it never came near its R1) - no breakout happened")
            algo = ("📂 IN TRADE" if sym in act else "🎯 ARMED" if sym in self.armed else "🟢 valid setup" if ev.get("eligible")
                    else ("⛔ " + str(ev.get("note", ""))[:60]) if ev.get("note") else "–")
            vt_ = None
            try:
                cdf_ = self.candles.get(sym)
                if cdf_ is not None and "volume" in cdf_: vt_ = int(pd.to_numeric(cdf_.loc[cdf_["date"].dt.date == cdf_["date"].dt.date.iloc[-1], "volume"], errors="coerce").fillna(0).sum())
                fl_ = self.flow.get(sym)
                if fl_ and fl_.get("vol"): vt_ = int(fl_["vol"])
            except Exception: pass
            rows.append({"Stock": lv["stock"], "Contract": sym, "Side": lv["side"], "Strike": lv["strike"], "Volume today": vt_, "LTP": round(px, 2), "Yesterday close": round(pc, 2),
                         "Change %": round((px / pc - 1) * 100, 1), "Day high": round(dh, 2) if dh else None, "Day-high gain %": round((dh / pc - 1) * 100, 1) if dh else None,
                         "1 lot ₹": round(px * lv["lot"]), "Algo status": algo, "Why no entry (clear reason)": why})
        if not rows: return pd.DataFrame()
        key = "Day-high gain %" if cfg["TG_SORT"] == "Day-high gain" else "Change %"
        d = pd.DataFrame(rows).sort_values(key, ascending=False, na_position="last").head(max(1, int(n or cfg["TG_N"])) if n != 0 else None).reset_index(drop=True)
        d.insert(0, "#", d.index + 1)
        return d

    def strike_ranks(self):
        """0 = nearest strike to the money for that stock & side (CE: lowest strike above, PE: highest strike below)."""
        g, out = {}, {}
        for sym, l in list(self.levels.items()): g.setdefault((l["stock"], l["side"]), []).append((l["strike"], sym))
        for (_, side), v in g.items():
            v.sort(reverse=(side == "PE"))
            for i, (_, sym) in enumerate(v): out[sym] = i
        return out

    def reset_day(self):
        self.log("New trading day - reloading universe & levels")
        self.levels, self.universe, self.candles, self.last_eval, self.px, self.dh = {}, {}, {}, {}, {}, {}
        self.sides_loaded, self.opt, self._deferred, self.no_lines = set(), None, set(), set()
        self.traded, self.alerted, self.positions, self.closed, self.orders = set(), set(), {}, [], []
        self.blocked, self.overrides, self.lots_override = set(), {}, {}; self.pc = {}
        self.trade_count, self.halted, self.scan = 0, False, pd.DataFrame()

    def setup(self):
        """Idempotent: loads the F&O universe + previous-day option pivots once per day (safe to call from several places)."""
        with self._setup_lock:
            today = now_ist().date()
            if self.levels and self.levels_day and self.levels_day != today and not self.active():      # data from an earlier day is useless
                self.levels, self.universe, self.candles, self.last_eval, self.px, self.dh = {}, {}, {}, {}, {}, {}
                self.sides_loaded, self.opt, self.no_lines = set(), None, set()
            if self.levels and set(self.load_sides()) <= self.sides_loaded and self.levels_n == self.cfg["STRIKES_PER_SIDE"]: return
            try:
                with open(self.cache_path(), "rb") as f: c = pickle.load(f)
                self.universe, self.levels = c["universe"], c["levels"]
                self.sides_loaded, self.levels_n = set(c.get("sides", ["CE", "PE"])), self.cfg["STRIKES_PER_SIDE"]
                self.levels_day, self.levels_ts = today, "cache"
                self.log(f"Loaded cached option pivots for {len(self.levels)} contracts")
                miss = set(self.load_sides()) - self.sides_loaded
                if miss: self.load_levels(miss)
            except Exception:
                self.load_universe(); self.load_levels()

    def preload_bg(self):
        """Right after login: load every F&O stock's previous-day data in the background, so it is all ready before the market opens."""
        if self.preloading or not self.connected: return

        def go():
            self.preloading = True
            try: self.setup()
            except Exception as e: self.err("morning data load", e)
            finally: self.preloading = False
        threading.Thread(target=go, daemon=True).start()

    def run_cycle(self):
        """One full scan. Never overlaps with another scan; errors are captured, not lost. Returns True on success."""
        if self._cycling: return True
        self._cycling = True; self._gen += 1; gen = self._gen; t0 = self.last_scan_ts = self.scan_progress = time.time()
        try:
            if self.cycle(gen) is False: return True                    # this scan was abandoned by the watchdog
            self.cycles_done += 1; self.last_cycle_secs = time.time() - t0; self.last_error = ""
            return True
        except Exception as e:
            if gen != self._gen: return True
            self.err("scan", e); self.status = f"Scan failed - {str(e)[:110]} - retrying in 10 s"
            return False
        finally:
            if gen == self._gen: self._cycling = False

    def start_live(self):
        if self._live_thread is None or not self._live_thread.is_alive():
            self._live_thread = threading.Thread(target=self.live_loop, daemon=True); self._live_thread.start()
        if self._bulk_thread is None or not self._bulk_thread.is_alive():
            self._bulk_thread = threading.Thread(target=self.bulk_loop, daemon=True); self._bulk_thread.start()
        self.ws_start(); self.start_watchdog()

    def ensure_alive(self):
        """Called by the dashboard: if a background thread died for any reason, restart it."""
        if not self.running: return
        if self._thread is None or not self._thread.is_alive():
            self.log("Engine thread had stopped - restarting it")
            self._thread = threading.Thread(target=self.run, daemon=True); self._thread.start()
        elif self.levels: self.start_live()

    def run(self):
        try:
            self.setup()
            self.day = now_ist().date()
        except Exception as e:
            self.err("start-up data load", e); self.status = "Start-up failed - see Last error"; self.running = False; return
        self.start_live()
        first, last_key, retry_at = True, None, 0.0
        while self.running:
            try:
                n = now_ist()
                if n.date() != self.day and n.time() >= dt.time(8, 45) and not self.active():
                    self.reset_day(); self.setup(); self.day = n.date()
                key = (n.date(), n.hour, n.minute // 5)
                in_window = (n.minute % 5 != 0) or (n.second >= self.cfg["SCAN_DELAY"])
                every = self.market_open(n) and self.last_scan_ts and time.time() - self.last_scan_ts >= self.cfg["SCAN_EVERY_MIN"] * 60
                due = first or (retry_at and time.time() >= retry_at) or (self.market_open(n) and key != last_key and in_window) or bool(every)
                if self._cycling and time.time() - self.scan_progress > 150:
                    self.log("A scan made no progress for 2.5 min - abandoning it and starting a fresh one"); self._gen += 1; self._cycling = False
                if due and not self._cycling:
                    first, last_key, retry_at = False, key, 0.0
                    if not self.run_cycle(): retry_at = time.time() + 10          # failed scan: try again soon, don't wait 5 minutes
            except Exception as e:
                self.err("engine loop", e)
            time.sleep(1)

    def start(self):
        if self.running: return
        self.running = True; self.paused = False; self.started_at = time.time()
        self._thread = threading.Thread(target=self.run, daemon=True); self._thread.start()

    def diagnostics(self):
        """Test every step the scanner depends on and report ✅/❌ with the exact error."""
        rows = []

        def step(name, fn):
            t0 = time.time()
            try: d = fn(); rows.append(dict(Check=name, Result="✅", Detail=str(d), Seconds=round(time.time() - t0, 1)))
            except Exception as e: rows.append(dict(Check=name, Result="❌", Detail=f"{type(e).__name__}: {e}", Seconds=round(time.time() - t0, 1)))

        def funds():
            v = self.fetch_funds()
            if v is None: raise RuntimeError(self.zfunds.get("err") or "could not read funds")
            return f"live balance ₹{v:,.0f}"
        step("Zerodha session", lambda: f"logged in as {self.kite.profile().get('user_name')}")
        step("Zerodha funds", funds)
        syms = list(self.levels)[:5]

        def lv():
            if not self.levels: raise RuntimeError("no option pivots loaded yet (press Start, wait for the loading bar)")
            return f"{len(self.levels)} contracts · sides {sorted(self.sides_loaded)} · {self.levels_n} strike(s)/side · cache file {'present' if os.path.exists(self.cache_path()) else 'missing'}"
        step("Option pivots (previous day)", lv)
        step("Live option prices", lambda: (lambda r: f"{len(r)} of {len(syms)} test prices received, e.g. {list(r.items())[0]}")(self._q(self.kite.ltp, [f"NFO:{x}" for x in syms])) if syms else "skipped (no contracts)")
        step("Day-high prices (all contracts)", lambda: (lambda r: f"{len(r)} of {len(syms)} test contracts, e.g. {list(r.items())[0]}")(self._q(self.kite.ohlc, [f"NFO:{x}" for x in syms])) if syms else "skipped (no contracts)")
        step("Prices cached by the engine", lambda: f"{len(self.px)} prices, e.g. {list(self.px.items())[:1]}")

        def cd():
            if not syms: raise RuntimeError("no contracts")
            d = self.candles_for(syms[0], fresh=False)
            return f"{syms[0]}: {len(d)} five-minute candles, last closed {d['date'].iloc[-1]:%d %b %H:%M}"
        step("5-minute candle data", cd)

        def near():
            pre, al = self.cfg["PREFILTER_PCT"] / 100, self.allowed_sides()
            n = sum(1 for sy, l in self.levels.items() if l["side"] in al and (self.px.get(f"NFO:{sy}") or 0) >= l["today"]["R1"] * (1 - pre))
            return f"{n} contracts are near/above their R1 right now (these are the ones scanned in detail)"
        step("Candidates near R1", near)

        def eng():
            th = bool(self._thread and self._thread.is_alive()); lt = bool(self._live_thread and self._live_thread.is_alive())
            info = (f"running={self.running} · engine thread alive={th} · price thread alive={lt} · scans completed={self.cycles_done} · "
                    + (f"last scan={self.last_scan:%H:%M:%S}" if self.last_scan else "no scan yet"))
            if not self.running: raise RuntimeError("engine is STOPPED - press ▶ Start. " + info)
            if not th: raise RuntimeError("engine thread is NOT alive (the dashboard restarts it automatically within seconds). " + info)
            return info
        step("Engine threads", eng)
        step("Market / entry window", lambda: f"market open={self.market_open()} · entries allowed now={self.entry_window()} (first entry {self.cfg['ENTRY_START']}, last {self.cfg['LAST_ENTRY']}) · mode {self.mode}/{self.cfg['EXEC_MODE']} · side {self.cfg['TRADE_SIDE']} · paused={self.paused} · halted={self.halted}")
        if self.last_error: rows.append(dict(Check="Last engine error", Result="⚠", Detail=self.last_error.splitlines()[0], Seconds=0))
        return pd.DataFrame(rows)

    def stop(self):
        """Fully stop only when flat; otherwise just pause entries and keep managing positions."""
        if self.active():
            self.paused = True; self.log("Entries paused - positions still managed. Square off, then stop."); return False
        self.running = False; self.status = "Stopped"; return True

    def square_all(self, reason="Manual square-off"):
        for p in self.active():
            if p["status"] == "OPEN": self.exit(p, reason)


# ============================================================================= hosting helpers (password, one-click login)
def get_secret(st, name, default=""):
    v = os.environ.get(name)
    if v: return str(v)
    try: return str(st.secrets.get(name, default))
    except Exception: return default


_PW_FAILS, _PW_LOCK = [], [0.0]            # shared by every visitor: 5 wrong passwords in 10 minutes lock the page for 15 minutes


def password_gate(st):
    """Page password (APP_PASSWORD). Without it the page is open to anyone who knows the link - set it when hosted online."""
    pw = get_secret(st, "APP_PASSWORD")
    if not pw or st.session_state.get("authed"): return True
    st.title("🔒 Kite Algo Desk Pro")
    left = _PW_LOCK[0] - time.time()
    if left > 0:
        st.error(f"Too many wrong passwords. Locked for {int(left // 60) + 1} more minute(s)."); return False
    x = st.text_input("Password", type="password", key="pw_in")
    if x:
        if hmac.compare_digest(x.encode(), pw.encode()):
            st.session_state.authed = True; _PW_FAILS.clear(); st.rerun()
        else:
            now_ = time.time(); _PW_FAILS[:] = [t for t in _PW_FAILS if now_ - t < 600] + [now_]
            time.sleep(1.5)
            if len(_PW_FAILS) >= 5: _PW_LOCK[0] = now_ + 900; _PW_FAILS.clear()
            st.error("Wrong password.")
    return False


def redirect_login(st, eng, key, sec):
    """Zerodha sends you back to this page with ?request_token=...&mode=PAPER: connect automatically (no copy-paste)."""
    qp = st.query_params
    rt = qp.get("request_token")
    if not (rt and key and sec): return
    want = (qp.get("mode") or get_secret(st, "DEFAULT_MODE", "PAPER")).upper()
    want = want if want in ("PAPER", "REAL") else "PAPER"
    ok = qp.get("status", "success") == "success"
    try:
        qp.clear()
        if not ok: raise RuntimeError("Zerodha login was not completed")
        tok = eng.connect(key, sec, rt)
        save_session(key, tok, want)
        m, msg = eng.set_mode(want); st.session_state.want = m
        if msg: st.session_state.notice = msg
    except Exception as e:
        st.session_state.login_error = f"Login failed: {e}"
    st.rerun()


# ============================================================================= storage helpers
BACKUP_FILES = ("algo_settings.json", "trade_journal_v2.csv", "signal_log.csv", "state.json")


def save_session(api_key, token, want):
    try:
        with open(SESSION_FILE, "w") as f: json.dump(dict(date=str(now_ist().date()), api_key=api_key, access_token=token, want=want), f)
    except Exception: pass


def load_session():
    try:
        with open(SESSION_FILE) as f: d = json.load(f)
        return d if d.get("date") == str(now_ist().date()) else None
    except Exception:
        return None


def make_backup():
    import io, zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for fn in os.listdir(DATA_DIR):
            if fn in BACKUP_FILES or fn.startswith("journal_archive_"): z.write(P(fn), fn)
    return buf.getvalue()


def restore_backup(data):
    import io, zipfile
    n = 0
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for fn in z.namelist():
            if fn in BACKUP_FILES or fn.startswith("journal_archive_"):
                with open(P(os.path.basename(fn)), "wb") as f: f.write(z.read(fn))
                n += 1
    return n


# ============================================================================= UI
SPEC = [
    ("💰 Capital & limits", [
        ("PAPER_CAPITAL", "Paper capital (₹)", "int", dict(min=0, step=5000)),
        ("MIN_REAL_FUNDS", "Min Zerodha funds for REAL (₹)", "int", dict(min=0, step=1000)),
        ("TRADE_SIDE", "Trade side", "select", dict(options=["ALL", "CE", "PE"])),
        ("LOTS", "Lots per trade (default - can be changed per armed contract)", "int", dict(min=1)),
        ("MAX_TRADES_DAY", "Max entries per day", "int", dict(min=1)),
        ("MAX_POSITIONS", "Max open positions", "int", dict(min=1)),
        ("MAX_LOT_VALUE", "Max cost of ONE lot ₹ = buy price × lot size (bigger lots are skipped, 0 = no limit)", "int", dict(min=0, step=1000)),
        ("MAX_CAPITAL_PER_TRADE", "Max ₹ per trade, all lots together (0 = off)", "int", dict(min=0, step=1000)),
        ("RECHECK_BEFORE_BUY", "Re-read the chart and re-check every rule (incl. the 5-min CLOSE above R1) just before each buy", "bool", {}),
        ("ALLOW_REENTRY", "Allow re-entry in same stock", "bool", {})]),
    ("📊 P&L guards & display", [
        ("MAX_DAILY_LOSS", "Daily loss kill-switch ₹ (0 = off)", "int", dict(min=0, step=500)),
        ("DAILY_PROFIT_LOCK", "Daily profit target ₹ - stop new entries (0 = off)", "int", dict(min=0, step=500)),
        ("WEEKLY_LOSS_LIMIT", "Weekly loss limit ₹ - stop new entries (0 = off)", "int", dict(min=0, step=1000)),
        ("PNL_BASIS", "Show P&L as", "select", dict(options=["Net", "Gross"])),
        ("PAPER_WEEKLY_RESET", "Paper: reset funds to starting capital every Monday", "bool", {})]),
    ("⏱ Timing", [
        ("ENTRY_START", "First entry time (not before 09:25)", "time", {}), ("LAST_ENTRY", "Last entry time", "time", {}),
        ("SQUARE_OFF", "Auto square-off time", "time", {}),
        ("SCAN_DELAY", "Seconds after candle close to scan", "int", dict(min=1, max=30)),
        ("TRACK_BOTH_SIDES", "Track CE AND PE (needed for PE in Top Gainers / Missed Entries even if you trade only CE)", "bool", {}),
        ("SCAN_ALL", "After the priority scan, also re-read the OTHER option charts (sweep) so every chart is re-confirmed", "bool", {}),
        ("SWEEP_BUDGET_SEC", "Seconds per scan spent on the sweep of the other charts", "int", dict(min=10, max=150)),
        ("SCAN_EVERY_MIN", "Also scan every N minutes (a scan always runs at each 5-min candle close)", "int", dict(min=1, max=5)),
        ("IGNORE_TIME", "Ignore entry window (PAPER testing only)", "bool", {})]),
    ("📐 Indicators (option chart)", [
        ("MA_TYPE", "Moving average type", "select", dict(options=["SMA", "EMA"])),
        ("MA1", "MA 1 (fastest)", "int", dict(min=2)), ("MA2", "MA 2", "int", dict(min=2)),
        ("MA3", "MA 3", "int", dict(min=2)), ("MA4", "MA 4 (slowest)", "int", dict(min=2))]),
    ("🚦 Breakout & entry trigger", [
        ("BREAKOUT_RULE", "Breakout means (Close above R1 = the 5-min candle must CLOSE above R1; a wick alone never counts)", "select", dict(options=["Close above R1", "Body above R1"])),
        ("REQ_GREEN", "Breakout candle must be green", "bool", {}),
        ("ENTRY_TRIGGER", "Buy when", "select", dict(options=["Day high break", "Immediately"])),
        ("REF_MODE", "High used for the entry. Default = the option chart's highest high so far, frozen the moment the setup is armed", "select", dict(options=['Chart high when armed (fixed until cancelled)', 'First 10 min + breakout candle (fixed)', 'First 10 min only (fixed)', 'Running day high (old)'])),
        ("REF_EARLY_CANDLES", "First-10-minutes high = high of the chart's first N candles of the day", "int", dict(min=1, max=4)),
        ("GAP_ENTRY", "Leave a GAP above the day high: buy only when price reaches day high + gap (OFF = buy right at the day-high break)", "bool", {}),
        ("LATE_ENTRY_PCT", "Late entry: if a VALID setup already ran past its buy level (slow scan / fast move), still buy at the nearest price, up to this % above the buy level (0 = off)", "float", dict(step=1.0)),
        ("CLOSE_GRACE_SEC", "Safety seconds after a 5-min candle ends before it counts as closed (on top of the exchange-clock check)", "int", dict(min=0, max=30)),
        ("ENTRY_CHASE_PCT", "Limit price = the buy price. If the price already moved past it, the limit follows the market but never more than this % above the buy price (else skipped)", "float", dict(step=0.5)),
        ("DAYHIGH_TOL_PCT", "Must be within % of day high to buy", "float", dict(step=0.1)),
        ("BEST_BONUS", "Accuracy bonus for BEST (prime + R1 near)", "int", dict(min=0, max=30))]),
    ("🎯 Signal filters", [
        ("REQUIRE_PREV_LINES", "Trade ONLY options that have previous-day lines (traded on both of the last 2 sessions)", "bool", {}),
        ("ONE_PER_STOCK", "Show/trade only ONE contract per stock (nearest strike + best accuracy)", "bool", {}),
        ("MAX_PRIO", "Trade pivot priorities up to (P1 only / P1-P2 / P1-P3)", "select", dict(options=[1, 2, 3])),
        ("STRIKES_PER_SIDE", "Strikes scanned per stock & side (1 = nearest only)", "int", dict(min=1, max=5)),
        ("TOUCH_RED_REJECT", "Ignore a RED candle touching R1 + another of today's lines", "bool", {}),
        ("BIG_RED_BODY_PCT", "...only if its body is at least this % of open (0 = any red candle)", "float", dict(step=0.5)),
        ("MIN_TODAY_CANDLES", "Wait for this many closed candles on the option's chart before trading it (2 = entries from the 3rd candle)", "int", dict(min=1, max=6)),
        ("R12_PENALTY_ON", "Penalise ONE green candle touching R1 AND R2 (switch off = treated like a normal breakout)", "bool", {}),
        ("PS1_PENALTY_ON", "Penalise ONE green candle touching S1 AND the pivot (P)", "bool", {}),
        ("PR1_PENALTY_ON", "Penalise ONE green candle touching the pivot (P) AND R1", "bool", {}),
        ("PAIR_TIER_PENALTY", "S1+P / P+R1 double touch: pivot tiers lost (0 = none)", "int", dict(min=0, max=3)),
        ("PAIR_ACC_PENALTY", "S1+P / P+R1 double touch: accuracy points removed", "int", dict(min=0, max=50)),
        ("R12_TIER_PENALTY", "ONE green candle touching R1 AND R2: pivot tiers lost (0 = none)", "int", dict(min=0, max=3)),
        ("R12_ACC_PENALTY", "ONE green candle touching R1 AND R2: accuracy points removed", "int", dict(min=0, max=50)),
        ("MIN_ACCURACY", "Minimum accuracy % to trade", "int", dict(min=0, max=100)),
        ("STRICT_PRIORITY", "Rank by priority tier first (P1 > P2 > P3)", "bool", {}),
        ("REJECT_R3", "Reject today R1 above prev R3", "bool", {}),
        ("MAX_BREAKOUT_AGE", "Max candles since breakout (0 = breakout candle only)", "int", dict(min=0, max=20)),
        ("MAX_EXTENSION_PCT", "Max % premium beyond R1 (0 = off)", "float", dict(step=1.0)),
        ("PREFILTER_PCT", "Pre-scan band below R1 (%)", "float", dict(step=0.5)),
        ("TOUCH_TOL_PCT", "Candle-touch tolerance (%)", "float", dict(step=0.05)),
        ("MAX_SCAN_CANDIDATES", "Max option charts read per scan (all charts that reached R1 are read)", "int", dict(min=10)),
        ("SCAN_BUDGET_SEC", "Max seconds one scan may spend reading charts", "int", dict(min=30, max=170))]),
    ("🧾 Entry price = day HIGH (>= initial 10-min high) + gap", [
        ("GAP_U10", "High under ₹10: + ₹", "float", dict(step=0.5)),
        ("GAP_10_20", "High ₹10-20: + ₹", "float", dict(step=0.5)),
        ("GAP_20_50", "High ₹20-50: + ₹", "float", dict(step=0.5)),
        ("GAP_50_100", "High ₹50-100: + ₹", "float", dict(step=0.5)),
        ("GAP_O100_PCT", "High above ₹100: + %", "float", dict(step=0.5))]),
    ("⚙️ Order execution", [
        ("EXIT_GAP_PCT", "Exit limit below LTP %", "float", dict(step=0.5)),
        ("PAPER_SLIPPAGE_PCT", "Paper slippage %", "float", dict(step=0.1)),
        ("ENTRY_TIMEOUT", "Cancel unfilled entry after (sec)", "int", dict(min=5)),
        ("EXIT_REPRICE_SEC", "Re-price unfilled exit after (sec)", "int", dict(min=2)),
        ("MIN_PREMIUM", "Min option premium ₹", "float", dict(step=0.5)),
        ("MAX_PREMIUM", "Max option premium ₹", "float", dict(step=10.0)),
        ("MAX_SPREAD_PCT", "Max bid-ask spread %", "float", dict(step=0.5)),
        ("ROLL_DAYS", "Use next expiry if fewer days left", "int", dict(min=0))]),
    ("🛡 Exits & risk", [
        ("EXIT_ON_MA", "Exit on exit-MA break (5m candles)", "bool", {}),
        ("EXIT_MA", "Exit MA length (type any number)", "int", dict(min=2, max=500)),
        ("EXIT_MA_TYPE", "Exit MA type", "select", dict(options=["Same as entry", "SMA", "EMA"])),
        ("EXIT_CONDITION", "Exit when (default: candle CLOSES below MA - wicks ignored)", "select", dict(options=["Close below MA", "Low below MA", "Whole body below MA"])),
        ("EXIT_CONFIRM", "Consecutive 5m candles needed", "int", dict(min=1, max=5)),
        ("EXIT_BUFFER_PCT", "Buffer below MA (%)", "float", dict(step=0.5)),
        ("SL_PCT", "Kill-switch stop on premium % (0 = off)", "float", dict(step=1.0)),
        ("TARGET_PCT", "Target on premium % (0 = off)", "float", dict(step=5.0)),
        ("TRAIL_ON_PCT", "Trailing starts at profit % (0 = off)", "float", dict(step=5.0)),
        ("TRAIL_GAP_PCT", "Trail gap from peak %", "float", dict(step=1.0))]),
    ("🚀 Top gainers", [
        ("TG_N", "How many top gainers to show (CE + PE combined)", "int", dict(min=5, max=100)),
        ("TG_SORT", "Rank by", "select", dict(options=["Change vs yesterday close", "Day-high gain"])),
        ("TG_MIN_PRICE", "Ignore options whose yesterday close was below Rs (removes tiny-price noise)", "float", dict(step=0.5))]),
    ("⭐ Prime setup (A+ pattern)", [
        ("PRIME_ENABLED", "Detect prime setups", "bool", {}),
        ("PRIME_ONLY", "Trade ONLY prime setups", "bool", {}),
        ("PRIME_BONUS", "Accuracy bonus for prime (points)", "int", dict(min=0, max=50)),
        ("PRIME_MIN_CRITERIA", "Criteria needed out of 5", "int", dict(min=1, max=5)),
        ("PRIME_BASE_BARS", "Quiet-base lookback: 5m bars BEFORE the breakout candle", "int", dict(min=6)),
        ("PRIME_BASE_MAX_PCT", "Quiet base: max median candle range % (option premiums are volatile)", "float", dict(step=0.5)),
        ("PRIME_SQUEEZE_PCT", "Max MA bunching % before breakout", "float", dict(step=0.5)),
        ("PRIME_FAN_MULT", "Min MA fan-out multiple", "float", dict(step=0.1)),
        ("PRIME_BODY_Q", "Min breakout-candle strength (0-1)", "float", dict(step=0.05)),
        ("PRIME_EXPAND_X", "Breakout candle range must be at least this x the base candles", "float", dict(step=0.25)),
        ("PRIME_MAX_BARS", "Breakout within first N bars of day", "int", dict(min=3)),
        ("PRIME_EXT_PCT", "A PRIME setup may be this % above R1 (ordinary breakouts use the limit above; 0 = no cap)", "float", dict(step=5.0))]),
    ("⚖️ Accuracy weights", [
        ("W_PRIO", "Pivot priority", "int", dict(min=0)), ("W_TOUCH", "Candle touch", "int", dict(min=0)),
        ("W_MA", "MA order", "int", dict(min=0)), ("W_SPREAD", "MA spread", "int", dict(min=0)),
        ("W_SLOPE", "MA slope", "int", dict(min=0)), ("W_CPR", "CPR position", "int", dict(min=0)),
        ("W_FRESH", "Breakout freshness", "int", dict(min=0)), ("W_CANDLE", "Candle strength", "int", dict(min=0)),
        ("W_VOL", "Volume (breakout volume, buying share, volume trend)", "int", dict(min=0))]),
    ("⚡ Speed", [
        ("USE_WEBSOCKET", "Live price stream (websocket) for open positions and armed setups - entries and exits react to every tick instead of once a second", "bool", {})]),
    ("📊 Level touch & volume", [
        ("R1_TOUCH_RULE", "The option chart's candles must have TOUCHED (reached or crossed) the R1 line(s) at least once today - otherwise the stock is rejected", "select", dict(options=["Both R1s (today's AND yesterday's)", "Either R1 (today's or yesterday's)", "Off"])),
        ("R1_TOUCH_TOL_PCT", "Touch tolerance % (a candle high within this % below the line counts as touching)", "float", dict(step=0.1)),
        ("NO_BUY_ABOVE_R3", "Never buy at/above today's R3 (extended move). OFF by default: Friday's two stop-loss trades were bought above R3, but so was your LT prime example", "bool", {}),
        ("VOL_GATE", "Volume gate: the breakout needs volume on the option chart", "bool", {}),
        ("VOL_MIN_X", "Min breakout volume = this x the median of the 12 candles before it", "float", dict(step=0.1)),
        ("BOOK_GATE", "Order-book gate: pending BUY quantity must beat pending SELL quantity (checked on the READY setups and again just before buying)", "bool", {}),
        ("BOOK_MIN_RATIO", "Min buy qty / sell qty in the order book", "float", dict(step=0.1))]),
]

CSS = """
<style>
.block-container{padding-top:1rem;max-width:1600px}
[data-stale="true"]{opacity:1 !important}
[data-testid="stStatusWidget"]{visibility:hidden}
.kpi{border:1px solid rgba(128,128,128,.28);border-radius:12px;padding:10px 14px;background:rgba(128,128,128,.07)}
.kpi .l{font-size:.68rem;opacity:.7;text-transform:uppercase;letter-spacing:.07em}
.kpi .v{font-size:1.35rem;font-weight:700;line-height:1.25}
.kpi .s{font-size:.72rem;opacity:.65}
.pos{color:#16a34a}.neg{color:#dc2626}
.chip{display:inline-block;padding:3px 11px;border-radius:999px;font-size:.75rem;font-weight:600;margin-right:6px;border:1px solid rgba(128,128,128,.35)}
.c-real{background:rgba(220,38,38,.15);color:#ef4444}.c-paper{background:rgba(37,99,235,.15);color:#3b82f6}
.c-on{background:rgba(22,163,74,.15);color:#22c55e}.c-off{background:rgba(128,128,128,.15)}
.c-warn{background:rgba(234,179,8,.18);color:#eab308}
</style>"""


def ui(st, go, eng):
    st.set_page_config(page_title="Kite Algo Desk Pro", layout="wide", page_icon="📈")
    st.markdown(CSS, unsafe_allow_html=True)
    cfg = eng.cfg
    if not password_gate(st): st.stop()
    key_env, sec_env = get_secret(st, "KITE_API_KEY"), get_secret(st, "KITE_API_SECRET")

    import functools

    def safe(fn):
        """A screen never shows a red traceback: any hiccup is logged and the screen simply refreshes again."""
        @functools.wraps(fn)
        def w(*a, **k):
            try: return fn(*a, **k)
            except Exception as e:
                if type(e).__module__.startswith("streamlit"): raise            # Streamlit's own flow control (rerun / stop)
                eng.log_once("ui_" + fn.__name__, f"screen '{fn.__name__}' hiccup: {type(e).__name__}: {e}", 60)
                st.caption(f"⏳ Refreshing {fn.__name__} ... ({type(e).__name__}) - it recovers automatically.")
        return w

    # ---------------- step 1: mode / step 2: connect
    if not eng.connected:
        st.title("📈 Kite Algo Desk Pro")
        redirect_login(st, eng, key_env, sec_env)
        if st.session_state.get("login_error"): st.error(st.session_state.pop("login_error"))
        sess = load_session()
        if (sess and sess.get("want") == "PAPER" and get_secret(st, "AUTO_RESUME", "1") == "1" and not st.session_state.get("_auto_tried")):
            st.session_state._auto_tried = True                       # after a server restart: PAPER sessions of today resume by themselves (REAL always asks you)
            try:
                eng.connect(sess["api_key"], access_token=sess["access_token"])
                m, msg = eng.set_mode("PAPER"); st.session_state.want = m
                st.rerun()
            except Exception as e:
                if type(e).__module__.startswith("streamlit"): raise
                st.caption(f"Saved token no longer valid ({type(e).__name__}) - log in again below.")
        if sess and "want" not in st.session_state:
            with st.container(border=True):
                st.markdown(f"**Saved session from today** ({sess['want']} mode) - no need to log in to Zerodha again.")
                if st.button(f"▶ Resume {sess['want']} session", type="primary"):
                    try:
                        eng.connect(sess["api_key"], access_token=sess["access_token"])
                        m, msg = eng.set_mode(sess["want"]); st.session_state.want = m
                        if msg: st.session_state.notice = msg
                        st.rerun()
                    except Exception as e:
                        st.error(f"Saved token expired or invalid: {e}")
        if "want" not in st.session_state:
            st.subheader("Choose today's trading mode")
            a, b = st.columns(2)
            if a.button(f"🧪 PAPER TRADE\n\nSimulated ₹{cfg['PAPER_CAPITAL']:,} virtual money", use_container_width=True):
                st.session_state.want = "PAPER"; st.rerun()
            if b.button("💰 REAL TRADE\n\nLive orders on Zerodha (needs funds)", use_container_width=True):
                st.session_state.want = "REAL"; st.rerun()
            st.stop()
        st.subheader("Connect Zerodha")
        want = st.session_state.want
        st.caption(f"Selected mode: **{want}**  ·  market data needs a Kite Connect subscription even in paper mode")
        if want == "REAL":
            st.warning("REAL mode places live orders with real money. If funds are below your minimum it falls back to PAPER.")
            ok = st.checkbox("I understand and accept the risk of live algorithmic orders")
        else:
            ok = True
        if key_env and sec_env and KiteConnect:
            lu_ = KiteConnect(api_key=key_env).login_url() + "&redirect_params=" + quote(f"mode={want}")
            st.link_button(f"🔑 Login with Zerodha and start {want}", lu_, type="primary", disabled=not ok)
            st.caption("After you log in, Zerodha brings you straight back to this page and the algo connects by itself. "
                       "(In your Kite Connect app set the Redirect URL to this page's address, exactly as in the browser bar.)")
        if key_env and sec_env:
            key, sec, rt, at = key_env, sec_env, "", ""                          # the keys stay on the server - they are never put into the page
        else:
            key = st.text_input("API key"); sec = st.text_input("API secret", type="password")
            if key and KiteConnect:
                st.markdown(f"Manual way: 1. [Login to Zerodha]({KiteConnect(api_key=key).login_url()})  2. Paste the `request_token` from the redirect URL:")
            rt = st.text_input("request_token"); at = st.text_input("...or an existing access_token", type="password")
        if not (key_env and sec_env) and st.button("Connect", type="primary", disabled=not ok):
            try:
                tok = eng.connect(key, sec, rt or None, at or None)
                save_session(key, tok, want)
                m, msg = eng.set_mode(want)
                if msg: st.session_state.notice = msg
                st.rerun()
            except Exception as e:
                st.error(f"Connection failed: {e}")
        if st.button("← change mode"): del st.session_state["want"]; st.rerun()
        st.stop()

    if st.session_state.get("notice"): st.warning(st.session_state.pop("notice"))

    # ---------------- sidebar
    with st.sidebar:
        st.header("Controls")
        st.markdown(f"<span class='chip {'c-real' if eng.mode == 'REAL' else 'c-paper'}'>{'🟢 REAL' if eng.mode == 'REAL' else '🧪 PAPER'}</span>", unsafe_allow_html=True)
        st.caption(f"👤 {eng.user}  ·  ⚡ live ticks: {eng.ws_state}")

        def quick(kind, label, k, **kw):
            wk = f"q_{k}_{eng.cfg_ver}"
            cb = lambda: eng.apply_cfg({k: st.session_state[wk]})
            if kind == "radio": return st.radio(label, key=wk, on_change=cb, horizontal=True, index=(kw["options"].index(cfg[k]) if cfg[k] in kw["options"] else len(kw["options"]) - 1), options=kw["options"], help=kw.get("help"), format_func=kw.get("fmt", str))
            if kind == "fnum": return st.number_input(label, key=wk, on_change=cb, value=float(cfg[k]), min_value=float(kw.get("min", 0.0)), step=float(kw.get("step", 1.0)), help=kw.get("help"))
            return st.number_input(label, key=wk, on_change=cb, value=int(cfg[k]), min_value=kw.get("min", 1), step=kw.get("step", 1))

        quick("radio", "Execution mode", "EXEC_MODE", options=["AUTO", "MANUAL"], help="AUTO: algo places entries.  MANUAL: scanner only - you press BUY.")
        quick("radio", "Trade side", "TRADE_SIDE", options=["CE", "PE", "ALL"], help="CE = only call options, PE = only put options, ALL = both.")
        q1, q2 = st.columns(2)
        with q1: quick("num", "Lots", "LOTS", min=1)
        with q2: quick("num", "Entries / day", "MAX_TRADES_DAY", min=1)
        quick("num", "Max open positions", "MAX_POSITIONS", min=1)
        quick("num", "Max cost of 1 lot (₹, 0 = no limit)", "MAX_LOT_VALUE", min=0, step=1000)
        quick("radio", "Trade priorities up to", "MAX_PRIO", options=[1, 2, 3], fmt=lambda x: f"P{x}",
              help="P1: no R2 line between today R1 and prev R1.  P2: today R1 above prev R1 & R2.  P3: today R1 & R2 below prev R1.")
        xk = f"q_exitma_{eng.cfg_ver}"
        st.toggle(f"📉 Exit when 5m closes below {cfg['EXIT_MA']} MA", value=bool(cfg["EXIT_ON_MA"]), key=xk,
                  on_change=lambda: eng.apply_cfg({"EXIT_ON_MA": st.session_state[xk]}),
                  help="ON: the trade is closed when a 5-min candle closes below the exit MA. OFF: no MA exit - only the stop-loss %, target % and trailing below (and square-off time) close the trade.")
        quick("num", "Exit MA length", "EXIT_MA", min=2, step=1)
        quick("fnum", "Stop-loss % on premium (0 = off)", "SL_PCT", min=0, step=1.0, help="Sells when the option is this % below your entry price.")
        quick("fnum", "Target % on premium (0 = off)", "TARGET_PCT", min=0, step=5.0, help="Sells when the option is this % above your entry price.")
        t1, t2 = st.columns(2)
        with t1: quick("fnum", "Trail starts at +%", "TRAIL_ON_PCT", min=0, step=5.0, help="Trailing stop starts once the trade is this % in profit (0 = off).")
        with t2: quick("fnum", "Trail gap %", "TRAIL_GAP_PCT", min=1, step=1.0, help="Sells when the price falls this % from its peak.")
        quick("num", "Scan every (minutes)", "SCAN_EVERY_MIN", min=1, step=1)
        pk = f"q_prime_{eng.cfg_ver}"
        st.toggle("⭐ Prime setups only", value=bool(cfg["PRIME_ONLY"]), key=pk,
                  on_change=lambda: eng.apply_cfg({"PRIME_ONLY": st.session_state[pk]}),
                  help="ON: only A+ setups (flat base, bunched MAs, strong early breakout, MAs fanning) are traded. OFF: prime setups are ranked first, others can still trade.")
        rk = f"q_r12_{eng.cfg_ver}"
        st.toggle("⚖️ R1+R2 touch penalty", value=bool(cfg["R12_PENALTY_ON"]), key=rk,
                  on_change=lambda: eng.apply_cfg({"R12_PENALTY_ON": st.session_state[rk]}),
                  help="ON: a single green candle touching both R1 and R2 gets lower priority and accuracy. OFF: no penalty (R1+R2 is treated like any normal breakout). Red candles touching two lines stay rejected either way.")
        for key_, lab_, hp_ in (("PS1_PENALTY_ON", "⚖️ S1+P touch penalty", "ON: a single green candle touching both S1 and the pivot (P) gets lower priority and accuracy. OFF: no penalty."),
                                ("PR1_PENALTY_ON", "⚖️ P+R1 touch penalty", "ON: a single green candle touching both the pivot (P) and R1 gets lower priority and accuracy. OFF: no penalty (P+R1 is treated as fine).")):
            kk_ = f"q_{key_}_{eng.cfg_ver}"
            st.toggle(lab_, value=bool(cfg[key_]), key=kk_, on_change=lambda k=key_, kk=kk_: eng.apply_cfg({k: st.session_state[kk]}), help=hp_)
        c1, c2 = st.columns(2)
        if c1.button("▶ Start", use_container_width=True): eng.start()
        if c2.button("⏹ Stop", use_container_width=True):
            if not eng.stop(): st.warning("Open positions - entries paused, still managing exits.")
        d1, d2 = st.columns(2)
        if d1.button("⚡ Scan now", use_container_width=True, help="Run a scan immediately instead of waiting for the next 5-minute candle."):
            if not eng.running: st.warning("Press ▶ Start first.")
            elif not eng._cycling: threading.Thread(target=eng.run_cycle, daemon=True).start()
        if d2.button("🩺 Diagnostics", use_container_width=True, help="Tests login, funds, prices, candle data and the engine and shows what is failing."):
            with st.spinner("Testing every step..."): st.session_state.diag = eng.diagnostics()
        if st.button("🔄 Reload option data", use_container_width=True, help="Deletes today's saved previous-day option data and loads it again. Use this if the scanner says no contracts are loaded."):
            threading.Thread(target=eng.reload_bg, daemon=True).start()
        eng.paused = st.toggle("⏸ Pause new entries", value=eng.paused, key=f"pause_{eng.paused}")
        if st.button("🧹 Cancel all armed & READY", use_container_width=True, help="Safety switch: removes every armed/READY setup now and skips those stocks for today. Open positions are not touched."):
            _s = eng.scan
            n_ = eng.cancel_all_armed([] if _s is None or _s.empty else list(_s[_s.status == "READY"].contract))
            st.session_state.notice = f"Cancelled {n_} armed/READY setup(s) - those stocks are skipped today."
        with st.expander("🏦 Zerodha account & mode", expanded=bool(eng.real_note)):
            eng.maybe_refresh_funds(30)
            z = eng.zfunds
            if z.get("err"): st.error(f"Funds read failed: {z['err']}")
            if "live" in z:
                st.metric("Zerodha live balance", f"₹{z['live']:,.0f}")
                st.caption(f"Cash ₹{z['cash']:,.0f} · Collateral ₹{z['collateral']:,.0f} · Net ₹{z['net']:,.0f} · updated {z['ts']}")
            if st.button("🔄 Refresh Zerodha funds", use_container_width=True): eng.fetch_funds(); st.rerun()
            quick("num", "Min funds to allow REAL (₹)", "MIN_REAL_FUNDS", min=0, step=1000)
            if eng.mode == "PAPER":
                ok_ = st.checkbox("I accept the risk of live orders", key="sw_ok")
                if st.button("Switch to REAL trading", use_container_width=True, disabled=not ok_):
                    m_, msg_ = eng.switch_mode("REAL")
                    if msg_ and m_ == "PAPER": st.session_state.notice = msg_
                    st.rerun()
            elif st.button("Switch to PAPER trading", use_container_width=True):
                m_, msg_ = eng.switch_mode("PAPER")
                if msg_: st.session_state.notice = msg_
                st.rerun()
        if eng.mode == "PAPER":
            with st.expander("💵 Paper funds"):
                amt = st.number_input("Amount ₹", min_value=1000, value=10000, step=5000, key="fund_amt")
                f1, f2 = st.columns(2)
                if f1.button("➕ Add", use_container_width=True): eng.add_funds(amt); st.rerun()
                if f2.button("➖ Remove", use_container_width=True): eng.add_funds(-amt); st.rerun()
                st.caption("Start fresh: archives the journal and resets P&L history.")
                newcap = st.number_input("New starting capital ₹", min_value=5000, value=int(cfg["PAPER_CAPITAL"]), step=5000, key="newcap")
                if st.checkbox("Confirm reset", key="rst_ok") and st.button("♻ Reset paper account", use_container_width=True):
                    eng.reset_paper(newcap); st.rerun()
        st.divider()
        sure = st.checkbox("Confirm emergency actions")
        if st.button("🚨 Square off ALL", use_container_width=True, disabled=not sure): eng.square_all()
        if eng.halted and st.button("Reset loss kill-switch", use_container_width=True): eng.halted = False
        st.divider()
        st.caption(f"Option-chart rules: {cfg['MA1']}>{cfg['MA2']}>{cfg['MA3']}>{cfg['MA4']} ({cfg['MA_TYPE']}, 5m) · candle body above option R1 · "
                   f"buy only at chart high + gap (frozen when armed) · exit: {cfg['EXIT_CONDITION'].lower()} {cfg['EXIT_MA']} {cfg['MA_TYPE'] if cfg['EXIT_MA_TYPE'] == 'Same as entry' else cfg['EXIT_MA_TYPE']} · kill-switch -{cfg['SL_PCT']:g}%")
        st.caption("Accuracy = rule-match score, not a profit probability.")
        if os.path.exists("/content") and not os.path.abspath(DATA_DIR).startswith("/content/drive"):
            st.warning("⚠ Saving to Colab's TEMPORARY disk - trades/P&L vanish when the runtime resets. Mount Google Drive (notebook cell 2).")
        else:
            st.caption(f"💾 Saved in: {os.path.abspath(DATA_DIR)}")

    # ---------------- header / KPIs
    def kpi(label, value, cls="", sub=""):
        return f"<div class='kpi'><div class='l'>{label}</div><div class='v {cls}'>{value}</div><div class='s'>{sub}</div></div>"

    def money(x): return f"{'-' if x < 0 else ''}₹{abs(x):,.0f}"
    def cl(x): return "pos" if x > 0 else "neg" if x < 0 else ""

    @st.fragment(run_every=2)
    @safe
    def header():
        act, un, re_ = eng.active(), eng.unrealised(), eng.realised()
        tot = un + re_; wins = [c for c in eng.closed if c["net"] > 0]
        base = eng.base_capital() or 1
        try: eng.maybe_refresh_funds(30)
        except Exception: pass
        try: eng.ensure_alive()                                   # restarts the background engine if it ever died
        except Exception: pass
        today = now_ist().date(); ws = eng.week_start(); wk = eng.period_net(ws) + un
        lastwk = eng.period_net(ws - dt.timedelta(days=7), ws - dt.timedelta(days=1))
        allt = eng.period_net("0000-00-00") + un
        chips = (f"<span class='chip {'c-on' if eng.running else 'c-off'}'>{'● RUNNING' if eng.running else '○ STOPPED'}</span>"
                 f"<span class='chip {'c-on' if eng.market_open() else 'c-off'}'>MARKET {'OPEN' if eng.market_open() else 'CLOSED'}</span>"
                 f"<span class='chip c-paper'>{cfg['EXEC_MODE']}</span><span class='chip c-paper'>SIDE: {cfg['TRADE_SIDE']}</span>"
                 f"<span class='chip c-paper'>{cfg['LOTS']} LOT</span>"
                 + ("<span class='chip c-warn'>⭐ PRIME ONLY</span>" if cfg["PRIME_ONLY"] else "")
                 + ("<span class='chip c-warn'>⏸ ENTRIES PAUSED</span>" if eng.paused else "")
                 + (f"<span class='chip c-real'>⛔ {eng.entries_blocked()}</span>" if eng.entries_blocked() else ""))
        st.markdown(f"<h2 style='margin:0'>📈 Kite Algo Desk Pro</h2>{chips}", unsafe_allow_html=True)
        st.caption(f"{eng.status}  ·  {now_ist():%a %d %b %H:%M:%S} IST")
        hb = f"Scans completed: {eng.cycles_done}" + (f" · last scan {eng.last_scan:%H:%M:%S} (took {eng.last_cycle_secs:.0f}s · {eng.sweep_last[0]} priority charts + {eng.sweep_last[1]} sweep charts re-read · prices & day-highs of all {eng.last_universe} contracts re-checked)" if eng.last_scan else " · no scan completed yet")
        if eng.running and eng.market_open():
            if eng._cycling: hb += f" · 🔄 scanning now ({time.time() - eng.last_scan_ts:.0f} s so far)"
            elif eng.last_scan_ts: hb += f" · next scan in ~{max(0, int(cfg['SCAN_EVERY_MIN'] * 60 - (time.time() - eng.last_scan_ts)))} s"
        st.caption(hb)
        if eng.levels:
            nst_ = len({v["stock"] for v in list(eng.levels.values())})
            st.caption(f"📦 Option data ready: {len(eng.levels)} contracts of {nst_} F&O stocks (loaded {eng.levels_ts}) · every chart that reaches its R1 is re-read every {cfg['SCAN_EVERY_MIN']} min · "
                       f"a chart is traded only after {int(cfg['MIN_TODAY_CANDLES'])} closed candles (entries from its 3rd candle)")
        elif eng.connected and not eng.load_prog:
            st.caption("📦 Option data is not loaded yet - it loads automatically after login (about 8-10 min for all F&O stocks).")
        waited = (time.time() - eng.started_at) if eng.started_at else 0
        every_s = max(480, 3 * cfg["SCAN_EVERY_MIN"] * 60)
        busy = eng._cycling
        stale = eng.running and eng.market_open() and not eng.load_prog and (
            (busy and time.time() - eng.scan_progress > 120) or
            (not busy and ((eng.last_scan is None and waited > 150) or (eng.last_scan is not None and (now_ist() - eng.last_scan).total_seconds() > every_s))))
        if stale: st.error("⚠ The scanner looks stuck (no progress for a while). It restarts itself automatically; if this stays, click **🩺 Diagnostics** in the sidebar.")
        if eng.last_error:
            st.warning("Engine message: " + eng.last_error.splitlines()[0])
            with st.expander("Full error details (click to read)"): st.code(eng.last_error)
        lp = eng.load_prog
        if lp:
            st.progress(min(1.0, lp[0] / max(1, lp[1])), text=f"Loading previous-day option data: {lp[0]}/{lp[1]} stocks - about {int(lp[2] // 60)} min {int(lp[2] % 60)} s left. "
                        f"Once per day, then cached. It starts by itself after login - log in before 9:00 and everything is ready by 9:25.")
        if eng.real_note and eng.mode == "PAPER": st.warning("⚠ " + eng.real_note + "  → open **🏦 Zerodha account & mode** in the sidebar to re-check funds and switch.")
        k = st.columns(8)
        for col, h in zip(k, [kpi("Available funds", money(eng.funds()), "", f"capital {money(base)}"),
                              kpi("Today (net)", money(tot), cl(tot), f"{tot / base * 100:+.2f}%"),
                              kpi("This week", money(wk), cl(wk), f"{wk / base * 100:+.2f}% · last wk {money(lastwk)}"),
                              kpi("Overall", money(allt), cl(allt), f"{allt / base * 100:+.2f}%"),
                              kpi("Unrealised", money(un), cl(un)),
                              kpi("Win rate today", f"{len(wins) / len(eng.closed) * 100:.0f}%" if eng.closed else "–", "", f"{len(eng.closed)} closed"),
                              kpi("Open / limit", f"{len(act)} / {cfg['MAX_POSITIONS']}", "", f"{eng.trade_count}/{cfg['MAX_TRADES_DAY']} entries today"),
                              kpi("Loss limit used", f"{max(0, -tot) / cfg['MAX_DAILY_LOSS'] * 100:.0f}%" if cfg["MAX_DAILY_LOSS"] else "off")]):
            col.markdown(h, unsafe_allow_html=True)

    header()
    if st.session_state.get("diag") is not None:
        with st.expander("🩺 Diagnostics result", expanded=True):
            st.dataframe(st.session_state.diag, hide_index=True, use_container_width=True)
            st.caption("✅ working · ❌ failing (the Detail column says why) · ⚠ warning. Send me a screenshot of this table if something is ❌.")
            if st.button("Close diagnostics"): st.session_state.diag = None; st.rerun()
    tabs = st.tabs(["🎯 Scanner", "🚀 Top Gainers", "⭐ Prime Charts (today)", "🧩 Missed Entries", "📂 Positions", "🧾 Orders", "📜 P&L Journal", "📈 Option Chart & Score", "⚙️ Settings", "🪵 Log"])

    # ---------------- scanner
    with tabs[0]:
        @st.fragment(run_every=3)
        @safe
        def scanner():
            s = eng.scan
            if not s.empty and (s.status == "READY").any():
                rdy_ = s[s.status == "READY"]; b_ = rdy_.iloc[0]
                st.success(f"✅ {len(rdy_)} setup(s) READY · top pick: **{b_['contract']}** (accuracy {b_['accuracy']}%, buy at {b_['plan_limit']} = chart high {b_['trigger']} + gap)")
            if cfg["EXEC_MODE"] == "MANUAL":
                with st.container(border=True):
                    st.markdown("**🖐 Manual trade panel**")
                    if s.empty: st.caption("No scan yet - press Start.")
                    else:
                        opts = {f"{'🏆 ' if r.best else '⭐ ' if r.prime else ''}{r.contract} · {'P' + str(r.prio) if r.prio in (1, 2, 3) else 'no P'} · {r.accuracy}% · limit {r.plan_limit} · {r.status}": i for i, r in s.iterrows()}
                        a, b, c = st.columns([4, 1, 1])
                        pick = a.selectbox("Signal", list(opts), key="man_pick")
                        lots = b.number_input("Lots", 1, 50, int(cfg["LOTS"]), key="man_lots")
                        row = s.loc[opts[pick]]
                        c.write(""); c.write("")
                        if c.button("BUY", type="primary", use_container_width=True, key="man_buy"):
                            ok, msg = eng.enter(row["contract"], row.to_dict(), lots=lots, manual=True)
                            (st.success if ok else st.error)(msg)
                        if not row["prime"]: st.caption("Not a prime (A+) setup.")
                        if row["status"] != "READY": st.caption("⚠ Not READY - manual override ignores the accuracy gate.")
            arm = dict(eng.armed)
            if arm:
                rows_ = []
                for sym_, a_ in sorted(arm.items(), key=lambda kv: kv[1]["rank"]):
                    l_ = eng.px.get(f"NFO:{sym_}")
                    rows_.append({"Armed": ("🏆 BEST" if a_["ev"].get("best") else "⭐ PRIME" if a_["ev"].get("prime") else "🎯"), "Stars": "⭐" * int(a_["ev"].get("stars", 0)), "Contract": sym_,
                                  "Since": a_["since"], "Volume ×": a_["ev"].get("rvol"), "Buy÷Sell book": (eng.flow.get(sym_) or {}).get("ratio"), "10-min high": a_["ev"].get("high10"), "Reference high": round(a_.get("anchor", a_["trigger"]), 2), "Chart high now": eng.dh.get(f"NFO:{sym_}"),
                                  "Buy at": a_.get("stop", a_["trigger"]), "Limit price (= buy price)": tick_up(a_.get("stop", a_["trigger"])), "Worst-case limit": tick_up(a_.get("stop", a_["trigger"]) * (1 + cfg["ENTRY_CHASE_PCT"] / 100)),
                                  "Set by": "YOU" if a_.get("custom") else "algo", "Lots": int(eng.lots_override.get(sym_) or cfg["LOTS"]),
                                  "1 lot ₹": round(a_.get("stop", a_["trigger"]) * (eng.levels.get(sym_) or {}).get("lot", 0)), "LTP": l_,
                                  "Still to rise %": round((a_.get("stop", a_["trigger"]) / l_ - 1) * 100, 2) if l_ else None,
                                  "Check": "⚠ chart high is now above the reference" if (eng.dh.get(f"NFO:{sym_}") or 0) > a_.get("anchor", a_["trigger"]) * 1.002 else "ok"})
                st.markdown("**🎯 Armed - bought when price reaches the buy price (chart high when armed + gap)**")
                st.dataframe(pd.DataFrame(rows_), hide_index=True, use_container_width=True)
            elif cfg["EXEC_MODE"] == "AUTO" and cfg["ENTRY_TRIGGER"] == "Day high break":
                st.caption("🎯 Nothing armed right now - setups that pass all rules are armed here and bought only when price rises the gap above the chart high.")
            ready_syms = [] if s.empty else list(s[s.status == "READY"].contract)
            pick_list = list(dict.fromkeys(list(arm) + ready_syms))
            if pick_list or eng.blocked:
                with st.expander("✋ Cancel / adjust armed & READY setups (your safety switch)", expanded=bool(pick_list)):
                    if pick_list:
                        pick = st.selectbox("Contract", pick_list, key="arm_pick", help="Check the reference high and the buy price against the real chart before the price gets there.")
                        a_ = arm.get(pick)
                        c1, c2, c3 = st.columns(3)
                        if a_:
                            newp = c1.number_input("My buy price (₹)", min_value=0.05, value=float(a_.get("stop", a_["trigger"])), step=0.05, key=f"arm_px_{pick}",
                                                   help="The algo buys this contract only when its price reaches YOUR price (limit order slightly above it).")
                            if c1.button("✔ Use my buy price", key=f"arm_set_{pick}"):
                                st.success("Saved." if eng.set_buy_price(pick, newp) else "This contract is not armed any more.")
                        if c2.button("✖ Cancel this one", key=f"arm_x_{pick}", help="Removes it from armed/READY and skips that stock for the rest of the day."):
                            eng.cancel_armed(pick); st.success(f"Cancelled {pick} - its stock is skipped today.")
                        if c3.button("🧹 Cancel ALL armed & READY", key="arm_xall"):
                            st.success(f"Cancelled {eng.cancel_all_armed(ready_syms)} setup(s) - those stocks are skipped today.")
                        if a_:
                            lot_sz = int((eng.levels.get(pick) or {}).get("lot", 0) or 0); buy_ = float(a_.get("stop", a_["trigger"]))
                            l1, l2 = st.columns([1, 2])
                            nl = l1.number_input("Lots for this contract", min_value=1, max_value=100, value=int(eng.lots_override.get(pick) or cfg["LOTS"]), step=1, key=f"arm_lots_{pick}",
                                                 help="Only for this armed contract. The default for every other trade is 'Lots' in the sidebar.")
                            lim_ = cfg["MAX_LOT_VALUE"]
                            l2.caption(f"1 lot = {lot_sz} qty ≈ ₹{buy_ * lot_sz:,.0f} · {nl} lot(s) ≈ ₹{buy_ * lot_sz * nl:,.0f}"
                                       + (f" · ⚠ 1 lot is above your ₹{lim_:,.0f} per-lot limit - it will not be bought" if lim_ and buy_ * lot_sz > lim_ else ""))
                            if l1.button("✔ Use these lots", key=f"arm_setl_{pick}"): st.success(f"{pick}: {eng.set_lots(pick, nl)} lot(s).")
                    if eng.blocked:
                        st.caption("Cancelled today: " + ", ".join(sorted(eng.blocked)))
                        if st.button("↩ Allow all cancelled stocks again", key="arm_unblock"): eng.allow_all_again()
            if s.empty:
                if eng.cycles_done and eng.last_scan:
                    st.info(f"Last scan {eng.last_scan:%H:%M:%S}: {eng.last_cands} option charts were near/above their R1 and checked in detail - none has produced a setup yet. "
                            f"The scanner re-reads every chart that reaches its R1 every {cfg['SCAN_EVERY_MIN']} minutes. (📡 Option radar below shows how close each contract is.)")
                else:
                    st.info("Scanner fills after the first scan (press ▶ Start). Only option charts near/above their R1 are scanned in detail.")
            else:
                f = st.radio("Show", ["All", "READY", "CE", "PE"], horizontal=True, key="scan_f")
                d = s if f == "All" else s[s.status == "READY"] if f == "READY" else s[s.side == f]
                d = d.assign(status=[("🏆 BEST" if b_ and s_ == "READY" else "⭐ PRIME" if p_ and s_ == "READY" else {"READY": "🟢 READY", "WATCH": "🟡 WATCH"}[s_]) for s_, p_, b_ in zip(d.status, d.prime, d.best)],
                             prime_n=d.prime_n.map(lambda x: f"{x}/5"), stars=d.stars.map(lambda n_: "⭐" * int(n_) if n_ else "–"),
                             prio=[(({1: "🥇 P1", 2: "🥈 P2", 3: "🥉 P3", 8: "✖ no P1/P2/P3", 9: "✖ rejected"}.get(p_, f"P{p_}")) + (f" → P{t_}" if t_ != p_ and p_ not in (8, 9) else "")) for p_, t_ in zip(d.prio, d.tier)])
                d = d[["stock", "side", "contract", "alt", "strike_note", "status", "stars", "prime_n", "prio", "accuracy", "match", "close", "level", "prev_r1", "high10", "trigger", "plan_limit", "lot_value", "rvol", "book_ratio", "day_vol", "ext", "age", "rel", "touch", "touch_line", "note"]].rename(
                    columns=dict(stock="Stock", side="Side", contract="Option contract", alt="Other strikes hidden", strike_note="Strike note", status="Status", stars="Stars", prime_n="Prime match", prio="Priority (→ after touch rule)", accuracy="Accuracy %",
                                 match="Match %", close="Opt 5m close", level="Today R1", prev_r1="Prev R1", high10="10-min high", trigger="Chart high (reference)",
                                 plan_limit="Buy at (fixed high + gap)", lot_value="1 lot cost ₹", rvol="Volume ×", book_ratio="Buy÷Sell book", day_vol="Day volume", touch_line="R1 touch check", ext="Above R1 %", age="Bars since BO", rel="Pivot priority",
                                 touch="Candle touch", note="Blocked by"))
                if st.toggle("Simple view", value=True, key="scan_simple", help="ON: only the columns you need. OFF: every detail."):
                    d = d[["Stock", "Side", "Option contract", "Other strikes hidden", "Strike note", "Status", "Stars", "Accuracy %", "Opt 5m close", "Today R1", "Prev R1", "Chart high (reference)", "Buy at (fixed high + gap)", "1 lot cost ₹", "Volume ×", "Buy÷Sell book", "R1 touch check", "Blocked by"]]
                st.dataframe(d, use_container_width=True, hide_index=True, height=430, column_config={
                    "Accuracy %": st.column_config.ProgressColumn(min_value=0, max_value=100, format="%.1f"),
                    "Match %": st.column_config.ProgressColumn(min_value=0, max_value=100, format="%d")})
            with st.expander("📡 Option radar - how far each contract is from its R1"):
                rr = []
                for sym, lv in list(eng.levels.items()):
                    sp = eng.px.get(f"NFO:{sym}")
                    if sp and lv["side"] in eng.allowed_sides() and lv["today"]["R1"]:
                        rr.append({"Contract": sym, "Side": lv["side"], "LTP": sp, "R1": round(lv["today"]["R1"], 2), "% to R1": round((lv["today"]["R1"] / sp - 1) * 100, 2)})
                if rr: st.dataframe(pd.DataFrame(rr).sort_values("% to R1", key=abs), use_container_width=True, hide_index=True, height=300)
                else: st.caption("Radar fills once the engine has loaded option pivots.")
        scanner()

    # ---------------- top gainers
    with tabs[1]:
        @st.fragment(run_every=5)
        @safe
        def gainers():
            c1, c2, c3 = st.columns([2, 2, 1])
            side_ = c1.radio("Show", ["All", "CE", "PE"], horizontal=True, key="tg_side", help="All = CE and PE combined")
            show_all = c3.checkbox("All", value=False, key="tg_all", help="Show every loaded option contract, ranked")
            nn = c2.number_input("How many (top N)", min_value=1, max_value=5000, value=int(cfg["TG_N"]), step=5, key="tg_n", disabled=show_all)
            g = eng.top_gainers(n=0 if show_all else int(nn), side=side_)
            if g.empty:
                st.info("Top gainers fill once the engine has option prices (press ▶ Start, or wait for market hours)."); return
            st.caption(f"{len(g)} of {len(eng.levels)} loaded option contracts ({side_}), ranked by {'day-high gain' if cfg['TG_SORT'] == 'Day-high gain' else 'change vs yesterday close'}. "
                       f"Yesterday close below ₹{cfg['TG_MIN_PRICE']:g} is ignored. The reason column is the algo's replay of that chart with your current rules.")
            st.dataframe(g, use_container_width=True, hide_index=True, height=min(900, 40 + 35 * len(g)), column_config={
                "Why no entry (clear reason)": st.column_config.TextColumn(width="large"), "Algo status": st.column_config.TextColumn(width="medium"),
                "Change %": st.column_config.NumberColumn(format="%.1f%%"), "Day-high gain %": st.column_config.NumberColumn(format="%.1f%%")})
        gainers()

    # ---------------- prime charts of the day
    with tabs[2]:
        @st.fragment(run_every=10)
        @safe
        def prime_tab():
            c1, c2, c3, c4 = st.columns([1.6, 3, 1.3, 1.8])
            side_ = c1.radio("Side", ["All", "CE", "PE"], horizontal=True, key="pr_side")
            lvl_ = c2.radio("Show", ["Prime only", "Near-prime (3+ of 5)", "All breakouts"], horizontal=True, key="pr_lvl")
            nn = c3.number_input("Show up to", min_value=1, max_value=1000, value=100, step=10, key="pr_n")
            srt = c4.selectbox("Sort by", ["Best first", "Potential gain", "Earliest"], key="pr_sort")
            d = eng.prime_today(side_, lvl_, nn, srt)
            st.caption(f"Every option chart (CE and PE) that made a prime / near-prime breakout today, judged with your current rules and replayed candle by candle - {len(eng._info)} charts analysed so far, refreshed after every scan. "
                       "Use it at the end of the day to compare which chart had the best prime setup, what it gave, and what the algo did.")
            if d.empty: st.info("No prime setup found yet today for this filter (charts are analysed after each scan; try 'Near-prime' or 'All breakouts')."); return
            g_ = d.groupby("Side").agg(Charts=("Contract", "count"), Prime=("Prime", lambda x: int((x == "⭐ PRIME").sum())), **{"Avg potential gain %": ("Potential gain %", "mean"), "Best gain %": ("Potential gain %", "max")}).round(1).reset_index()
            b_ = d.loc[d["Potential gain %"].idxmax()]
            m1, m2, m3 = st.columns(3)
            m1.metric("Charts listed", len(d)); m2.metric("Prime (5-criteria)", int((d.Prime == "⭐ PRIME").sum()))
            m3.metric("Best potential gain", f"{b_['Potential gain %']:.1f}%", b_["Contract"], delta_color="off")
            st.dataframe(g_, use_container_width=True, hide_index=True)
            st.dataframe(d, use_container_width=True, hide_index=True, height=min(900, 40 + 35 * len(d)), column_config={
                "What the algo did": st.column_config.TextColumn(width="large"), "Passed": st.column_config.TextColumn(width="large"), "Missing": st.column_config.TextColumn(width="medium"),
                "Potential gain %": st.column_config.NumberColumn(format="%.1f%%"), "Accuracy %": st.column_config.NumberColumn(format="%.1f")})
            st.download_button("⬇ Download today's prime list (CSV)", d.to_csv(index=False).encode("utf-8"), file_name=f"prime_charts_{now_ist():%Y-%m-%d}.csv", mime="text/csv", key="pr_dl")
        prime_tab()

    # ---------------- missed potential entries
    with tabs[3]:
        @st.fragment(run_every=10)
        @safe
        def missed_tab():
            c1, c2, c3 = st.columns([2, 2, 2])
            side_ = c1.radio("Side", ["All", "CE", "PE"], horizontal=True, key="ms_side")
            mg = c2.number_input("Minimum potential gain %", min_value=0.0, max_value=1000.0, value=20.0, step=5.0, key="ms_gain", help="Gain from the buy level to the peak after it")
            nn = c3.number_input("Show up to", min_value=1, max_value=1000, value=50, step=10, key="ms_n")
            d = eng.missed(side_, mg, nn)
            st.caption(f"Charts that closed above R1, later reached the algo's buy level and kept running - but were NOT bought. Analysed from the {len(eng._info)} charts read today with your current rules; updates after every scan.")
            if d.empty: st.info("Nothing missed at this gain level so far (or the charts have not been analysed yet)."); return
            st.dataframe(d, use_container_width=True, hide_index=True, height=min(900, 40 + 35 * len(d)), column_config={
                "Exact reason it was missed": st.column_config.TextColumn(width="large"), "Potential gain %": st.column_config.NumberColumn(format="%.1f%%")})
        missed_tab()

    # ---------------- positions
    with tabs[4]:
        @st.fragment(run_every=2)
        @safe
        def positions():
            act = eng.active()
            if not act: st.info("No active trades"); return
            d = pd.DataFrame(act)
            d["P&L ₹"] = ((d.ltp - d.entry) * d.qty).round(2)
            d["P&L %"] = ((d.ltp / d.entry - 1) * 100).round(2)
            d["Kill px"] = (d.entry * (1 - cfg["SL_PCT"] / 100)).round(2) if cfg["SL_PCT"] else np.nan
            d["Target"] = [p.get("tgt_px") for p in act]
            st.dataframe(d[["stock", "symbol", "side", "qty", "entry", "ltp", "P&L ₹", "P&L %", "Target", "Kill px", "status", "prio", "accuracy", "entry_time", "src"]],
                         use_container_width=True, hide_index=True)
            xr_ = (f"option 5-min {cfg['EXIT_CONDITION'].lower()} {cfg['EXIT_MA']} {cfg['MA_TYPE'] if cfg['EXIT_MA_TYPE'] == 'Same as entry' else cfg['EXIT_MA_TYPE']}"
                   f"{' (x' + str(cfg['EXIT_CONFIRM']) + ' candles)' if cfg['EXIT_CONFIRM'] > 1 else ''}, checked at every candle close") if cfg["EXIT_ON_MA"] else "MA exit is OFF"
            st.caption(f"Exit rules: {xr_} · stop-loss {('-' + format(cfg['SL_PCT'], 'g') + '%') if cfg['SL_PCT'] else 'off'} · target {(format(cfg['TARGET_PCT'], 'g') + '%') if cfg['TARGET_PCT'] else 'off'}"
                       f" · trailing {('from +' + format(cfg['TRAIL_ON_PCT'], 'g') + '%, gap ' + format(cfg['TRAIL_GAP_PCT'], 'g') + '%') if cfg['TRAIL_ON_PCT'] else 'off'}. Change in the sidebar or Settings → Exits & risk.")
            for p in act:
                if p["status"] != "OPEN": continue
                pid, e_ = p["id"], float(p["entry"])
                with st.container(border=True):
                    tg_ = p.get("tgt_px")
                    st.markdown(f"**{p['symbol']}** · entry {e_} · LTP {p['ltp']} ({(p['ltp'] / e_ - 1) * 100:+.1f}%) · exit rule: " + (f"🎯 **your target {tg_} ({(tg_ / e_ - 1) * 100:+.1f}%)** + MA exit" if tg_ else "5-min MA exit (default)"))
                    kp, kq = f"tp_{pid}", f"tq_{pid}"
                    if kp not in st.session_state:
                        st.session_state[kp] = float(tg_ or tick_up(e_ * 1.2)); st.session_state[kq] = round((st.session_state[kp] / e_ - 1) * 100, 1)
                    def _p2q(kp=kp, kq=kq, e_=e_): st.session_state[kq] = round((st.session_state[kp] / e_ - 1) * 100, 1)
                    def _q2p(kp=kp, kq=kq, e_=e_): st.session_state[kp] = tick_up(e_ * (1 + st.session_state[kq] / 100))
                    c1, c2, c3, c4, c5 = st.columns([2, 2, 1.4, 1.6, 1.2])
                    c1.number_input("Target price ₹", min_value=0.05, step=0.05, format="%.2f", key=kp, on_change=_p2q)
                    c2.number_input("Target % vs entry", step=1.0, format="%.1f", key=kq, on_change=_q2p)
                    c3.write(""); c3.write("")
                    if c3.button("🎯 Set target", key=f"st_{pid}", use_container_width=True): st.success(eng.set_target(pid, st.session_state[kp]))
                    c4.write(""); c4.write("")
                    if c4.button("↩ Back to MA exit", key=f"sc_{pid}", use_container_width=True): st.info(eng.set_target(pid, None))
                    c5.write(""); c5.write("")
                    if c5.button("⏹ Exit now", key=f"x_{pid}", use_container_width=True): eng.exit(p, "Manual exit")
        positions()

    with tabs[5]:
        @st.fragment(run_every=3)
        @safe
        def orders():
            if eng.orders: st.dataframe(pd.DataFrame(eng.orders[::-1]), use_container_width=True, hide_index=True)
            else: st.info("No orders yet")
        orders()

    # ---------------- journal
    with tabs[6]:
        @st.fragment(run_every=5)
        @safe
        def journal():
            h = eng.hist.copy()
            c1, c2, c3 = st.columns([2, 1, 1])
            period = c1.radio("Period", ["Today", "This week", "Last week", "This month", "Last 30 days", "All time", "Custom"], index=5, horizontal=True, key="jr_p")
            modes = c2.selectbox("Mode", ["Current", "PAPER", "REAL", "Both"], key="jr_m")
            basis = c3.selectbox("P&L basis", ["Net", "Gross"], index=0 if cfg["PNL_BASIS"] == "Net" else 1, key="jr_b")
            if len(h):
                h["net"] = pd.to_numeric(h["net"]); h["gross"] = pd.to_numeric(h["gross"]); h["charges"] = pd.to_numeric(h["charges"])
                h["accuracy"] = pd.to_numeric(h["accuracy"], errors="coerce")
                h = h[h["mode"] == eng.mode] if modes == "Current" else h if modes == "Both" else h[h["mode"] == modes]
            today = now_ist().date()
            ws_ = eng.week_start()
            since = {"Today": today, "This week": ws_, "Last week": ws_ - dt.timedelta(days=7), "This month": today.replace(day=1),
                     "Last 30 days": today - dt.timedelta(days=30), "All time": dt.date(2000, 1, 1), "Custom": dt.date(2000, 1, 1)}[period]
            until = ws_ - dt.timedelta(days=1) if period == "Last week" else today
            if period == "Custom":
                r_ = st.date_input("Date range", value=(today - dt.timedelta(days=30), today), key="jr_rng")
                if isinstance(r_, (list, tuple)) and len(r_) == 2: since, until = r_
            v = h[(h["date"].astype(str) >= str(since)) & (h["date"].astype(str) <= str(until))].copy() if len(h) else h
            if v.empty: st.info("No closed trades in this period yet."); return
            col = "net" if basis == "Net" else "gross"
            base = eng.base_capital() or 1
            w, l = v[v[col] > 0], v[v[col] <= 0]
            pf = w[col].sum() / abs(l[col].sum()) if len(l) and l[col].sum() else float("inf")
            eq = v[col].cumsum(); dd = (eq - eq.cummax()).min()
            daily = v.groupby("date")[col].sum()
            m = st.columns(6)
            m[0].metric(f"{basis} P&L", money(v[col].sum()), f"{v[col].sum() / base * 100:+.2f}% of capital")
            m[1].metric("Trades", len(v)); m[2].metric("Win rate", f"{len(w) / len(v) * 100:.0f}%")
            m[3].metric("Avg win / loss", f"{money(w[col].mean() if len(w) else 0)} / {money(l[col].mean() if len(l) else 0)}")
            m[4].metric("Profit factor", "∞" if pf == float("inf") else f"{pf:.2f}"); m[5].metric("Max drawdown", money(dd))
            m = st.columns(6)
            m[0].metric("Charges (est.)", money(v.charges.sum())); m[1].metric("Expectancy / trade", money(v[col].mean()))
            m[2].metric("Best day", money(daily.max())); m[3].metric("Worst day", money(daily.min()))
            m[4].metric("Green days", f"{(daily > 0).sum()} / {len(daily)}"); m[5].metric("Best trade", money(v[col].max()))
            # period summary
            rows = []
            for nm, sd, ud in [("Today", today, today), ("This week", ws_, today), ("Last week", ws_ - dt.timedelta(days=7), ws_ - dt.timedelta(days=1)),
                               ("This month", today.replace(day=1), today), ("All time", dt.date(2000, 1, 1), today)]:
                x = h[(h["date"].astype(str) >= str(sd)) & (h["date"].astype(str) <= str(ud))] if len(h) else h
                rows.append({"Period": nm, "Trades": len(x), f"{basis} P&L ₹": round(float(x[col].sum()), 0) if len(x) else 0,
                             "% of capital": round(float(x[col].sum()) / base * 100, 2) if len(x) else 0,
                             "Win rate %": round(float((x[col] > 0).mean() * 100), 0) if len(x) else 0})
            st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)
            g1, g2 = st.columns(2)
            f = go.Figure(go.Bar(x=daily.index.astype(str), y=daily.values, marker_color=["#16a34a" if x > 0 else "#dc2626" for x in daily.values]))
            f.update_layout(height=260, margin=dict(l=0, r=0, t=25, b=0), title="Daily P&L")
            g1.plotly_chart(f, use_container_width=True)
            f = go.Figure(go.Scatter(x=list(range(1, len(eq) + 1)), y=eq, mode="lines+markers", fill="tozeroy"))
            f.update_layout(height=260, margin=dict(l=0, r=0, t=25, b=0), title="Equity curve (cumulative)", xaxis_title="Trade #")
            g2.plotly_chart(f, use_container_width=True)
            b1, b2, b3, b4 = st.columns(4)
            v["setup"] = v["prime"].astype(str).str.lower().map(lambda x: "⭐ Prime" if x == "true" else "Normal")
            agg = lambda k: v.groupby(k)[col].agg(Trades="count", PnL="sum", Win=lambda s: round((s > 0).mean() * 100)).round(0).reset_index()
            b1.markdown("**By side**"); b1.dataframe(agg("side"), hide_index=True, use_container_width=True)
            b2.markdown("**By priority tier**"); b2.dataframe(agg("prio"), hide_index=True, use_container_width=True)
            vr = v.assign(reason=v.reason.astype(str).str.replace(r"[\d.]+%?", "", regex=True).str.strip())
            b3.markdown("**By exit reason**"); b3.dataframe(vr.groupby("reason")[col].agg(Trades="count", PnL="sum").round(0).reset_index(), hide_index=True, use_container_width=True)
            b4.markdown("**Prime vs normal**"); b4.dataframe(agg("setup"), hide_index=True, use_container_width=True)
            with st.expander("📅 Daily history (every saved day)"):
                dd_ = v.groupby("date").agg(Trades=(col, "count"), PnL=(col, "sum"), Win=(col, lambda x_: round((x_ > 0).mean() * 100))).reset_index()
                dd_["Cumulative"] = dd_["PnL"].cumsum(); dd_["Day %"] = (dd_["PnL"] / base * 100).round(2)
                st.dataframe(dd_[::-1].round(0), hide_index=True, use_container_width=True)
                st.caption(f"{len(dd_)} trading day(s) saved · journal file: {os.path.abspath(JOURNAL_FILE)}")
            st.dataframe(v[::-1], use_container_width=True, hide_index=True)
            st.download_button("⬇ Download trades (CSV)", v.to_csv(index=False), "trades.csv", key="dl_trades")
        journal()

    # ---------------- option chart & score
    with tabs[7]:
        @st.fragment(run_every=5)
        @safe
        def chart():
            lvs, cds = eng.levels, dict(eng.candles)                       # one consistent snapshot for this refresh
            names = [n for n in cds if n in lvs]
            if not names: st.info("Option charts appear for contracts the scanner evaluates."); return
            n = st.selectbox("Option contract", sorted(names), key="chartsel")
            if n not in lvs or n not in cds: st.info("Refreshing option data..."); return
            d = cds[n].tail(150); lv = lvs[n]["today"]; pv = lvs[n]["prev"]
            f = go.Figure(go.Candlestick(x=d.date, open=d.open, high=d.high, low=d.low, close=d.close, name=n))
            for i in (cfg["MA1"], cfg["MA2"], cfg["MA3"], cfg["MA4"]):
                f.add_scatter(x=d.date, y=d[f"ma{i}"], name=f"MA{i}", line=dict(width=1.3))
            f.add_scatter(x=d.date, y=d["xma"], name=f"EXIT MA{cfg['EXIT_MA']}", line=dict(width=2, dash="dash", color="#ef4444"))
            f.add_hrect(y0=lv["BC"], y1=lv["TC"], fillcolor="rgba(120,120,255,.12)", line_width=0, annotation_text="CPR")
            for kk in ("P", "R1", "R2"): f.add_hline(y=lv[kk], line_dash="dot", annotation_text=f"today {kk}", line_width=1)
            for kk in ("R1", "R2"): f.add_hline(y=pv[kk], line_dash="dash", annotation_text=f"prev {kk}", line_width=1, line_color="gray")
            f.update_layout(height=520, xaxis_rangeslider_visible=False, margin=dict(l=0, r=0, t=10, b=0))
            f.update_xaxes(rangebreaks=[dict(bounds=["sat", "mon"]), dict(bounds=[15.5, 9.25], pattern="hour")])
            st.plotly_chart(f, use_container_width=True)
            ev = eng.last_eval.get(n)
            if ev:
                with st.expander(f"Score breakdown: {ev['accuracy']}%  ({'P' + str(ev['prio']) if ev['prio'] in (1, 2, 3) else 'no P1/P2/P3 case'}, {'eligible' if ev['eligible'] else 'blocked: ' + ev['note']})", expanded=True):
                    st.dataframe(pd.DataFrame([dict(Factor=k, Points=v_[0], Max=v_[1]) for k, v_ in ev["breakdown"].items()]), hide_index=True, use_container_width=True)
                    if ev.get("prime_checks"):
                        st.markdown(f"**⭐ Prime pattern: {ev['prime_n']}/5** ({'PRIME' if ev['prime'] else 'not prime'})")
                        for k_, ok_ in ev["prime_checks"].items(): st.write(("✅ " if ok_ else "⬜ ") + k_)
                    st.caption(f"{ev['rel']}  ·  {ev['touch']}  ·  {ev['age']} bars since breakout  ·  {ev.get('n_today', '?')} candles closed today  ·  first-10-min high {ev['high10']} · breakout candle high {ev['bo_high']} → reference high {ev['trigger']} (chart high so far {ev['day_high']}) → buy at {ev['plan_limit']}")
        chart()

    # ---------------- settings
    with tabs[8]:
        st.markdown("**Presets**")
        pc = st.columns(len(PRESETS) + 1)
        for col, (name, vals) in zip(pc, PRESETS.items()):
            if col.button(name, use_container_width=True): eng.apply_cfg(vals); st.rerun()
        if pc[-1].button("Reset all to defaults", use_container_width=True): eng.apply_cfg(DEFAULTS); st.rerun()
        ver = eng.cfg_ver
        with st.form("settings"):
            new = {}
            for title, items in SPEC:
                with st.expander(title, expanded=title.startswith(("💰", "📊", "🧾"))):
                    cols = st.columns(3)
                    for j, (k, label, kind, a) in enumerate(items):
                        col, wk, v = cols[j % 3], f"cfg_{k}_{ver}", cfg[k]
                        if kind == "int": new[k] = col.number_input(label, value=int(v), step=a.get("step", 1), min_value=a.get("min", 0), max_value=a.get("max"), key=wk)
                        elif kind == "float": new[k] = col.number_input(label, value=float(v), step=a.get("step", 0.1), min_value=0.0, key=wk)
                        elif kind == "bool": new[k] = col.toggle(label, value=bool(v), key=wk)
                        elif kind == "select": new[k] = col.selectbox(label, a["options"], index=(a["options"].index(v) if v in a["options"] else len(a["options"]) - 1), key=wk)
                        elif kind == "time": new[k] = f"{col.time_input(label, value=T(v), step=60, key=wk):%H:%M}"
            if st.form_submit_button("💾 Apply & save settings", type="primary"):
                errs = []
                if not (new["MA1"] < new["MA2"] < new["MA3"] < new["MA4"]): errs.append("MA lengths must be increasing (MA1 < MA2 < MA3 < MA4).")
                if not (T(new["ENTRY_START"]) < T(new["LAST_ENTRY"]) < T(new["SQUARE_OFF"])): errs.append("Times must satisfy first entry < last entry < square-off.")
                if T(new["ENTRY_START"]) < dt.time(9, 25): errs.append("First entry time cannot be earlier than 09:25.")
                if errs:
                    for msg_ in errs: st.error(msg_)
                else: eng.apply_cfg(new); st.success("Saved - applies from the next scan."); st.rerun()
        with st.expander("💾 Data & backup (trade history for backtesting)"):
            st.write(f"Saved in **{os.path.abspath(DATA_DIR)}**: settings, full trade journal (every day), today's open positions, and a signal log of every eligible setup the scanner saw.")
            try:
                jr = len(eng.hist); sl = len(pd.read_csv(SIGNAL_LOG)) if os.path.exists(SIGNAL_LOG) else 0
                st.caption(f"Journal: {jr} trades · Signal log: {sl} rows")
            except Exception: pass
            st.download_button("⬇ Download full backup (zip)", make_backup(), f"kite_algo_backup_{now_ist():%Y%m%d}.zip", key="dl_bk")
            if os.path.exists(SIGNAL_LOG): st.download_button("⬇ Download signal log (CSV)", open(SIGNAL_LOG, "rb").read(), "signal_log.csv", key="dl_sig")
            up = st.file_uploader("Restore from backup (zip)", type="zip", key="bk_up")
            if up is not None and st.button("♻ Restore backup", key="bk_go"):
                n_ = restore_backup(up.getvalue()); eng.hist = eng.load_hist(); eng.cfg.update(load_cfg()); eng.cfg_ver += 1
                st.success(f"Restored {n_} file(s)."); st.rerun()
        st.caption(f"Settings file: {SETTINGS_FILE}  ·  journal: {JOURNAL_FILE}")

    with tabs[9]:
        @st.fragment(run_every=3)
        @safe
        def logs(): st.text("\n".join(eng.logs[:80]))
        logs()


if os.environ.get("ALGO_NO_UI") != "1":
    import streamlit as st
    import plotly.graph_objects as go

    @st.cache_resource
    def get_engine(): return Engine()

    ui(st, go, get_engine())
