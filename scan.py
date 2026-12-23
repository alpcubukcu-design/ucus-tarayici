"""Çin, Japonya ve Kore ara uçuşları. TP_TOKEN ve NTFY_TOPIC Actions sırlarından alınır."""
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
HISTORY_FILE = os.path.join(DATA, "history.csv")
TR = timezone(timedelta(hours=3))

API_DATES = "https://api.travelpayouts.com/aviasales/v3/prices_for_dates"
SKY = {"SEL": "sela", "SHA": "csha", "BJS": "bjsa", "TYO": "tyoa", "OSA": "osaa"}
NAMES = {"SEL": "Seul", "SHA": "Şanghay", "BJS": "Pekin", "HGH": "Hangzhou",
         "TYO": "Tokyo", "OSA": "Osaka", "PUS": "Busan"}

def nm(code):
    return NAMES.get(code, code)


def departure_name(o, d):
    return "Hongqiao" if o == "SHA" and d in ("ICN", "GMP") else nm(o)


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


def api_call(token, origin, dest, departure_at, currency, limit=30, market=None, direct=False):
    """prices_for_dates: tek yon, departure_at 'YYYY-MM' veya 'YYYY-MM-DD'. Liste dondurur."""
    q = {"origin": origin, "destination": dest, "departure_at": departure_at,
         "one_way": "true", "direct": "true" if direct else "false", "sorting": "price", "unique": "false",
         "limit": limit, "page": 1, "currency": currency, "token": token}
    if market:
        q["market"] = market
    return _get(API_DATES + "?" + urllib.parse.urlencode(q), token=token)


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
    src = "sha" if o == "SHA" and d in ("ICN", "GMP") else SKY.get(o, o.lower())
    url = (f"https://www.skyscanner.com.tr/transport/flights/{src}/"
           f"{SKY.get(d, d.lower())}/{day.strftime('%y%m%d')}/"
           f"?adultsv2={pax['adults']}&cabinclass=economy&rtn=0")
    if pax.get("children") and pax.get("child_age") is not None:
        url += "&childrenv2=" + "|".join([str(pax["child_age"])] * pax["children"])
    return url


def describe(t):
    tr = t.get("transfers")
    stops = "direkt" if str(tr) == "0" else (f"{tr} aktarma" if tr else "aktarma bilgisi yok")
    dur = dur_min(t)
    dur_s = f", {dur // 60}s{dur % 60:02d}dk" if dur else ", süre bilinmiyor"
    return f"{t.get('airline', '?')} {t.get('flight_number', '')}".strip() + f" · {stops}{dur_s}"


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
        return False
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
            return False


def tg(text, priority=3, tags=None):
    """Ilk satir baslik, gerisi govde."""
    first, _, rest = text.partition("\n")
    push(first, rest or first, priority, tags)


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


NAMES.update({"PVG": "Şanghay Pudong", "NGB": "Ningbo", "NKG": "Nanjing", "ICN": "Incheon", "GMP": "Gimpo"})


