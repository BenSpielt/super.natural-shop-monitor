"""Artikel je Kategorie: liest alle Kategorien aus der Hauptnavigation und zählt die Produkte
(über alle Seiten ?p=1, 2, ...). Ergebnis landet als Kennzahl je Kategorie im Status und Verlauf,
ein Einbruch (z. B. -50 %) löst über metrics.py einen Alarm aus.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlparse

from .core import Result, Shop, soup

AVAIL_RE = re.compile(r'itemprop="availability"[^>]*(?:href|content)="([^"]+)"')

NAV_SELECTORS = ".main-navigation-menu a[href], .navigation-flyout a[href], .main-navigation a[href]"


def discover(shop: Shop, sess) -> list[tuple[str, str]]:
    """[(name, pfad)] aller Kategorie-Links aus der Navigation der Startseite (ohne #-Links)."""
    cc = shop.cfg.get("kategorien") or {}
    fixed = [(c["name"], c["path"]) for c in cc.get("immer", [])]
    r, _, err = shop.get(sess, shop.locale + "/")
    found = []
    if r is not None and r.ok:
        doc = soup(r.text)
        sel = cc.get("nav_selector", NAV_SELECTORS)
        for a in doc.select(sel):
            href = a.get("href", "").strip()
            if not href or href.startswith(("#", "mailto:", "javascript:")):
                continue
            u = urljoin(shop.url(shop.locale + "/"), href)
            if not shop.is_internal(u):
                continue
            path = urlparse(u).path
            if not path.endswith("/") or path.rstrip("/") == shop.locale.rstrip("/"):
                continue
            if any(x in path.lower() for x in ("/hilfe", "/support", "/blog", "/account", "/checkout")):
                continue
            name = " ".join(a.get_text(" ", strip=True).split()) or path.strip("/").split("/")[-1]
            found.append((name, path))
    seen, out = set(), []
    for name, path in fixed + found:
        if path in seen or path in cc.get("ignorieren", []):
            continue
        seen.add(path)
        out.append((name, path))
    # Unterkategorien mit Elternnamen versehen: "Damen › Winter"
    names = dict((p, n) for n, p in out)
    named = []
    for n, p in out:
        parents = [q for q in names if q != p and p.startswith(q)]
        if parents:
            parent = max(parents, key=len)
            n = f"{names[parent]} › {n}"
        named.append((n, p))
    return named[: cc.get("max", 120)]


def count_products(shop: Shop, sess, path: str, box: str, max_pages: int, pdps: dict | None = None,
                   label: str = "", abgeschnitten: set | None = None) -> tuple[int | None, str]:
    """Zählt Produktboxen über alle Seiten. (anzahl|None, fehler). Sammelt nebenbei die Produkt-URLs in `pdps`.
    Stößt die Zählung an max_pages, kommt der Pfad in `abgeschnitten` (Zahl ist dann zu niedrig)."""
    total, first_prev = 0, None
    for p in range(1, max_pages + 2):
        if p > max_pages:
            if abgeschnitten is not None:
                abgeschnitten.add(path)
            break
        url = path if p == 1 else f"{path}?p={p}"
        r, _, err = shop.get(sess, url)
        if err or r is None or r.status_code >= 400:
            return (None, err or f"HTTP {r.status_code}") if p == 1 else (total, "")
        boxes = soup(r.text).select(box)
        if not boxes:
            break
        first = str(boxes[0])[:300]
        if first == first_prev:  # Seite wiederholt sich -> Ende
            break
        first_prev = first
        total += len(boxes)
        if pdps is not None:
            for b in boxes:
                a = b.select_one("a.product-name[href], a.product-image-link[href], a[href]")
                if not a:
                    continue
                u = urljoin(shop.base + "/", a["href"]).split("?")[0].split("#")[0]
                if not u.startswith(shop.base):
                    continue
                name_el = b.select_one(".product-name") or a
                e = pdps.setdefault(u, {"name": " ".join(name_el.get_text(" ", strip=True).split())[:60], "kats": []})
                if label and label not in e["kats"] and len(e["kats"]) < 3:
                    e["kats"].append(label)
    return total, ""


def check_pdps(shop: Shop, sess, pdps: dict, workers: int, limit: int):
    """Ruft jede Produktseite einmal auf. -> [(url, status|None, fehler, lieferbar|None)]"""
    urls = list(pdps)[:limit]

    def one(u):
        r, _, err = shop.get(sess, u)
        if r is None:
            return u, None, err, None
        lief = None
        if r.status_code == 200:
            m = AVAIL_RE.search(r.text[:300000])
            lief = bool(re.search("instock", m.group(1), re.I)) if m else None
        return u, r.status_code, "", lief
    with ThreadPoolExecutor(max_workers=workers) as ex:
        out = list(ex.map(one, urls))
    # 403/429 = Bot-Schutz hat gebremst, nicht die Seite kaputt: langsam einzeln nachprüfen
    import time as _t
    for i, (u, st, err, lief) in enumerate(out):
        if st in (403, 429):
            _t.sleep(1.0)
            out[i] = one(u)
    return out


def run(shop: Shop) -> Result:
    res = Result("kategorien")
    cc = shop.cfg.get("kategorien") or {}
    # spart GitHub-Minuten: geplante Läufe zählen nur alle X Stunden
    import os
    from datetime import datetime, timedelta, timezone
    every = int(cc.get("alle_x_stunden", 1) or 1)
    if os.environ.get("GITHUB_EVENT_NAME") == "schedule" and (datetime.now(timezone.utc) - timedelta(minutes=17)).hour % every:  # GitHub startet oft verspätet
        return res
    box = shop.cfg.get("journey", {}).get("selectors", {}).get("product_box", ".product-box")
    sess = shop.session()
    cats = discover(shop, sess)
    if not cats:
        res.add("MITTEL", "Kategorie", "Keine Kategorien in der Navigation gefunden", shop.url(shop.locale + "/"), "",
                "Navigation/Theme geändert? Selektor in config.yaml (kategorien.nav_selector) prüfen.")
        return res
    max_pages = cc.get("max_seiten", 40)
    pdps = {}
    abgeschnitten = set()
    with ThreadPoolExecutor(max_workers=shop.cfg.get("crawl", {}).get("workers", 2)) as ex:
        counts = list(ex.map(lambda c: (c, *count_products(shop, sess, c[1], box, max_pages, pdps, c[0], abgeschnitten)), cats))
    if abgeschnitten:
        res.add("NIEDRIG", "Monitor", f"Zählung bei {len(abgeschnitten)} Kategorien nach {max_pages} Seiten abgebrochen", "",
                ", ".join(sorted(abgeschnitten))[:300], "In config.yaml kategorien.max_seiten erhöhen, sonst sind die Zahlen zu niedrig.")
    if len(cats) >= cc.get("max", 120):
        res.add("NIEDRIG", "Monitor", f"Mehr als {cc.get('max', 120)} Kategorien im Menü: nicht alle gezählt", "", "",
                "In config.yaml kategorien.max erhöhen.")
    result = {}
    erreich = []
    for (name, path), n, err in counts:
        erreich.append({"gruppe": "Kategorien", "name": name, "url": shop.url(path), "http": "" if n is None else 200,
                        "ok": n is not None, "detail": (err if n is None else f"{n} Artikel")})
        if n is None:
            res.add("HOCH", "Kategorie", f"Kategorie „{name}“ nicht erreichbar ({err})", shop.url(path), "",
                    "Kategorie deaktiviert oder URL geändert? Navigation und 301-Weiterleitungen prüfen.")
            continue
        result[path] = {"name": name, "anzahl": n}
        if n == 0:
            res.add("HOCH", "Kategorie", f"Kategorie „{name}“ zeigt keine Produkte", shop.url(path), "",
                    "Produktzuordnung, Bestand und Sichtbarkeit im Verkaufskanal prüfen.")
    res.stats["kategorien"] = result
    res.stats["kategorien_gesamt"] = len(counts)
    res.stats["kategorien_ok"] = len(result)

    # --- Produktseiten (PDPs): jede in den Kategorien verlinkte Produktseite einmal aufrufen
    pc = cc.get("produktseiten") or {}
    if pc.get("pruefen", True) and pdps:
        # Alle gefundenen Produktseiten prüfen. Sind es mehr als das Limit, jede Nacht einen anderen Ausschnitt (rotierend).
        alle = sorted(pdps)
        limit = int(pc.get("max", 3000))
        res.stats["pdp_gefunden"] = len(alle)
        if len(alle) > limit:
            import datetime as _dt
            start = (_dt.date.today().toordinal() * limit) % len(alle)
            auswahl = (alle[start:] + alle[:start])[:limit]
            res.ok("Erreichbarkeit & Technik", f"Produktseiten: {limit} von {len(alle)} geprüft (rotierend, "
                   f"alle {-(-len(alle) // limit)} Nächte komplett)")
        else:
            auswahl = alle
        checked = check_pdps(shop, sess, {u: pdps[u] for u in auswahl}, pc.get("workers", 4), limit)
        blockiert = [u for u, st, _, _ in checked if st in (403, 429)]
        bad = [(u, st, err) for u, st, err, _ in checked if (st is None or st >= 400) and st not in (403, 429)]
        res.stats["pdp_gesamt"] = len(checked) - len(blockiert)
        res.stats["pdp_ok"] = len(checked) - len(blockiert) - len(bad)
        res.stats["pdp_blockiert"] = len(blockiert)
        if blockiert:
            res.add("MITTEL", "Erreichbarkeit", f"{len(blockiert)} Produktseiten vom Bot-Schutz blockiert (403/429)",
                    blockiert[0], "Nicht geprüft, Ergebnis unvollständig.",
                    "Hosting bitten, den User-Agent 'SuperNatural-ShopMonitor' freizugeben, oder workers in config.yaml senken.")
        res.stats["pdp_nicht_lieferbar"] = sum(1 for *_, l in checked if l is False)
        for u, st, err in bad:
            info = pdps[u]
            erreich.append({"gruppe": "Produktseiten", "name": info["name"], "url": u, "http": st or "",
                            "ok": False, "detail": "verlinkt in: " + ", ".join(info["kats"])})
            res.add("HOCH", "Produktseite", f"Produktseite „{info['name']}“ nicht erreichbar ({st or err})", u,
                    "verlinkt in: " + ", ".join(info["kats"]),
                    "Produkt deaktiviert oder URL geändert? Aus Kategorie entfernen oder 301 auf Nachfolger einrichten.",
                    theme="Erreichbarkeit & Technik")
    res.stats["erreichbarkeit"] = erreich
    leer = sum(1 for v in result.values() if v["anzahl"] == 0)
    res.ok("Sortiment & Bestand", f"{len(result)} Kategorien gezählt, {leer} leer")
    return res
