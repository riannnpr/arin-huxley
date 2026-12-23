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
#   Zona yang terbentuk SEBELUM candle pertama chart diambil dari data TF slot itu sendiri (calc_on):
#   konteks SecZones / SecOb menghitung state di histori TF slot, dipadatkan jadi angka, lalu dipakai Main
#   sebagai state awal. Kalau histori TF slot tidak tersedia, Main tetap merakit dari candle chart seperti biasa.
#   Semua gambar memakai "pool" objek yang dibuat sekali di __init__, lalu digambar ulang di bar terakhir.

from math import nan, isnan
from dataclasses import dataclass
from indie import indicator, param, param_ref, MainContext, SecContext, Color, line_style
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
    pen: float          # body terjauh yang pernah masuk zona
    spen: float         # sama, khusus candle sebelum candle pertama chart (nan = tidak ada)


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
        g.append(Gap(x.top, x.bot, x.side, x.t0, x.mt, x.hid, x.c3, x.pen, x.spen))
    q: list[Gap] = []
    for x in s.pend:
        q.append(Gap(x.top, x.bot, x.side, x.t0, x.mt, x.hid, x.c3, x.pen, x.spen))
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
    if sec >= 2419200:
        res = f'{int((sec + 1296000) / 2592000)}MN'
    elif sec % 604800 == 0:
        res = f'{int(sec / 604800)}W'
    elif sec % 86400 == 0:
        res = f'{int(sec / 86400)}D'
    elif sec % 3600 == 0:
        res = f'{int(sec / 3600)}H'
    elif sec % 60 == 0:
        res = f'{int(sec / 60)}M'
    else:
        res = f'{sec}S'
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
def overlap_mitigated(g: Gap, o_top: float, o_bot: float, t_to: float, s: Slot) -> bool:
    side = g.side
    t_from = g.c3
    m = False
    # Candle sebelum candle pertama chart tidak ada di histori: pakai catatan body terjauhnya
    if not isnan(g.spen):
        if side == -1:
            m = g.spen >= o_top
        else:
            m = g.spen <= o_bot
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
            elif g.side == -1:
                if isnan(g.pen) or max(co, cc) > g.pen:
                    g.pen = max(co, cc)
            else:
                if isnan(g.pen) or min(co, cc) < g.pen:
                    g.pen = min(co, cc)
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
                        if not overlap_mitigated(og, tt, bb, t0, s):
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
                        if not overlap_mitigated(pg, tt2, bb2, t0, s):
                            bd2 = pg.side
                            if cfg.newer:
                                bd2 = d
                            s.bprs.append(Bpr(tt2, bb2, bd2, min(t0, pg.t0), False, 0.0))
                            n_form += 1
                j2 -= 1

            while len(s.bprs) > cfg.max_bpr:
                s.bprs.pop(0)

            # Belum jadi BPR: FVG biasa (tampil). Sudah jadi BPR: disimpan tersembunyi supaya bisa berpasangan lagi.
            s.gaps.append(Gap(tp, bt, d, t0, 0.0, n_form > 0, ct, nan, nan))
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
BIG = 1000000000000000.0
OB_LIST_CAP = 200   # jumlah OB yang disimpan per sisi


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
    brk: bool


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
    tc: bool
    t_ext: float        # candle ekstrem sejak swing (calon order block)
    t_opp: float
    t_loc: float
    by: float
    bc: bool
    b_ext: float
    b_opp: float
    b_loc: float
    bull: list[ObBlock]
    bear: list[ObBlock]
    live: bool
    bu_btm: float       # batas terdekat: daftar OB hanya diperiksa kalau harga melewatinya
    bu_top: float
    be_top: float
    be_btm: float


def new_ob_eng() -> ObEng:
    ht: list[float] = []
    ho: list[float] = []
    hh: list[float] = []
    hl: list[float] = []
    hc: list[float] = []
    bu: list[ObBlock] = []
    be: list[ObBlock] = []
    return ObEng(0.0, nan, nan, nan, nan, nan, ht, ho, hh, hl, hc, 0, 0, nan, False, nan, nan, nan, nan, False, nan, nan, nan, bu, be, False, -BIG, BIG, BIG, -BIG)