def route_chart(pairs, days, prices, count, limit, now, path, plan):
    """İki sütunlu fiyat geçmişi. Her noktada o taramanın en ucuz aile fiyatı."""
    import csv
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import matplotlib.dates as mdates
    from matplotlib.ticker import FuncFormatter, MaxNLocator

    history = {pair: {} for pair in pairs}
    if os.path.isfile(HISTORY_FILE):
        with open(HISTORY_FILE, encoding="utf-8") as f:
            for row in csv.DictReader(f):
                pair = row["kalkis"], row["varis"]
                if row["tur"] != "ara" or pair not in history:
                    continue
                if row["tarih"] not in days or row["tarih"] not in plan["rotalar"]["-".join(pair)]:
                    continue
                try:
                    stamp = datetime.fromisoformat(row["zaman"])
                    total = float(row["fiyat_kisi"]) * count
                except (ValueError, TypeError):
                    continue
                series = history[pair]
                series[stamp] = min(total, series.get(stamp, total))

    current = {}
    stamp = now.replace(second=0, microsecond=0)
    for (o, d, day), ticket in prices.items():
        pair = o, d
        offer = ticket["price"] * count, day
        current[pair] = min(current.get(pair, offer), offer)
    for pair, (amount, _) in current.items():
        history[pair][stamp] = amount

    order = sorted(pairs, key=lambda p: current.get(p, (float("inf"), "")))
    rows = (len(order) + 1) // 2
    fig, axes = plt.subplots(rows, 2, figsize=(9, 1.85 * rows + 1), dpi=125, squeeze=False)
    palette = "#191919", "#666666", "#257de0"
    ink, muted, blue = palette
    fig.text(.02, .987, f"Ara uçuşlar · {count} kişi tahmini toplam · {now:%d.%m %H:%M} TSİ",
             fontsize=13, weight="bold", va="top")
    fig.text(.02, 1 - .60 / fig.get_figheight(),
             f"Yeşil ≤ {tl(limit)}   ·   Sarı ≤ {tl(limit * 1.25)}   ·   Gri daha yüksek   ·   Yatay eksen tarama zamanı",
             fontsize=9, color=muted, va="top")
    for ax, pair in zip(axes.flat, order):
        series = history[pair]
        name = f"{departure_name(*pair)} → {nm(pair[1])}"
        info = "Veri yok"
        if pair in current:
            amount, day = current[pair]
            info = f"{tl(amount)}  ·  {ddmm(day)}"
        ax.set_title(name, loc="left", fontsize=9.5, color=ink, weight="bold", pad=6)
        ax.set_title(info, loc="right", fontsize=9, color=ink if pair in current else muted, pad=6)
        if not series:
            ax.set_axis_off()
            continue
        xs = sorted(series)
        ys = [series[x] for x in xs]
        low = min(min(ys) * .92, limit * .85)
        high = max(max(ys) * 1.08, limit * 1.4)
        for start, end, color in [(low, limit, "#0aac23"), (limit, limit * 1.25, "#fbb315"),
                                  (limit * 1.25, high, "#9c9c9c")]:
            ax.axhspan(start, end, color=color, alpha=.13, lw=0)
        ax.plot(xs, ys, color=blue if pair in current else muted, lw=2)
        ax.plot(xs[-1], ys[-1], "o", ms=6, color=blue if pair in current else muted, mec="white")
        ax.set_ylim(low, high)
        ax.set_xlim(min(xs[0], stamp - timedelta(hours=4)), stamp + timedelta(minutes=5))
        ax.grid(axis="y", color="#dddddd", lw=.6)
        ax.tick_params(colors=muted, labelsize=7.5, length=0)
        for side in ("top", "right", "left"):
            ax.spines[side].set_visible(False)
        ax.spines["bottom"].set_color("#c2c2c2")
        ax.yaxis.set_major_locator(MaxNLocator(nbins=4))
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v / 1000:g} bin"))
        ax.xaxis.set_major_locator(mdates.AutoDateLocator(tz=TR, minticks=3, maxticks=5))
        fmt = "%H:%M" if stamp - xs[0] < timedelta(days=1) else "%d.%m %Hh" if stamp - xs[0] < timedelta(days=4) else "%d.%m"
        ax.xaxis.set_major_formatter(mdates.DateFormatter(fmt, tz=TR))
    for ax in list(axes.flat)[len(order):]:
        ax.axis("off")
    fig.tight_layout(rect=(0, 0, 1, 1 - .83 / fig.get_figheight()), h_pad=1.45)
    fig.savefig(path)
    plt.close(fig)


NAMES.update({"YNT":"Yantai", "TAO":"Qingdao", "WEH":"Weihai", "TSN":"Tianjin",
              "DLC":"Dalian", "CGO":"Zhengzhou", "TNA":"Jinan", "YNJ":"Yanji",
              "CJU":"Jeju", "CJJ":"Cheongju", "TAE":"Daegu", "MWX":"Muan"})


