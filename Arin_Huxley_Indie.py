# indie:lang_version = 5
# Arin Huxley: MTF Fair Value Gap + BPR + MSS/BOS + Order Blocks  -  versi Indie untuk Exness Terminal
# Port dari skrip Pine "Arin Huxley" (turunan "Fair Value Gap", "ICT Concepts" dan "Order Blocks & Breaker Blocks" [LuxAlgo])
# Lisensi: CC BY-NC-SA 4.0 https://creativecommons.org/licenses/by-nc-sa/4.0/  (c) LuxAlgo
#
# Cara kerja multi timeframe:
#   Candle TF slot (1D / 1H / 30M / 15M) dirakit sendiri dari candle chart (bucket waktu UTC),
#   jadi hasil FVG/BPR sama di semua TF chart selama TF chart <= TF slot dan TF slot kelipatan TF chart.
#   State hanya di-commit dari candle chart yang sudah close. Candle yang sedang berjalan dihitung
#   di salinan state (tidak mengubah state asli) lalu digambar  =>  realtime tanpa merusak histori.
#   Semua gambar memakai "pool" objek yang dibuat sekali di __init__, lalu digambar ulang di bar terakhir.

from math import nan, isnan
from dataclasses import dataclass
from indie import indicator, param, MainContext, Color, line_style
from indie.color import rgba
from indie.drawings import Rectangle, LabelAbs, LabelRel, LineSegment, AbsolutePosition, RelativePosition, vertical_anchor, horizontal_anchor, callout_position


HIST_CAP = 800       # jumlah candle TF slot yang disimpan (untuk cek mitigasi area BPR)
MS_CAP = 100         # jumlah maksimum garis MSS/BOS yang disimpan


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------
@dataclass
class Gap:
    top: float
    bot: float
    side: int
    t0: float
    mt: float
    hid: bool
    c3: float


@dataclass
class Bpr:
    top: float
    bot: float
    side: int
    t0: float
    mit: bool
    et: float


@dataclass
class Cfg:
    fvg_min: float
    bpr_min: float
    newer: bool
    keep_mit: bool
    max_fvg: int
    max_bpr: int


@dataclass
class Slot:
    sec: float          # panjang candle TF slot dalam satuan waktu chart
    gaps: list[Gap]
    pend: list[Gap]
    bprs: list[Bpr]
    last0: float
    last1: float
    hT: list[float]     # histori candle TF slot yang sudah close
    hO: list[float]
    hH: list[float]
    hL: list[float]
    hC: list[float]
    atr: float          # ATR(14) gaya RMA (sama dengan ta.atr)
    tr_sum: float
    tr_n: int
    fT: float           # candle TF slot yang sedang terbentuk
    fO: float
    fH: float
    fL: float
    fC: float
    live: bool          # True = salinan realtime (histori dipakai bersama, tidak boleh dipangkas)


@dataclass
class MsRec:
    kind: int           # 0 MSS bull, 1 MSS bear, 2 BOS bull, 3 BOS bear
    x1: float
    y: float
    x2: float


@dataclass
class Ms:
    hT: list[float]
    hH: list[float]
    hL: list[float]
    zd: list[int]
    zx: list[float]
    zy: list[float]
    sdir: int
    recs: list[MsRec]


@dataclass
class MsCfg:
    show: bool
    present: bool
    left: int
    bos: bool


# ---------------------------------------------------------------------------
# Helper FVG / BPR
# ---------------------------------------------------------------------------
def new_slot() -> Slot:
    g: list[Gap] = []
    q: list[Gap] = []
    b: list[Bpr] = []
    ht: list[float] = []
    ho: list[float] = []
    hh: list[float] = []
    hl: list[float] = []
    hc: list[float] = []
    return Slot(0.0, g, q, b, -1.0, -1.0, ht, ho, hh, hl, hc, nan, 0.0, 0, nan, nan, nan, nan, nan, False)


def clone_slot(s: Slot) -> Slot:
    g: list[Gap] = []
    for x in s.gaps:
        g.append(Gap(x.top, x.bot, x.side, x.t0, x.mt, x.hid, x.c3))
    q: list[Gap] = []
    for x in s.pend:
        q.append(Gap(x.top, x.bot, x.side, x.t0, x.mt, x.hid, x.c3))
    b: list[Bpr] = []
    for y in s.bprs:
        b.append(Bpr(y.top, y.bot, y.side, y.t0, y.mit, y.et))
    # Histori TIDAK disalin (hemat waktu): dipakai bersama, lalu dipotong kembali dengan trim_back
    return Slot(s.sec, g, q, b, s.last0, s.last1,
                s.hT, s.hO, s.hH, s.hL, s.hC,
                s.atr, s.tr_sum, s.tr_n, s.fT, s.fO, s.fH, s.fL, s.fC, True)


def tail_list(x: list[float], k: int) -> list[float]:
    out: list[float] = []
    for i in range(len(x) - k, len(x)):
        out.append(x[i])
    return out


def trim_back(x: list[float], n0: int) -> None:
    while len(x) > n0:
        x.pop()


def tf_label(sec: int) -> str:
    res = ''
    if sec >= 86400:
        res = f'{int(sec / 86400)}D'
    elif sec >= 3600:
        res = f'{int(sec / 3600)}H'
    else:
        res = f'{int(sec / 60)}M'
    return res


# Full body: open & close sama-sama di luar zona (menutup seluruh zona, atau seluruhnya di sisi jauh zona)
def full_body(side: int, z_top: float, z_bot: float, o: float, c: float) -> bool:
    hi = max(o, c)
    lo = min(o, c)
    spans = hi >= z_top and lo <= z_bot
    beyond = False
    if side == -1:
        beyond = lo > z_top
    else:
        beyond = hi < z_bot
    return spans or beyond


# Area calon BPR sudah termitigasi full body oleh candle TF slot antara t_from (exclusive) dan t_to (exclusive)?
def overlap_mitigated(side: int, o_top: float, o_bot: float, t_from: float, t_to: float, s: Slot) -> bool:
    m = False
    k = len(s.hT) - 1
    while k >= 0 and not m:
        tk = s.hT[k]
        if tk <= t_from:
            k = -1
        else:
            if tk < t_to:
                if full_body(side, o_top, o_bot, s.hO[k], s.hC[k]):
                    m = True
            k -= 1
    return m


