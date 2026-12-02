"""Stündlicher Kaufprozess-Test (ohne Bestellung):
Suche -> Kategorie -> Topseller-PDP -> In den Warenkorb -> Warenkorb -> Checkout (Gast) -> Aufräumen.
"""
from __future__ import annotations

import re

from .core import Result, Shop, microdata_offer, soup, status_label


def run(shop: Shop) -> Result:
    res = Result("journey")
    jc = shop.cfg.get("journey", {})
    sel = jc.get("selectors", {})
    box = sel.get("product_box", ".product-box")
    sess = shop.session()
    loc = shop.locale

    res.stats.update({"suche_treffer": 0, "kategorie_produkte": 0, "warenkorb_ok": 0, "checkout_ok": 0,
                      "topseller_lieferbar": 0})
    # --- 0. Navigation ---------------------------------------------------
    from .categories import discover
    try:
        nav = discover(shop, sess)
    except Exception:  # noqa: BLE001
        nav = []
    res.stats["navi_kategorien"] = len(nav)
    res.step("02", "Navigation zeigt Kategorien", len(nav) > 0, f"{len(nav)} Kategorie-Links im Menü")
    if not nav:
        res.add("HOCH", "Kaufprozess", "Navigation enthält keine Kategorie-Links", shop.url(loc + "/"), "",
                "Menü im Browser prüfen (Theme-Update? Kategorien deaktiviert?).")

    # --- 1. Suche --------------------------------------------------------
    search_bad = []
    for term in jc.get("search_terms", []):
        path = f"{loc}/search?search={term}"
        r, secs, err = shop.get(sess, path)
        if err or r.status_code >= 400:
            res.add("KRITISCH", "Suche", f"Suche '{term}' fehlerhaft ({status_label(r, err)})", shop.url(path), "",
                    "Suchindex/Elasticsearch und Shopware-Logs prüfen.")
            search_bad.append(term)
            continue
        n = len(soup(r.text).select(box))
        res.stats["suche_treffer"] += n
        if n < shop.th.get("min_search_results", 1):
            search_bad.append(term)
            res.add("KRITISCH", "Suche", f"Suche '{term}' liefert 0 Treffer", shop.url(path), "",
                    "Suchindex neu aufbauen (bin/console es:index bzw. dal:refresh:index), Agentur informieren.")
        else:
            res.ok("Kaufprozess & Usability", f"Suche '{term}': {n} Treffer ({secs:.1f}s)")

    if jc.get("search_terms"):
        res.step("04", "Suche liefert Treffer", not search_bad,
                 ("ohne Treffer: " + ", ".join(search_bad)) if search_bad else f"{res.stats['suche_treffer']} Treffer für "
                 + ", ".join(jc["search_terms"]))

    # --- 2. Kategorien nicht leer ---------------------------------------
    cat_bad = []
    for path in jc.get("categories", []):
        r, secs, err = shop.get(sess, path)
        if err or r.status_code >= 400:
            res.add("HOCH", "Kategorie", f"Kategorie nicht erreichbar ({status_label(r, err)})", shop.url(path))
            cat_bad.append(path)
            continue
        n = len(soup(r.text).select(box))
        res.stats["kategorie_produkte"] += n
        if n == 0:
            cat_bad.append(path)
            res.add("HOCH", "Kategorie", "Kategorie zeigt keine Produkte", shop.url(path), "",
                    "Produktzuordnung, Sichtbarkeit im Verkaufskanal und Bestand prüfen.")
        else:
            res.ok("Kaufprozess & Usability", f"Kategorie {path}: {n} Produkte")

    if jc.get("categories"):
        res.step("03", "Kategorieseiten zeigen Produkte", not cat_bad,
                 ("leer/fehlerhaft: " + ", ".join(cat_bad)) if cat_bad else f"{len(jc['categories'])} Kategorien, "
                 f"{res.stats['kategorie_produkte']} Produkte auf Seite 1")

    # --- 3. Topseller-PDPs -----------------------------------------------
    buyable = []
    pdp = {"ok": 0, "preis": 0, "bilder": 0, "varianten": 0, "lieferbar": 0, "n": 0}
    img_sel = sel.get("product_images", "img[itemprop=image], .gallery-slider-image, .product-detail-media img")
    var_sel = sel.get("variants", ".product-detail-configurator input, .product-detail-configurator select, "
                                  ".product-detail-configurator-option")
    for p in jc.get("topseller", []):
        path, name = p["path"], p["name"]
        r, secs, err = shop.get(sess, path)
        url = shop.url(path)
        if err or r.status_code >= 400:
            res.add("KRITISCH", "Topseller", f"Topseller '{name}' nicht erreichbar ({status_label(r, err)})", url, "",
                    "Produkt deaktiviert/gelöscht? Sonst 301 auf Nachfolger einrichten.")
            continue
        doc = soup(r.text)
        offer = microdata_offer(doc)
        avail = offer.get("availability", "")
        pdp["n"] += 1
        pdp["ok"] += 1
        pdp["preis"] += bool(offer.get("price"))
        has_img = bool(doc.select(img_sel))
        pdp["bilder"] += has_img
        pdp["varianten"] += bool(doc.select(var_sel))
        pdp["lieferbar"] += (not avail or "instock" in avail.lower())
        if not has_img:
            res.add("HOCH", "Topseller", f"Topseller '{name}': keine Produktbilder gefunden", url, "",
                    "Bilder im Backend/Medien prüfen, Theme-Galerie testen.")
        if not offer.get("price"):
            res.add("HOCH", "Topseller", f"Topseller '{name}': kein Preis in den strukturierten Daten", url, "",
                    "Theme/Plugin prüfen – ohne Preis-Markup leidet Google-Sichtbarkeit (Händler-Box).")
        if avail and "instock" not in avail.lower():
            res.add("HOCH", "Bestand", f"Topseller '{name}' nicht lieferbar ({avail.rsplit('/', 1)[-1]})", url, "",
                    "Nachbestellung/Bestand prüfen, ggf. Alternativvariante prominent verlinken.")
        form = doc.select_one(sel.get("buy_form", "form#productDetailPageBuyProductForm"))
        if form is None:
            res.add("HOCH", "Topseller", f"Topseller '{name}': kein Warenkorb-Button", url, "",
                    "Produkt kaufbar? Abverkauf/Freigabe im Verkaufskanal prüfen.")
        elif not avail or "instock" in avail.lower():
            buyable.append((name, url, form))
            res.stats["topseller_lieferbar"] += 1
            res.ok("Sortiment & Bestand", f"Topseller {name}: {offer.get('price', '?')} {offer.get('priceCurrency', '')}, "
                   f"{avail.rsplit('/', 1)[-1] or 'Verfügbarkeit ?'}")

    n_ts = len(jc.get("topseller", []))
    if n_ts:
        res.step("05", "Produktseiten erreichbar mit Preis", pdp["ok"] == n_ts and pdp["preis"] == n_ts,
                 f"{pdp['ok']} von {n_ts} erreichbar, {pdp['preis']} mit Preis")
        res.step("06", "Produktbilder vorhanden", pdp["bilder"] == pdp["ok"] if pdp["ok"] else False,
                 f"{pdp['bilder']} von {pdp['ok']} Produktseiten mit Bildern")
        res.step("07", "Größen-/Variantenauswahl vorhanden", (pdp["varianten"] > 0) if pdp["ok"] else None,
                 f"{pdp['varianten']} von {pdp['ok']} Produktseiten mit Auswahl")
        # Ein Fehler zählt nur einmal: nicht erreichbare Topseller stehen schon in Schritt 05
        res.step("08", "Topseller lieferbar", pdp["lieferbar"] == pdp["ok"] if pdp["ok"] else None,
                 f"{pdp['lieferbar']} von {pdp['ok']} erreichbaren lieferbar"
                 + (f" ({n_ts - pdp['ok']} nicht erreichbar, siehe 05)" if pdp["ok"] < n_ts else ""))

    # Fallback: wenn kein Topseller kaufbar ist, nimm ersten Suchtreffer
    if not buyable:
        buyable = _find_buyable_from_search(shop, sess, jc, box, sel)

    # --- 4. Warenkorb + Checkout ----------------------------------------
    if not buyable:
        res.add("KRITISCH", "Kaufprozess", "Kein kaufbares Produkt gefunden – Warenkorb-Test unmöglich",
                shop.url(loc + "/"), "", "Shop manuell testen. Möglicherweise sind alle Produkte nicht kaufbar.")
        res.step("09", "In den Warenkorb legen", False, "kein kaufbares Produkt gefunden")
        return res
    _cart_flow(shop, res, buyable[0], sel)
    return res