def country_candidates(cfg, token, dates):
    """Discover city pairs; never alert on unverified calendar estimates."""
    spec = cfg["ara_takip"]["genel"]
    candidates = set()
    errors = 0
    # The calendar rejects two country codes together. Expand only the destination.
    scopes = dict.fromkeys(s for scope in spec["aramalar"] for s in
                           (["CN-" + b for b in spec["kore_sehirleri"]]
                            if scope == "CN-KR" else [scope]))
    for scope in scopes:
        o, d = scope.split("-")
        for month in sorted({day[:7] for day in dates}):
            params = dict(token=token, origin=o, destination=d, month=month+"-01", limit=31,
                          currency=cfg["currency"], one_way="true", show_to_affiliates="false")
            if cfg.get("market"):
                params["market"] = cfg["market"]
            try:
                url = "https://api.travelpayouts.com/v2/prices/month-matrix?"
                rows = _get(url + urllib.parse.urlencode(params), token=token)
                for row in rows:
                    day = row.get("depart_date")
                    a, b = row.get("origin"), row.get("destination")
                    if (day not in dates or row.get("return_date") or row.get("actual") is False
                            or row.get("trip_class", 0) != 0
                            or not all(re.fullmatch("[A-Z]{3}", x or "") for x in (a,b))):
                        continue
                    if o == "SHA" and a not in ("SHA","PVG"):
                        continue
                    if d not in ("KR", "SEL") and b != d:
                        continue
                    if d == "SEL" and b not in ("SEL","ICN","GMP"):
                        continue
                    candidates.add((a, b, day))
            except Exception as exc:
                errors += 1
                print("Takvim hatası", scope, month, type(exc).__name__)
            time.sleep(1.05)
    print("Ülke takvimi:", len(candidates), "aday,", errors, "hata")
    for pair in spec["ek_kontrol"]:
        for day in dates:
            candidates.add((*pair.split("-"), day))
    return candidates, errors


def country_table(prices, dates, candidates, count, errors):
    rows = []
    for (o,d,day), t in prices.items():
        if day not in dates:
            continue
        if ((o,d,day) not in candidates and
                not (o in ("SHA","PVG","HGH","NGB","NKG","BJS")
                     and d in ("ICN","GMP","PUS"))):
            continue
        rows.append((t["price"]*count, day, t.get("origin_airport") or o,
                     t.get("destination_airport") or d, t.get("transfers")))
    lines = [f"{count} kişi · Tarih | Kalkış → Varış | Tahmini toplam"]
    for amount, day, a, b, stops in sorted(rows, key=lambda x:x[:4])[:10]:
        kind = "" if stops is None else ("direkt" if not stops else f"{stops} akt.")
        lines.append(f"{ddmm(day)} | {a} → {b} | {tl(amount)} {kind}")
    if not rows:
        lines.append("Bu taramada doğrulanabilen fiyat yok.")
    if errors:
        lines.append(f"{errors} takvim sorgusu başarısız. Liste kısmi.")
    lines.append("Uzak şehirler dahil. Kara ulaşımı hariç, bagajı kontrol et.")
    return "\n".join(lines)


SEOUL_DAYS = ("2027-01-31", "2027-02-01", "2027-02-02")
SEOUL_CITIES = {"SHA": "Şanghay", "PVG": "Şanghay", "HGH": "Hangzhou",
                "NGB": "Ningbo", "NKG": "Nanjing", "WUX": "Wuxi"}


# Jeju aktarması: Şanghay → Jeju (aynı gün veya bir gün önce), Jeju → Seul.
JEJU_OUT = ("PVG", "SHA")
JEJU_OUT_DAYS = ("2027-01-30",) + SEOUL_DAYS
JEJU_LIMIT = 4500          # iki bacak toplamı, kişi başı
JEJU_BUY_TL = 3000         # Şanghay→Jeju tek bacak: bunun altı acil alarm
STALE_HOURS = 6            # bu kadar saat aynı kalan fiyat önbellek sayılır