# Satu langkah state untuk satu candle TF slot: mitigasi full body -> FVG baru -> BPR
def step(s: Slot, cfg: Cfg, d: int, tp: float, bt: float, t0: float, atr_v: float, ct: float, co: float, cc: float) -> None:
    if ct != s.last1:
        s.last1 = ct
        i = len(s.gaps) - 1
        while i >= 0:
            g = s.gaps[i]
            if full_body(g.side, g.top, g.bot, co, cc):
                g.mt = ct
                s.pend.append(g)
                s.gaps.pop(i)
                if len(s.pend) > 20:
                    s.pend.pop(0)
            i -= 1
        j = len(s.bprs) - 1
        while j >= 0:
            b = s.bprs[j]
            if not b.mit:
                if full_body(b.side, b.top, b.bot, co, cc):
                    if cfg.keep_mit:
                        b.mit = True
                        b.et = ct + s.sec
                    else:
                        s.bprs.pop(j)
            j -= 1

    if d != 0 and t0 != s.last0:
        s.last0 = t0
        a = 0.0
        if not isnan(atr_v):
            a = atr_v
        if (tp - bt) > a * cfg.fvg_min:
            n_form = 0

            # a) FVG lawan yang masih berlaku (tampil maupun tersembunyi) dan overlap -> satu BPR per pasangan
            i2 = len(s.gaps) - 1
            while i2 >= 0:
                og = s.gaps[i2]
                if og.side != d:
                    tt = min(tp, og.top)
                    bb = max(bt, og.bot)
                    if tt - bb > a * cfg.bpr_min:
                        if not overlap_mitigated(og.side, tt, bb, og.c3, t0, s):
                            bd = og.side
                            if cfg.newer:
                                bd = d
                            s.bprs.append(Bpr(tt, bb, bd, min(t0, og.t0), False, 0.0))
                            og.hid = True
                            n_form += 1
                i2 -= 1

            # b) FVG lawan yang baru termitigasi full body oleh candle pembentuk FVG baru ini (mt >= t0)
            j2 = len(s.pend) - 1
            while j2 >= 0:
                pg = s.pend[j2]
                if pg.mt < t0:
                    s.pend.pop(j2)
                elif pg.side != d:
                    tt2 = min(tp, pg.top)
                    bb2 = max(bt, pg.bot)
                    if tt2 - bb2 > a * cfg.bpr_min:
                        if not overlap_mitigated(pg.side, tt2, bb2, pg.c3, t0, s):
                            bd2 = pg.side
                            if cfg.newer:
                                bd2 = d
                            s.bprs.append(Bpr(tt2, bb2, bd2, min(t0, pg.t0), False, 0.0))
                            n_form += 1
                j2 -= 1

            while len(s.bprs) > cfg.max_bpr:
                s.bprs.pop(0)

            # Belum jadi BPR: FVG biasa (tampil). Sudah jadi BPR: disimpan tersembunyi supaya bisa berpasangan lagi.
            s.gaps.append(Gap(tp, bt, d, t0, 0.0, n_form > 0, ct))
            if len(s.gaps) > cfg.max_fvg * 2:
                s.gaps.pop(0)


# Deteksi FVG dari candle 1 (h2/l2), candle 2 (c1) dan candle 3 (hi/lo/ct/co/cc), lalu jalankan step
def detect_step(s: Slot, cfg: Cfg, h2: float, l2: float, c1: float, hi: float, lo: float,
                t0: float, atr_v: float, ct: float, co: float, cc: float) -> None:
    d = 0
    tp = nan
    bt = nan
    if lo > h2 and c1 > h2:
        d = 1
        tp = lo
        bt = h2
    elif hi < l2 and c1 < l2:
        d = -1
        tp = l2
        bt = hi
    step(s, cfg, d, tp, bt, t0, atr_v, ct, co, cc)


# Candle TF slot yang sedang terbentuk dinyatakan close: update ATR, simpan ke histori, deteksi FVG
def close_candle(s: Slot, cfg: Cfg) -> None:
    n0 = len(s.hC)
    tr = s.fH - s.fL
    if n0 > 0:
        pc = s.hC[n0 - 1]
        tr = max(tr, max(abs(s.fH - pc), abs(s.fL - pc)))
    if s.tr_n < 14:
        s.tr_sum += tr
        s.tr_n += 1
        if s.tr_n == 14:
            s.atr = s.tr_sum / 14.0
    else:
        s.atr = (s.atr * 13.0 + tr) / 14.0

    s.hT.append(s.fT)
    s.hO.append(s.fO)
    s.hH.append(s.fH)
    s.hL.append(s.fL)
    s.hC.append(s.fC)
    n = len(s.hT)
    if n >= 3:
        detect_step(s, cfg, s.hH[n - 3], s.hL[n - 3], s.hC[n - 2], s.hH[n - 1], s.hL[n - 1],
                    s.hT[n - 3], s.atr, s.hT[n - 1], s.hO[n - 1], s.hC[n - 1])
    # Pangkas berkala (bukan per candle) supaya ringan
    if n > HIST_CAP * 2 and not s.live:
        s.hT = tail_list(s.hT, HIST_CAP)
        s.hO = tail_list(s.hO, HIST_CAP)
        s.hH = tail_list(s.hH, HIST_CAP)
        s.hL = tail_list(s.hL, HIST_CAP)
        s.hC = tail_list(s.hC, HIST_CAP)


# Masukkan satu candle chart ke perakit candle TF slot
def add_bar(s: Slot, cfg: Cfg, t: float, o: float, h: float, l: float, c: float) -> None:
    bucket = float(int(t / s.sec)) * s.sec
    if isnan(s.fT):
        s.fT = bucket
        s.fO = o
        s.fH = h
        s.fL = l
        s.fC = c
    elif bucket != s.fT:
        close_candle(s, cfg)
        s.fT = bucket
        s.fO = o
        s.fH = h
        s.fL = l
        s.fC = c
    else:
        s.fH = max(s.fH, h)
        s.fL = min(s.fL, l)
        s.fC = c


# Deteksi memakai candle TF slot yang SEDANG berjalan (realtime), hanya untuk salinan state
def live_forming(s: Slot, cfg: Cfg) -> None:
    n = len(s.hT)
    if n >= 2 and not isnan(s.fT):
        pc = s.hC[n - 1]
        tr = max(s.fH - s.fL, max(abs(s.fH - pc), abs(s.fL - pc)))
        atr_v = nan
        if s.tr_n >= 14:
            atr_v = (s.atr * 13.0 + tr) / 14.0
        elif s.tr_n == 13:
            atr_v = (s.tr_sum + tr) / 14.0
        detect_step(s, cfg, s.hH[n - 2], s.hL[n - 2], s.hC[n - 1], s.fH, s.fL,
                    s.hT[n - 2], atr_v, s.fT, s.fO, s.fC)


# ---------------------------------------------------------------------------
# Helper MSS / BOS (meniru ICT Concepts [LuxAlgo], hanya TF chart)
# ---------------------------------------------------------------------------
def new_ms() -> Ms:
    ht: list[float] = []
    hh: list[float] = []
    hl: list[float] = []
    zd: list[int] = []
    zx: list[float] = []
    zy: list[float] = []
    for i in range(50):
        zd.append(0)
        zx.append(0.0)
        zy.append(nan)
    r: list[MsRec] = []
    return Ms(ht, hh, hl, zd, zx, zy, 0, r)