def clone_ob_eng(e: ObEng) -> ObEng:
    bu: list[ObBlock] = []
    for x in e.bull:
        bu.append(ObBlock(x.top, x.btm, x.loc, x.breaker, x.brk_loc))
    be: list[ObBlock] = []
    for y in e.bear:
        be.append(ObBlock(y.top, y.btm, y.loc, y.breaker, y.brk_loc))
    return ObEng(e.sec, e.fT, e.fO, e.fH, e.fL, e.fC,
                 e.hT, e.hO, e.hH, e.hL, e.hC,
                 e.n, e.os, e.ty, e.tc, e.t_ext, e.t_opp, e.t_loc, e.by, e.bc, e.b_ext, e.b_opp, e.b_loc, bu, be, True, e.bu_btm, e.bu_top, e.be_top, e.be_btm)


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
            e.tc = False
            e.t_ext = nan
            for j in range(m - ln, m - 1):
                if isnan(e.t_ext) or ob_mn(e, cfg, j) < e.t_ext:
                    e.t_ext = ob_mn(e, cfg, j)
                    e.t_opp = ob_mx(e, cfg, j)
                    e.t_loc = e.hT[j]
        if e.os == 1 and prev_os != 1:
            e.by = ll
            e.bc = False
            e.b_ext = nan
            for j in range(m - ln, m - 1):
                if isnan(e.b_ext) or ob_mx(e, cfg, j) > e.b_ext:
                    e.b_ext = ob_mx(e, cfg, j)
                    e.b_opp = ob_mn(e, cfg, j)
                    e.b_loc = e.hT[j]

    # Bullish OB
    chk_bull = min(c, o) < e.bu_btm or c > e.bu_top
    if m >= 2 and not e.tc and not isnan(e.ty) and c > e.ty:
        e.tc = True
        chk_bull = True
        e.bull.insert(0, ObBlock(e.t_opp, e.t_ext, e.t_loc, False, 0.0))
        if len(e.bull) > OB_LIST_CAP:
            e.bull.pop()

    if chk_bull:
        e.bu_btm = -BIG
        e.bu_top = BIG
        k = len(e.bull) - 1
        while k >= 0:
            el = e.bull[k]
            rm = False
            if not el.breaker:
                if min(c, o) < el.btm:
                    el.breaker = True
                    el.brk_loc = t
                    rm = not cfg.brk
            else:
                rm = c > el.top
            if rm:
                e.bull.pop(k)
            elif el.breaker:
                e.bu_top = min(e.bu_top, el.top)
            else:
                e.bu_btm = max(e.bu_btm, el.btm)
            k -= 1

    # Bearish OB
    chk_bear = max(c, o) > e.be_top or c < e.be_btm
    if m >= 2 and not e.bc and not isnan(e.by) and c < e.by:
        e.bc = True
        chk_bear = True
        e.bear.insert(0, ObBlock(e.b_ext, e.b_opp, e.b_loc, False, 0.0))
        if len(e.bear) > OB_LIST_CAP:
            e.bear.pop()

    if chk_bear:
        e.be_top = BIG
        e.be_btm = -BIG
        k2 = len(e.bear) - 1
        while k2 >= 0:
            el2 = e.bear[k2]
            rm2 = False
            if not el2.breaker:
                if max(c, o) > el2.top:
                    el2.breaker = True
                    el2.brk_loc = t
                    rm2 = not cfg.brk
            else:
                rm2 = c < el2.btm
            if rm2:
                e.bear.pop(k2)
            elif el2.breaker:
                e.be_btm = max(e.be_btm, el2.btm)
            else:
                e.be_top = min(e.be_top, el2.top)
            k2 -= 1

    # Candle ini ikut jadi calon order block untuk candle berikutnya
    mn_c = ob_mn(e, cfg, m - 1)
    mx_c = ob_mx(e, cfg, m - 1)
    if not e.tc and mn_c < e.t_ext:
        e.t_ext = mn_c
        e.t_opp = mx_c
        e.t_loc = t
    if not e.bc and mx_c > e.b_ext:
        e.b_ext = mx_c
        e.b_opp = mn_c
        e.b_loc = t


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
# State TF slot dari histori TF itu sendiri (calc_on), dipadatkan jadi deretan float
#   2 harga  -> 1 float (masing-masing bilangan bulat < 2^26, skala = harga x sc)
#   waktu    -> menit sejak epoch, digabung dengan penanda kecil
# ---------------------------------------------------------------------------
P26 = 67108864.0
SEED_GAP = 20
SEED_BPR = 15
SEED_OB = 4        # per sisi
SEED_HIST = 11     # candle terakhir untuk deteksi swing OB
SEED_NF = 78
SEED_NO = 34


def price_scale(p: float) -> float:
    sc = 1.0
    if p > 0.0:
        while p * sc < 2000000.0:
            sc = sc * 10.0
    return sc


def time_unit(t: float) -> float:
    uf = 1.0
    if t > 100000000000.0:
        uf = 1000.0
    return uf


def pack2(a: float, b: float, sc: float) -> float:
    x = a * sc + 0.5
    y = b * sc + 0.5
    res = 0.0
    if x >= 1.0 and y >= 1.0 and x < P26 and y < P26:
        res = float(int(x)) * P26 + float(int(y))
    return res


def unpack_a(v: float, sc: float) -> float:
    return float(int(v / P26)) / sc


def unpack_b(v: float, sc: float) -> float:
    return (v - float(int(v / P26)) * P26) / sc


# waktu (menit) x 8192 + kedalaman (0-2047) x 4 + penanda (0-3)
def pack_t(t: float, dep: int, flag: int) -> float:
    mnt = float(int(t / (60.0 * time_unit(t)) + 0.5))
    return mnt * 8192.0 + float(dep * 4 + flag)


def pad_to(x: list[float], n: int) -> None:
    while len(x) < n:
        x.append(0.0)


def pack_slot(s: Slot, sc: float) -> list[float]:
    out: list[float] = []
    n = len(s.hT)
    if n >= 2:
        out.append(s.hT[n - 1])
        out.append(sc)
        atr_v = 0.0
        if not isnan(s.atr):
            atr_v = s.atr
        out.append(atr_v)
        out.append(s.hT[n - 2])
        for i in range(n - 2, n):
            out.append(pack2(s.hH[i], s.hL[i], sc))
            out.append(pack2(s.hO[i], s.hC[i], sc))
        # Prioritas: FVG yang tampil dulu, lalu yang tersembunyi (sudah jadi BPR), masing-masing dari yang terbaru
        cnt = 0
        for ps in range(2):
            i2 = len(s.gaps) - 1
            while i2 >= 0 and cnt < SEED_GAP:
                g = s.gaps[i2]
                if g.hid == (ps == 1):
                    v = pack2(g.top, g.bot, sc)
                    if v > 0.0 and g.top > g.bot:
                        dep = 0
                        if not isnan(g.pen):
                            fr = (g.pen - g.bot) / (g.top - g.bot)
                            if g.side == 1:
                                fr = (g.top - g.pen) / (g.top - g.bot)
                            dep = int(max(0.0, min(1.0, fr)) * 2046.0 + 0.5)
                        fl = 0
                        if g.side == 1:
                            fl += 1
                        if g.hid:
                            fl += 2
                        out.append(v)
                        out.append(pack_t(g.t0, dep, fl))
                        cnt += 1
                i2 -= 1
        pad_to(out, 8 + SEED_GAP * 2)
        cnt2 = 0
        j = len(s.bprs) - 1
        while j >= 0 and cnt2 < SEED_BPR:
            b = s.bprs[j]
            if not b.mit:
                v2 = pack2(b.top, b.bot, sc)
                if v2 > 0.0:
                    fl2 = 0
                    if b.side == 1:
                        fl2 = 1
                    out.append(v2)
                    out.append(pack_t(b.t0, 0, fl2))
                    cnt2 += 1
            j -= 1
    pad_to(out, SEED_NF)
    return out