def is_seoul_leg(key):
    return key[0] in SEOUL_CITIES and key[1] in ("ICN", "GMP")


def stale_note(key, seen, now):
    rec = seen.get("-".join(key))
    if not rec:
        return ""
    hours = (now - datetime.fromisoformat(rec["since"])).total_seconds() / 3600
    return f" · {int(hours)} saattir aynı (önbellek)" if hours >= STALE_HOURS else ""


def track_seen(directs, current, now):
    """Her aktarmasız fiyatın ne zamandan beri değişmediğini tut."""
    seen = current.setdefault("seoul_seen", {})
    for key, t in directs.items():
        k = "-".join(key)
        rec = seen.get(k)
        if not rec or rec["p"] != t["price"]:
            seen[k] = {"p": t["price"], "since": now.isoformat(timespec="minutes")}
    return seen


def jeju_combos(directs):
    """(toplam, çıkış anahtarı, varış anahtarı) listesi, ucuzdan pahalıya."""
    out = [(k, t) for k, t in directs.items() if k[0] in JEJU_OUT and k[1] == "CJU"]
    inn = [(k, t) for k, t in directs.items() if k[0] == "CJU" and k[1] in ("ICN", "GMP")]
    combos = []
    for ok_, ot in out:
        d1 = date.fromisoformat(ok_[2])
        for ik, it in inn:
            gap = (date.fromisoformat(ik[2]) - d1).days
            if ik[2] in SEOUL_DAYS and gap in (0, 1):
                combos.append((ot["price"] + it["price"], ok_, ik))
    return sorted(combos)