def ms_push(m: Ms, d: int, x: float, y: float) -> None:
    m.zd.insert(0, d)
    m.zx.insert(0, x)
    m.zy.insert(0, y)
    m.zd.pop()
    m.zx.pop()
    m.zy.pop()


def ms_last_y(m: Ms, kind: int) -> float:
    res = nan
    k = len(m.recs) - 1
    while k >= 0:
        if m.recs[k].kind == kind:
            res = m.recs[k].y
            k = -1
        else:
            k -= 1
    return res


# Diproses per candle chart yang sudah close
def ms_commit(m: Ms, mc: MsCfg, t: float, h: float, l: float, c: float) -> None:
    left = mc.left
    m.hT.append(t)
    m.hH.append(h)
    m.hL.append(l)
    if len(m.hT) > left + 3:
        m.hT.pop(0)
        m.hH.pop(0)
        m.hL.pop(0)
    n = len(m.hT)

    if n >= left + 2:
        p = n - 2
        x2 = m.hT[p]
        is_ph = m.hH[p] > m.hH[n - 1]
        is_pl = m.hL[p] < m.hL[n - 1]
        for i in range(1, left + 1):
            if m.hH[p - i] >= m.hH[p]:
                is_ph = False
            if m.hL[p - i] <= m.hL[p]:
                is_pl = False

        if is_ph:
            dd = m.zd[0]
            y2 = m.hH[p]
            if dd < 1:
                ms_push(m, 1, x2, y2)
            elif dd == 1 and y2 > m.zy[0]:
                m.zx[0] = x2
                m.zy[0] = y2

        if is_pl:
            dd2 = m.zd[0]
            y3 = m.hL[p]
            if dd2 > -1:
                ms_push(m, -1, x2, y3)
            elif dd2 == -1 and y3 < m.zy[0]:
                m.zx[0] = x2
                m.zy[0] = y3

    if mc.show:
        ih = 1
        il = 1
        if m.zd[2] == 1:
            ih = 2
        if m.zd[2] == -1:
            il = 2
        yh = m.zy[ih]
        yl = m.zy[il]

        if c > yh and m.zd[ih] == 1 and m.sdir < 1:
            m.sdir = 1
            if mc.present:
                m.recs.clear()
            m.recs.append(MsRec(0, m.zx[ih], yh, t))
        elif c < yl and m.zd[il] == -1 and m.sdir > -1:
            m.sdir = -1
            if mc.present:
                m.recs.clear()
            m.recs.append(MsRec(1, m.zx[il], yl, t))
        elif m.sdir == 1 and c > yh and mc.bos:
            if yh != ms_last_y(m, 2) and yh != ms_last_y(m, 0):
                m.recs.append(MsRec(2, m.zx[ih], yh, t))
        elif m.sdir == -1 and c < yl and mc.bos:
            if yl != ms_last_y(m, 3) and yl != ms_last_y(m, 1):
                m.recs.append(MsRec(3, m.zx[il], yl, t))

        while len(m.recs) > MS_CAP:
            m.recs.pop(0)


# ---------------------------------------------------------------------------
# Order Blocks & Breaker Blocks (deteksi persis "Order Blocks & Breaker Blocks [LuxAlgo]", CC BY-NC-SA 4.0)
# Satu mesin per TF. sec == 0: diberi candle chart langsung (OB TF chart).
# sec > 0: candle TF slot dirakit dari candle chart (OB multi timeframe), sama seperti FVG.
# ---------------------------------------------------------------------------
OB_HIST = 600       # jumlah candle yang disimpan per mesin OB
OB_LIST_CAP = 60    # jumlah OB yang disimpan per sisi


@dataclass
class ObBlock:
    top: float
    btm: float
    loc: float
    breaker: bool
    brk_loc: float


@dataclass
class ObCfg:
    length: int
    body: bool


@dataclass
class ObEng:
    sec: float
    fT: float
    fO: float
    fH: float
    fL: float
    fC: float
    hT: list[float]
    hO: list[float]
    hH: list[float]
    hL: list[float]
    hC: list[float]
    n: int
    os: int
    ty: float
    tx: int
    tc: bool
    by: float
    bx: int
    bc: bool
    bull: list[ObBlock]
    bear: list[ObBlock]
    live: bool


def new_ob_eng() -> ObEng:
    ht: list[float] = []
    ho: list[float] = []
    hh: list[float] = []
    hl: list[float] = []
    hc: list[float] = []
    bu: list[ObBlock] = []
    be: list[ObBlock] = []
    return ObEng(0.0, nan, nan, nan, nan, nan, ht, ho, hh, hl, hc, 0, 0, nan, 0, False, nan, 0, False, bu, be, False)


def clone_ob_eng(e: ObEng) -> ObEng:
    bu: list[ObBlock] = []
    for x in e.bull:
        bu.append(ObBlock(x.top, x.btm, x.loc, x.breaker, x.brk_loc))
    be: list[ObBlock] = []
    for y in e.bear:
        be.append(ObBlock(y.top, y.btm, y.loc, y.breaker, y.brk_loc))
    return ObEng(e.sec, e.fT, e.fO, e.fH, e.fL, e.fC,
                 e.hT, e.hO, e.hH, e.hL, e.hC,
                 e.n, e.os, e.ty, e.tx, e.tc, e.by, e.bx, e.bc, bu, be, True)


def ob_mx(e: ObEng, cfg: ObCfg, j: int) -> float:
    res = e.hH[j]
    if cfg.body:
        res = max(e.hO[j], e.hC[j])
    return res


def ob_mn(e: ObEng, cfg: ObCfg, j: int) -> float:
    res = e.hL[j]
    if cfg.body:
        res = min(e.hO[j], e.hC[j])
    return res


