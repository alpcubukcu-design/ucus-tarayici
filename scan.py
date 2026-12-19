"""Ucus Tarayici - Uzak Asya'dan Istanbul'a en ucuz donus zincirini bulur, telefona (ntfy) bildirir.

Mantik: Baslangic sehrinden (Seul) en fazla N ara durakla (bolge ici ucuslar),
donus tarihlerinde bolgedeki HERHANGI bir sehirden Istanbul'a. Sabit plan yok;
en ucuz zincir hangisiyse o.

Ortam degiskenleri (GitHub Secrets):
  TP_TOKEN    Travelpayouts API token
  NTFY_TOPIC  ntfy kanal adi (gizli tut: adi bilen herkes okuyabilir)
Sadece standart kutuphane (grafik icin opsiyonel matplotlib).
"""
import json
import os
import re
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
STATE_FILE = os.path.join(DATA, "state.json")
EDGES_FILE = os.path.join(DATA, "edges.json")
HISTORY_FILE = os.path.join(DATA, "history.csv")
TR = timezone(timedelta(hours=3))

API_DATES = "https://api.travelpayouts.com/aviasales/v3/prices_for_dates"
API_GROUPED = "https://api.travelpayouts.com/aviasales/v3/grouped_prices"

SKY = {"SEL": "sela", "SHA": "csha", "BJS": "bjsa", "HGH": "hgh", "SIN": "sin",
       "KUL": "kul", "IST": "ista", "TYO": "tyoa", "OSA": "osaa", "HKG": "hkg",
       "BKK": "bkkt", "SZX": "szx", "CAN": "can", "PUS": "pus", "TPE": "tpet"}
NAMES = {"SEL": "Seul", "SHA": "Şanghay", "BJS": "Pekin", "HGH": "Hangzhou",
         "SIN": "Singapur", "KUL": "Kuala Lumpur", "IST": "İstanbul", "TYO": "Tokyo",
         "OSA": "Osaka", "HKG": "Hong Kong", "BKK": "Bangkok", "SZX": "Şenzen",
         "CAN": "Guangzhou", "PUS": "Busan", "TPE": "Taipei"}

# Kara yolu / trenle gecilebilen yakin sehir gruplari (birine inip digerinden devam)
NEAR = [{"SIN", "KUL"}, {"HKG", "SZX", "CAN"}, {"SHA", "HGH"}, {"TYO", "OSA"}]

KEEP = ("price", "airline", "flight_number", "transfers", "duration", "duration_to",
        "departure_at", "link")


def nm(code):
    return NAMES.get(code, code)


def near(a, b):
    return a == b or any(a in g and b in g for g in NEAR)


def dates(a, b):
    d, end = date.fromisoformat(a), date.fromisoformat(b)
    out = []
    while d <= end:
        out.append(d)
        d += timedelta(days=1)
    return out


def ddmm(iso):
    return f"{iso[8:10]}.{iso[5:7]}"


def tl(x):
    return f"{int(round(x)):,}".replace(",", ".") + " TL"


def load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=0, separators=(",", ":"))


def slim(t):
    return {k: t[k] for k in KEEP if k in t}


# ---------------------------------------------------------------- API
STATS = {"ok": 0, "err": 0, "sec": 0.0, "429": 0}
_LOCK = threading.Lock()


def _get(url, retries=2, token=None):
    last = None
    t0 = time.time()
    try:
        return _get_inner(url, retries, token)
    finally:
        with _LOCK:
            STATS["sec"] += time.time() - t0


def _get_inner(url, retries, token):
    last = None
    for i in range(retries):
        try:
            hdr = {"Accept-Encoding": "identity", "User-Agent": "ucus-tarayici/2.0"}
            if token and token.isascii():
                hdr["X-Access-Token"] = token
            req = urllib.request.Request(url, headers=hdr)
            with urllib.request.urlopen(req, timeout=15) as r:
                body = json.loads(r.read().decode("utf-8"))
            with _LOCK:
                STATS["ok"] += 1
            if not body.get("success", False):
                raise RuntimeError(str(body.get("error") or "success=false"))
            return body.get("data") or []
        except urllib.error.HTTPError as e:
            try:
                detail = e.read().decode("utf-8", "replace")[:200]
            except Exception:
                detail = ""
            last = f"HTTP {e.code} {detail}"
            with _LOCK:
                STATS["err"] += 1
                if e.code == 429:
                    STATS["429"] += 1
            if e.code in (401, 403):
                raise RuntimeError(f"Travelpayouts token geçersiz (HTTP {e.code}): {detail}")
            time.sleep(5 * (i + 1) if e.code == 429 else 2)
        except RuntimeError:
            raise
        except Exception as e:  # ag hatasi vb.
            last = str(e)
            with _LOCK:
                STATS["err"] += 1
            time.sleep(1)
    raise RuntimeError(last or "bilinmeyen hata")


def api_call(token, origin, dest, departure_at, currency, limit=30, market=None):
    """prices_for_dates: tek yon, departure_at 'YYYY-MM' veya 'YYYY-MM-DD'. Liste dondurur."""
    q = {"origin": origin, "destination": dest, "departure_at": departure_at,
         "one_way": "true", "direct": "false", "sorting": "price", "unique": "false",
         "limit": limit, "page": 1, "currency": currency, "token": token}
    if market:
        q["market"] = market
    return _get(API_DATES + "?" + urllib.parse.urlencode(q), token=token)


def api_grouped(token, origin, dest, month, currency, market=None):
    """grouped_prices: ayin her gunu icin en ucuz tek yon bilet. {tarih: bilet} dondurur."""
    q = {"origin": origin, "destination": dest, "departure_at": month,
         "group_by": "departure_at", "direct": "false", "currency": currency, "token": token}
    if market:
        q["market"] = market
    data = _get(API_GROUPED + "?" + urllib.parse.urlencode(q), token=token)
    return data if isinstance(data, dict) else {}


def by_day(tickets):
    out = {}
    for t in tickets:
        out.setdefault(str(t.get("departure_at", ""))[:10], []).append(t)
    return out


def dur_min(t):
    return t.get("duration_to") or t.get("duration")


def ok_dur(t, max_min):
    d = dur_min(t)
    return max_min is None or d is None or d <= max_min


def best(tickets, max_min=None):
    """En ucuz bilet; toplam yolculuk suresi (aktarma dahil) max_min'i asanlar elenir.
    Suresi bilinmeyen bilet elenmez; mesajda 'süre bilinmiyor' yazar."""
    ok = [t for t in tickets if ok_dur(t, max_min)]
    return min(ok, key=lambda t: t["price"]) if ok else None