def seoul_summary(directs, current, pax, count, drop, failed, now=None):
    now = now or datetime.now(TR)
    sent = current.setdefault("seoul_direct", {})
    seen = current.get("seoul_seen", {})
    ranked = sorted((t["price"], key) for key, t in directs.items() if is_seoul_leg(key))
    offers, pending, cities = [], {}, {}
    for unit, (o, d, day) in ranked:
        city = SEOUL_CITIES[o]
        key = f"{o}-{d}-{day}"
        line = (f"{city} · {ddmm(day)} {o}–{d} · {tl(unit)}/kişi · ≈{tl(unit * count)}"
                + stale_note((o, d, day), seen, now))
        cities.setdefault(city, line)
        prev = sent.get(key)
        if unit > 7000:
            sent.pop(key, None)
        elif not prev or unit <= prev * (1 - drop / 100) or unit <= 6000 < prev:
            offers.append(f'{line}\n<a href="{sky_link(o, d, day, pax)}">Bilete bak</a>')
            pending[key] = unit
    if offers:
        title = f"✈ Seul aktarmasız · {tl(min(pending.values()))}/kişi"
        if push(title, "\n".join(offers + ["Tahmini fiyat. Bagajı ve fiyatı doğrula."]), 4, ["airplane"]) is not False:
            sent.update(pending)
    lines = ["Seul · Aktarmasız · 31 Ocak–2 Şubat", *cities.values()]
    for city in dict.fromkeys(SEOUL_CITIES.values()):
        if city not in cities:
            lines.append(city + (" · sorgu eksik" if city in failed else " · veri yok"))

    # Jeju üzerinden, iki ayrı bilet
    combos = jeju_combos(directs)
    jsent = current.setdefault("jeju_combo", {})
    joffers, jpending = [], {}
    lines.append("")
    lines.append("Jeju aktarmalı · iki ayrı bilet")
    if not combos:
        out_ok = any(k[1] == "CJU" for k in directs)
        in_ok = any(k[0] == "CJU" for k in directs)
        lines.append("Şanghay→Jeju " + ("var" if out_ok else "veri yok")
                     + " · Jeju→Seul " + ("var" if in_ok else "veri yok"))
    best_pairs = {}
    for unit, ok_, ik in combos:
        best_pairs.setdefault((ok_[2], ik[2]), (unit, ok_, ik))
    for unit, ok_, ik in sorted(best_pairs.values())[:3]:
        o, _, d1 = ok_
        _, b, d2 = ik
        line = (f"{ddmm(d1)} {o}–CJU {tl(directs[ok_]['price'])} + {ddmm(d2)} CJU–{b} "
                f"{tl(directs[ik]['price'])} = {tl(unit)}/kişi · ≈{tl(unit * count)}"
                + (" · gece Jeju'da" if d1 != d2 else "")
                + stale_note(ok_, seen, now))
        lines.append(line)
        key = f"{o}-{d1}-{b}-{d2}"
        prev = jsent.get(key)
        if unit > JEJU_LIMIT:
            jsent.pop(key, None)
        elif not prev or unit <= prev * (1 - drop / 100):
            joffers.append(f"{line}\n"
                           f'<a href="{sky_link(o, "CJU", d1, pax)}">{o}–CJU {ddmm(d1)}</a>\n'
                           f'<a href="{sky_link("CJU", b, d2, pax)}">CJU–{b} {ddmm(d2)}</a>')
            jpending[key] = unit
    # Şanghay→Jeju tek bacak acil alarm (Jeju→Seul ayrıca ~1.500 TL)
    legs = sorted((t["price"], k) for k, t in directs.items() if k[0] in JEJU_OUT and k[1] == "CJU")
    if legs:
        unit, (o, _, d1) = legs[0]
        lines.insert(lines.index("Jeju aktarmalı · iki ayrı bilet") + 1,
                     f"En ucuz Şanghay→Jeju: {ddmm(d1)} {o} {tl(unit)}/kişi · alarm ≤{tl(JEJU_BUY_TL)}"
                     + stale_note((o, "CJU", d1), seen, now))
    urgent, upend, days_done = [], {}, set()
    for unit, (o, _, d1) in legs:
        if d1 in days_done:      # SHA sorgusu Pudong'u da döndürür; günde bir satır yeter
            continue
        days_done.add(d1)
        key = f"leg-{o}-CJU-{d1}"
        prev = jsent.get(key)
        if unit > JEJU_BUY_TL:
            jsent.pop(key, None)
        elif not prev or unit <= prev * (1 - drop / 100):
            urgent.append(f"{ddmm(d1)} {o}→CJU · {tl(unit)}/kişi · ≈{tl(unit * count)}\n"
                          f'<a href="{sky_link(o, "CJU", d1, pax)}">Hemen bak</a>')
            upend[key] = unit
    if urgent:
        if push(f"🚨 AL! Şanghay→Jeju {tl(min(upend.values()))}/kişi",
                "\n".join(urgent + ["Eşik altı. Hemen al, fiyat çabuk kaçar.", "Jeju→Seul ayrı bilet."]),
                5, ["rotating_light", "airplane"]) is not False:
            jsent.update(upend)
    if joffers:
        title = f"✈ Jeju üzerinden Seul · {tl(min(jpending.values()))}/kişi"
        body = joffers + ["İki ayrı bilet: aktarma riski sende. Bagajı ve fiyatı doğrula."]
        if push(title, "\n".join(body), 4, ["airplane"]) is not False:
            jsent.update(jpending)
    return "\n".join(lines) + f"\nToplamlar {count} kişi için tahmini.\n\n"


