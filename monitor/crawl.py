"""Täglicher Crawl: alle Sitemap-URLs + interne Links auf Statuscodes, noindex, Lieferbarkeit."""
from __future__ import annotations

import csv
import gzip
import io
import re
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

from .core import Result, Shop, abs_links, meta_robots, microdata_offer, soup

LOC_RE = re.compile(r"<loc>\s*(.*?)\s*</loc>", re.S)
SKIP_EXT = (".jpg", ".jpeg", ".png", ".webp", ".avif", ".gif", ".svg", ".pdf", ".zip", ".css", ".js", ".ico")
SKIP_PATH = ("/account", "/checkout", "/widgets", "/wishlist", "/note/", "/compare", "/logout")


def _xml_text(resp) -> str:
    raw = resp.content
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.GzipFile(fileobj=io.BytesIO(raw)).read()
    return raw.decode("utf-8", "replace")


def load_sitemap(shop: Shop, sess, path: str, depth=0) -> list[str]:
    r, _, err = shop.get(sess, path)
    if err or r.status_code != 200:
        return []
    xml = _xml_text(r)
    locs = [l.replace("&amp;", "&") for l in LOC_RE.findall(xml)]
    if "<sitemapindex" in xml and depth < 2:
        urls = []
        for child in locs:
            urls += load_sitemap(shop, sess, child, depth + 1)
        return urls
    return locs


def _check(shop: Shop, sess, url: str, parse: bool):
    r, secs, err = shop.get(sess, url, allow_redirects=False)
    row = {"url": url, "status": None, "secs": round(secs, 2), "error": err or "", "location": "",
           "noindex": False, "availability": "", "links": set()}
    if r is None:
        return row
    row["status"] = r.status_code
    if 300 <= r.status_code < 400:
        row["location"] = r.headers.get("Location", "")
    elif r.status_code == 200 and parse and "html" in r.headers.get("content-type", ""):
        doc = soup(r.text)
        row["noindex"] = "noindex" in meta_robots(doc)
        # Verfügbarkeit nur auf Produktseiten werten (Listings enthalten Microdata der Produktboxen)
        if doc.select_one("body.is-ctl-product, form#productDetailPageBuyProductForm"):
            row["availability"] = microdata_offer(doc).get("availability", "").rsplit("/", 1)[-1]
        row["links"] = {u for u in abs_links(doc, url) if shop.is_internal(u)}
    return row