# State awal slot dari deretan float. Mengembalikan jumlah zona yang didapat (-1 = data tidak bisa dipakai).
def seed_slot(s: Slot, x: list[float], bucket: float) -> int:
    ct = x[0]
    if isnan(ct) or isnan(x[1]) or ct <= 0.0 or ct >= bucket or x[1] <= 0.0:
        return -1
    sc = x[1]
    uf = time_unit(ct)
    s.gaps.clear()
    s.pend.clear()
    s.bprs.clear()
    s.hT.clear()
    s.hO.clear()
    s.hH.clear()
    s.hL.clear()
    s.hC.clear()
    s.last0 = -1.0
    s.last1 = ct
    s.fT = nan
    if x[2] > 0.0:
        s.atr = x[2]
        s.tr_n = 14
    s.hT.append(x[3])
    s.hT.append(ct)
    for q in range(2):
        s.hH.append(unpack_a(x[4 + q * 2], sc))
        s.hL.append(unpack_b(x[4 + q * 2], sc))
        s.hO.append(unpack_a(x[5 + q * 2], sc))
        s.hC.append(unpack_b(x[5 + q * 2], sc))
    cnt = 0
    # Urutan daftar = dari yang terlama ke yang terbaru
    for i in range(SEED_GAP):
        k = 8 + i * 2
        if x[k] > 0.0:
            top = unpack_a(x[k], sc)
            bot = unpack_b(x[k], sc)
            mnt = int(x[k + 1] / 8192.0)
            rem = int(x[k + 1] - float(mnt) * 8192.0)
            dep = int(rem / 4)
            fl = rem % 4
            side = -1
            if fl % 2 == 1:
                side = 1
            pen = nan
            if dep > 0:
                fr = float(dep) / 2046.0
                pen = bot + fr * (top - bot)
                if side == 1:
                    pen = top - fr * (top - bot)
            t0 = float(mnt) * 60.0 * uf
            g = Gap(top, bot, side, t0, 0.0, fl >= 2, ct, pen, pen)
            pos = 0
            while pos < len(s.gaps) and s.gaps[pos].t0 <= t0:
                pos += 1
            s.gaps.insert(pos, g)
            cnt += 1
    for i in range(SEED_BPR):
        k = 8 + SEED_GAP * 2 + i * 2
        if x[k] > 0.0:
            mnt = int(x[k + 1] / 8192.0)
            rem = int(x[k + 1] - float(mnt) * 8192.0)
            side = -1
            if rem % 4 == 1:
                side = 1
            s.bprs.insert(0, Bpr(unpack_a(x[k], sc), unpack_b(x[k], sc), side, float(mnt) * 60.0 * uf, False, 0.0))
            cnt += 1
    return cnt


def pack_side(out: list[float], lst: list[ObBlock], sc: float) -> None:
    base = len(out)
    i = 0
    while i < len(lst) and len(out) < base + SEED_OB * 2:
        el = lst[i]
        v = 0.0
        if not el.breaker:
            v = pack2(el.top, el.btm, sc)
        if v > 0.0:
            out.append(v)
            out.append(pack_t(el.loc, 0, 0))
        i += 1
    pad_to(out, base + SEED_OB * 2)


def pack_ob(e: ObEng, sc: float) -> list[float]:
    out: list[float] = []
    n = len(e.hT)
    if n >= SEED_HIST:
        out.append(e.hT[n - 1])
        out.append(sc)
        fl = 0
        if e.tc:
            fl += 1
        if e.bc:
            fl += 2
        out.append(float(e.os * 4 + fl))
        ty = 0.0
        if not isnan(e.ty) and not isnan(e.t_ext):
            ty = pack2(e.t_opp, e.t_ext, sc)
        by = 0.0
        if not isnan(e.by) and not isnan(e.b_ext):
            by = pack2(e.b_ext, e.b_opp, sc)
        out.append(ty)
        out.append(by)
        ya = 0.0
        yb = 0.0
        if ty > 0.0:
            ya = e.ty
        if by > 0.0:
            yb = e.by
        out.append(ya)
        out.append(yb)
        for i in range(n - SEED_HIST, n):
            out.append(pack2(e.hH[i], e.hL[i], sc))
        pack_side(out, e.bull, sc)
        pack_side(out, e.bear, sc)
    pad_to(out, SEED_NO)
    return out