def regional_scan(cfg, token, state, now):
    """Yalnızca yapılandırmadaki tek yön uçuşları tara."""
    plan = cfg["ara_takip"]
    local_day = now.astimezone(timezone(timedelta(hours=8))).date().isoformat()
    focus = [(o, d, day) for o in SEOUL_CITIES for d in ("ICN", "GMP")
             for day in SEOUL_DAYS if day >= local_day]
    focus += [(o, "CJU", day) for o in JEJU_OUT for day in JEJU_OUT_DAYS if day >= local_day]
    focus += [("CJU", d, day) for d in ("GMP", "ICN") for day in SEOUL_DAYS if day >= local_day]
    seoul_focus = [k for k in focus if is_seoul_leg(k)]
    for o, d, day in seoul_focus:
        dates = plan["rotalar"].setdefault(f"{o}-{d}", [])
        if day not in dates:
            dates.append(day)
    keys = [(o, d, day) for route, days in plan["rotalar"].items()
            for o, d in [route.split("-")] for day in sorted(set(days))
            if day >= local_day]
    # Jeju bacakları yalnızca aktarmasız sorguda; tek başına bildirim üretmesin.
    keys = list(dict.fromkeys(seoul_focus + keys))
    general_days = {d for d in plan.get("genel", {}).get("tarihler", []) if d >= local_day}
    extra, calendar_errors = country_candidates(cfg, token, general_days) if general_days else (set(), 0)
    fixed = set(keys)
    # Both Seoul airports are already checked separately for Shanghai.
    keys.extend(sorted(k for k in extra - fixed
                       if not (k[0] in ("SHA", "PVG") and k[1] == "SEL"
                               and all((k[0], b, k[2]) in fixed for b in ("ICN","GMP")))))
    if not keys:
        print("Ara uçuş tarihleri geçti.")
        return 0
    pairs = list(dict.fromkeys(k[:2] for k in keys))
    days = sorted({k[2] for k in keys})
    pax = cfg["passengers"]
    count = pax["adults"] + pax["children"]
    limit = plan["aile_esik_tl"]
    settings = cfg["bildirim"]
    current = state.setdefault("ara_takip", {})
    sent = current.setdefault("alerts", {})
    prices = {}
    failures = []
    # Travelpayouts sometimes uses city codes even with airport filters.
    city = {"PVG": "SHA", "ICN": "SEL", "GMP": "SEL"}

    def matches(t, o, d, day):
        # SHA is also the city code. Keep Seoul alerts separate from Pudong.
        if o == "SHA" and d in ("ICN", "GMP") and t.get("origin_airport") != "SHA":
            return False
        for code, side in [(o, "origin"), (d, "destination")]:
            airport = t.get(side + "_airport")
            airports = {"SHA": ("PVG", "SHA"), "TYO": ("NRT", "HND", "TYO"),
                        "BJS": ("PEK", "PKX", "BJS"), "OSA": ("KIX", "ITM", "UKB", "OSA"),
                        "SEL": ("ICN", "GMP", "SEL")}
            if code in airports and (airport or t.get(side)) in airports[code]:
                continue
            if (airport or t.get(side)) != code:
                return False
        return (str(t.get("departure_at", ""))[:10] == day
                and not t.get("return_at") and (t.get("price") or 0) > 0)

    # Sorguları zamana yay, ana hatlar ilk sırada kalsın.
    start = time.monotonic()
    gate = threading.Lock()
    next_call = [start]

    directs = {}
    def lookup(key, direct=False):
        o, d, day = key
        queries = [(o, d)]
        fallback = (city.get(o, o), city.get(d, d))
        if fallback not in queries:
            queries.append(fallback)
        for origin, dest in queries:
            with gate:
                tick = time.monotonic()
                if tick - start > 325:
                    raise TimeoutError("Tarama süresi doldu")
                time.sleep(max(0, next_call[0] - tick))
                next_call[0] = time.monotonic() + 0.78
            rows = api_call(token, origin, dest, day, cfg["currency"],
                            limit=100, market=cfg.get("market"), direct=direct)
            if direct:
                rows = [t for t in rows if str(t.get("transfers")) == "0"]
            result = best([t for t in rows if matches(t, o, d, day)],
                          cfg["max_sure_saat"] * 60)
            if result:
                return result
        return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        priority = {key: pool.submit(lookup, key, True) for key in focus}
        jobs = {key: pool.submit(lookup, key) for key in keys}
        missing = set()
        for key, job in priority.items():
            try:
                ticket = job.result()
                if ticket:
                    directs[key] = ticket
            except Exception as exc:
                missing.add(SEOUL_CITIES.get(key[0], "Jeju"))
                print("Aktarmasız sorgu hatası", key, type(exc).__name__)
        for key, job in jobs.items():
            try:
                result = job.result()
                if result:
                    if key in priority and str(result.get("transfers")) == "0" and (key not in directs or result["price"] < directs[key]["price"]):
                        directs[key] = result
                    target = key
                    if key not in fixed:
                        for candidate in ((o,d,key[2]) for o,d in pairs if (o,d,key[2]) in fixed):
                            if matches(result, *candidate):
                                target = candidate
                                break
                        else:
                            a = result.get("origin_airport") or key[0]
                            b = result.get("destination_airport") or key[1]
                            target = (a,b,key[2])
                            extra.add(target)
                    if target not in prices or result["price"] < prices[target]["price"]:
                        prices[target] = result
            except Exception as exc:
                failures.append(key)
                print("Sorgu hatası", key, type(exc).__name__)

    print(f"Ara uçuşlar: {len(pairs)} hat, {len(keys)} arama, "
          f"{len(prices)} fiyat, {len(failures)} hata", flush=True)
    stamp = now.isoformat(timespec="minutes")
    today = now.date().isoformat()
    hour = stamp[:13]
    if failures and current.get("error_day") != today:
        tg(f"Uçuş Tarayıcı · {len(failures)}/{len(keys)} sorgu başarısız\n"
           "GitHub Actions kaydını kontrol et.", 4, ["warning"])
        current["error_day"] = today
    # Seed once before appending this scan. Later scans persist even intrahour lows.
    if "route_lows" not in current:
        import csv
        lows = current["route_lows"] = {}
        if os.path.isfile(HISTORY_FILE):
            with open(HISTORY_FILE, encoding="utf-8", newline="") as history:
                for row in csv.DictReader(history):
                    route = f"{row['kalkis']}-{row['varis']}"
                    if row["tur"] != "ara" or row["tarih"] not in plan["rotalar"].get(route, general_days):
                        continue
                    try:
                        unit = float(row["fiyat_kisi"])
                    except (ValueError, TypeError):
                        continue
                    if 0 < unit < lows.get(route, float("inf")):
                        lows[route] = unit
        print("Geçmişten alınan rota dipleri:", len(lows))
    lows = current["route_lows"]
    if prices and current.get("hour") != hour:
        import csv
        os.makedirs(DATA, exist_ok=True)
        with open(HISTORY_FILE, "a", encoding="utf-8", newline="") as f:
            w = csv.writer(f, lineterminator="\n")
            if f.tell() == 0:
                w.writerow("zaman tur kalkis varis tarih fiyat_kisi havayolu aktarma".split())
            for (o, d, day), t in sorted(prices.items()):
                w.writerow([stamp, "ara", o, d, day, t["price"],
                            t.get("airline", ""), t.get("transfers", "")])
        current["hour"] = hour

    lines = []
    active_pairs = list(dict.fromkeys([k[:2] for k in keys if k in fixed] + [k[:2] for k in prices]))
    for o, d in active_pairs:
        label = f"{departure_name(o, d)} → {nm(d)}"
        found = sorted((t["price"] * count, day) for (a, b, day), t in prices.items()
                       if (o, d) == (a, b))
        if not found:
            status = "sorgu hatası" if any(k[:2] == (o,d) for k in failures) else "veri yok"
            lines.append(f"{label} · {status}")
            continue
        total, cheapest = found[0]
        route = f"{o}-{d}"
        ticket = prices[o, d, cheapest]
        unit = ticket["price"]
        previous = lows.setdefault(route, unit)
        is_low = unit < previous
        if is_low:
            pct = f"{100 * (previous - unit) / previous:.2f}".replace(".", ",")
            body = [f"{ddmm(cheapest)} · {route} · {count} kişi tahmini toplam",
                    f"Eski dip {tl(previous * count)} → Yeni dip {tl(total)}",
                    f"Düşüş %{pct} · {tl((previous - unit) * count)} tasarruf",
                    describe(ticket), "Bagajı ve canlı fiyatı kontrol et.",
                    f'<a href="{sky_link(o, d, cheapest, pax)}">Bilete bak</a>']
            if push(f"🔥 YENİ DİP FİYAT · {label} · {tl(total)}", "\n".join(body), 4, ["airplane"]) is not False:
                lows[route] = unit
                if total <= limit:
                    sent[f"{route}-{cheapest}"] = total
                print("Yeni dip bildirimi", route, cheapest, total)
        if f"{o}-{d}" in plan["rotalar"]:
            lines.append(f"{label} · {ddmm(cheapest)} · {tl(total)}")
        offers = []
        for amount, day in found:
            key = f"{o}-{d}-{day}"
            prev = sent.get(key)
            if amount > limit:
                sent.pop(key, None)
                continue
            if is_low and day == cheapest:
                continue
            if prev and amount > prev * (1 - settings["drop_percent"] / 100):
                continue
            t = prices[o, d, day]
            offers.append((amount, day, key, t))
        if offers:
            note = "Busan → Seul treni hariç." if d == "PUS" else "Kara ulaşımı hariç."
            body = [f"{o} → {d} · {count} kişi tahmini · {note}"]
            for amount, day, key, t in offers:
                body.append(f"{ddmm(day)} · {tl(amount)} · {describe(t)}")
            body.append("Bagajı ve canlı fiyatı kontrol et.")
            for _, day, _, _ in offers[:3]:
                body.append(f'<a href="{sky_link(o, d, day, pax)}">{ddmm(day)} uçuşları</a>')
            if push(f"✈ {label} · {tl(offers[0][0])}", "\n".join(body), 4, ["airplane"]) is not False:
                for amount, _, key, _ in offers:
                    sent[key] = amount

    track_seen(directs, current, now)
    lead = seoul_summary(directs, current, pax, count, settings["drop_percent"], missing, now) if focus else ""
    if "summary" not in current or (current["summary"] != today and now.hour >= settings["daily_summary_hour_tr"]):
        push("Ara uçuşlar · Günlük en düşük tahminler",
             lead + f"{count} kişi · {ddmm(days[0])}–{ddmm(days[-1])}\n"
             + "\n".join(lines) + "\nKara ulaşımı hariç. Veri yoksa uçuş yine de olabilir.", 3)
        current["summary"] = today
    every = settings.get("grafik_saat", 4)
    if settings.get("grafik_gonder") and every:
        anchor = current.setdefault("table_anchor", now.timestamp())
        slot = int((now.timestamp() - anchor) // (3600 * every))
        if current.get("table_slot") != slot:
            path = os.path.join(DATA, "rotalar.png")
            os.makedirs(DATA, exist_ok=True)
            chart_pairs = [p for p in pairs if "-".join(p) in plan["rotalar"]]
            route_chart(chart_pairs, days, {k:v for k,v in prices.items() if k in fixed},
                        count, limit, now, path, plan)
            tg_photo(path, "", title=f"Ara ucuslar - {now:%d.%m %H:%M}", filename="rotalar.png")
            current["table_slot"] = slot
            current["chart"] = stamp
        if general_days and current.get("general_slot") != slot:
            report = lead + country_table(prices, general_days, extra, count, calendar_errors)
            if push("Seul aktarmasız · Çin → Kore ilk 10" if lead else "Çin → Güney Kore · En ucuz 10", report, 3) is not False:
                current["general_slot"] = slot
    save(STATE_FILE, state)
    return 0


def main():
    cfg = load(os.path.join(ROOT, "config.json"), None)
    token = (os.environ.get("TP_TOKEN") or "").strip().strip('"').strip("'") or None
    state = load(STATE_FILE, {})
    now = datetime.now(TR)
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
    return regional_scan(cfg, token, state, now)


if __name__ == "__main__":
    sys.exit(main())