# ---------------------------------------------------------------- linkler / metin
def sky_link(o, d, iso, pax):
    day = date.fromisoformat(iso)
    url = (f"https://www.skyscanner.com.tr/transport/flights/{SKY.get(o, o.lower())}/"
           f"{SKY.get(d, d.lower())}/{day.strftime('%y%m%d')}/"
           f"?adultsv2={pax['adults']}&cabinclass=economy&rtn=0")
    if pax.get("children") and pax.get("child_age") is not None:
        url += "&childrenv2=" + "|".join([str(pax["child_age"])] * pax["children"])
    return url


def sky_multi(legs, pax):
    """Skyscanner multi-city (tek bilet) linki. legs: [(o, d, iso), ...]"""
    path = "/".join(f"{SKY.get(o, o.lower())}/{iso}/{SKY.get(d, d.lower())}" for o, d, iso in legs)
    url = (f"https://www.skyscanner.com.tr/transport/d/{path}/"
           f"?adultsv2={pax['adults']}&cabinclass=economy")
    if pax.get("children") and pax.get("child_age") is not None:
        url += "&childrenv2=" + "|".join([str(pax["child_age"])] * pax["children"])
    return url


def avia_link(t):
    link = t.get("link") or ""
    if not link:
        return None
    if link.startswith("http"):
        return link
    return "https://www.aviasales.com" + (link if link.startswith("/") else "/search/" + link)


def describe(t):
    tr = t.get("transfers", 0) or 0
    stops = "direkt" if tr == 0 else f"{tr} aktarma"
    dur = dur_min(t)
    dur_s = f", {dur // 60}s{dur % 60:02d}dk" if dur else ", süre bilinmiyor"
    return f"{t.get('airline', '?')} {t.get('flight_number', '')}".strip() + f" · {stops}{dur_s}"


def leg_line(i, leg, pax):
    o, d, iso, t = leg
    links = f"<a href=\"{sky_link(o, d, iso, pax)}\">{i}) {nm(o)}→{nm(d)}</a>"
    av = avia_link(t)
    if av:
        links += f" · <a href=\"{av}\">Aviasales</a>"
    return (f"{i}) {nm(o)} → {nm(d)} {ddmm(iso)}: {tl(t['price'])} · {describe(t)}\n"
            f"   {links}")


def path_str(legs):
    s = nm(legs[0][0])
    for k, (o, d, iso, t) in enumerate(legs):
        if k > 0 and o != legs[k - 1][1]:
            s += f" ⇢ {nm(o)}"          # kara yolu gecisi
        s += f" → {nm(d)}"
    return s


# ---------------------------------------------------------------- ntfy (telefona bildirim)
NTFY_SERVER = os.environ.get("NTFY_SERVER", "https://ntfy.sh")
A_RE = re.compile(r'<a href="([^"]+)">(.*?)</a>', re.S)
TAG_RE = re.compile(r"</?(b|i)>")


def html_to_plain(text):
    """<a href=..>etiket</a> -> etiket (linkler ayri liste), <b>/<i> temizlenir."""
    links = [(html_unescape(lbl), url) for url, lbl in A_RE.findall(text)]
    kept = []
    for line in text.split("\n"):
        rest = A_RE.sub("", line).replace("·", "").strip()
        if A_RE.search(line) and not rest:
            continue          # sadece linklerden olusan satir -> dugme olacak
        kept.append(line)
    plain = A_RE.sub(lambda m: m.group(2), "\n".join(kept))
    plain = TAG_RE.sub("", plain)
    return html_unescape(plain), links


def html_unescape(t):
    return t.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")


def push(title, body_html, priority=3, tags=None):
    """ntfy JSON yayini (UTF-8 guvenli). Ilk link bildirime dokununca acilir,
    ilk 3 link dugme olur. 4000 bayti asan govde bolunur."""
    topic = os.environ.get("NTFY_TOPIC")
    plain, links = html_to_plain(body_html)
    title_plain, _ = html_to_plain(title)
    if not topic:
        print(f"[ntfy yok] P{priority} | {title_plain}\n{plain}\n" +
              "".join(f"  [{l}] {u}\n" for l, u in links[:3]))
        return
    chunks, cur_c = [], ""
    for line in plain.split("\n"):
        if len((cur_c + line).encode("utf-8")) > 3800:
            chunks.append(cur_c)
            cur_c = ""
        cur_c += line + "\n"
    chunks.append(cur_c)
    for i, ch in enumerate(chunks):
        msg = {"topic": topic, "title": title_plain + (f" ({i + 1}/{len(chunks)})" if len(chunks) > 1 else ""),
               "message": ch.strip() or "-", "priority": priority}
        if tags:
            msg["tags"] = tags
        if i == 0 and links:
            msg["click"] = links[0][1]
            btn = [x for x in links if x[0] != "Aviasales"][:3]
            msg["actions"] = [{"action": "view", "label": l[:40], "url": u, "clear": False}
                              for l, u in btn]
        req = urllib.request.Request(NTFY_SERVER, data=json.dumps(msg).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=30).read()
        except Exception as e:
            print("ntfy hatası:", e, file=sys.stderr)


def tg(text, priority=3, tags=None):
    """Ilk satir baslik, gerisi govde."""
    first, _, rest = text.partition("\n")
    push(first, rest or first, priority, tags)


def tg_long(head, blocks, priority=5, tags=None):
    """Her blok ayri bildirim: her rotanin kendi dugmeleri olsun."""
    for blk in blocks:
        first, _, rest = blk.partition("\n")
        push(head, blk, priority, tags)


def tg_photo(path, caption, title="Fiyat trendi", filename="trend.png", priority=2):
    topic = os.environ.get("NTFY_TOPIC")
    if not topic:
        print(f"[ntfy foto yok] {path}")
        return
    queue = os.getenv("CHART_QUEUE")
    if queue:
        with open(queue, "a", encoding="utf-8") as out:
            print(json.dumps([path, caption, title, filename, priority]), file=out)
        return
    repo = os.getenv("GITHUB_REPOSITORY", "alpcubukcu-design/ucus-tarayici")
    ref = os.getenv("CHART_REF", "main")
    link = f"https://github.com/{repo}/blob/{ref}/data/{os.path.basename(path)}"
    with open(path, "rb") as f:
        img = f.read()
    req = urllib.request.Request(f"{NTFY_SERVER}/{topic}", data=img, method="PUT",
                                 headers={"Filename": filename, "Title": title,
                                          "Click": link, "Actions": f"view, GitHub, {link}",
                                          "Priority": str(priority), "Tags": "chart_with_upwards_trend"})
    try:
        urllib.request.urlopen(req, timeout=60).read()
    except Exception as e:
        print("ntfy foto hatası:", e, file=sys.stderr)