def seed_ob(e: ObEng, x: list[float], bucket: float) -> int:
    ct = x[0]
    if isnan(ct) or isnan(x[1]) or ct <= 0.0 or ct >= bucket or x[1] <= 0.0:
        return -1
    sc = x[1]
    uf = time_unit(ct)
    fl = int(x[2])
    e.fT = nan
    e.n = SEED_HIST
    e.os = int(fl / 4)
    e.tc = fl % 2 == 1
    e.bc = fl % 4 >= 2
    e.ty = nan
    e.by = nan
    e.t_ext = nan
    e.b_ext = nan
    if x[3] > 0.0:
        e.ty = x[5]
        e.t_opp = unpack_a(x[3], sc)
        e.t_ext = unpack_b(x[3], sc)
        e.t_loc = ct
    if x[4] > 0.0:
        e.by = x[6]
        e.b_ext = unpack_a(x[4], sc)
        e.b_opp = unpack_b(x[4], sc)
        e.b_loc = ct
    e.hT.clear()
    e.hO.clear()
    e.hH.clear()
    e.hL.clear()
    e.hC.clear()
    for i in range(SEED_HIST):
        hh = unpack_a(x[7 + i], sc)
        ll = unpack_b(x[7 + i], sc)
        e.hT.append(ct - float(SEED_HIST - 1 - i) * e.sec)
        e.hO.append(hh)
        e.hH.append(hh)
        e.hL.append(ll)
        e.hC.append(ll)
    e.bull.clear()
    e.bear.clear()
    e.bu_btm = -BIG
    e.bu_top = BIG
    e.be_top = BIG
    e.be_btm = -BIG
    cnt = 0
    for i in range(SEED_OB):
        k = 7 + SEED_HIST + i * 2
        if x[k] > 0.0:
            ob = ObBlock(unpack_a(x[k], sc), unpack_b(x[k], sc), float(int(x[k + 1] / 8192.0)) * 60.0 * uf, False, 0.0)
            e.bull.append(ob)
            e.bu_btm = max(e.bu_btm, ob.btm)
            cnt += 1
        k2 = k + SEED_OB * 2
        if x[k2] > 0.0:
            ob2 = ObBlock(unpack_a(x[k2], sc), unpack_b(x[k2], sc), float(int(x[k2 + 1] / 8192.0)) * 60.0 * uf, False, 0.0)
            e.bear.append(ob2)
            e.be_top = min(e.be_top, ob2.top)
            cnt += 1
    return cnt


@param_ref('fvg_min_atr')
@param_ref('bpr_min_atr')
@param_ref('bpr_dir_mode')
@param_ref('max_fvg')
@param_ref('max_bpr')
@param_ref('old_zones')
class SecZones(SecContext):
    def __init__(self):
        self._slot = new_slot()
        self._last_t = -1.0
        self._v: list[float] = []
        pad_to(self._v, SEED_NF)

    def calc(self, fvg_min_atr, bpr_min_atr, bpr_dir_mode, max_fvg, max_bpr, old_zones):
        t = self.time[0]
        if old_zones and t > self._last_t:
            self._last_t = t
            s = self._slot
            s.fT = t
            s.fO = self.open[0]
            s.fH = self.high[0]
            s.fL = self.low[0]
            s.fC = self.close[0]
            close_candle(s, Cfg(fvg_min_atr, bpr_min_atr, bpr_dir_mode == 'Newer FVG', False, max_fvg, max_bpr))
            self._v = pack_slot(s, price_scale(s.fC))
        v = self._v
        return (v[0], v[1], v[2], v[3], v[4], v[5], v[6], v[7], v[8], v[9],
                v[10], v[11], v[12], v[13], v[14], v[15], v[16], v[17], v[18], v[19],
                v[20], v[21], v[22], v[23], v[24], v[25], v[26], v[27], v[28], v[29],
                v[30], v[31], v[32], v[33], v[34], v[35], v[36], v[37], v[38], v[39],
                v[40], v[41], v[42], v[43], v[44], v[45], v[46], v[47], v[48], v[49],
                v[50], v[51], v[52], v[53], v[54], v[55], v[56], v[57], v[58], v[59],
                v[60], v[61], v[62], v[63], v[64], v[65], v[66], v[67], v[68], v[69],
                v[70], v[71], v[72], v[73], v[74], v[75], v[76], v[77])


@param_ref('ob_len')
@param_ref('ob_body')
@param_ref('old_zones')
class SecOb(SecContext):
    def __init__(self):
        self._eng = new_ob_eng()
        self._last_t = -1.0
        self._v: list[float] = []
        pad_to(self._v, SEED_NO)

    def calc(self, ob_len, ob_body, old_zones):
        t = self.time[0]
        if old_zones and t > self._last_t:
            self._last_t = t
            ob_step(self._eng, ObCfg(ob_len, ob_body, False), t, self.open[0], self.high[0], self.low[0], self.close[0])
            self._v = pack_ob(self._eng, price_scale(self.close[0]))
        v = self._v
        return (v[0], v[1], v[2], v[3], v[4], v[5], v[6], v[7], v[8], v[9],
                v[10], v[11], v[12], v[13], v[14], v[15], v[16], v[17], v[18], v[19],
                v[20], v[21], v[22], v[23], v[24], v[25], v[26], v[27], v[28], v[29],
                v[30], v[31], v[32], v[33])