def _find_buyable_from_search(shop, sess, jc, box, sel):
    terms = jc.get("search_terms") or ["merino"]
    r, _, err = shop.get(sess, f"{shop.locale}/search?search={terms[0]}")
    if err or not r.ok:
        return []
    for a in soup(r.text).select(f"{box} a[href]")[:10]:
        r2, _, err2 = shop.get(sess, a["href"])
        if r2 is not None and r2.ok:
            form = soup(r2.text).select_one(sel.get("buy_form"))
            if form is not None:
                return [("Suchtreffer", r2.url, form)]
    return []


def _cart_flow(shop: Shop, res: Result, item, sel):
    name, pdp_url, form = item
    sess = shop.session()  # frische Session = neuer, leerer Warenkorb
    loc = shop.locale
    # Session-Cookie holen
    shop.get(sess, pdp_url)

    data = []
    for inp in form.select("input[name]"):
        if inp.get("type") in ("radio", "checkbox") and not inp.has_attr("checked"):
            continue
        data.append((inp["name"], inp.get("value", "")))
    for s in form.select("select[name]"):
        opt = s.select_one("option[selected]") or s.select_one("option")
        data.append((s["name"], opt.get("value", "1") if opt else "1"))

    action = shop.url(form.get("action") or f"{loc}/checkout/line-item/add")
    try:
        r = sess.post(action, data=data, timeout=shop.timeout, allow_redirects=False,
                      headers={"Referer": pdp_url})
        add_status = r.status_code
    except Exception as e:  # noqa: BLE001
        res.add("KRITISCH", "Kaufprozess", "In-den-Warenkorb-Request fehlgeschlagen", action, str(e)[:200],
                "Sofort manuell testen und Agentur informieren.")
        res.step("09", "In den Warenkorb legen", False, "Request fehlgeschlagen")
        return
    if add_status >= 500:
        res.add("KRITISCH", "Kaufprozess", f"In den Warenkorb legen: Serverfehler HTTP {add_status}", pdp_url, "",
                "Sofort manuell testen und Agentur informieren.")
        res.step("09", "In den Warenkorb legen", False, f"Serverfehler HTTP {add_status}")
        return

    # Warenkorb prüfen
    r, secs, err = shop.get(sess, f"{loc}/checkout/cart")
    if err or r.status_code >= 400:
        res.add("KRITISCH", "Kaufprozess", f"Warenkorb nicht erreichbar ({status_label(r, err)})",
                shop.url(f"{loc}/checkout/cart"))
        res.step("10", "Warenkorb zeigt Produkt und Summe", False, status_label(r, err))
        return
    cdoc = soup(r.text)
    items = cdoc.select(sel.get("cart_item", ".line-item-product"))
    if not items:
        res.add("KRITISCH", "Kaufprozess", f"Produkt landet nicht im Warenkorb ('{name}')", pdp_url,
                f"Add-Request HTTP {add_status}, Warenkorb leer.",
                "Kaufprozess manuell testen (Desktop + Mobil), Agentur sofort informieren.")
        res.step("09", "In den Warenkorb legen", False, "Produkt landet nicht im Warenkorb")
        return
    res.ok("Kaufprozess & Usability", f"Warenkorb: Produkt '{name}' hinzugefügt ({secs:.1f}s)")
    res.stats["warenkorb_ok"] = 1
    res.step("09", "In den Warenkorb legen", True, f"„{name}“ hinzugefügt")
    total = cdoc.select_one(sel.get("cart_total", ".checkout-aside-summary-total, .summary-total, .checkout-aside-summary-value"))
    res.step("10", "Warenkorb zeigt Produkt und Summe", True if total else None,
             ("Summe " + " ".join(total.get_text(" ", strip=True).split())[:30]) if total else "Produkt da, Summe nicht erkannt")
    alerts = [a.get_text(" ", strip=True) for a in cdoc.select(".alert-danger, .alert-warning")]
    if alerts:
        res.add("MITTEL", "Kaufprozess", "Warnhinweis im Warenkorb", shop.url(f"{loc}/checkout/cart"),
                " | ".join(alerts)[:300], "Hinweis prüfen (z. B. Versandart/Zahlart nicht verfügbar).")

    # Checkout als Gast
    r, secs, err = shop.get(sess, f"{loc}/checkout/confirm")
    if err or r.status_code >= 400:
        res.add("KRITISCH", "Kaufprozess", f"Checkout nicht erreichbar ({status_label(r, err)})",
                shop.url(f"{loc}/checkout/confirm"), "", "Sofort manuell testen, Agentur informieren.")
        res.step("11", "Checkout als Gast erreichbar", False, status_label(r, err))
    else:
        final = r.url
        rdoc = soup(r.text)
        if "/checkout/register" in final:
            if rdoc.select_one(sel.get("guest_option", "[name=guest]")) is None:
                res.add("HOCH", "Kaufprozess", "Gastbestellung im Checkout nicht (mehr) angeboten", final, "",
                        "Shopware-Einstellung 'Gastbestellung' prüfen – Pflicht-Registrierung kostet Conversion.")
                res.step("11", "Checkout als Gast erreichbar", False, "keine Gastoption")
            else:
                res.ok("Kaufprozess & Usability", f"Checkout-Registrierung mit Gastoption erreichbar ({secs:.1f}s)")
                res.stats["checkout_ok"] = 1
                res.step("11", "Checkout als Gast erreichbar", True, f"Registrierung mit Gastoption ({secs:.1f} s)")
        elif "/checkout/confirm" in final:
            res.ok("Kaufprozess & Usability", "Checkout-Bestätigungsseite erreichbar")
            res.stats["checkout_ok"] = 1
            res.step("11", "Checkout als Gast erreichbar", True, "Bestätigungsseite erreichbar")
        else:
            res.add("HOCH", "Kaufprozess", "Checkout leitet unerwartet weiter", final,
                    "Erwartet: /checkout/register", "Manuell testen.")
            res.step("11", "Checkout als Gast erreichbar", False, "unerwartete Weiterleitung")

    # Aufräumen: Positionen löschen (best effort)
    ids = set()
    for el in items:
        for f in el.select("form[action*='line-item/delete']"):
            ids.add(f["action"])
    if not ids:
        for m in re.finditer(r"lineItems\[([0-9a-f]{32})\]\[id\]", str(form)):
            ids.add(f"{loc}/checkout/line-item/delete/{m.group(1)}")
    for a in ids:
        try:
            sess.post(shop.url(a), timeout=shop.timeout, allow_redirects=False)
        except Exception:  # noqa: BLE001
            pass