# ---------------------------------------------------------------- zincir hesabi
def build_chains(start, start_day, edges, returns, max_hops, hop_from, hop_to):
    """edges[(o,d)][iso] = bilet (bolge ici), returns[c][iso] = bilet (c -> IST).
    Her ucus bir oncekinden en az 1 gun sonra. Yakin sehirler arasi kara yolu gecisi serbest.
    Doner: [(toplam, [ (o,d,iso,t), ... ])] fiyata gore sirali, ayni sehir dizisi tekil."""
    # durumlar: (bulunulan sehir, en erken ucabilecegi gun, maliyet, bacaklar)
    states = [(start, start_day, 0, [])]
    frontier = list(states)
    hop_days = {d.isoformat() for d in dates(hop_from, hop_to)}
    for _ in range(max_hops):
        nxt = []
        for city, ready, cost, legs in frontier:
            for (o, d), byd in edges.items():
                if not near(city, o) or d == city:
                    continue
                if any(d == l[0] or d == l[1] for l in legs) or d == start:
                    continue    # ayni sehre geri donme
                for iso, t in byd.items():
                    if iso in hop_days and iso >= ready:
                        nd = (date.fromisoformat(iso) + timedelta(days=1)).isoformat()
                        nxt.append((d, nd, cost + t["price"], legs + [(o, d, iso, t)]))
        # her (sehir, gun) icin en ucuzu tut -> patlamayi onle
        bestmap = {}
        for s in nxt:
            k = (s[0], s[1])
            if k not in bestmap or s[2] < bestmap[k][2]:
                bestmap[k] = s
        frontier = list(bestmap.values())
        states += frontier

    chains = []
    for city, ready, cost, legs in states:
        for c, byd in returns.items():
            if not near(city, c):
                continue
            for iso, t in byd.items():
                if iso >= ready:
                    chains.append((cost + t["price"], legs + [(c, "IST", iso, t)]))
    chains.sort(key=lambda x: (x[0], len(x[1])))
    out, seen = [], set()
    for total, legs in chains:
        k = tuple((l[0], l[1]) for l in legs)
        if k in seen:
            continue
        seen.add(k)
        out.append((total, legs))
    return out


# ---------------------------------------------------------------- rapor
def trend(daily, today, key):
    cur = daily.get(today.isoformat(), {}).get(key)
    if cur is None:
        return None, ""
    parts = []
    for label, back in (("dün", 1), ("3 gün önce", 3), ("1 hafta önce", 7)):
        old = daily.get((today - timedelta(days=back)).isoformat(), {}).get(key)
        if old:
            diff = cur - old
            arrow = "🔻" if diff < 0 else ("🔺" if diff > 0 else "➖")
            parts.append(f"{label} {arrow}{tl(abs(diff))}" if diff else f"{label} ➖")
    lows = [v.get(key) for v in daily.values() if v.get(key)]
    if len(lows) > 1:
        lo = min(lows)
        parts.append("🏆 takip boyunca en düşük" if cur <= lo else f"en düşük {tl(lo)}")
    return cur, " · ".join(parts)


