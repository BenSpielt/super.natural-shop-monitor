"""SEO-Wächter (stündlich, ohne Systemzugang): Indexierbarkeit wichtiger Seiten + Änderungen an robots.txt/Sitemap.

1. Indexierbarkeit von Startseiten, Testkategorien (inkl. Seite 2) und Topseller-PDPs:
   noindex (Meta + X-Robots-Tag), Canonical (fehlt, zeigt woanders hin, kaputt), hreflang
   (doppelte Sprachcodes, erwartete Codes fehlen, Ziele nicht erreichbar).
2. robots.txt und Sitemap-Index je Storefront werden als Referenz gespeichert (Tab „Referenz“).
   Ändert sich etwas, entsteht ein Befund mit den geänderten Zeilen.
"""
from __future__ import annotations

import hashlib
import re
from urllib.parse import urljoin, urlparse

from .core import Result, Shop, soup

LOC_RE = re.compile(r"<loc>\s*(.*?)\s*</loc>", re.S)


def _norm(u: str) -> str:
    p = urlparse(u)
    return (p.netloc.replace("www.", "") + p.path.rstrip("/") + ("?" + p.query if p.query else "")).lower()


def _page_checks(shop: Shop, sess, res: Result, name: str, path: str, sev_noindex: str, cache: dict, sc: dict, sammel: dict):
    url = shop.url(path)
    r, _, err = shop.get(sess, path)
    if r is None or r.status_code >= 400:
        return None  # Erreichbarkeit meldet smoke/journey
    if "?" not in path and urlparse(r.url).path.rstrip("/") != path.rstrip("/"):
        return None  # leitet weiter (z. B. /eu-de/ → /de-de): kein eigener Index-Kandidat
    doc = soup(r.text)
    xr = (r.headers.get("X-Robots-Tag") or "").lower()
    meta = doc.find("meta", attrs={"name": "robots"})
    robots = (meta.get("content") or "").lower() if meta else ""
    if "noindex" in robots or "noindex" in xr:
        res.add(sev_noindex, "SEO", f"{name} steht auf noindex", url,
                f"meta robots: {robots or '–'} · X-Robots-Tag: {xr or '–'}",
                "Sofort prüfen: Seite fliegt aus dem Google-Index. SEO-Einstellung bzw. Theme-Deploy zurückdrehen.")
    can = doc.find("link", rel="canonical")
    href = (can.get("href") or "").strip() if can else ""
    expected = urljoin(r.url, path) if "?" in path else r.url
    if not href:
        res.add("MITTEL", "SEO", f"{name}: kein Canonical", url, "", "Canonical-Tag im Theme ergänzen.")
    elif href.count("?") > 1 or " " in href:
        res.add("HOCH", "SEO", f"{name}: Canonical ist fehlerhaft", url, f"Canonical: {href}",
                "Canonical-Ausgabe im Theme/SEO-Plugin korrigieren (Parameter doppelt angehängt).")
    elif _norm(href) != _norm(expected):
        res.add("HOCH", "SEO", f"{name}: Canonical zeigt auf eine andere URL", url, f"Canonical: {href}",
                "Prüfen, ob gewollt. Sonst rankt Google die falsche URL.")
    # hreflang
    alts = [(l.get("hreflang", ""), l.get("href", "")) for l in doc.find_all("link", rel="alternate") if l.get("hreflang")]
    if sc.get("hreflang", True):
        codes = {}
        for c, h in alts:
            codes.setdefault(c.lower(), []).append(h)
        dup = {c: hs for c, hs in codes.items() if len(set(hs)) > 1 and c != "x-default"}
        if dup:  # gesammelt, am Ende ein Befund für alle Seiten (eine Ursache = ein Befund)
            sammel.setdefault("dup", []).append((name, url, {c: sorted(set(hs)) for c, hs in dup.items()}))
        missing = [c for c in sc.get("hreflang_erwartet", []) if c.lower() not in codes]
        if alts and missing:
            sammel.setdefault("fehlt:" + ", ".join(missing), []).append((name, url, sorted(codes)))
        if sc.get("hreflang_ziele_pruefen", False):
            for c, h in alts:
                k = _norm(h)
                if k not in cache:
                    rr, _, _ = shop.get(sess, h, allow_redirects=False)
                    cache[k] = rr.status_code if rr is not None else None
                st = cache[k]
                if st is None or st >= 300:
                    res.add("NIEDRIG", "SEO", f"{name}: hreflang-Ziel antwortet nicht mit 200 ({st})", url,
                            f"{c} → {h}", "hreflang muss auf die finale, indexierbare URL zeigen (keine Weiterleitung).")
    return {"robots": robots, "canonical": href, "hreflang": len(alts)}


