"""Stöbern-Prüfungen (stündlich, ohne Browser):
- 18 Alle Links im Hauptmenü erreichbar
- 19 „Mehr laden“ liefert weitere Artikel (Shopware-Widget ?p=2)
- 20 SEO-Text auf Kategorieseiten vorhanden
- 21 Breadcrumbs vorhanden, verlinkt, erreichbar und korrekt ausgezeichnet
Alle Kategorieseiten aus dem Menü werden dabei genau einmal abgerufen.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlparse

from .core import Result, Shop, soup, status_label

NAV_SELECTORS = ".main-navigation-menu a[href], .navigation-flyout a[href], .main-navigation a[href]"
ENTFERNEN = ("style, script, noscript, header, footer, nav, .product-box, .cms-element-product-listing, .offcanvas, "
             ".modal, .cookie-permission-container, .filter-panel, .breadcrumb, [class*=breadcrumb], "
             "[class*=newsletter], .header-main, .footer-main, form")


def _nav_links(shop: Shop, sess, sel: str) -> tuple[list[tuple[str, str]], str]:
    r, _, err = shop.get(sess, shop.locale + "/")
    if r is None or not r.ok:
        return [], status_label(r, err)
    base = shop.url(shop.locale + "/")
    seen, out = set(), []
    for a in soup(r.text).select(sel):
        href = (a.get("href") or "").strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        u = urljoin(base, href).split("#")[0]
        if not shop.is_internal(u) or u in seen:
            continue
        seen.add(u)
        name = " ".join(a.get_text(" ", strip=True).split()) or urlparse(u).path
        out.append((name[:60], u))
    return out, ""


def seo_woerter(doc) -> int:
    """Wörter redaktionellen Texts auf einer Kategorieseite (ohne Produktliste, Menü, Footer,
    Breadcrumb; doppelte Blöcke für Mobil/Desktop werden nur einmal gezählt)."""
    main = doc.select_one("main, .content-main") or doc.body
    if main is None:
        return 0
    import copy
    m = copy.copy(main)
    for x in m.select(ENTFERNEN):
        x.decompose()
    zeilen = []
    for z in m.get_text("\n").split("\n"):
        z = " ".join(z.split())
        if z and z not in zeilen:
            zeilen.append(z)
    return len(" ".join(zeilen).split())


def breadcrumb(doc) -> list[dict] | None:
    lst = doc.select_one('[itemtype*="BreadcrumbList"]')
    if lst is None:
        return None
    out = []
    for li in lst.select('[itemprop="itemListElement"]'):
        a = li.select_one("a[href]")
        name = li.select_one('[itemprop="name"]') or li
        pos = li.select_one('[itemprop="position"]')
        out.append({"name": " ".join(name.get_text(" ", strip=True).split()),
                    "href": a["href"] if a else "", "pos": (pos.get("content") if pos else "")})
    return out


def run(shop: Shop) -> Result:
    res = Result("navigation")
    nc = shop.cfg.get("navigation") or {}
    sess = shop.session()
    workers = int((shop.cfg.get("crawl") or {}).get("workers", 2))
    home = shop.url(shop.locale + "/")

    # --- 18: alle Menü-Links ------------------------------------------------
    links, err = _nav_links(shop, sess, nc.get("selector", NAV_SELECTORS))
    if not links:
        res.step("18", "Alle Links im Menü erreichbar", False, f"Menü nicht lesbar {err}".strip())
        return res
    links = links[: int(nc.get("max_links", 150))]

    def hole(item):
        name, u = item
        r, secs, e = shop.get(sess, u)
        if r is not None and r.status_code in (403, 429):  # Bot-Schutz: langsam nochmal
            import time
            time.sleep(3)
            r, secs, e = shop.get(sess, u)
        return name, u, r, e

    with ThreadPoolExecutor(max_workers=workers) as ex:
        seiten = list(ex.map(hole, links))
    kaputt, blockiert = [], 0
    for name, u, r, e in seiten:
        if r is not None and r.status_code in (403, 429):
            blockiert += 1
        elif r is None or r.status_code >= 400:
            kaputt.append((name, u, status_label(r, e)))
            res.add("HOCH", "Navigation", f"Kaputter Link „{name}“ im Menü ({status_label(r, e)})", u,
                    f"gefunden auf: {urlparse(home).path} · Bereich „Hauptmenü“",
                    "Menüpunkt im Shopware-Backend (Kategorien bzw. Menü-Konfiguration) korrigieren oder 301 einrichten.")
    geprueft = len(seiten) - blockiert
    res.stats["nav_links_gesamt"] = geprueft
    res.stats["nav_links_ok"] = geprueft - len(kaputt)
    res.step("18", "Alle Links im Menü erreichbar", not kaputt,
             (f"{len(kaputt)} kaputt: " + ", ".join(n for n, _, _ in kaputt[:4])) if kaputt
             else f"{geprueft} Menü-Links geprüft" + (f", {blockiert} vom Bot-Schutz blockiert" if blockiert else ""))

    # Kategorieseiten (Pfad endet auf /, kein Service-Bereich) für 19–21
    kats = []
    for name, u, r, e in seiten:
        p = urlparse(u).path
        if r is None or not r.ok or not p.endswith("/") or p.rstrip("/") == shop.locale.rstrip("/"):
            continue
        if any(x in p.lower() for x in ("/hilfe", "/support", "/blog", "/account", "/checkout", "/magazin")):
            continue
        kats.append((name, u, soup(r.text)))

    # --- 19: „Mehr laden“ ---------------------------------------------------
    lm_ok, lm_bad, lm_detail = 0, [], ""
    for name, u, doc in kats[: int(nc.get("mehr_laden_kategorien", 3)) * 4]:
        btn = doc.select_one("[data-load-more][data-url]")
        if btn is None:
            continue
        try:
            total = int(btn.get("data-total-pages") or 0)
        except ValueError:
            total = 0
        if total < 2:
            continue
        url2 = shop.url(btn["data-url"]) + ("&" if "?" in btn["data-url"] else "?") + "p=2"
        r2, _, e2 = shop.get(sess, url2)
        seite1 = {a.get("href", "").split("?")[0] for a in doc.select(".product-box a[href]")}
        neu = []
        if r2 is not None and r2.ok:
            neu = [a.get("href", "").split("?")[0] for a in soup(r2.text).select(".product-box a[href]")]
            neu = [h for h in neu if h and h not in seite1]
        if neu:
            lm_ok += 1
            lm_detail = f"„{name}“: +{len(set(neu))} Artikel auf Seite 2"
        else:
            lm_bad.append(name)
            res.add("HOCH", "Kaufprozess", f"„Mehr laden“ liefert keine weiteren Artikel in „{name}“", u,
                    f"Widget {btn['data-url']}?p=2 → {status_label(r2, e2)}, {len(neu)} neue Artikel",
                    "Kategorie im Browser öffnen und „Mehr laden“ klicken. Agentur: Listing-Widget/Paginierung prüfen.")
        if lm_ok + len(lm_bad) >= int(nc.get("mehr_laden_kategorien", 3)):
            break
    if lm_ok or lm_bad:
        res.step("19", "„Mehr laden“ funktioniert", not lm_bad,
                 ("ohne Nachladen: " + ", ".join(lm_bad)) if lm_bad else f"{lm_ok} Kategorien geprüft, {lm_detail}")
    else:
        res.step("19", "„Mehr laden“ funktioniert", None, "keine Kategorie mit mehr als einer Seite gefunden")

    # --- 20: SEO-Text -------------------------------------------------------
    min_w = int(nc.get("seo_text_min_woerter", 80))
    ohne = []
    for name, u, doc in kats:
        w = seo_woerter(doc)
        if w < min_w:
            ohne.append((name, u, w))
    res.stats["seo_text_kategorien_gesamt"] = len(kats)
    res.stats["seo_text_kategorien_ok"] = len(kats) - len(ohne)
    if kats:
        if ohne:
            res.add("MITTEL", "SEO", f"{len(ohne)} von {len(kats)} Kategorien ohne SEO-Text (unter {min_w} Wörter)",
                    ohne[0][1], "; ".join(f"{n} ({w} Wörter)" for n, _, w in ohne)[:1500],
                    "SEO-Texte für die umsatzstärksten Kategorien schreiben (ca. 150–300 Wörter, unter der Produktliste).")
        res.step("20", "SEO-Texte auf Kategorieseiten", "hinweis" if ohne else True,
                 f"{len(kats) - len(ohne)} von {len(kats)} Kategorien mit Text (ab {min_w} Wörtern)")

    # --- 21: Breadcrumbs ----------------------------------------------------
    from .journey import testartikel
    pruef = [(n, u, d, "Kategorie") for n, u, d in kats]
    pruef += [(t["name"], t["url"], t["doc"], "Produktseite") for t in testartikel(shop, sess) if not t.get("fehler")]
    fehlt, falsch, markup, ziele = [], [], set(), {}
    for name, u, doc, art in pruef:
        bc = breadcrumb(doc)
        if not bc:
            fehlt.append((name, u, art))
            continue
        for b in bc:
            if b["href"]:
                ziele.setdefault(urljoin(u, b["href"]).split("#")[0], set()).add(urlparse(u).path)
        letzte = urljoin(u, bc[-1]["href"]).rstrip("/") if bc[-1]["href"] else ""
        if art == "Kategorie" and letzte and letzte != u.split("?")[0].rstrip("/"):
            falsch.append((name, u, f"letzter Eintrag „{bc[-1]['name']}“ zeigt auf {urlparse(letzte).path}"))
        pos = [b["pos"] for b in bc]
        if pos and pos[0] == "0":
            markup.add("Positionen beginnen bei 0 statt 1")
        ohne_link = [b["name"] for b in bc[:-1] if not b["href"]]
        if ohne_link:
            markup.add("Einträge ohne Link: " + ", ".join(dict.fromkeys(ohne_link)))
    tot = []
    if ziele:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            erg = list(ex.map(lambda z: (z, shop.get(sess, z)), list(ziele)[:60]))
        for z, (r, _, e) in erg:
            if r is None or r.status_code >= 400 and r.status_code not in (403, 429):
                tot.append(z)
                res.add("HOCH", "Navigation", f"Kaputter Breadcrumb-Link ({status_label(r, e)})", z,
                        "gefunden auf: " + ", ".join(sorted(ziele[z])[:3]) + " · Bereich „Breadcrumb“",
                        "Kategorie-Zuordnung bzw. Kategorie-URL im Backend prüfen.")
    for name, u, art in fehlt:
        res.add("MITTEL", "Navigation", f"Keine Breadcrumb auf {art} „{name}“", u, "",
                "Breadcrumb hilft Kunden zurück zur Kategorie und Google beim Verständnis. Theme/Template prüfen.")
    for name, u, d in falsch:
        res.add("MITTEL", "Navigation", f"Breadcrumb passt nicht zur Seite „{name}“", u, d,
                "Kategorie-Zuordnung (Haupt-Kategorie) im Backend prüfen.")
    if markup:
        res.add("NIEDRIG", "SEO", "Breadcrumb-Auszeichnung (schema.org) unvollständig", pruef[0][1] if pruef else home,
                "; ".join(sorted(markup)),
                "Agentur: BreadcrumbList laut Google-Vorgabe auszeichnen (position ab 1, jedes Element außer dem letzten mit item-URL).")
    if pruef:
        probleme = len(fehlt) + len(falsch) + len(tot)
        res.step("21", "Breadcrumbs stimmen und funktionieren", not probleme,
                 (f"{len(fehlt)} ohne, {len(falsch)} falsch, {len(tot)} kaputte Links" if probleme
                  else f"{len(pruef)} Seiten geprüft, {len(ziele)} Links erreichbar")
                 + (" · Auszeichnung unvollständig" if markup else ""))
    res.ok("Kaufprozess & Usability", f"{geprueft} Menü-Links, {len(kats)} Kategorieseiten geprüft")
    return res