def run(shop: Shop) -> Result:
    res = Result("crawl")
    cc = shop.cfg.get("crawl", {})
    sess = shop.session()
    cap = cc.get("max_findings_per_type", 25)
    t0 = time.time()

    urls = list(dict.fromkeys(load_sitemap(shop, sess, cc.get("sitemap_url", "/sitemap.xml"))))
    if not urls:
        res.add("HOCH", "Crawl", "Sitemap enthält keine URLs – Crawl nicht möglich", shop.url(cc.get("sitemap_url", "")),
                "", "Sitemap in Shopware neu generieren.")
        return res
    gesamt_sitemap = len(urls)
    n = int(cc.get("max_urls", 6000))
    if cc.get("rotieren") and gesamt_sitemap > n:
        # jeden Tag ein anderer Ausschnitt: nach gesamt/n Tagen ist die ganze Sitemap einmal geprüft
        import datetime as _dt
        start = (_dt.date.today().toordinal() * n) % gesamt_sitemap
        urls = (urls[start:] + urls[:start])[:n]
        res.stats["crawl_stichprobe"] = f"{n} von {gesamt_sitemap} (ab Nr. {start + 1})"
    else:
        urls = urls[:n]
    sitemap_set = set(urls)
    parse_links = cc.get("check_internal_links", True)

    with ThreadPoolExecutor(max_workers=cc.get("workers", 6)) as ex:
        rows = list(ex.map(lambda u: _check(shop, sess, u, True), urls))

    # interne Links, die nicht in der Sitemap sind, zusätzlich prüfen
    link_sources = defaultdict(set)
    if parse_links:
        for row in rows:
            for l in row["links"]:
                link_sources[l].add(row["url"])
        extra = [u for u in link_sources
                 if u not in sitemap_set and "?" not in u
                 and not u.lower().endswith(SKIP_EXT) and not any(s in u for s in SKIP_PATH)]
        extra = extra[: cc.get("max_extra_links", 1500)]
        with ThreadPoolExecutor(max_workers=cc.get("workers", 6)) as ex:
            extra_rows = list(ex.map(lambda u: _check(shop, sess, u, False), extra))
    else:
        extra_rows = []

    # --- Auswertung -----------------------------------------------------
    groups = defaultdict(list)
    for row in rows:
        s = row["status"]
        if s is None or s >= 500:
            groups["sm_5xx"].append(row)
        elif s in (404, 410):
            groups["sm_404"].append(row)
        elif 300 <= s < 400:
            groups["sm_redirect"].append(row)
        elif s in (403, 429):
            groups["blocked"].append(row)
        elif s == 200:
            if row["noindex"]:
                groups["sm_noindex"].append(row)
            if row["availability"] and row["availability"].lower() != "instock":
                groups["oos"].append(row)
            if row["secs"] > shop.th.get("slow_warn_s", 3):
                groups["slow"].append(row)
    for row in extra_rows:
        s = row["status"]
        row["found_on"] = sorted(link_sources[row["url"]])[:3]
        if s is None or s >= 500 or s in (404, 410):
            groups["link_broken"].append(row)
        elif 300 <= s < 400:
            groups["link_redirect"].append(row)
    # Sitemap-URLs mit Fehler: zeigen, wo sie intern verlinkt sind
    for row in groups.get("sm_404", []) + groups.get("sm_5xx", []):
        row["found_on"] = sorted(link_sources.get(row["url"], []))[:3]

    def emit(key, sev, check, title_fn, todo, detail_fn=lambda r: "", theme=None):
        items = groups.get(key, [])
        for row in items[:cap]:
            res.add(sev, check, title_fn(row), row["url"], detail_fn(row), todo, theme)
        if len(items) > cap:
            res.add(sev, check, f"… und {len(items) - cap} weitere (siehe crawl.csv)", "", "", todo, theme)

    emit("sm_5xx", "HOCH", "Crawl", lambda r: f"Serverfehler/Timeout ({r['status'] or r['error'][:60]})",
         "Seite manuell aufrufen, Shopware-Log prüfen, Agentur informieren.")
    n404 = len(groups.get("sm_404", []))
    emit("sm_404", "HOCH" if n404 >= shop.th.get("sitemap_404_high", 10) else "MITTEL", "Crawl",
         lambda r: f"URL aus Sitemap liefert {r['status']}",
         "Produkt gelöscht? 301 auf Nachfolger/Kategorie einrichten und aus Sitemap entfernen.",
         lambda r: ("intern verlinkt auf: " + ", ".join(r.get("found_on", []))) if r.get("found_on") else "",
         theme="SEO")
    emit("link_broken", "MITTEL", "Interne Links", lambda r: f"Kaputter interner Link ({r['status'] or 'Timeout'})",
         "Link auf der Quellseite korrigieren oder 301 einrichten.",
         lambda r: "gefunden auf: " + ", ".join(r.get("found_on", [])))
    emit("sm_noindex", "MITTEL", "SEO", lambda r: "URL in Sitemap, aber noindex",
         "Widerspruch auflösen: entweder indexierbar machen oder aus Sitemap nehmen.")
    if groups.get("link_redirect"):
        ex_ = "; ".join(r["url"].replace(shop.base, "") + " → " + r["location"] for r in groups["link_redirect"][:5])
        res.add("NIEDRIG", "Interne Links", f"{len(groups['link_redirect'])} interne Links über Weiterleitung", "",
                ex_, "Links direkt auf die Ziel-URL setzen (siehe crawl.csv, Spalte gefunden_auf).")
    if groups.get("blocked"):
        res.add("MITTEL", "Crawl", f"{len(groups['blocked'])} URLs vom Bot-Schutz blockiert (403/429)", "",
                "Ergebnisse unvollständig.", "Hosting bitten, den Monitor-User-Agent freizugeben oder workers senken.")
    if groups.get("sm_redirect"):
        res.add("NIEDRIG", "SEO", f"{len(groups['sm_redirect'])} Weiterleitungen in der Sitemap", "",
                "Sitemap sollte nur finale 200-URLs enthalten.", "Sitemap-Generierung prüfen (siehe crawl.csv).")
    if groups.get("slow"):
        res.add("NIEDRIG", "Performance", f"{len(groups['slow'])} Seiten langsamer als "
                f"{shop.th.get('slow_warn_s', 3)}s", "", "", "Cache-Trefferquote und schwere Seiten prüfen (crawl.csv).")
    oos = groups.get("oos", [])
    if oos:
        res.add("INFO", "Bestand", f"{len(oos)} Produkt-URLs nicht lieferbar (OutOfStock)", "",
                "Liste in crawl.csv (Spalte availability).",
                "Mit Topseller-Liste abgleichen. Dauerhaft weg? 301 statt 404, Seiten mit Rankings nicht löschen.")

    ok200 = sum(1 for r in rows if r["status"] == 200)
    n_kaputt = len(groups.get("link_broken", [])) + len(groups.get("sm_404", [])) + len(groups.get("sm_5xx", []))
    res.step("26", "Links auf allen Seiten funktionieren", n_kaputt == 0,
             (f"{n_kaputt} kaputte Ziele" if n_kaputt else "keine kaputten Links")
             + f" · {len(rows)} Seiten aus der Sitemap und {len(extra_rows)} weitere interne Links geprüft")
    res.ok("Erreichbarkeit & Technik", f"{ok200} von {len(rows)} Sitemap-URLs mit HTTP 200")
    if extra_rows:
        res.ok("Kaufprozess & Usability", f"{len(extra_rows)} zusätzliche interne Links geprüft")
    res.stats.update({"crawl_urls": len(rows), "crawl_extra_links": len(extra_rows),
                      "crawl_ok": ok200, "crawl_oos": len(oos), "crawl_duration_s": round(time.time() - t0),
                      # ohne Fehler = 200 oder Weiterleitung. Weiterleitungen sind ein SEO-Hinweis, aber kein Ausfall;
                      # wegen der rotierenden Stichprobe würde eine reine 200-Quote von Tag zu Tag springen.
                      "crawl_ok_quote": round(100 * (ok200 + len(groups.get("sm_redirect", []))) / len(rows), 1) if rows else 0,
                      "crawl_weiterleitungen": len(groups.get("sm_redirect", [])),
                      "crawl_404": len(groups.get("sm_404", [])), "crawl_5xx": len(groups.get("sm_5xx", [])),
                      "crawl_links_kaputt": len(groups.get("link_broken", [])),
                      "crawl_blockiert": len(groups.get("blocked", [])), "crawl_langsam": len(groups.get("slow", [])),
                      "crawl_nicht_lieferbar": len(oos)})

    # CSV-Anhang
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["quelle", "url", "status", "sekunden", "weiterleitung_nach", "noindex", "availability", "fehler", "gefunden_auf"])
    for row in rows:
        w.writerow(["sitemap", row["url"], row["status"], row["secs"], row["location"], row["noindex"],
                    row["availability"], row["error"], ""])
    for row in extra_rows:
        w.writerow(["link", row["url"], row["status"], row["secs"], row["location"], "", "", row["error"],
                    " ".join(sorted(link_sources[row["url"]])[:3])])
    res.attachments["crawl.csv"] = buf.getvalue()
    return res