def hist_series():
    """history.csv -> {rota_anahtari: [(zaman, kisi_basi_en_ucuz)]} ; rota: 'donus:SIN' veya 'zincir'."""
    import csv
    out = {}
    if not os.path.exists(HISTORY_FILE):
        return out
    tmp = {}
    with open(HISTORY_FILE, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            try:
                t = datetime.fromisoformat(r["zaman"])
                p = int(r["fiyat_kisi"])
            except (ValueError, KeyError):
                continue
            if r["tur"] == "donus":
                k = f"donus:{r['kalkis']}"
            elif r["tur"] == "zincir":
                k = "zincir"
            elif r["tur"] == "ara":
                k = f"ara:{r['kalkis']}-{r['varis']}"
            else:
                k = None
            if not k:
                continue
            d = tmp.setdefault(k, {})
            if t not in d or p < d[t]:
                d[t] = p
    for k, d in tmp.items():
        out[k] = sorted(d.items())
    return out


def route_chart(cfg, daily, out_path, n_pax, now):
    """Tum donus guzergahlari icin kucuk-coklu fiyat grafigi (3 kisi toplam).
    history.csv'den saatlik en ucuz fiyat; esik bantlari guclu/orta/zayif."""
    try:
        import csv
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        import matplotlib.dates as mdates
        from matplotlib.ticker import FuncFormatter
    except ImportError:
        return False
    if not os.path.exists(HISTORY_FILE):
        return False
    series = {}          # ad -> {zaman: fiyat_3kisi}
    with open(HISTORY_FILE, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            try:
                t = datetime.fromisoformat(r["zaman"])
                p3 = int(r["fiyat_kisi"]) * n_pax
            except (ValueError, KeyError):
                continue
            if r["tur"] == "donus":
                name = nm(r["kalkis"]) + " → İst"
            elif r["tur"] == "zincir":
                name = "★ Seul'den en iyi rota (her şey dahil)"
            else:
                continue
            d = series.setdefault(name, {})
            if t not in d or p3 < d[t]:
                d[t] = p3
    for sc_name in [k[4:] for k in (list(daily.values())[-1] if daily else {}) if k.startswith("sen_")]:
        pts = {datetime.fromisoformat(day + "T12:00:00+03:00"): rec["sen_" + sc_name] * n_pax
               for day, rec in daily.items() if rec.get("sen_" + sc_name)}
        if pts:
            series["Plan: " + sc_name] = pts
    if not series:
        return False

    al = cfg["esikler"]
    kad = al.get("donus_kademe", {})
    g, o, z = kad.get("guclu", 35000), kad.get("orta", 40000), kad.get("zayif", al["donus_toplam"])
    cur = {k: v[max(v)] for k, v in series.items()}
    order = sorted(series, key=lambda k: (not k.startswith("★"), cur[k]))
    n = len(order)
    cols = 2
    rows = (n + cols - 1) // cols
    allv = [v for d in series.values() for v in d.values()]
    ymin = min(25000, min(allv) * 0.9)
    ymax = min(max(max(allv) * 1.05, z * 1.3), max(z * 3, 150000))

    INK, INK2, GRID, BASE, LINE = "#191919", "#666666", "#e7e7e7", "#c2c2c2", "#257de0"
    fig, axes = plt.subplots(rows, cols, figsize=(8, 1.9 * rows + 0.75), dpi=110, sharex=True, sharey=True)
    axes = axes.flatten() if n > 1 else [axes]
    for ax in axes[n:]:
        ax.axis("off")
    for ax, name in zip(axes, order):
        d = series[name]
        xs = sorted(d)
        ys = [d[x] for x in xs]
        ax.axhspan(ymin, g, color="#0aac23", alpha=0.10, lw=0)
        ax.axhspan(g, o, color="#fbb315", alpha=0.14, lw=0)
        ax.axhspan(o, z, color="#9c9c9c", alpha=0.10, lw=0)
        ax.plot(xs, ys, color=LINE, lw=2, solid_capstyle="round")
        ax.plot([xs[-1]], [ys[-1]], "o", ms=5, color=LINE, mec="white", mew=1.5)
        v = ys[-1]
        tier = "güçlü" if v <= g else "orta" if v <= o else "zayıf" if v <= z else ""
        ax.set_title(f"{name}   {v / 1000:.1f} bin" + (f" · {tier}" if tier else ""),
                     loc="left", fontsize=9.5, color=INK, pad=4, fontweight="bold" if tier else "normal")
        ax.set_ylim(ymin, ymax)
        ax.grid(axis="y", color=GRID, lw=0.6)
        ax.tick_params(colors=INK2, labelsize=7.5, length=0)
        for side in ("top", "right", "left"):
            ax.spines[side].set_visible(False)
        ax.spines["bottom"].set_color(BASE)
        ax.yaxis.set_major_formatter(FuncFormatter(lambda val, _: f"{val / 1000:.0f}b"))
        ax.xaxis.set_major_locator(mdates.DayLocator(tz=TR))
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%d.%m", tz=TR))
    missing = [nm(c) for c in cfg["bolge"] if nm(c) + " → İst" not in series]
    head_in = 0.75
    fig.text(0.012, 1 - 0.28 / fig.get_figheight(),
             f"İstanbul'a dönüş · {n_pax} kişi toplam TL · güncelleme {now.strftime('%d.%m %H:%M')}",
             fontsize=11.5, color=INK, ha="left", va="top", fontweight="bold")
    fig.text(0.012, 1 - 0.55 / fig.get_figheight(),
             f"Bantlar: yeşil ≤ {g // 1000}b güçlü · sarı ≤ {o // 1000}b orta · gri ≤ {z // 1000}b zayıf"
             + (f"   ·   Veri yok: {', '.join(missing)}" if missing else ""),
             fontsize=8, color=INK2, ha="left", va="top")
    fig.tight_layout(rect=(0, 0, 1, 1 - head_in / fig.get_figheight()), h_pad=1.2)
    fig.savefig(out_path, facecolor="white")
    plt.close(fig)
    return True


def send_chart(daily):
    days = sorted(daily)
    if len(days) < 2:
        return
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.ticker import FuncFormatter
    except ImportError:
        return
    fig, ax = plt.subplots(figsize=(8, 4.2), dpi=120)
    for key, label, color in (("direkt", "Seul'den direkt dönüş (3 kişi)", "#2563eb"),
                              ("zincir", "En iyi zincir (3 kişi)", "#16a34a")):
        xs = [ddmm(d) for d in days if daily[d].get(key)]
        ys = [daily[d][key] * daily[d].get("pax", 3) for d in days if daily[d].get(key)]
        if ys:
            ax.plot(xs, ys, marker="o", label=label, color=color, linewidth=2)
    ax.set_ylabel("TL")
    ax.set_title("Fiyat trendi")
    ax.grid(alpha=0.3)
    ax.legend()
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{int(v):,}".replace(",", ".")))
    plt.xticks(rotation=45, fontsize=8)
    fig.tight_layout()
    path = os.path.join(DATA, "trend.png")
    fig.savefig(path)
    plt.close(fig)
    tg_photo(path, "📈 Fiyat trendi")


# ---------------------------------------------------------------- ana akis
def main():
    cfg = load(os.path.join(ROOT, "config.json"), None)
    token = (os.environ.get("TP_TOKEN") or "").strip().strip('"').strip("'") or None
    state = load(STATE_FILE, {})
    state.setdefault("notified", {})
    edges_cache = load(EDGES_FILE, {"ts": None, "data": {}})
    now = datetime.now(TR)
    today = now.date()

    pax = cfg["passengers"]
    n_pax = pax["adults"] + pax["children"]
    cur = cfg["currency"]
    market = cfg.get("market")
    max_min = int(cfg.get("max_sure_saat", 0) * 60) or None
    mult = n_pax if cfg.get("esik_tipi") == "aile_toplami" else 1
    R = cfg["bolge"]
    start = cfg["baslangic"]["sehir"]
    start_day = cfg["baslangic"]["tarih"]
    don, ara, al = cfg["donus"], cfg["ara_ucuslar"], cfg["esikler"]

    if not token:
        tg("⚠️ Uçuş Tarayıcı: TP_TOKEN yok\nGitHub Secrets'a TP_TOKEN ekle, tarama yapılamadı.", 4, ["warning"])
        return 0   # uyari zaten gitti; workflow'u "coktu" diye ikinci kez bildirmesin
    if not re.fullmatch(r"[0-9a-fA-F]{32}", token):
        bad = sorted({ch for ch in token if not re.match(r"[0-9a-fA-F]", ch)})
        msg = (f"TP_TOKEN biçimi hatalı: {len(token)} karakter"
               + (f", geçersiz karakter içeriyor ({len(bad)} farklı)" if bad else "")
               + ". Travelpayouts API token'ı 32 karakterdir; yalnızca rakam ve a-f harfleri. "
               "Travelpayouts → Profil → API token'ı yeniden kopyalayıp GitHub Secrets'ta TP_TOKEN'ı güncelle.")
        print("HATA:", msg, flush=True)
        last = state.get("last_error_alert")
        if not last or now - datetime.fromisoformat(last) > timedelta(hours=6):
            tg("⚠️ Uçuş Tarayıcı: token hatalı\n" + msg, 4, ["warning"])
            state["last_error_alert"] = now.isoformat()
            save(STATE_FILE, state)
        return 0
    if date.fromisoformat(don["date_to"]) < today:
        print("Tüm tarihler geçti.")
        return 0

    errors, calls = [], 0

    # ---- 1) Donus ayaklari: her saat. Ay sorgusu + bos gunlere tek tek (hicbir gun atlanmaz)
    returns = {}
    ret_days = [d for d in dates(don["date_from"], don["date_to"]) if d >= today]
    token_bad = False
    T0 = time.time()
    BUDGET = cfg.get("sure_butcesi_sn", 300)
    WORKERS = cfg.get("paralel", 6)

    def scan_return(c):
        """Bir sehir icin donus: ay sorgusu + bos gunlere tek tek. (sonuc, sorgu sayisi, hata)"""
        n, got, out = 0, {}, {}
        try:
            for m in sorted({d.strftime("%Y-%m") for d in ret_days}):
                n += 1
                got.update(by_day(api_call(token, c, don["destination"], m, cur, 1000, market)))
            for d in ret_days:
                iso = d.isoformat()
                b_ = best(got.get(iso, []), max_min)
                if b_ is None:
                    n += 1
                    b_ = best(api_call(token, c, don["destination"], iso, cur, 30, market), max_min)
                if b_:
                    out[iso] = slim(b_)
            return c, out, n, None
        except RuntimeError as e:
            return c, out, n, str(e)

    with ThreadPoolExecutor(WORKERS) as ex:
        for c, out, n, err in ex.map(scan_return, R):
            calls += n
            if out:
                returns[c] = out
            if err:
                errors.append(f"{c}→İST: {err}")
                if "token" in err:
                    token_bad = True
    print(f"[dönüş] {len(returns)}/{len(R)} şehir, {calls} sorgu, {time.time() - T0:.1f} sn", flush=True)

    # ---- 2) Bolge ici ucuslar: her N saatte bir yenilenir (grouped_prices = gunluk en ucuz)
    refresh_h = ara.get("yenileme_saat", 3)
    ts = edges_cache.get("ts")
    stale = (not ts) or (now - datetime.fromisoformat(ts) > timedelta(hours=refresh_h) - timedelta(minutes=10))
    if stale and not token_bad:
        hop_days = [d for d in dates(ara["date_from"], ara["date_to"]) if d >= today]
        months = sorted({d.strftime("%Y-%m") for d in hop_days})
        hop_isos = {d.isoformat() for d in hop_days}
        upd = edges_cache.get("upd", {})
        pairs = [(o, d) for o in R for d in R if o != d and not near(o, d)]
        pairs.sort(key=lambda p_: upd.get(f"{p_[0]}|{p_[1]}", ""))   # hic/eski guncellenen once
        stop = threading.Event()

        def scan_edge(pair):
            o, d = pair
            if stop.is_set() or time.time() - T0 > BUDGET:
                return pair, None, 0, "süre bütçesi"
            n, byd = 0, {}
            try:
                for m in months:
                    n += 1
                    g = api_grouped(token, o, d, m, cur, market)
                    for iso, t in g.items():
                        if iso in hop_isos and isinstance(t, dict) and "price" in t and ok_dur(t, max_min):
                            byd[iso] = slim(t)
                return pair, byd, n, None
            except RuntimeError as e:
                if "token" in str(e):
                    stop.set()
                return pair, None, n, str(e)

        old = edges_cache.get("data", {})
        new_edges, e_err, skipped = dict(old), 0, 0
        t1 = time.time()
        with ThreadPoolExecutor(WORKERS) as ex:
            for (o, d), byd, n, err in ex.map(scan_edge, pairs):
                calls += n
                key = f"{o}|{d}"
                if err == "süre bütçesi":
                    skipped += 1          # eski veri (varsa) korunur
                elif err:
                    e_err += 1
                    if e_err <= 5:
                        errors.append(f"{o}→{d}: {err}")
                elif byd:
                    new_edges[key] = byd
                    upd[key] = now.isoformat()
                else:
                    new_edges.pop(key, None)
                    upd[key] = now.isoformat()
        print(f"[bölge] {len(pairs)} rota, {e_err} hata, {skipped} atlandı (bütçe), "
              f"{time.time() - t1:.1f} sn", flush=True)
        if e_err < len(pairs) // 2:
            # atlanan varsa ts'yi guncelleme -> bir sonraki turda tamamlanir
            edges_cache = {"ts": now.isoformat() if skipped == 0 else ts, "data": new_edges, "upd": upd}
            save(EDGES_FILE, edges_cache)
    edges = {tuple(k.split("|")): v for k, v in edges_cache.get("data", {}).items()}

    # ---- 3) Zincirler
    chains = build_chains(start, start_day, edges, returns, ara.get("max_ara_durak", 2),
                          ara["date_from"], ara["date_to"])
    # ---- 3b) Senaryolar (ornegin "Guney plani": Kore/Cin -> SIN/KUL 30-31 Oca, oradan IST 3-6 Sub)
    scen_results = {}
    for sc in cfg.get("senaryolar", []):
        # duraklar: [{"sehirler": [...], "from": ..., "to": ...}, ...]; eski bicim (hub/ara_from/ara_to) da gecerli
        stages = sc.get("duraklar") or [{"sehirler": sc["hub"], "from": sc["ara_from"], "to": sc["ara_to"]}]
        ret_isos = {d.isoformat() for d in dates(sc["donus_from"], sc["donus_to"])}
        partial = [(0, [], o, "") for o in sc["kalkis"]]       # (fiyat, ayaklar, bulunulan_sehir, son_tarih)
        for st in stages:
            st_isos = {d.isoformat() for d in dates(st["from"], st["to"])}
            nxt = []
            for tot, legs, here, last in partial:
                for (o, d), byd in edges.items():
                    if d not in st["sehirler"] or not near(o, here) or (legs and o == d):
                        continue
                    for iso, t in byd.items():
                        if iso in st_isos and iso > last:
                            nxt.append((tot + t["price"], legs + [(o, d, iso, t)], d, iso))
            nxt.sort(key=lambda x: x[0])
            per_slot = {}                                      # (sehir, tarih) basina en ucuz 5 yol
            partial = []
            for item in nxt:
                k = (item[2], item[3])
                if per_slot.get(k, 0) < 5:
                    per_slot[k] = per_slot.get(k, 0) + 1
                    partial.append(item)
        cand = []
        for tot, legs, here, last in partial:
            for c, byd in returns.items():
                if not near(c, here):
                    continue
                for iso2, t2 in byd.items():
                    if iso2 in ret_isos and iso2 > last:
                        cand.append((tot + t2["price"], legs + [(c, "IST", iso2, t2)]))
        cand.sort(key=lambda x: x[0])
        uniq, seen_s = [], set()
        for tot, legs in cand:
            k = tuple((l[0], l[1]) for l in legs)
            if k in seen_s:
                continue
            seen_s.add(k)
            uniq.append((tot, legs))
        scen_results[sc["ad"]] = (sc, uniq)

    direct = [c for c in chains if len(c[1]) == 1 and c[1][0][0] == start]
    best_direct = direct[0] if direct else None
    best_chain = chains[0] if chains else None

    # ---- gecmis (repo sismesin diye saatte bir yazilir)
    os.makedirs(DATA, exist_ok=True)
    new_file = not os.path.exists(HISTORY_FILE)
    hist_hour = now.strftime("%Y-%m-%dT%H")
    write_hist = state.get("last_hist") != hist_hour
    if write_hist:
        state["last_hist"] = hist_hour
    with open(HISTORY_FILE, "a", encoding="utf-8") if write_hist else open(os.devnull, "w") as f:
        if new_file:
            f.write("zaman,tur,kalkis,varis,tarih,fiyat_kisi,havayolu,aktarma\n")
        stamp = now.isoformat(timespec="minutes")
        for c, byd in sorted(returns.items()):
            for iso, t in sorted(byd.items()):
                f.write(f"{stamp},donus,{c},IST,{iso},{t['price']},{t.get('airline', '')},{t.get('transfers', '')}\n")
        # baslangictan tek ara ucuslar: rota basina en ucuz gun (dip/rekor takibi icin)
        for (o, d), byd in sorted(edges.items()):
            if o == start and byd:
                iso, t = min(byd.items(), key=lambda kv: kv[1]["price"])
                f.write(f"{stamp},ara,{o},{d},{iso},{t['price']},{t.get('airline', '')},{t.get('transfers', '')}\n")
        if best_chain:
            f.write(f"{stamp},zincir,{best_chain[1][0][0]},IST,{best_chain[1][-1][2]},{best_chain[0]},"
                    f"\"{' > '.join(l[0] + '-' + l[1] for l in best_chain[1])}\",\n")

    # ---- 4) Bildirimler
    drop = cfg["bildirim"]["drop_percent"] / 100.0
    notified = state["notified"]
    out_blocks = []

    def fresh(key, price):
        old = notified.get(key)
        if old is None or price <= old * (1 - drop):
            return True
        if price > old:
            notified[key] = price      # yukselirse esigi guncelle; sonraki dususu yakalar
        return False

    # Istanbul donusu sinyal kademeleri (3 kisi toplam): guclu / orta / zayif
    kad = al.get("donus_kademe", {})
    K_G = kad.get("guclu", al["super_toplam"])
    K_O = kad.get("orta", al["donus_toplam"])
    K_Z = kad.get("zayif", al["donus_toplam"])

    def kademe(total_pp):
        t3 = total_pp * mult
        if t3 <= al["super_toplam"]:
            return "super"
        if t3 <= K_G:
            return "guclu"
        if t3 <= K_O:
            return "orta"
        if t3 <= K_Z:
            return "zayif"
        return "yok"

    KAD_TXT = {"super": "🔥 SÜPER", "guclu": "🟢 GÜÇLÜ sinyal", "orta": "🟡 Orta sinyal", "zayif": "⚪ Zayıf sinyal",
               "yok": "sınır üstü"}

    # P1: hedef altindaki zincirler (direkt dahil) -- en iyi 5 farkli rota, hicbiri kesilmez
    p1_cities = set()
    for total, legs in chains[:15]:
        if total * mult > al["donus_toplam"]:
            break
        key = "zincir|" + "|".join(f"{l[0]}-{l[1]}" for l in legs)
        p1_cities.add(legs[-1][0])    # hedef altindaki her rotanin donus sehri (bildirilmis olsa da)
        if not fresh(key, total):
            continue
        hops = len(legs) - 1
        title = "🏠 <b>DİREKT DÖNÜŞ</b>" if hops == 0 else f"🧩 <b>{hops} ara duraklı rota</b>"
        block = (f"{title}: {path_str(legs)}\n"
                 f"{n_pax} kişi <b>{tl(total * n_pax)}</b> (kişi başı {tl(total)}) · {KAD_TXT[kademe(total)]}\n"
                 + "\n".join(leg_line(i + 1, l, pax) for i, l in enumerate(legs)))
        lvl = kademe(total)
        out_blocks.append((key, total, block, lvl))
        if len(out_blocks) >= 5:
            break

    # P2: tek basina ucuz donus ayagi (ulasim verisi eksik olsa bile kacmasin) -- sehir basina 1, en fazla 3
    p2 = 0
    for c in sorted(returns, key=lambda c: min(t["price"] for t in returns[c].values())):
        iso, t = min(returns[c].items(), key=lambda kv: kv[1]["price"])
        if t["price"] * mult > al["donus_toplam"] or p2 >= 3:
            continue
        key = f"donus|{c}|{iso}"
        if c in p1_cities:
            continue    # bu sehirden donus zaten bir rota uyarisinda var
        if fresh(key, t["price"]):
            out_blocks.append((key, t["price"],
                f"🛫 <b>Dönüş ayağı</b>: {nm(c)} → İstanbul {ddmm(iso)}\n"
                f"{n_pax} kişi <b>{tl(t['price'] * n_pax)}</b> (kişi başı {tl(t['price'])}) · {KAD_TXT[kademe(t['price'])]}\n"
                f"{describe(t)}\n"
                f"<a href=\"{sky_link(c, 'IST', iso, pax)}\">{nm(c)}→İst Skyscanner</a>"
                f" · {nm(c)} için ulaşım ayrıca", kademe(t["price"])))
            p2 += 1

    # P3: baslangictan cok ucuz tek bolge ici ucus (firsat) -- en fazla 3
    p3 = 0
    cheap = sorted(((t["price"], o, d, iso, t) for (o, d), byd in edges.items() if o == start
                    for iso, t in byd.items()), key=lambda x: x[0])
    seen_r = set()
    hedef = al.get("ara_tek_hedef", {})     # varis sehrine gore esik (yoksa ara_tek)
    for price, o, d, iso, t in cheap:
        if p3 >= 5:
            break
        limit = hedef.get(d, al["ara_tek"])
        if (o, d) in seen_r or price * mult > limit:
            continue
        seen_r.add((o, d))
        key = f"ara|{o}|{d}|{iso}"
        if fresh(key, price):
            out_blocks.append((key, price,
                f"🔀 <b>Ucuz ara uçuş</b>: {nm(o)} → {nm(d)} {ddmm(iso)}\n"
                f"{n_pax} kişi <b>{tl(price * n_pax)}</b> (kişi başı {tl(price)}) · sınır {tl(limit)}\n"
                f"{describe(t)}\n"
                f"<a href=\"{sky_link(o, d, iso, pax)}\">{nm(o)}→{nm(d)} Skyscanner</a>", "ara"))
            p3 += 1

    # P4: senaryo esigi (kisi basi) altindaki planlar -- en iyi 3
    for name, (sc, res) in scen_results.items():
        for tot, legs in res[:3]:
            if tot > sc["max_kisi"]:
                break
            key = f"sen|{name}|" + "|".join(f"{l[0]}-{l[1]}-{l[2]}" for l in legs)
            if not fresh(key, tot):
                continue
            ml = sky_multi([(l[0], l[1], l[2]) for l in legs], pax)
            block = (f"🌴 <b>{name}</b>: {path_str(legs)}\n"
                     f"Kişi başı <b>{tl(tot)}</b> ({n_pax} kişi ≈ {tl(tot * n_pax)}) · sınır {tl(sc['max_kisi'])}\n"
                     + "\n".join(leg_line(i + 1, l, pax) for i, l in enumerate(legs))
                     + f"\n<a href=\"{ml}\">Tek bilet (multi-city) fiyatına bak</a>")
            # multi-city linki dokununca acilsin diye en basa da koy
            block = f"<a href=\"{ml}\">Tek bilet (multi-city)</a>\n" + block
            lvl = "super" if tot * mult <= al["super_toplam"] else "senaryo"
            out_blocks.append((key, tot, block, lvl))

    # P5: her rota icin DIP (son 3 gun medyaninin X% alti) ve YENI EN DUSUK (takip boyunca rekor)
    dip_cfg = cfg.get("dip", {})
    if dip_cfg.get("aktif", True):
        dip_pct = dip_cfg.get("yuzde", 15) / 100.0
        low_pct = dip_cfg.get("rekor_esik_yuzde", 1) / 100.0
        win_h = dip_cfg.get("pencere_saat", 72)
        min_pts = dip_cfg.get("min_nokta", 12)
        hs = hist_series()
        lows = state.setdefault("lows", {})
        cur_items = []        # (anahtar, gorunen_ad, kisi_basi_fiyat, link)
        for c, byd in returns.items():
            iso, t = min(byd.items(), key=lambda kv: kv[1]["price"])
            cur_items.append((f"donus:{c}", f"{nm(c)} → İstanbul ({ddmm(iso)})", t["price"],
                              sky_link(c, "IST", iso, pax)))
        if best_chain:
            legs = best_chain[1]
            cur_items.append(("zincir", f"Seul'den en iyi rota: {path_str(legs)}", best_chain[0],
                              sky_link(legs[0][0], legs[0][1], legs[0][2], pax)))
        for (o, d), byd in edges.items():
            if o == start and byd:
                iso, t = min(byd.items(), key=lambda kv: kv[1]["price"])
                cur_items.append((f"ara:{o}-{d}", f"Ara uçuş {nm(o)} → {nm(d)} ({ddmm(iso)})", t["price"],
                                  sky_link(o, d, iso, pax)))
        for name, (sc, res) in scen_results.items():
            if res:
                tot, legs = res[0]
                cur_items.append((f"sen:{name}", f"{name}: {path_str(legs)}", tot,
                                  sky_multi([(l[0], l[1], l[2]) for l in legs], pax)))
        cutoff_new = now - timedelta(minutes=30)
        cutoff_old = now - timedelta(hours=win_h)
        for key, label, price, link in cur_items:
            past = [p for t_, p in hs.get(key, []) if cutoff_old <= t_ < cutoff_new]
            prev_low = lows.get(key)
            if prev_low is None:          # ilk gorus: tarihceden rekoru kur, uyari yok
                hist_all = [p for t_, p in hs.get(key, []) if t_ < cutoff_new]
                lows[key] = min(hist_all + [price]) if hist_all else price
                continue
            msgs = []
            if price < prev_low * (1 - low_pct):
                msgs.append(f"📉 Takip başından beri <b>en düşük</b> (önceki rekor {tl(prev_low * n_pax)})")
            if len(past) >= min_pts:
                med = sorted(past)[len(past) // 2]
                if price <= med * (1 - dip_pct):
                    msgs.append(f"🔻 Son {win_h // 24} günün medyanının <b>%{round((1 - price / med) * 100)} altında</b> "
                                f"(medyan {tl(med * n_pax)})")
            if price < prev_low:
                lows[key] = price
            if not msgs:
                continue
            k2 = f"dip|{key}"
            if not fresh(k2, price):
                continue
            # ayni turda bu rota icin zaten bir sinyal varsa, dip/rekor bilgisini ona ekle (cift bildirim olmasin)
            if key.startswith("donus:"):
                prefix = f"donus|{key[6:]}|"
            elif key.startswith("ara:"):
                prefix = "ara|" + key[4:].replace("-", "|") + "|"
            elif key == "zincir":
                prefix = "zincir|"
            else:
                prefix = f"sen|{key[4:]}|"
            idx = next((i for i, b in enumerate(out_blocks) if b[0].startswith(prefix)), None)
            if idx is not None:
                bk, bp, btxt, blvl = out_blocks[idx]
                out_blocks[idx] = (bk, bp, btxt + "\n" + "\n".join(msgs), blvl)
                notified[k2] = price
                continue
            tier = kademe(price) if key.startswith(("donus", "zincir")) else None
            block = (f"<a href=\"{link}\">Skyscanner'da aç</a>\n"
                     f"<b>{label}</b>\n"
                     f"{n_pax} kişi <b>{tl(price * n_pax)}</b> (kişi başı {tl(price)})"
                     + (f" · {KAD_TXT[tier]}" if tier else "") + "\n"
                     + "\n".join(msgs))
            lvl = tier if tier in ("super", "guclu") else ("aradip" if key.startswith("ara:") else "dip")
            out_blocks.append((k2, price, block, lvl))

    if out_blocks:
        LV = {"super": (5, ["rotating_light", "fire"], "🔥🔥 SÜPER FİYAT — HEMEN BAK 🔥🔥"),
              "dip":   (4, ["chart_with_downwards_trend"], "🔻 Fiyat dibi / rekor düşük"),
              "guclu": (5, ["rotating_light", "green_circle"], "🟢 GÜÇLÜ SİNYAL — İstanbul dönüşü"),
              "orta":  (4, ["yellow_circle", "airplane"], "🟡 Orta sinyal — İstanbul dönüşü"),
              "zayif": (3, ["white_circle", "airplane"], "⚪ Zayıf sinyal — İstanbul dönüşü"),
              "hedef": (4, ["airplane"], "🚨 Hedefin altında dönüş rotası"),
              "ayak":  (4, ["airplane"], "🛫 Ucuz dönüş ayağı (ulaşımı ayrıca)"),
              "ara":   (3, ["airplane"], "🔀 Ucuz ara uçuş"),
              "aradip": (3, ["chart_with_downwards_trend"], "🔻 Ara uçuşta dip / rekor düşük"),
              "senaryo": (4, ["palm_tree", "airplane"], "🌴 Plan sınırının altında")}
        for key, price, block, lvl in out_blocks:
            prio, tags, head = LV[lvl]
            push(head, block, prio, tags)
        for key, price, _, _ in out_blocks:
            notified[key] = price

    # ---- ilk basarili tur: bir kerelik "calisiyor" bildirimi (sessiz basari ile arizayi ayirt etmek icin)
    if returns and not state.get("first_ok"):
        lines = [f"{len(returns)}/{len(R)} şehirden dönüş fiyatı, {len(edges)} bölge içi rota, {len(chains)} olası zincir."]
        if best_chain:
            lines.append(f"En ucuz rota şu an: {tl(best_chain[0] * n_pax)} — {path_str(best_chain[1])}")
        if best_direct:
            lines.append(f"Seul'den direkt: {tl(best_direct[0] * n_pax)}")
        lines.append(f"Hedef ≤ {tl(al['donus_toplam'])}. Bundan sonra sadece fırsat, sorun ve sabah raporu gelecek.")
        tg("✅ Uçuş Tarayıcı çalışıyor\n" + "\n".join(lines), 3, ["white_check_mark"])
        state["first_ok"] = now.isoformat()

    # ---- 5) Hata uyarisi (6 saatte en fazla 1)
    ret_calls = max(1, len(R))
    ret_errs = sum(1 for e in errors if "→İST" in e)
    if token_bad or ret_errs / ret_calls > 0.3:
        last = state.get("last_error_alert")
        if not last or now - datetime.fromisoformat(last) > timedelta(hours=6):
            tg(f"⚠️ Uçuş Tarayıcı sorunu: {len(errors)} sorgu başarısız\n" + "\n".join(errors[:5]), 4, ["warning"])
            state["last_error_alert"] = now.isoformat()

    # ---- 6) Gunluk en dusukler + rapor
    daily = state.setdefault("daily", {})
    rec = daily.setdefault(today.isoformat(), {"pax": n_pax})

    def upd(k, v):
        if v is not None and (k not in rec or v < rec[k]):
            rec[k] = v
    upd("direkt", best_direct[0] if best_direct else None)
    upd("zincir", best_chain[0] if best_chain else None)
    for c, byd in returns.items():
        upd("o_" + c, min(t["price"] for t in byd.values()))
    for name, (sc, res) in scen_results.items():
        upd("sen_" + name, res[0][0] if res else None)

    hour = cfg["bildirim"]["daily_summary_hour_tr"]
    if now.hour >= hour and state.get("last_summary") != today.isoformat():
        L = [f"📊 <b>Günlük rapor</b> · {today.strftime('%d.%m.%Y')}",
             f"Fiyatlar {n_pax} kişi toplamı (parantez: kişi başı). Hedef ≤ {tl(al['donus_toplam'])}."]
        for key, title, ch in (("direkt", f"🏠 {nm(start)}'den direkt dönüş", best_direct),
                               ("zincir", "🧩 En ucuz rota (her şey dahil)", best_chain)):
            v, tr_s = trend(daily, today, key)
            if v is None:
                L.append(f"\n{title}: veri yok")
                continue
            L.append(f"\n{title}: <b>{tl(v * n_pax)}</b> ({tl(v)})")
            if ch:
                L.append(f"   {path_str(ch[1])} · " + ", ".join(ddmm(l[2]) for l in ch[1]))
            if tr_s:
                L.append(f"   {tr_s}")
        for name, (sc, res) in scen_results.items():
            v, tr_s = trend(daily, today, "sen_" + name)
            if not res:
                L.append(f"\n🌴 {name}: veri yok (ara uçuş ya da dönüş fiyatı gelmedi)")
                continue
            tot, legs = res[0]
            ml = sky_multi([(l[0], l[1], l[2]) for l in legs], pax)
            L.append(f"\n🌴 {name}: kişi başı <b>{tl(tot)}</b> ({n_pax} kişi {tl(tot * n_pax)}) · sınır {tl(sc['max_kisi'])}")
            L.append(f"   {path_str(legs)} · " + ", ".join(ddmm(l[2]) for l in legs))
            if tr_s:
                L.append(f"   {tr_s}")
            L.append(f"   <a href=\"{ml}\">Tek bilet (multi-city) karşılaştır</a>")
        alts = [c for c in chains[1:6] if c is not best_direct]
        if alts:
            L.append(f"\n<b>Diğer ucuz rotalar</b> ({n_pax} kişi toplam)")
            for total, legs in alts[:4]:
                L.append(f"• {tl(total * n_pax)}: {path_str(legs)} (" + ", ".join(ddmm(l[2]) for l in legs) + ")")
        rows = sorted((min(t["price"] for t in byd.values()), c) for c, byd in returns.items())
        if rows:
            L.append("\n<b>Şehir şehir İstanbul dönüşü</b> (3 kişi, en ucuz gün)")
            for v, c in rows:
                _, tr_s = trend(daily, today, "o_" + c)
                L.append(f"• {nm(c)}: {tl(v * n_pax)}" + (f"  ({tr_s})" if tr_s else ""))
        missing = [c for c in R if c not in returns]
        if missing:
            d0 = ret_days[0].isoformat() if ret_days else don["date_from"]
            L.append("\n⚠️ <b>Veri gelmeyen dönüş şehirleri</b> ('ucuz yok' demek değil, elle bak):")
            L += [f"• <a href=\"{sky_link(c, 'IST', d0, pax)}\">{nm(c)} → İstanbul</a>" for c in missing]
        L.append(f"\n<i>{calls} sorgu · {len(edges)} bölge içi rota · {len(chains)} olası zincir</i>")
        tg("\n".join(L), 2, ["bar_chart"])
        send_chart(daily)
        state["last_summary"] = today.isoformat()

    # ---- 6b) Tum guzergahlar grafigi (README'nin en altinda), 4 saatte bir
    every_h = cfg["bildirim"].get("grafik_saat", 4)
    lc = state.get("last_route_chart")
    if not lc or now - datetime.fromisoformat(lc) >= timedelta(hours=every_h) - timedelta(minutes=5):
        rpath = os.path.join(DATA, "rotalar.png")
        if route_chart(cfg, daily, rpath, n_pax, now):
            state["last_route_chart"] = now.isoformat()
            if cfg["bildirim"].get("grafik_gonder", True):
                # basliklar HTTP basligi oldugu icin ASCII
                tg_photo(rpath, "", title=f"Tum guzergahlar {now.strftime('%d.%m %H:%M')}",
                         filename=f"guzergahlar_{now.strftime('%m%d_%H%M')}.png", priority=2)

    # ---- 7) Iptal karari
    karar = cfg.get("karar") or {}
    son = karar.get("iptal_son_gun")
    if son:
        left = (date.fromisoformat(son) - today).days
        if 0 <= left <= 3 and state.get("last_karar") != today.isoformat():
            if not best_chain:
                verdict = "Hiç dönüş fiyatı bulunamadı."
            elif best_chain[0] * mult <= al["donus_toplam"]:
                verdict = (f"✅ Hedefin altında rota var: {tl(best_chain[0] * n_pax)} — "
                           f"{path_str(best_chain[1])}. Gidişi tut, dönüşü al.")
            else:
                verdict = (f"❌ En iyi rota {tl(best_chain[0] * n_pax)}, hedef {tl(al['donus_toplam'])}. "
                           f"Gidiş ({tl(karar.get('gidis_toplam', 0))}) için iptal kararını değerlendir.")
            tg(f"⏰ İptal için son {left} gün (son gün {ddmm(son)})\n{verdict}", 4, ["alarm_clock"])
            state["last_karar"] = today.isoformat()

    save(STATE_FILE, state)
    tok_len = len(token or "")
    print(f"token uzunluğu: {tok_len} karakter | API: {STATS['ok']} başarılı, {STATS['err']} hata, "
          f"{STATS['429']}x429, ort. {STATS['sec'] / max(1, STATS['ok'] + STATS['err']):.2f} sn/sorgu, "
          f"toplam {time.time() - T0:.1f} sn", flush=True)
    for e in errors[:10]:
        print("HATA:", e.replace(token or "\x00", "***"))
    print(f"{calls} sorgu, {sum(len(v) for v in returns.values())} dönüş fiyatı, {len(edges)} bölge rotası, "
          f"{len(chains)} zincir, {len(errors)} hata, {len(out_blocks)} bildirim")
    return 0


if __name__ == "__main__":
    sys.exit(main())