# ---------------------------------------------------------------------------
# Indikator
# ---------------------------------------------------------------------------
@indicator('Arin Huxley', overlay_main_pane=True)
@param.float('fvg_min_atr', default=0.0, min=0.0, step=0.05, title='Min FVG Size (x ATR)')
@param.float('bpr_min_atr', default=0.0, min=0.0, step=0.05, title='Min BPR Size (x ATR)')
@param.str('bpr_dir_mode', default='Newer FVG', options=['Newer FVG', 'Older FVG'], title='BPR Direction Follows')
@param.int('max_fvg', default=15, min=1, max=50, title='Max Active FVG per TF')
@param.int('max_bpr', default=15, min=1, max=50, title='Max BPR per TF')
@param.bool('old_zones', default=True, title='Load Older Zones (from higher TF data)')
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
@param.time_frame('tf1', default='1h', title='TF 1: Timeframe')
@param.color('fb1', default=rgba(0, 96, 100, 0.2), title='TF 1: Bull FVG')
@param.color('fr1', default=rgba(128, 25, 34, 0.2), title='TF 1: Bear FVG')
@param.color('bb1', default=rgba(12, 50, 153, 0.2), title='TF 1: Bull BPR')
@param.color('br1', default=rgba(230, 81, 0, 0.2), title='TF 1: Bear BPR')
@param.bool('on2', default=True, title='TF 2: Enable')
@param.bool('sf2', default=False, title='TF 2: Show FVG')
@param.bool('sb2', default=True, title='TF 2: Show BPR')
@param.time_frame('tf2', default='30m', title='TF 2: Timeframe')
@param.color('fb2', default=rgba(0, 96, 100, 0.25), title='TF 2: Bull FVG')
@param.color('fr2', default=rgba(128, 25, 34, 0.25), title='TF 2: Bear FVG')
@param.color('bb2', default=rgba(12, 50, 153, 0.25), title='TF 2: Bull BPR')
@param.color('br2', default=rgba(230, 81, 0, 0.25), title='TF 2: Bear BPR')
@param.bool('on3', default=True, title='TF 3: Enable')
@param.bool('sf3', default=False, title='TF 3: Show FVG')
@param.bool('sb3', default=True, title='TF 3: Show BPR')
@param.time_frame('tf3', default='15m', title='TF 3: Timeframe')
@param.color('fb3', default=rgba(0, 96, 100, 0.3), title='TF 3: Bull FVG')
@param.color('fr3', default=rgba(128, 25, 34, 0.3), title='TF 3: Bear FVG')
@param.color('bb3', default=rgba(12, 50, 153, 0.3), title='TF 3: Bull BPR')
@param.color('br3', default=rgba(230, 81, 0, 0.3), title='TF 3: Bear BPR')
@param.bool('on4', default=True, title='TF 4: Enable')
@param.bool('sf4', default=False, title='TF 4: Show FVG')
@param.bool('sb4', default=True, title='TF 4: Show BPR')
@param.time_frame('tf4', default='5m', title='TF 4: Timeframe')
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
@param.bool('ob_show', default=False, title='OB: Show Chart TF Order Blocks')
@param.int('ob_len', default=10, min=3, title='OB: Swing Lookback')
@param.int('ob_nbull', default=3, min=0, max=10, title='OB: Show Last Bullish OB')
@param.int('ob_nbear', default=3, min=0, max=10, title='OB: Show Last Bearish OB')
@param.bool('ob_body', default=False, title='OB: Use Candle Body')
@param.bool('ob_brk', default=False, title='OB: Show Breaker Blocks')
@param.color('ob_bull_css', default=rgba(0, 151, 167, 0.2), title='OB: Bullish OB')
@param.color('ob_bull_brk', default=rgba(178, 40, 51, 0.2), title='OB: Bullish Break')
@param.color('ob_bear_css', default=rgba(178, 40, 51, 0.2), title='OB: Bearish OB')
@param.color('ob_bear_brk', default=rgba(0, 151, 167, 0.2), title='OB: Bearish Break')
@param.bool('ob_on1', default=True, title='OB TF 1: Enable')
@param.time_frame('ob_tf1', default='1h', title='OB TF 1: Timeframe')
@param.bool('ob_on2', default=True, title='OB TF 2: Enable')
@param.time_frame('ob_tf2', default='30m', title='OB TF 2: Timeframe')
@param.bool('ob_on3', default=True, title='OB TF 3: Enable')
@param.time_frame('ob_tf3', default='15m', title='OB TF 3: Timeframe')
@param.bool('ob_on4', default=True, title='OB TF 4: Enable')
@param.time_frame('ob_tf4', default='5m', title='OB TF 4: Timeframe')
class Main(MainContext):
    def __init__(self, fvg_min_atr, bpr_min_atr, bpr_dir_mode, max_fvg, max_bpr, old_zones, show_labels, lbl_color, lbl_size, keep_mit_bpr,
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
        self._obcfg = ObCfg(ob_len, ob_body, ob_brk)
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
        # Data TF slot sendiri untuk zona sebelum candle pertama chart.
        # Slot yang TF-nya lebih kecil dari TF chart (atau dimatikan) memakai TF chart supaya tidak error.
        ctf = self.time_frame
        self._seeded: list[bool] = [False, False, False, False, False, False, False, False]
        self._n_old: list[int] = [0, 0, 0, 0, 0, 0, 0, 0]
        ctf0 = tf1 if (on1 and ctf <= tf1) else ctf
        (self._a0, self._a1, self._a2, self._a3, self._a4, self._a5, self._a6, self._a7,
         self._a8, self._a9, self._a10, self._a11, self._a12, self._a13, self._a14, self._a15,
         self._a16, self._a17, self._a18, self._a19, self._a20, self._a21, self._a22, self._a23,
         self._a24, self._a25, self._a26, self._a27, self._a28, self._a29, self._a30, self._a31,
         self._a32, self._a33, self._a34, self._a35, self._a36, self._a37, self._a38, self._a39,
         self._a40, self._a41, self._a42, self._a43, self._a44, self._a45, self._a46, self._a47,
         self._a48, self._a49, self._a50, self._a51, self._a52, self._a53, self._a54, self._a55,
         self._a56, self._a57, self._a58, self._a59, self._a60, self._a61, self._a62, self._a63,
         self._a64, self._a65, self._a66, self._a67, self._a68, self._a69, self._a70, self._a71,
         self._a72, self._a73, self._a74, self._a75, self._a76, self._a77) = self.calc_on(SecZones, time_frame=ctf0)
        ctf1 = tf2 if (on2 and ctf <= tf2) else ctf
        (self._b0, self._b1, self._b2, self._b3, self._b4, self._b5, self._b6, self._b7,
         self._b8, self._b9, self._b10, self._b11, self._b12, self._b13, self._b14, self._b15,
         self._b16, self._b17, self._b18, self._b19, self._b20, self._b21, self._b22, self._b23,
         self._b24, self._b25, self._b26, self._b27, self._b28, self._b29, self._b30, self._b31,
         self._b32, self._b33, self._b34, self._b35, self._b36, self._b37, self._b38, self._b39,
         self._b40, self._b41, self._b42, self._b43, self._b44, self._b45, self._b46, self._b47,
         self._b48, self._b49, self._b50, self._b51, self._b52, self._b53, self._b54, self._b55,
         self._b56, self._b57, self._b58, self._b59, self._b60, self._b61, self._b62, self._b63,
         self._b64, self._b65, self._b66, self._b67, self._b68, self._b69, self._b70, self._b71,
         self._b72, self._b73, self._b74, self._b75, self._b76, self._b77) = self.calc_on(SecZones, time_frame=ctf1)
        ctf2 = tf3 if (on3 and ctf <= tf3) else ctf
        (self._c0, self._c1, self._c2, self._c3, self._c4, self._c5, self._c6, self._c7,
         self._c8, self._c9, self._c10, self._c11, self._c12, self._c13, self._c14, self._c15,
         self._c16, self._c17, self._c18, self._c19, self._c20, self._c21, self._c22, self._c23,
         self._c24, self._c25, self._c26, self._c27, self._c28, self._c29, self._c30, self._c31,
         self._c32, self._c33, self._c34, self._c35, self._c36, self._c37, self._c38, self._c39,
         self._c40, self._c41, self._c42, self._c43, self._c44, self._c45, self._c46, self._c47,
         self._c48, self._c49, self._c50, self._c51, self._c52, self._c53, self._c54, self._c55,
         self._c56, self._c57, self._c58, self._c59, self._c60, self._c61, self._c62, self._c63,
         self._c64, self._c65, self._c66, self._c67, self._c68, self._c69, self._c70, self._c71,
         self._c72, self._c73, self._c74, self._c75, self._c76, self._c77) = self.calc_on(SecZones, time_frame=ctf2)
        ctf3 = tf4 if (on4 and ctf <= tf4) else ctf
        (self._d0, self._d1, self._d2, self._d3, self._d4, self._d5, self._d6, self._d7,
         self._d8, self._d9, self._d10, self._d11, self._d12, self._d13, self._d14, self._d15,
         self._d16, self._d17, self._d18, self._d19, self._d20, self._d21, self._d22, self._d23,
         self._d24, self._d25, self._d26, self._d27, self._d28, self._d29, self._d30, self._d31,
         self._d32, self._d33, self._d34, self._d35, self._d36, self._d37, self._d38, self._d39,
         self._d40, self._d41, self._d42, self._d43, self._d44, self._d45, self._d46, self._d47,
         self._d48, self._d49, self._d50, self._d51, self._d52, self._d53, self._d54, self._d55,
         self._d56, self._d57, self._d58, self._d59, self._d60, self._d61, self._d62, self._d63,
         self._d64, self._d65, self._d66, self._d67, self._d68, self._d69, self._d70, self._d71,
         self._d72, self._d73, self._d74, self._d75, self._d76, self._d77) = self.calc_on(SecZones, time_frame=ctf3)
        ctf4 = ob_tf1 if (ob_on1 and ctf <= ob_tf1) else ctf
        (self._e0, self._e1, self._e2, self._e3, self._e4, self._e5, self._e6, self._e7,
         self._e8, self._e9, self._e10, self._e11, self._e12, self._e13, self._e14, self._e15,
         self._e16, self._e17, self._e18, self._e19, self._e20, self._e21, self._e22, self._e23,
         self._e24, self._e25, self._e26, self._e27, self._e28, self._e29, self._e30, self._e31,
         self._e32, self._e33) = self.calc_on(SecOb, time_frame=ctf4)
        ctf5 = ob_tf2 if (ob_on2 and ctf <= ob_tf2) else ctf
        (self._f0, self._f1, self._f2, self._f3, self._f4, self._f5, self._f6, self._f7,
         self._f8, self._f9, self._f10, self._f11, self._f12, self._f13, self._f14, self._f15,
         self._f16, self._f17, self._f18, self._f19, self._f20, self._f21, self._f22, self._f23,
         self._f24, self._f25, self._f26, self._f27, self._f28, self._f29, self._f30, self._f31,
         self._f32, self._f33) = self.calc_on(SecOb, time_frame=ctf5)
        ctf6 = ob_tf3 if (ob_on3 and ctf <= ob_tf3) else ctf
        (self._g0, self._g1, self._g2, self._g3, self._g4, self._g5, self._g6, self._g7,
         self._g8, self._g9, self._g10, self._g11, self._g12, self._g13, self._g14, self._g15,
         self._g16, self._g17, self._g18, self._g19, self._g20, self._g21, self._g22, self._g23,
         self._g24, self._g25, self._g26, self._g27, self._g28, self._g29, self._g30, self._g31,
         self._g32, self._g33) = self.calc_on(SecOb, time_frame=ctf6)
        ctf7 = ob_tf4 if (ob_on4 and ctf <= ob_tf4) else ctf
        (self._h0, self._h1, self._h2, self._h3, self._h4, self._h5, self._h6, self._h7,
         self._h8, self._h9, self._h10, self._h11, self._h12, self._h13, self._h14, self._h15,
         self._h16, self._h17, self._h18, self._h19, self._h20, self._h21, self._h22, self._h23,
         self._h24, self._h25, self._h26, self._h27, self._h28, self._h29, self._h30, self._h31,
         self._h32, self._h33) = self.calc_on(SecOb, time_frame=ctf7)
        self._old_zones = old_zones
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

        prev_t = self._pT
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

        if self._old_zones and (isnan(prev_t) or t > prev_t):
            self._seed_all(t, prev_t)

        self._pT = t
        self._pO = o
        self._pH = h
        self._pL = l
        self._pC = c

        # Gambar dicicil di 30 candle terakhir histori (tiap candle maks 45 perubahan), lalu realtime
        if self.is_last_bar or self.bar_index >= self.bar_count - 30:
            self._draw_all(t, o, h, l, c)

    # Baca data konteks TF slot ke-k (0-3 = FVG/BPR, 4-7 = OB), q = 0 candle chart ini, 1 = candle chart sebelumnya
    def _sec_vals(self, k: int, q: int) -> list[float]:
        x: list[float] = []
        if k == 0:
            x = [self._a0[q], self._a1[q], self._a2[q], self._a3[q], self._a4[q], self._a5[q], self._a6[q], self._a7[q],
                 self._a8[q], self._a9[q], self._a10[q], self._a11[q], self._a12[q], self._a13[q], self._a14[q], self._a15[q],
                 self._a16[q], self._a17[q], self._a18[q], self._a19[q], self._a20[q], self._a21[q], self._a22[q], self._a23[q],
                 self._a24[q], self._a25[q], self._a26[q], self._a27[q], self._a28[q], self._a29[q], self._a30[q], self._a31[q],
                 self._a32[q], self._a33[q], self._a34[q], self._a35[q], self._a36[q], self._a37[q], self._a38[q], self._a39[q],
                 self._a40[q], self._a41[q], self._a42[q], self._a43[q], self._a44[q], self._a45[q], self._a46[q], self._a47[q],
                 self._a48[q], self._a49[q], self._a50[q], self._a51[q], self._a52[q], self._a53[q], self._a54[q], self._a55[q],
                 self._a56[q], self._a57[q], self._a58[q], self._a59[q], self._a60[q], self._a61[q], self._a62[q], self._a63[q],
                 self._a64[q], self._a65[q], self._a66[q], self._a67[q], self._a68[q], self._a69[q], self._a70[q], self._a71[q],
                 self._a72[q], self._a73[q], self._a74[q], self._a75[q], self._a76[q], self._a77[q]]
        elif k == 1:
            x = [self._b0[q], self._b1[q], self._b2[q], self._b3[q], self._b4[q], self._b5[q], self._b6[q], self._b7[q],
                 self._b8[q], self._b9[q], self._b10[q], self._b11[q], self._b12[q], self._b13[q], self._b14[q], self._b15[q],
                 self._b16[q], self._b17[q], self._b18[q], self._b19[q], self._b20[q], self._b21[q], self._b22[q], self._b23[q],
                 self._b24[q], self._b25[q], self._b26[q], self._b27[q], self._b28[q], self._b29[q], self._b30[q], self._b31[q],
                 self._b32[q], self._b33[q], self._b34[q], self._b35[q], self._b36[q], self._b37[q], self._b38[q], self._b39[q],
                 self._b40[q], self._b41[q], self._b42[q], self._b43[q], self._b44[q], self._b45[q], self._b46[q], self._b47[q],
                 self._b48[q], self._b49[q], self._b50[q], self._b51[q], self._b52[q], self._b53[q], self._b54[q], self._b55[q],
                 self._b56[q], self._b57[q], self._b58[q], self._b59[q], self._b60[q], self._b61[q], self._b62[q], self._b63[q],
                 self._b64[q], self._b65[q], self._b66[q], self._b67[q], self._b68[q], self._b69[q], self._b70[q], self._b71[q],
                 self._b72[q], self._b73[q], self._b74[q], self._b75[q], self._b76[q], self._b77[q]]
        elif k == 2:
            x = [self._c0[q], self._c1[q], self._c2[q], self._c3[q], self._c4[q], self._c5[q], self._c6[q], self._c7[q],
                 self._c8[q], self._c9[q], self._c10[q], self._c11[q], self._c12[q], self._c13[q], self._c14[q], self._c15[q],
                 self._c16[q], self._c17[q], self._c18[q], self._c19[q], self._c20[q], self._c21[q], self._c22[q], self._c23[q],
                 self._c24[q], self._c25[q], self._c26[q], self._c27[q], self._c28[q], self._c29[q], self._c30[q], self._c31[q],
                 self._c32[q], self._c33[q], self._c34[q], self._c35[q], self._c36[q], self._c37[q], self._c38[q], self._c39[q],
                 self._c40[q], self._c41[q], self._c42[q], self._c43[q], self._c44[q], self._c45[q], self._c46[q], self._c47[q],
                 self._c48[q], self._c49[q], self._c50[q], self._c51[q], self._c52[q], self._c53[q], self._c54[q], self._c55[q],
                 self._c56[q], self._c57[q], self._c58[q], self._c59[q], self._c60[q], self._c61[q], self._c62[q], self._c63[q],
                 self._c64[q], self._c65[q], self._c66[q], self._c67[q], self._c68[q], self._c69[q], self._c70[q], self._c71[q],
                 self._c72[q], self._c73[q], self._c74[q], self._c75[q], self._c76[q], self._c77[q]]
        elif k == 3:
            x = [self._d0[q], self._d1[q], self._d2[q], self._d3[q], self._d4[q], self._d5[q], self._d6[q], self._d7[q],
                 self._d8[q], self._d9[q], self._d10[q], self._d11[q], self._d12[q], self._d13[q], self._d14[q], self._d15[q],
                 self._d16[q], self._d17[q], self._d18[q], self._d19[q], self._d20[q], self._d21[q], self._d22[q], self._d23[q],
                 self._d24[q], self._d25[q], self._d26[q], self._d27[q], self._d28[q], self._d29[q], self._d30[q], self._d31[q],
                 self._d32[q], self._d33[q], self._d34[q], self._d35[q], self._d36[q], self._d37[q], self._d38[q], self._d39[q],
                 self._d40[q], self._d41[q], self._d42[q], self._d43[q], self._d44[q], self._d45[q], self._d46[q], self._d47[q],
                 self._d48[q], self._d49[q], self._d50[q], self._d51[q], self._d52[q], self._d53[q], self._d54[q], self._d55[q],
                 self._d56[q], self._d57[q], self._d58[q], self._d59[q], self._d60[q], self._d61[q], self._d62[q], self._d63[q],
                 self._d64[q], self._d65[q], self._d66[q], self._d67[q], self._d68[q], self._d69[q], self._d70[q], self._d71[q],
                 self._d72[q], self._d73[q], self._d74[q], self._d75[q], self._d76[q], self._d77[q]]
        elif k == 4:
            x = [self._e0[q], self._e1[q], self._e2[q], self._e3[q], self._e4[q], self._e5[q], self._e6[q], self._e7[q],
                 self._e8[q], self._e9[q], self._e10[q], self._e11[q], self._e12[q], self._e13[q], self._e14[q], self._e15[q],
                 self._e16[q], self._e17[q], self._e18[q], self._e19[q], self._e20[q], self._e21[q], self._e22[q], self._e23[q],
                 self._e24[q], self._e25[q], self._e26[q], self._e27[q], self._e28[q], self._e29[q], self._e30[q], self._e31[q],
                 self._e32[q], self._e33[q]]
        elif k == 5:
            x = [self._f0[q], self._f1[q], self._f2[q], self._f3[q], self._f4[q], self._f5[q], self._f6[q], self._f7[q],
                 self._f8[q], self._f9[q], self._f10[q], self._f11[q], self._f12[q], self._f13[q], self._f14[q], self._f15[q],
                 self._f16[q], self._f17[q], self._f18[q], self._f19[q], self._f20[q], self._f21[q], self._f22[q], self._f23[q],
                 self._f24[q], self._f25[q], self._f26[q], self._f27[q], self._f28[q], self._f29[q], self._f30[q], self._f31[q],
                 self._f32[q], self._f33[q]]
        elif k == 6:
            x = [self._g0[q], self._g1[q], self._g2[q], self._g3[q], self._g4[q], self._g5[q], self._g6[q], self._g7[q],
                 self._g8[q], self._g9[q], self._g10[q], self._g11[q], self._g12[q], self._g13[q], self._g14[q], self._g15[q],
                 self._g16[q], self._g17[q], self._g18[q], self._g19[q], self._g20[q], self._g21[q], self._g22[q], self._g23[q],
                 self._g24[q], self._g25[q], self._g26[q], self._g27[q], self._g28[q], self._g29[q], self._g30[q], self._g31[q],
                 self._g32[q], self._g33[q]]
        elif k == 7:
            x = [self._h0[q], self._h1[q], self._h2[q], self._h3[q], self._h4[q], self._h5[q], self._h6[q], self._h7[q],
                 self._h8[q], self._h9[q], self._h10[q], self._h11[q], self._h12[q], self._h13[q], self._h14[q], self._h15[q],
                 self._h16[q], self._h17[q], self._h18[q], self._h19[q], self._h20[q], self._h21[q], self._h22[q], self._h23[q],
                 self._h24[q], self._h25[q], self._h26[q], self._h27[q], self._h28[q], self._h29[q], self._h30[q], self._h31[q],
                 self._h32[q], self._h33[q]]
        return x

    # Pasang state awal dari histori TF slot. Dipanggil di candle chart pertama, lalu sekali lagi di candle chart
    # pertama yang persis membuka candle TF slot baru (sejak titik itu rakitan candle TF slot pasti utuh).
    def _try_seed(self, k: int, bucket: float) -> bool:
        x = self._sec_vals(k, 0)
        if self.bar_index > 0 and not (x[0] < bucket):
            x = self._sec_vals(k, 1)
        n = -1
        if k < 4:
            n = seed_slot(self._slots[k], x, bucket)
        else:
            n = seed_ob(self._obs[k - 3], x, bucket)
        if n >= 0:
            self._n_old[k] = n
        return n >= 0

    def _seed_all(self, t: float, prev_t: float) -> None:
        for k in range(8):
            act = False
            sec = 0.0
            if k < 4:
                act = self._act[k]
                sec = self._slots[k].sec
            else:
                act = self._ob_act[k - 3]
                sec = self._obs[k - 3].sec
            if act and not self._seeded[k]:
                bucket = float(int(t / sec)) * sec
                if isnan(prev_t):
                    self._try_seed(k, bucket)
                elif float(int(prev_t / sec)) * sec != bucket:
                    self._seeded[k] = True
                    self._try_seed(k, bucket)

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
                            want[key] = want[key] + 1
                            key = key + f'#{want[key]}'
                        want[key] = 1
                        txt = ''
                        if self._show_labels:
                            txt = 'FVG ' + lbl
                        keys.append(key)
                        sigs.append(f'{g.top}|{g.bot}|{txt}')
                        ta.append(max(g.t0, self._first_t))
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
                            want[key2] = want[key2] + 1
                            key2 = key2 + f'#{want[key2]}'
                        want[key2] = 1
                        keys.append(key2)
                        ta.append(max(b.t0, self._first_t))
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
                dash_txt = dash_txt + f'\n{lbl}    {gb}      {gs}      {pb} / {ps}    ({n_hist} candle {lbl}, +{self._n_old[k]} zona lama)'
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
                            want[okey] = want[okey] + 1
                            okey = okey + f'#{want[okey]}'
                        want[okey] = 1
                        otxt = ''
                        btxt = ''
                        if self._show_labels and e > 0:
                            otxt = 'OB ' + olbl
                            btxt = 'BB ' + olbl
                        keys.append(okey)
                        ta.append(max(ob.loc, self._first_t))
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
                    self._rfree.insert(0, idx)
                elif budget >= 2:
                    self.chart.erase(self._rects[idx])
                    budget -= 1
                    if self._rlon[idx]:
                        self.chart.erase(self._rlbls[idx])
                        self._rlon[idx] = False
                        budget -= 1
                    self._rsig[idx] = ''
                    self._rmap.pop(key)
                    self._rfree.insert(0, idx)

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
                    self._mfree.insert(0, mi)
                elif budget >= 2:
                    self.chart.erase(self._mlines[mi])
                    if self._mkind[mi] == 0 or self._mkind[mi] == 2:
                        self.chart.erase(self._mlab_up[mi])
                    else:
                        self.chart.erase(self._mlab_dn[mi])
                    budget -= 2
                    self._msig[mi] = ''
                    self._mmap.pop(mkey2)
                    self._mfree.insert(0, mi)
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