# Satu candle (TF mesin) diproses sebagai "bar sekarang", sama urutannya dengan skrip LuxAlgo
def ob_step(e: ObEng, cfg: ObCfg, t: float, o: float, h: float, l: float, c: float) -> None:
    e.hT.append(t)
    e.hO.append(o)
    e.hH.append(h)
    e.hL.append(l)
    e.hC.append(c)
    e.n += 1
    if len(e.hT) > OB_HIST * 2 and not e.live:
        e.hT = tail_list(e.hT, OB_HIST)
        e.hO = tail_list(e.hO, OB_HIST)
        e.hH = tail_list(e.hH, OB_HIST)
        e.hL = tail_list(e.hL, OB_HIST)
        e.hC = tail_list(e.hC, OB_HIST)
    m = len(e.hT)
    bi = e.n - 1
    ln = cfg.length

    # Swings
    prev_os = e.os
    if m > ln:
        upper = e.hH[m - 1]
        lower = e.hL[m - 1]
        for q in range(m - ln, m):
            upper = max(upper, e.hH[q])
            lower = min(lower, e.hL[q])
        hl = e.hH[m - 1 - ln]
        ll = e.hL[m - 1 - ln]
        if hl > upper:
            e.os = 0
        elif ll < lower:
            e.os = 1
        if e.os == 0 and prev_os != 0:
            e.ty = hl
            e.tx = bi - ln
            e.tc = False
        if e.os == 1 and prev_os != 1:
            e.by = ll
            e.bx = bi - ln
            e.bc = False

    # Bullish OB
    if m >= 2 and not e.tc and not isnan(e.ty) and c > e.ty:
        e.tc = True
        minima = ob_mx(e, cfg, m - 2)
        maxima = ob_mn(e, cfg, m - 2)
        loc = e.hT[m - 2]
        end = (bi - e.tx) - 1
        i = 1
        keep_scan = end >= 1
        while keep_scan:
            j = m - 1 - i
            if j < 0:
                keep_scan = False
            else:
                mn_i = ob_mn(e, cfg, j)
                minima = min(mn_i, minima)
                if minima == mn_i:
                    maxima = ob_mx(e, cfg, j)
                    loc = e.hT[j]
                if i >= end:
                    keep_scan = False
                i += 1
        e.bull.insert(0, ObBlock(maxima, minima, loc, False, 0.0))
        if len(e.bull) > OB_LIST_CAP:
            e.bull.pop()

    k = len(e.bull) - 1
    while k >= 0:
        el = e.bull[k]
        if not el.breaker:
            if min(c, o) < el.btm:
                el.breaker = True
                el.brk_loc = t
        elif c > el.top:
            e.bull.pop(k)
        k -= 1

    # Bearish OB
    if m >= 2 and not e.bc and not isnan(e.by) and c < e.by:
        e.bc = True
        minima2 = ob_mn(e, cfg, m - 2)
        maxima2 = ob_mx(e, cfg, m - 2)
        loc2 = e.hT[m - 2]
        end2 = (bi - e.bx) - 1
        i2 = 1
        keep_scan2 = end2 >= 1
        while keep_scan2:
            j2 = m - 1 - i2
            if j2 < 0:
                keep_scan2 = False
            else:
                mx_i = ob_mx(e, cfg, j2)
                maxima2 = max(mx_i, maxima2)
                if maxima2 == mx_i:
                    minima2 = ob_mn(e, cfg, j2)
                    loc2 = e.hT[j2]
                if i2 >= end2:
                    keep_scan2 = False
                i2 += 1
        e.bear.insert(0, ObBlock(maxima2, minima2, loc2, False, 0.0))
        if len(e.bear) > OB_LIST_CAP:
            e.bear.pop()

    k2 = len(e.bear) - 1
    while k2 >= 0:
        el2 = e.bear[k2]
        if not el2.breaker:
            if max(c, o) > el2.top:
                el2.breaker = True
                el2.brk_loc = t
        elif c < el2.btm:
            e.bear.pop(k2)
        k2 -= 1


# Masukkan satu candle chart yang sudah close
def ob_add_bar(e: ObEng, cfg: ObCfg, t: float, o: float, h: float, l: float, c: float) -> None:
    if e.sec <= 0.0:
        ob_step(e, cfg, t, o, h, l, c)
    else:
        bucket = float(int(t / e.sec)) * e.sec
        if isnan(e.fT):
            e.fT = bucket
            e.fO = o
            e.fH = h
            e.fL = l
            e.fC = c
        elif bucket != e.fT:
            ob_step(e, cfg, e.fT, e.fO, e.fH, e.fL, e.fC)
            e.fT = bucket
            e.fO = o
            e.fH = h
            e.fL = l
            e.fC = c
        else:
            e.fH = max(e.fH, h)
            e.fL = min(e.fL, l)
            e.fC = c


# Realtime (hanya untuk salinan): candle TF yang sedang berjalan diproses sebagai bar sekarang
def ob_live(e: ObEng, cfg: ObCfg, t: float, o: float, h: float, l: float, c: float) -> None:
    if e.sec <= 0.0:
        ob_step(e, cfg, t, o, h, l, c)
    else:
        ob_add_bar(e, cfg, t, o, h, l, c)
        if not isnan(e.fT):
            ob_step(e, cfg, e.fT, e.fO, e.fH, e.fL, e.fC)


# OB yang ditampilkan: Show Breaker on = N elemen terbaru (termasuk breaker), off = N OB aktif terbaru
def ob_select(lst: list[ObBlock], n: int, show_brk: bool) -> list[ObBlock]:
    out: list[ObBlock] = []
    cnt = 0
    for i in range(len(lst)):
        el = lst[i]
        if show_brk:
            if i <= n - 1:
                out.append(el)
        elif not el.breaker and cnt < n:
            out.append(el)
            cnt += 1
    return out