def run(shop: Shop) -> Result:
    res = Result("seo")
    sc = shop.cfg.get("seo") or {}
    sess = shop.session()
    cache = {}
    pages = []
    for p in shop.cfg.get("key_pages", []):
        if p["path"].rstrip("/").count("/") == 1:  # /de-de/, /at-de/ … (Root/EU leiten weiter)
            pages.append((p["name"], p["path"], "KRITISCH"))
    jc = shop.cfg.get("journey", {})
    for c in jc.get("categories", [])[:3]:
        path = c["path"] if isinstance(c, dict) else c
        pages.append((f"Kategorie {path.rstrip('/').rsplit('/', 1)[-1]}", path, "KRITISCH"))
    if jc.get("categories"):
        # Seite 2 nur prüfen, wenn sie auch verlinkt ist (Pagination-Link oder rel=next).
        # Bei „Mehr laden“ per AJAX gibt es keine Seite 2, die Google sieht.
        c0 = jc["categories"][0]
        c0 = c0["path"] if isinstance(c0, dict) else c0
        r0, _, _ = shop.get(sess, c0)
        if r0 is not None and r0.ok:
            d0 = soup(r0.text)
            nxt = d0.find("link", rel="next") or d0.select_one('a[href*="?p=2"], a[href*="&p=2"]')
            if nxt is not None:
                pages.append((f"Kategorie {c0.rstrip('/').rsplit('/', 1)[-1]} Seite 2", nxt.get("href"), "HOCH"))
    from .journey import testartikel
    for t in [t for t in testartikel(shop, sess) if not t.get("fehler")][:3]:
        pages.append((t["name"], t["path"], "HOCH"))
    ok = 0
    sammel = {}
    for name, path, sev in pages:
        if _page_checks(shop, sess, res, name, path, sev, cache, sc, sammel) is not None:
            ok += 1
    for key, liste in sammel.items():
        seiten = "; ".join(f"{n}" for n, _, _ in liste)
        if key == "dup":
            bsp = liste[0][2]
            det = "Beispiel " + liste[0][0] + ": " + " | ".join(f"{c} → " + ", ".join(h.replace(shop.base, "") or "/" for h in hs)
                                                                   for c, hs in sorted(bsp.items()))
            res.add("MITTEL", "SEO", f"hreflang: Sprachcode mehrfach vergeben ({len(liste)} von {ok} Seiten)", liste[0][1],
                    (det + " · betroffen: " + seiten)[:1500],
                    "Hreflang-Zuordnung der Verkaufskanäle korrigieren: jeder Code genau eine URL (de-DE → /de-de/, de-AT → /at-de/, de-CH → /ch-de/).")
        else:
            fehlt = key.split(":", 1)[1]
            res.add("MITTEL", "SEO", f"hreflang fehlt für {fehlt} ({len(liste)} von {ok} Seiten)", liste[0][1],
                    ("vorhanden: " + ", ".join(liste[0][2]) + " · betroffen: " + seiten)[:1500],
                    "In den Verkaufskanälen die Sprache/Region korrekt setzen (AT-Kanal als de-AT ausgeben).")
    res.stats["seo_seiten_geprueft"] = ok
    res.stats["seo_noindex"] = sum(1 for f in res.findings if "noindex" in f.title)

    # --- Referenzen: robots.txt + Sitemap-Index je Storefront -----------
    ref = {}
    r, _, err = shop.get(sess, "/robots.txt")
    if r is not None and r.ok:
        ref["robots.txt"] = r.text.strip()
    for loc in sc.get("sitemap_storefronts", ["/de-de", "/at-de", "/ch-de", "/eu-de"]):
        r, _, err = shop.get(sess, loc.rstrip("/") + "/sitemap.xml")
        if r is not None and r.ok:
            kids = sorted(re.sub(r"-\d+\.xml(\.gz)?$", "", urlparse(u).path.rsplit("/", 1)[-1])
                          for u in LOC_RE.findall(r.text))
            ref["sitemap-index " + loc] = "\n".join(kids)
    res.stats["referenz"] = ref
    return res


def compare(res: Result, old_rows, base_url: str):
    """Vergleicht die neuen Referenzen (res.stats['referenz']) mit den gespeicherten Zeilen [Schlüssel, Wert, Hash, Stand]."""
    new = res.stats.get("referenz") or {}
    old = {str(r[0]): str(r[1]) for r in old_rows if len(r) >= 2}
    for key, val in new.items():
        if key not in old:
            continue  # erster Lauf: Referenz anlegen
        if old[key].strip() == val.strip():
            continue
        a, b = old[key].splitlines(), val.splitlines()
        weg = [x for x in a if x not in b]
        neu = [x for x in b if x not in a]
        det = "; ".join([f"− {x}" for x in weg][:10] + [f"+ {x}" for x in neu][:10])
        if key == "robots.txt":
            hart = any(re.match(r"(?i)^disallow:\s*/\s*$", x.strip()) for x in neu) or \
                any(x.lower().startswith("sitemap:") for x in weg)
            res.add("KRITISCH" if hart else "HOCH", "SEO", "robots.txt wurde geändert", base_url + "/robots.txt", det,
                    "Änderung mit Agentur abgleichen. Ungewollte Sperren sofort zurücknehmen.")
        elif key.startswith("dns "):
            res.add("HOCH", "Technik", f"DNS-Eintrag geändert: {key[4:]}", "", det,
                    "Mit Agentur/IT abgleichen. Ungewollte Änderungen gefährden Mailzustellung.")
        elif key.startswith("recht "):
            res.add("NIEDRIG", "Recht", f"Rechtstext geändert: {key[6:]}", "", f"vorher {old[key]}, jetzt {val}",
                    "Info: Änderung bewusst? Kurz gegenlesen.")
        else:
            loc = key.split(" ", 1)[1]
            res.add("HOCH" if weg else "MITTEL", "SEO", f"Sitemap-Index {loc} wurde geändert",
                    base_url + loc + "/sitemap.xml", det,
                    "Prüfen, ob Teil-Sitemaps gewollt weggefallen sind; Search Console beobachten.")
    stored = {k: v for k, v in old.items()}
    stored.update(new)
    return [[k, v, hashlib.sha1(v.encode()).hexdigest()[:10]] for k, v in sorted(stored.items())]
