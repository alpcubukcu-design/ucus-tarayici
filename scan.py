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


def api_call(token, origin, dest, departure_at, currency, limit=30, market=None):
    """prices_for_dates: tek yon, departure_at 'YYYY-MM' veya 'YYYY-MM-DD'. Liste dondurur."""
    q = {"origin": origin, "destination": dest, "departure_at": departure_at,
         "one_way": "true", "direct": "false", "sorting": "price", "unique": "false",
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
    url = (f"https://www.skyscanner.com.tr/transport/flights/{SKY.get(o, o.lower())}/"
           f"{SKY.get(d, d.lower())}/{day.strftime('%y%m%d')}/"
           f"?adultsv2={pax['adults']}&cabinclass=economy&rtn=0")
    if pax.get("children") and pax.get("child_age") is not None:
        url += "&childrenv2=" + "|".join([str(pax["child_age"])] * pax["children"])
    return url


def describe(t):
    tr = t.get("transfers", 0) or 0
    stops = "direkt" if tr == 0 else f"{tr} aktarma"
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


NAMES.update({"PVG": "Şanghay Pudong", "NGB": "Ningbo", "NKG": "Nanjing", "ICN": "Incheon"})


def regional_scan(cfg, token, state, now):
    """Yalnızca yapılandırmadaki tek yön uçuşları tara."""
    plan = cfg["ara_takip"]
    local_day = now.astimezone(timezone(timedelta(hours=8))).date().isoformat()
    keys = [(o, d, day) for route, days in plan["rotalar"].items()
            for o, d in [route.split("-")] for day in sorted(set(days))
            if day >= local_day]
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
    city = {"PVG": "SHA", "ICN": "SEL"}

    def matches(t, o, d, day):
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

    def lookup(key):
        o, d, day = key
        queries = [(o, d)]
        fallback = (city.get(o, o), city.get(d, d))
        if fallback != queries:
            queries.append(fallback)
        for origin, dest in queries:
            with gate:
                tick = time.monotonic()
                if tick - start > 325:
                    raise TimeoutError("Tarama süresi doldu")
                time.sleep(max(0, next_call[0] - tick))
                next_call[0] = time.monotonic() + 0.78
            rows = api_call(token, origin, dest, day, cfg["currency"],
                            limit=100, market=cfg.get("market"))
            result = best([t for t in rows if matches(t, o, d, day)],
                          cfg["max_sure_saat"] * 60)
            if result:
                return result
        return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = {key: pool.submit(lookup, key) for key in keys}
        for key, job in jobs.items():
            try:
                result = job.result()
                if result:
                    prices[key] = result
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
    for o, d in pairs:
        label = f"{nm(o)} → {nm(d)}"
        found = sorted((t["price"] * count, day) for (a, b, day), t in prices.items()
                       if (o, d) == (a, b))
        if not found:
            status = "sorgu hatası" if any(k[:2] == (o,d) for k in failures) else "veri yok"
            lines.append(f"{label} · {status}")
            continue
        total, cheapest = found[0]
        lines.append(f"{label} · {ddmm(cheapest)} · {tl(total)}")
        offers = []
        for amount, day in found:
            key = f"{o}-{d}-{day}"
            prev = sent.get(key)
            if amount > limit:
                sent.pop(key, None)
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

    if "summary" not in current or (current["summary"] != today and now.hour >= settings["daily_summary_hour_tr"]):
        push("Ara uçuşlar · Günlük en düşük tahminler",
             f"{count} kişi · {ddmm(days[0])}–{ddmm(days[-1])}\n"
             + "\n".join(lines) + "\nKara ulaşımı hariç. Veri yoksa uçuş yine de olabilir.", 3)
        current["summary"] = today
    every = settings.get("grafik_saat", 4)
    last = current.get("chart")
    if settings.get("grafik_gonder") and prices and every and (
            not last or now - datetime.fromisoformat(last) >= timedelta(hours=every)):
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        fig, ax = plt.subplots(figsize=(10, max(5, len(pairs) * 0.41 + 2)))
        for i, (o, d) in enumerate(pairs):
            amount = min((t["price"] * count for k, t in prices.items()
                          if k[:2] == (o, d)), default=None)
            if amount:
                ax.barh(i, amount, color="#11846b" if amount <= limit else "#59749a")
            ax.text(amount or 0, i, "  " + (tl(amount) if amount else "Veri yok"), va="center")
        ax.set_yticks(range(len(pairs)), [f"{nm(o)} → {nm(d)}" for o, d in pairs])
        ax.invert_yaxis()
        ax.axvline(limit, color="#d86d26", linestyle="--", label=f"Alarm {tl(limit)}")
        ax.set_xlim(0, max([limit] + [t["price"] * count for t in prices.values()]) * 1.3)
        ax.set_title(f"{ddmm(days[0])}–{ddmm(days[-1])} · {count} kişi tahmini uçak bileti · {now:%d.%m %H:%M} TSİ")
        ax.legend(loc="lower center", bbox_to_anchor=(0.5, -0.09))
        fig.tight_layout()
        path = os.path.join(DATA, "rotalar.png")
        os.makedirs(DATA, exist_ok=True)
        fig.savefig(path)
        plt.close(fig)
        tg_photo(path, "", title="Ara ucuslar - fiyatlar", filename="rotalar.png")
        current["chart"] = stamp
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