# ---------------------------------------------------------------------------
# Indikator
# ---------------------------------------------------------------------------
@indicator('Arin Huxley', overlay_main_pane=True)
@param.float('fvg_min_atr', default=0.0, min=0.0, step=0.05, title='Min FVG Size (x ATR)')
@param.float('bpr_min_atr', default=0.0, min=0.0, step=0.05, title='Min BPR Size (x ATR)')
@param.str('bpr_dir_mode', default='Newer FVG', options=['Newer FVG', 'Older FVG'], title='BPR Direction Follows')
@param.int('max_fvg', default=15, min=1, max=50, title='Max Active FVG per TF')
@param.int('max_bpr', default=15, min=1, max=50, title='Max BPR per TF')
@param.bool('show_labels', default=True, title='Show TF Labels')
@param.color('lbl_color', default=rgba(255, 245, 157, 1.0), title='TF Label Color')
@param.str('lbl_size', default='Normal', options=['Tiny', 'Small', 'Normal', 'Large', 'Huge'], title='TF Label Size')
@param.bool('keep_mit_bpr', default=False, title='Keep Mitigated BPR (faded)')
@param.color('mit_bpr_color', default=rgba(128, 128, 128, 0.12), title='Mitigated BPR Color')
@param.bool('show_dash', default=False, title='Dashboard: Show Dashboard')
@param.str('dash_loc', default='Top Right', options=['Top Right', 'Bottom Right', 'Bottom Left'], title='Dashboard: Location')
@param.str('dash_size', default='Small', options=['Tiny', 'Small', 'Normal'], title='Dashboard: Size')
@param.bool('on1', default=True, title='TF 1: Enable')
@param.bool('sf1', default=True, title='TF 1: Show FVG')
@param.bool('sb1', default=True, title='TF 1: Show BPR')
@param.time_frame('tf1', default='5m', title='TF 1: Timeframe')
@param.color('fb1', default=rgba(0, 96, 100, 0.2), title='TF 1: Bull FVG')
@param.color('fr1', default=rgba(128, 25, 34, 0.2), title='TF 1: Bear FVG')
@param.color('bb1', default=rgba(12, 50, 153, 0.2), title='TF 1: Bull BPR')
@param.color('br1', default=rgba(230, 81, 0, 0.2), title='TF 1: Bear BPR')
@param.bool('on2', default=True, title='TF 2: Enable')
@param.bool('sf2', default=True, title='TF 2: Show FVG')
@param.bool('sb2', default=True, title='TF 2: Show BPR')
@param.time_frame('tf2', default='1h', title='TF 2: Timeframe')
@param.color('fb2', default=rgba(0, 96, 100, 0.25), title='TF 2: Bull FVG')
@param.color('fr2', default=rgba(128, 25, 34, 0.25), title='TF 2: Bear FVG')
@param.color('bb2', default=rgba(12, 50, 153, 0.25), title='TF 2: Bull BPR')
@param.color('br2', default=rgba(230, 81, 0, 0.25), title='TF 2: Bear BPR')
@param.bool('on3', default=True, title='TF 3: Enable')
@param.bool('sf3', default=True, title='TF 3: Show FVG')
@param.bool('sb3', default=True, title='TF 3: Show BPR')
@param.time_frame('tf3', default='30m', title='TF 3: Timeframe')
@param.color('fb3', default=rgba(0, 96, 100, 0.3), title='TF 3: Bull FVG')
@param.color('fr3', default=rgba(128, 25, 34, 0.3), title='TF 3: Bear FVG')
@param.color('bb3', default=rgba(12, 50, 153, 0.3), title='TF 3: Bull BPR')
@param.color('br3', default=rgba(230, 81, 0, 0.3), title='TF 3: Bear BPR')
@param.bool('on4', default=True, title='TF 4: Enable')
@param.bool('sf4', default=True, title='TF 4: Show FVG')
@param.bool('sb4', default=True, title='TF 4: Show BPR')
@param.time_frame('tf4', default='15m', title='TF 4: Timeframe')
@param.color('fb4', default=rgba(0, 96, 100, 0.35), title='TF 4: Bull FVG')
@param.color('fr4', default=rgba(128, 25, 34, 0.35), title='TF 4: Bear FVG')
@param.color('bb4', default=rgba(12, 50, 153, 0.35), title='TF 4: Bull BPR')
@param.color('br4', default=rgba(230, 81, 0, 0.35), title='TF 4: Bear BPR')
@param.bool('ms_show', default=True, title='MS: Show MSS / BOS')
@param.str('ms_mode', default='Historical', options=['Present', 'Historical'], title='MS: Mode')
@param.int('ms_len', default=5, min=3, max=10, title='MS: Length')
@param.bool('ms_mss', default=True, title='MS: Show MSS')
@param.color('c_mss_bl', default=rgba(0, 151, 167, 1.0), title='MS: MSS Bullish')
@param.color('c_mss_br', default=rgba(178, 40, 51, 1.0), title='MS: MSS Bearish')
@param.bool('ms_bos', default=True, title='MS: Show BOS')
@param.color('c_bos_bl', default=rgba(0, 151, 167, 1.0), title='MS: BOS Bullish')
@param.color('c_bos_br', default=rgba(178, 40, 51, 1.0), title='MS: BOS Bearish')
@param.bool('ob_show', default=True, title='OB: Show Chart TF Order Blocks')
@param.int('ob_len', default=10, min=3, title='OB: Swing Lookback')
@param.int('ob_nbull', default=3, min=0, max=10, title='OB: Show Last Bullish OB')
@param.int('ob_nbear', default=3, min=0, max=10, title='OB: Show Last Bearish OB')
@param.bool('ob_body', default=False, title='OB: Use Candle Body')
@param.bool('ob_brk', default=False, title='OB: Show Breaker Blocks')
@param.color('ob_bull_css', default=rgba(0, 151, 167, 0.2), title='OB: Bullish OB')
@param.color('ob_bull_brk', default=rgba(178, 40, 51, 0.2), title='OB: Bullish Break')
@param.color('ob_bear_css', default=rgba(178, 40, 51, 0.2), title='OB: Bearish OB')
@param.color('ob_bear_brk', default=rgba(0, 151, 167, 0.2), title='OB: Bearish Break')
@param.bool('ob_on1', default=False, title='OB TF 1: Enable')
@param.time_frame('ob_tf1', default='4h', title='OB TF 1: Timeframe')
@param.bool('ob_on2', default=True, title='OB TF 2: Enable')
@param.time_frame('ob_tf2', default='1h', title='OB TF 2: Timeframe')
@param.bool('ob_on3', default=True, title='OB TF 3: Enable')
@param.time_frame('ob_tf3', default='30m', title='OB TF 3: Timeframe')
@param.bool('ob_on4', default=True, title='OB TF 4: Enable')
@param.time_frame('ob_tf4', default='15m', title='OB TF 4: Timeframe')
class Main(MainContext):
    def __init__(self, fvg_min_atr, bpr_min_atr, bpr_dir_mode, max_fvg, max_bpr, show_labels, lbl_color, lbl_size, keep_mit_bpr,
                 mit_bpr_color, show_dash, dash_loc, dash_size,
                 on1, sf1, sb1, tf1, fb1, fr1, bb1, br1,
                 on2, sf2, sb2, tf2, fb2, fr2, bb2, br2,
                 on3, sf3, sb3, tf3, fb3, fr3, bb3, br3,
                 on4, sf4, sb4, tf4, fb4, fr4, bb4, br4,
                 ms_show, ms_mode, ms_len, ms_mss, c_mss_bl, c_mss_br, ms_bos, c_bos_bl, c_bos_br,
                 ob_show, ob_len, ob_nbull, ob_nbear, ob_body, ob_brk, ob_bull_css, ob_bull_brk, ob_bear_css, ob_bear_brk,
                 ob_on1, ob_tf1, ob_on2, ob_tf2, ob_on3, ob_tf3, ob_on4, ob_tf4):
        self._cfg = Cfg(fvg_min_atr, bpr_min_atr, bpr_dir_mode == 'Newer FVG', keep_mit_bpr, max_fvg, max_bpr)
        self._mscfg = MsCfg(ms_show, ms_mode == 'Present', ms_len, ms_bos)
        self._show_labels = show_labels
        self._lbl_col = lbl_color
        lfs = 11
        if lbl_size == 'Tiny':
            lfs = 9
        elif lbl_size == 'Normal':
            lfs = 13
        elif lbl_size == 'Large':
            lfs = 16
        elif lbl_size == 'Huge':
            lfs = 20
        # Order Blocks: mesin 0 = TF chart, mesin 1-4 = slot OB TF
        self._obcfg = ObCfg(ob_len, ob_body)
        self._ob_nbull = ob_nbull
        self._ob_nbear = ob_nbear
        self._ob_brk = ob_brk
        self._ob_bull_css = ob_bull_css
        self._ob_bull_brk = ob_bull_brk
        self._ob_bear_css = ob_bear_css
        self._ob_bear_brk = ob_bear_brk
        self._ob_on: list[bool] = [ob_show, ob_on1, ob_on2, ob_on3, ob_on4]
        self._ob_sec_raw: list[int] = [0, ob_tf1.to_seconds(), ob_tf2.to_seconds(), ob_tf3.to_seconds(), ob_tf4.to_seconds()]
        self._ob_lbl: list[str] = ['', tf_label(ob_tf1.to_seconds()), tf_label(ob_tf2.to_seconds()), tf_label(ob_tf3.to_seconds()), tf_label(ob_tf4.to_seconds())]
        self._ob_act: list[bool] = [False, False, False, False, False]
        self._obs: list[ObEng] = [new_ob_eng(), new_ob_eng(), new_ob_eng(), new_ob_eng(), new_ob_eng()]
        self._show_dash = show_dash
        self._ms_mss = ms_mss
        self._mit_col = mit_bpr_color
        self._c_mss_bl = c_mss_bl
        self._c_mss_br = c_mss_br
        self._c_bos_bl = c_bos_bl
        self._c_bos_br = c_bos_br

        self._on: list[bool] = [on1, on2, on3, on4]
        self._sf: list[bool] = [sf1, sf2, sf3, sf4]     # tampilkan FVG (logika tetap jalan)
        self._sb: list[bool] = [sb1, sb2, sb3, sb4]     # tampilkan BPR
        self._sec_raw: list[int] = [tf1.to_seconds(), tf2.to_seconds(), tf3.to_seconds(), tf4.to_seconds()]
        self._lbl: list[str] = [tf_label(tf1.to_seconds()), tf_label(tf2.to_seconds()), tf_label(tf3.to_seconds()), tf_label(tf4.to_seconds())]
        self._cfb: list[Color] = [fb1, fb2, fb3, fb4]
        self._cfr: list[Color] = [fr1, fr2, fr3, fr4]
        self._cbb: list[Color] = [bb1, bb2, bb3, bb4]
        self._cbr: list[Color] = [br1, br2, br3, br4]

        self._slots: list[Slot] = [new_slot(), new_slot(), new_slot(), new_slot()]
        self._act: list[bool] = [False, False, False, False]
        self._ms = new_ms()

        self._ready = False
        self._first_t = nan
        self._pT = nan
        self._pO = nan
        self._pH = nan
        self._pL = nan
        self._pC = nan
        self._committed = -1.0

        # Pool objek gambar (dibuat sekali, dipakai ulang tiap update)
        clear = rgba(0, 0, 0, 0.0)
        p0 = AbsolutePosition(0.0, 0.0)
        self._rects: list[Rectangle] = []
        self._rlbls: list[LabelAbs] = []
        n_pool = 4 * (max_fvg * 2 + max_bpr) + 5 * (ob_nbull + ob_nbear) * 2
        for i in range(n_pool):
            self._rects.append(Rectangle(p0, p0, line_color=clear, bg_color=clear, extend_right=True))
            self._rlbls.append(LabelAbs('', p0, font_size=lfs, text_color=clear, bg_color=clear))
        self._rmap: dict[str, int] = {}       # kunci zona -> indeks pool
        self._rsig: list[str] = []            # tanda tangan yang sedang tergambar ('' = belum tergambar)
        self._rlon: list[bool] = []           # label pool sedang tergambar?
        self._rfree: list[int] = []
        for i in range(n_pool):
            self._rsig.append('')
            self._rlon.append(False)
            self._rfree.append(n_pool - 1 - i)
        self._mmap: dict[str, int] = {}
        self._msig: list[str] = []
        self._mkind: list[int] = []
        self._mfree: list[int] = []
        for i in range(MS_CAP):
            self._msig.append('')
            self._mkind.append(0)
            self._mfree.append(MS_CAP - 1 - i)
        self._dash_sig = ''
        # Salinan catatan gambar per candle close (Exness membatalkan perubahan gambar di tick lain pada candle yang sama)
        self._dirty = False
        self._c_rmap = self._rmap.copy()
        self._c_rsig = self._rsig.copy()
        self._c_rlon = self._rlon.copy()
        self._c_rfree = self._rfree.copy()
        self._c_mmap = self._mmap.copy()
        self._c_msig = self._msig.copy()
        self._c_mkind = self._mkind.copy()
        self._c_mfree = self._mfree.copy()
        self._c_dash_sig = ''
        self._mlines: list[LineSegment] = []
        self._mlab_up: list[LabelAbs] = []
        self._mlab_dn: list[LabelAbs] = []
        for i in range(MS_CAP):
            self._mlines.append(LineSegment(p0, p0, color=clear))
            self._mlab_up.append(LabelAbs('', p0, font_size=10, text_color=clear, bg_color=clear, callout_position=callout_position.TOP_RIGHT))
            self._mlab_dn.append(LabelAbs('', p0, font_size=10, text_color=clear, bg_color=clear, callout_position=callout_position.BOTTOM_RIGHT))

        dfs = 12
        if dash_size == 'Tiny':
            dfs = 10
        elif dash_size == 'Normal':
            dfs = 14
        dpos = RelativePosition(vertical_anchor.TOP, horizontal_anchor.RIGHT, 0.03, 0.98)
        if dash_loc == 'Bottom Right':
            dpos = RelativePosition(vertical_anchor.BOTTOM, horizontal_anchor.RIGHT, 0.97, 0.98)
        elif dash_loc == 'Bottom Left':
            dpos = RelativePosition(vertical_anchor.BOTTOM, horizontal_anchor.LEFT, 0.97, 0.02)
        self._dash = LabelRel('', dpos, font_size=dfs, text_color=rgba(255, 255, 255, 1.0), bg_color=rgba(30, 34, 45, 0.92))

    def calc(self):
        # Catatan gambar disinkronkan dengan perilaku chart:
        #  - tick pertama candle baru: gambar candle sebelumnya sudah permanen -> simpan catatannya
        #  - tick lain pada candle yang sama: gambar tick sebelumnya dibatalkan chart -> kembalikan catatannya
        if self.is_new_bar:
            if self._dirty:
                self._c_rmap = self._rmap.copy()
                self._c_rsig = self._rsig.copy()
                self._c_rlon = self._rlon.copy()
                self._c_rfree = self._rfree.copy()
                self._c_mmap = self._mmap.copy()
                self._c_msig = self._msig.copy()
                self._c_mkind = self._mkind.copy()
                self._c_mfree = self._mfree.copy()
                self._c_dash_sig = self._dash_sig
                self._dirty = False
        elif self._dirty:
            self._rmap = self._c_rmap.copy()
            self._rsig = self._c_rsig.copy()
            self._rlon = self._c_rlon.copy()
            self._rfree = self._c_rfree.copy()
            self._mmap = self._c_mmap.copy()
            self._msig = self._c_msig.copy()
            self._mkind = self._c_mkind.copy()
            self._mfree = self._c_mfree.copy()
            self._dash_sig = self._c_dash_sig
            self._dirty = False

        t = self.time[0]
        o = self.open[0]
        h = self.high[0]
        l = self.low[0]
        c = self.close[0]

        if not self._ready:
            self._ready = True
            self._first_t = t
            uf = 1.0
            if t > 100000000000.0:
                uf = 1000.0     # waktu chart dalam milidetik
            chart_sec = self.time_frame.to_seconds()
            for k in range(4):
                self._slots[k].sec = float(self._sec_raw[k]) * uf
                self._act[k] = self._on[k] and self._sec_raw[k] >= chart_sec
            for k2 in range(5):
                self._obs[k2].sec = float(self._ob_sec_raw[k2]) * uf
                self._ob_act[k2] = self._ob_on[k2] and (k2 == 0 or self._ob_sec_raw[k2] >= chart_sec)

        # Commit candle chart sebelumnya (sudah close) ke state permanen. Aman dipanggil berulang.
        if not isnan(self._pT) and t != self._pT and self._pT > self._committed:
            self._committed = self._pT
            for k in range(4):
                if self._act[k]:
                    add_bar(self._slots[k], self._cfg, self._pT, self._pO, self._pH, self._pL, self._pC)
            ms_commit(self._ms, self._mscfg, self._pT, self._pH, self._pL, self._pC)
            for k3 in range(5):
                if self._ob_act[k3]:
                    ob_add_bar(self._obs[k3], self._obcfg, self._pT, self._pO, self._pH, self._pL, self._pC)

        self._pT = t
        self._pO = o
        self._pH = h
        self._pL = l
        self._pC = c

        # Gambar dicicil di 80 candle terakhir histori (tiap candle maks 45 perubahan), lalu realtime
        if self.is_last_bar or self.bar_index >= self.bar_count - 80:
            self._draw_all(t, o, h, l, c)

    # Menggambar dengan batas perubahan per update (Exness: maks 100 perubahan gambar per update bar).
    # Hanya objek yang berubah yang digambar ulang; sisanya menyusul di update berikutnya.
    def _draw_all(self, t: float, o: float, h: float, l: float, c: float) -> None:
        budget = 45
        self._dirty = True

        keys: list[str] = []
        sigs: list[str] = []
        ta: list[float] = []
        ya: list[float] = []
        tb: list[float] = []
        yb: list[float] = []
        exts: list[bool] = []
        cols: list[Color] = []
        ltx: list[str] = []
        lcols: list[Color] = []
        rlc: list[Color] = []
        want: dict[str, int] = {}

        hari = 0.0
        if not isnan(self._first_t) and self._slots[0].sec > 0.0:
            hari = (t - self._first_t) / (self._slots[0].sec / float(self._sec_raw[0]) * 86400.0)
        dash_txt = f'Data chart: {self.bar_index + 1} candle (~{hari:.1f} hari)\nTF   FVG▲  FVG▼  BPR▲/▼'
        for k in range(4):
            if self._act[k]:
                # Salin state committed + terapkan candle chart yang sedang berjalan (realtime)
                base = self._slots[k]
                n0 = len(base.hT)
                tmp = clone_slot(base)
                add_bar(tmp, self._cfg, t, o, h, l, c)
                live_forming(tmp, self._cfg)
                n_hist = len(tmp.hT)
                trim_back(base.hT, n0)
                trim_back(base.hO, n0)
                trim_back(base.hH, n0)
                trim_back(base.hL, n0)
                trim_back(base.hC, n0)

                lbl = self._lbl[k]
                # Ujung kanan kotak ditaruh ~1 tahun ke depan: kotak tetap tergambar walau sudut kirinya di luar layar
                far_t = t + tmp.sec / float(self._sec_raw[k]) * 31536000.0
                gb = 0
                gs = 0
                pb = 0
                ps = 0
                for g in tmp.gaps:
                    col = self._cfr[k]
                    if g.side == 1:
                        col = self._cfb[k]
                    if not g.hid:
                        if g.side == 1:
                            gb += 1
                        else:
                            gs += 1
                    if not g.hid and self._sf[k]:
                        key = f'{k}G{g.side}@{g.t0}'
                        if key in want:
                            key = key + f'#{len(keys)}'
                        want[key] = 1
                        txt = ''
                        if self._show_labels:
                            txt = 'FVG ' + lbl
                        keys.append(key)
                        sigs.append(f'{g.top}|{g.bot}|{txt}')
                        ta.append(g.t0)
                        ya.append(g.top)
                        tb.append(far_t)
                        yb.append(g.bot)
                        exts.append(True)
                        cols.append(col)
                        rlc.append(col)
                        ltx.append(txt)
                        lcols.append(self._lbl_col)
                for b in tmp.bprs:
                    if not b.mit:
                        if b.side == 1:
                            pb += 1
                        else:
                            ps += 1
                    if self._sb[k]:
                        bcol = self._cbr[k]
                        if b.side == 1:
                            bcol = self._cbb[k]
                        key2 = f'{k}B{b.side}@{b.t0}'
                        if key2 in want:
                            key2 = key2 + f'#{len(keys)}'
                        want[key2] = 1
                        keys.append(key2)
                        ta.append(b.t0)
                        ya.append(b.top)
                        yb.append(b.bot)
                        if b.mit:
                            sigs.append(f'{b.top}|{b.bot}|m{b.et}')
                            tb.append(b.et)
                            exts.append(False)
                            cols.append(self._mit_col)
                            rlc.append(self._mit_col)
                            ltx.append('')
                            lcols.append(self._lbl_col)
                        else:
                            txt2 = ''
                            if self._show_labels:
                                txt2 = 'BPR ' + lbl
                            sigs.append(f'{b.top}|{b.bot}|{txt2}')
                            tb.append(far_t)
                            exts.append(True)
                            cols.append(bcol)
                            rlc.append(bcol)
                            ltx.append(txt2)
                            lcols.append(self._lbl_col)
                dash_txt = dash_txt + f'\n{lbl}    {gb}      {gs}      {pb} / {ps}    ({n_hist} candle {lbl})'
            else:
                dash_txt = dash_txt + f'\n{self._lbl[k]}    -      -      -'

        # Order Blocks (mesin 0 = TF chart tanpa label, 1-4 = slot OB TF dengan label "OB 4H" / "BB 4H")
        for e in range(5):
            if self._ob_act[e]:
                obase = self._obs[e]
                m0 = len(obase.hT)
                oe = clone_ob_eng(obase)
                ob_live(oe, self._obcfg, t, o, h, l, c)
                trim_back(obase.hT, m0)
                trim_back(obase.hO, m0)
                trim_back(obase.hH, m0)
                trim_back(obase.hL, m0)
                trim_back(obase.hC, m0)
                uf2 = 1.0
                if t > 100000000000.0:
                    uf2 = 1000.0
                far2 = t + uf2 * 31536000.0
                olbl = self._ob_lbl[e]
                for sd in range(2):
                    sel = ob_select(oe.bull, self._ob_nbull, self._ob_brk)
                    css = self._ob_bull_css
                    bcss = self._ob_bull_brk
                    if sd == 1:
                        sel = ob_select(oe.bear, self._ob_nbear, self._ob_brk)
                        css = self._ob_bear_css
                        bcss = self._ob_bear_brk
                    for ob in sel:
                        okey = f'O{e}{sd}@{ob.loc}'
                        if okey in want:
                            okey = okey + f'#{len(keys)}'
                        want[okey] = 1
                        otxt = ''
                        btxt = ''
                        if self._show_labels and e > 0:
                            otxt = 'OB ' + olbl
                            btxt = 'BB ' + olbl
                        keys.append(okey)
                        ta.append(ob.loc)
                        ya.append(ob.top)
                        yb.append(ob.btm)
                        cols.append(css)
                        rlc.append(css(1.0))
                        ltx.append(otxt)
                        lcols.append(self._lbl_col)
                        if ob.breaker:
                            sigs.append(f'{ob.top}|{ob.btm}|b{ob.brk_loc}|{otxt}')
                            tb.append(ob.brk_loc)
                            exts.append(False)
                            bkey = okey + 'x'
                            want[bkey] = 1
                            keys.append(bkey)
                            sigs.append(f'{ob.top}|{ob.btm}|x{ob.brk_loc}|{btxt}')
                            ta.append(ob.brk_loc)
                            ya.append(ob.top)
                            tb.append(far2)
                            yb.append(ob.btm)
                            exts.append(True)
                            cols.append(bcss)
                            rlc.append(bcss(1.0))
                            ltx.append(btxt)
                            lcols.append(self._lbl_col)
                        else:
                            sigs.append(f'{ob.top}|{ob.btm}|a|{otxt}')
                            tb.append(far2)
                            exts.append(True)

        # 1) Hapus zona yang sudah tidak berlaku
        for key in self._rmap.keys():
            if not (key in want):
                idx = self._rmap[key]
                if self._rsig[idx] == '':
                    self._rmap.pop(key)
                    self._rfree.append(idx)
                elif budget >= 2:
                    self.chart.erase(self._rects[idx])
                    budget -= 1
                    if self._rlon[idx]:
                        self.chart.erase(self._rlbls[idx])
                        self._rlon[idx] = False
                        budget -= 1
                    self._rsig[idx] = ''
                    self._rmap.pop(key)
                    self._rfree.append(idx)

        # 2) Gambar zona baru / yang berubah
        for j in range(len(keys)):
            idx2 = self._rmap.get(keys[j], -1)
            if idx2 < 0 and len(self._rfree) > 0:
                idx2 = self._rfree.pop()
                self._rmap[keys[j]] = idx2
            if idx2 >= 0 and budget >= 2 and self._rsig[idx2] != sigs[j]:
                r = self._rects[idx2]
                r.point_a = AbsolutePosition(ta[j], ya[j])
                r.point_b = AbsolutePosition(tb[j], yb[j])
                r.bg_color = cols[j]
                r.line_color = rlc[j]
                r.extend_right = exts[j]
                self.chart.draw(r)
                budget -= 1
                lb = self._rlbls[idx2]
                if ltx[j] != '':
                    lb.text = ltx[j]
                    lb.position = AbsolutePosition(ta[j], (ya[j] + yb[j]) / 2.0)
                    lb.text_color = lcols[j]
                    self.chart.draw(lb)
                    self._rlon[idx2] = True
                    budget -= 1
                elif self._rlon[idx2]:
                    self.chart.erase(lb)
                    self._rlon[idx2] = False
                    budget -= 1
                self._rsig[idx2] = sigs[j]

        # 3) MSS / BOS
        mwant: dict[str, int] = {}
        for rec in self._ms.recs:
            show = self._mscfg.show
            if rec.kind <= 1 and not self._ms_mss:
                show = False
            if show:
                mkey = f'{rec.kind}@{rec.x1}@{rec.y}'
                mwant[mkey] = 1
        for mkey2 in self._mmap.keys():
            if not (mkey2 in mwant):
                mi = self._mmap[mkey2]
                if self._msig[mi] == '':
                    self._mmap.pop(mkey2)
                    self._mfree.append(mi)
                elif budget >= 2:
                    self.chart.erase(self._mlines[mi])
                    if self._mkind[mi] == 0 or self._mkind[mi] == 2:
                        self.chart.erase(self._mlab_up[mi])
                    else:
                        self.chart.erase(self._mlab_dn[mi])
                    budget -= 2
                    self._msig[mi] = ''
                    self._mmap.pop(mkey2)
                    self._mfree.append(mi)
        for rec2 in self._ms.recs:
            mkey3 = f'{rec2.kind}@{rec2.x1}@{rec2.y}'
            if mkey3 in mwant:
                mi2 = self._mmap.get(mkey3, -1)
                if mi2 < 0 and len(self._mfree) > 0:
                    mi2 = self._mfree.pop()
                    self._mmap[mkey3] = mi2
                msig = f'{rec2.x2}'
                if mi2 >= 0 and budget >= 2 and self._msig[mi2] != msig:
                    mcol = self._c_bos_br
                    txt3 = 'BOS'
                    if rec2.kind == 0:
                        mcol = self._c_mss_bl
                        txt3 = 'MSS'
                    elif rec2.kind == 1:
                        mcol = self._c_mss_br
                        txt3 = 'MSS'
                    elif rec2.kind == 2:
                        mcol = self._c_bos_bl
                    ln = self._mlines[mi2]
                    ln.point_a = AbsolutePosition(rec2.x1, rec2.y)
                    ln.point_b = AbsolutePosition(rec2.x2, rec2.y)
                    ln.color = mcol
                    if rec2.kind <= 1:
                        ln.line_style = line_style.SOLID
                    else:
                        ln.line_style = line_style.DOTTED
                    self.chart.draw(ln)
                    mid = rec2.x1 + (rec2.x2 - rec2.x1) / 2.0
                    if rec2.kind == 0 or rec2.kind == 2:
                        lu = self._mlab_up[mi2]
                        lu.text = txt3
                        lu.position = AbsolutePosition(mid, rec2.y)
                        lu.text_color = mcol
                        self.chart.draw(lu)
                    else:
                        ld = self._mlab_dn[mi2]
                        ld.text = txt3
                        ld.position = AbsolutePosition(mid, rec2.y)
                        ld.text_color = mcol
                        self.chart.draw(ld)
                    budget -= 2
                    self._msig[mi2] = msig
                    self._mkind[mi2] = rec2.kind

        # 4) Dashboard
        if self._show_dash:
            if dash_txt != self._dash_sig and budget >= 1:
                self._dash.text = dash_txt
                self.chart.draw(self._dash)
                self._dash_sig = dash_txt
