"""Weitere Schritte des Kaufwegs (stündlich, ohne Browser, legt nichts im Shop an):
27 Filter · 28 Sortierung · 29 Suche ohne Treffer · 30 Suchvorschläge · 31 Variantenwechsel ·
32 Beschreibung/Lieferzeit/Größentabelle · 36 Kasse (zurückgestellt) · 37 Formulare ·
38/39 Kaufweg in weiteren Ländern (AT, CH): Kategorie → Produkt → Warenkorb → wieder leeren.
"""
from __future__ import annotations

import json
import re
from urllib.parse import quote, urljoin

from .core import Result, Shop, microdata_offer, soup, status_label

PREIS_RE = re.compile(r"(\d{1,3}(?:[.’']\d{3})*[.,]\d{2})")


def _zahl(txt: str):
    m = PREIS_RE.findall(txt or "")
    if not m:
        return None
    s = m[-1].replace("’", "").replace("'", "")
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def _hrefs(doc, box):
    out = []
    for b in doc.select(box):
        a = b.select_one("a[href]")
        if a is not None:
            out.append(a["href"].split("?")[0])
    return out


def run(shop: Shop) -> Result:
    res = Result("kaufprozess")
    jc = shop.cfg.get("journey", {})
    kc = shop.cfg.get("kaufprozess") or {}
    sel = jc.get("selectors", {})
    box = sel.get("product_box", ".product-box")
    sess = shop.session()
    loc = shop.locale
    kats = [k["path"] for k in (jc.get("testartikel") or [])] or [c if isinstance(c, str) else c["path"] for c in jc.get("categories", [])]
    kat = kats[0] if kats else None

    # --- 27 Filter + 28 Sortierung ---------------------------------------
    if kat:
        r, _, err = shop.get(sess, kat)
        if r is None or not r.ok:
            res.step("27", "Filter grenzt die Produktliste ein", None, f"Kategorie nicht abrufbar ({status_label(r, err)})")
        else:
            doc = soup(r.text)
            basis = _hrefs(doc, box)
            gruppen = []
            for g in doc.select(".filter-multi-select-properties, .filter-multi-select"):
                try:
                    name = json.loads(g.get("data-filter-property-select-options") or "{}").get("propertyName", "")
                except ValueError:
                    name = ""
                opts = [(i.get("value"), i.get("id")) for i in g.select("input[type=checkbox]") if i.get("value") and not i.has_attr("disabled")]
                if opts:
                    gruppen.append((name or "Filter", g, opts))
            if not gruppen:
                res.step("27", "Filter grenzt die Produktliste ein", False, "kein Filter auf der Kategorieseite gefunden")
                res.add("HOCH", "Kaufprozess", "Kategorie hat keine Filter", shop.url(kat), "",
                        "Filter (Größe, Farbe …) im Listing prüfen: ohne Filter finden Kunden ihre Größe nicht.")
            else:
                # bevorzugt ein Filter, der wirklich eingrenzt (nicht „Größe“, die fast alle Artikel haben)
                gruppen.sort(key=lambda g: (g[0].lower().startswith(("gr", "geschlecht")), g[0]))
                ok, det = False, ""
                for name, g, opts in gruppen[:3]:
                    wert, oid = opts[min(1, len(opts) - 1)]
                    lbl = g.select_one(f'label[for="{oid}"]')
                    lbl = " ".join(lbl.get_text(" ", strip=True).split()) if lbl else wert[:8]
                    r2, _, e2 = shop.get(sess, f"{kat}?properties={wert}")
                    gef = _hrefs(soup(r2.text), box) if r2 is not None and r2.ok else []
                    if gef and gef != basis:
                        ok, det = True, f"{len(gruppen)} Filter vorhanden · „{name}: {lbl}“ zeigt {len(gef)} passende Artikel"
                        break
                    det = f"„{name}: {lbl}“ → {status_label(r2, e2) if not gef else 'Liste unverändert'}"
                res.step("27", "Filter grenzt die Produktliste ein", ok, det)
                if not ok:
                    res.add("HOCH", "Kaufprozess", "Filter ändert die Produktliste nicht", shop.url(kat), det,
                            "Filter im Browser testen. Agentur: Listing-Filter/Elasticsearch prüfen.")
            # Sortierung
            opts = [o.get("value") for o in doc.select("select.sorting option, [name=order] option")]
            if "price-asc" not in opts:
                res.step("28", "Sortierung nach Preis stimmt", None, "keine Sortierung „Preis aufsteigend“ gefunden")
            else:
                r3, _, e3 = shop.get(sess, f"{kat}?order=price-asc")
                preise = []
                if r3 is not None and r3.ok:
                    for b in soup(r3.text).select(box)[:12]:
                        p = b.select_one(".product-price")
                        md = b.select_one('[itemprop="price"]')
                        v = None
                        if md is not None and md.get("content"):
                            try:
                                v = float(md["content"])
                            except ValueError:
                                v = None
                        if v is None and p is not None:
                            # Verkaufspreis = kleinster Betrag in der Preiszeile (Streichpreis ist höher)
                            ws = [x for x in (_zahl(t) for t in PREIS_RE.findall(p.get_text(" "))) if x is not None]
                            v = min(ws) if ws else None
                        if v is not None:
                            preise.append(v)
                sortiert = len(preise) >= 3 and all(a <= b + 0.001 for a, b in zip(preise, preise[1:]))
                res.step("28", "Sortierung nach Preis stimmt", sortiert if len(preise) >= 3 else None,
                         (f"{len(opts)} Sortierungen · aufsteigend: " + " ≤ ".join(f"{p:.0f}" for p in preise[:6]))
                         if len(preise) >= 3 else f"Preise nicht lesbar ({status_label(r3, e3)})")
                if len(preise) >= 3 and not sortiert:
                    res.add("MITTEL", "Kaufprozess", "Sortierung „Preis aufsteigend“ sortiert nicht richtig", shop.url(f"{kat}?order=price-asc"),
                            "Reihenfolge: " + ", ".join(f"{p:.2f}" for p in preise[:10]), "Sortierung im Listing prüfen (Agentur).")

    # --- 29 Suche ohne Treffer -------------------------------------------
    r, _, err = shop.get(sess, f"{loc}/search?search={kc.get('unsinn_suchbegriff', 'xqzvk7391')}")
    if r is None or r.status_code >= 400:
        res.step("29", "Suche ohne Treffer zeigt eine saubere Seite", False, status_label(r, err))
        res.add("HOCH", "Suche", f"Suche ohne Treffer liefert Fehlerseite ({status_label(r, err)})", shop.url(f"{loc}/search"), "",
                "Suchseite für unbekannte Begriffe prüfen (Agentur).")
    else:
        d = soup(r.text)
        n = len(d.select(box))
        hat_feld = d.select_one("input[type=search], input[name=search]") is not None
        res.step("29", "Suche ohne Treffer zeigt eine saubere Seite", n == 0 and hat_feld,
                 "Seite lädt, 0 Treffer, Suchfeld bleibt nutzbar" if n == 0 and hat_feld else f"{n} Treffer für Unsinn-Begriff")

    # --- 30 Suchvorschläge -----------------------------------------------
    term = (jc.get("search_terms") or ["merino"])[0]
    r, _, err = shop.get(sess, f"{loc}/suggest?search={quote(term)}", headers={"X-Requested-With": "XMLHttpRequest"})
    n = r.text.count("search-suggest-product") if r is not None and r.ok else 0
    res.step("30", "Suchvorschläge beim Tippen", n > 0, f"{n} Vorschläge für „{term}“" if n else f"keine Vorschläge ({status_label(r, err)})")
    if not n:
        res.add("MITTEL", "Suche", f"Suchvorschläge liefern nichts für „{term}“", shop.url(f"{loc}/suggest?search={term}"), "",
                "Suchvorschläge (Suggest) im Browser testen; Suchindex prüfen.")

    # --- 31 Variantenwechsel + 32 PDP-Inhalte ----------------------------
    from .journey import testartikel
    artikel = [t for t in testartikel(shop, sess) if not t.get("fehler")]
    if artikel:
        t = artikel[0]
        doc = t["doc"]
        form = doc.select_one("form[data-variant-switch]")
        gruppen = {}
        for i in doc.select(".product-detail-configurator input[type=radio]"):
            gruppen.setdefault(i.get("name"), []).append(i)
        if form is None or not gruppen:
            res.step("31", "Variante wechseln (andere Größe/Farbe)", None, f"{t['name']}: keine wählbaren Varianten")
        else:
            try:
                url = json.loads(form.get("data-variant-switch-options") or "{}").get("url", "")
            except ValueError:
                url = ""
            aktuell = {n: next((i.get("value") for i in ins if i.has_attr("checked")), ins[0].get("value")) for n, ins in gruppen.items()}
            # letzte Gruppe (meist Größe): auf eine andere, kombinierbare Option wechseln
            gname = list(gruppen)[-1]
            andere = [i for i in gruppen[gname] if not i.has_attr("checked") and "is-combinable" in (i.get("class") or [])] \
                or [i for i in gruppen[gname] if not i.has_attr("checked")]
            if not url or not andere:
                res.step("31", "Variante wechseln (andere Größe/Farbe)", None, "nur eine Variante vorhanden")
            else:
                ziel = dict(aktuell, **{gname: andere[0].get("value")})
                r, _, err = shop.get(sess, f"{url}?options={quote(json.dumps(ziel, separators=(',', ':')))}&switched={gname}",
                                     headers={"X-Requested-With": "XMLHttpRequest"})
                neu = ""
                try:
                    neu = r.json().get("url", "") if r is not None and r.ok else ""
                except ValueError:
                    neu = ""
                r2, _, e2 = shop.get(sess, neu) if neu else (None, 0, "keine Ziel-URL")
                preis = microdata_offer(soup(r2.text)).get("price") if r2 is not None and r2.ok else None
                ok = bool(neu) and neu.rstrip("/") != t["url"].rstrip("/") and bool(preis)
                lbl = doc.select_one(f'label[for="{andere[0].get("id")}"]')
                lbl = (lbl.get("title") or lbl.get_text(" ", strip=True)) if lbl else "andere Variante"
                res.step("31", "Variante wechseln (andere Größe/Farbe)", ok,
                         f"Wechsel auf „{lbl}“ lädt eigene Seite mit Preis {preis}" if ok
                         else f"Wechsel auf „{lbl}“ fehlgeschlagen ({status_label(r2, e2) if neu else status_label(r, err)})")
                if not ok:
                    res.add("HOCH", "Kaufprozess", f"Variantenwechsel funktioniert nicht bei {t['name']}", t["url"],
                            f"gewählt: {lbl}", "Größe/Farbe auf der Produktseite im Browser wechseln. Agentur: Varianten-Konfigurator prüfen.")
        # 32: Inhalte der Produktseite
        desc = doc.select_one(".product-detail-description-text, [itemprop=description]")
        dlen = len(" ".join(desc.get_text(" ", strip=True).split())) if desc else 0
        liefer = doc.select_one(".delivery-information, .product-detail-delivery-information")
        liefer = " ".join(liefer.get_text(" ", strip=True).split())[:40] if liefer else ""
        groesse = any(re.search(r"größentabelle|groessentabelle|size.?guide", (a.get_text(" ") + " " + (a.get("href") or "")), re.I)
                      for a in (doc.select_one("main") or doc).select("a, button"))
        fehlt = [n for n, v in (("Beschreibung", dlen >= 100), ("Lieferzeit", bool(liefer)), ("Größentabelle auf der Produktseite (nur im Footer verlinkt)", groesse)) if not v]
        res.step("32", "Beschreibung, Lieferzeit und Größentabelle", "hinweis" if fehlt else True,
                 ("fehlt: " + ", ".join(fehlt)) if fehlt else f"Beschreibung {dlen} Zeichen · „{liefer}“ · Größentabelle verlinkt")
        if fehlt:
            res.add("NIEDRIG", "Kaufprozess", f"Produktseite ohne {', '.join(fehlt)} ({t['name']})", t["url"], "",
                    "Größentabelle direkt bei der Größenauswahl verlinken: weniger Unsicherheit, weniger Retouren. Produktdaten bzw. Template ergänzen.")

    # --- 36 Kasse: bewusst zurückgestellt --------------------------------
    res.step("36", "Kasse: Adresse, Versand- und Zahlarten", None,
             "zurückgestellt bis Januar: der Test müsste bei jedem Lauf einen Gast-Kunden im Shop anlegen")

    # --- 37 Formulare vorhanden ------------------------------------------
    fehlt = []
    r, _, err = shop.get(sess, f"{loc}/account/login")
    d = soup(r.text) if r is not None and r.ok else None
    if d is None:
        fehlt.append(f"Login-Seite ({status_label(r, err)})")
    else:
        if d.select_one('form[action*="account/login"] input[type=password]') is None:
            fehlt.append("Login-Formular")
        if d.select_one('form[action*="account/register"] input[name=email]') is None:
            fehlt.append("Registrierung")
    r, _, err = shop.get(sess, loc + "/")
    if r is None or not r.ok or soup(r.text).select_one('form[action*="newsletter"] input[type=email]') is None:
        fehlt.append("Newsletter-Anmeldung auf der Startseite")
    r, _, err = shop.get(sess, f"{loc}/account/recover")
    if r is None or not r.ok or soup(r.text).select_one('form[action*="account/recover"]') is None:
        fehlt.append("Passwort vergessen")
    res.step("37", "Login, Registrierung, Passwort, Newsletter: Formulare da", not fehlt,
             ("fehlt: " + ", ".join(fehlt)) if fehlt else "alle 4 Formulare vorhanden (nicht abgeschickt)")
    if fehlt:
        res.add("HOCH", "Kaufprozess", "Formular fehlt: " + ", ".join(fehlt), shop.url(f"{loc}/account/login"), "",
                "Seite im Browser öffnen; Theme/Plugin-Update prüfen.")

    # --- 38/39 Kaufweg in weiteren Ländern -------------------------------
    for nr, land in (("38", kc.get("laender", {}).get("at", {"locale": "/at-de", "waehrung": "EUR", "name": "Österreich"})),
                     ("39", kc.get("laender", {}).get("ch", {"locale": "/ch-de", "waehrung": "CHF", "name": "Schweiz"}))):
        name = f"Kaufweg {land['name']}"
        try:
            ok, det = _kaufweg(shop, land, kat, box, sel)
        except Exception as e:  # noqa: BLE001
            ok, det = None, f"Test abgebrochen: {type(e).__name__}: {e}"[:150]
        res.step(nr, name, ok, det)
        if ok is False:
            res.add("KRITISCH", "Kaufprozess", f"{name}: {det}", shop.url(land["locale"] + "/"), "",
                    f"Im Shop {land['name']} selbst testen (Produkt in den Warenkorb). Verkaufskanal/Währung/Preise prüfen.")
    return res


def _kaufweg(shop: Shop, land: dict, kat: str | None, box: str, sel: dict):
    """Kategorie → erster kaufbarer Artikel → Preis in richtiger Währung → Warenkorb → wieder leeren."""
    loc = land["locale"]
    sess = shop.session()
    pfad = (kat or shop.locale + "/").replace(shop.locale, loc, 1)
    r, _, err = shop.get(sess, pfad)
    if r is None or not r.ok:
        return False, f"Kategorie {pfad} nicht erreichbar ({status_label(r, err)})"
    links = []
    for b in soup(r.text).select(box):
        a = b.select_one("a[href]")
        if a is not None:
            u = urljoin(shop.base + "/", a["href"]).split("?")[0]
            if u not in links:
                links.append(u)
    if not links:
        return False, f"Kategorie {pfad} zeigt keine Produkte"
    for u in links[:6]:
        r2, _, e2 = shop.get(sess, u)
        if r2 is None or not r2.ok:
            continue
        d = soup(r2.text)
        offer = microdata_offer(d)
        form = d.select_one(sel.get("buy_form", "form#productDetailPageBuyProductForm"))
        avail = offer.get("availability", "")
        if form is None or (avail and "instock" not in avail.lower()):
            continue
        if not offer.get("price"):
            return False, f"Produktseite ohne Preis ({u.replace(shop.base, '')})"
        if offer.get("priceCurrency") and offer["priceCurrency"] != land["waehrung"]:
            return False, f"falsche Währung {offer['priceCurrency']} statt {land['waehrung']} ({u.replace(shop.base, '')})"
        if shop.lesemodus:
            return True, f"Produkt mit Preis {offer.get('price')} {offer.get('priceCurrency', '')} und Kaufen-Button (Warenkorb im Lesemodus nicht getestet)"
        data = [(i["name"], i.get("value", "")) for i in form.select("input[name]")
                if not (i.get("type") in ("radio", "checkbox") and not i.has_attr("checked"))]
        sess.post(shop.url(form.get("action") or f"{loc}/checkout/line-item/add"), data=data, timeout=shop.timeout,
                  allow_redirects=False, headers={"Referer": u})
        rc, _, ec = shop.get(sess, f"{loc}/checkout/cart")
        if rc is None or not rc.ok:
            return False, f"Warenkorb nicht erreichbar ({status_label(rc, ec)})"
        cd = soup(rc.text)
        items = cd.select(sel.get("cart_item", ".line-item-product"))
        if not items:
            return False, "Produkt landet nicht im Warenkorb"
        txt = " ".join((cd.select_one(".checkout-aside-summary, .checkout-aside") or cd).get_text(" ").split())
        zeichen = "CHF" if land["waehrung"] == "CHF" else "€"
        # aufräumen
        ids = set(re.findall(r'data-line-item-remove-url="([^"]+)"', rc.text)) | \
            {f["action"] for f in cd.select("form[action*='line-item/delete']")}
        if not ids:
            ids = {f"{loc}/checkout/line-item/delete/{m}" for m in re.findall(r"lineItems\[([0-9a-f]{32})\]\[id\]", str(form))}
        for a in ids:
            try:
                sess.post(shop.url(a), timeout=shop.timeout, allow_redirects=False)
            except Exception:  # noqa: BLE001
                pass
        if zeichen not in txt:
            return False, f"Warenkorb zeigt keine Beträge in {zeichen}"
        return True, f"Artikel für {offer.get('price')} {offer.get('priceCurrency', '')} gekauft-fähig, Warenkorb in {zeichen}, wieder geleert"
    return None, "kein kaufbarer Artikel unter den ersten 6 der Kategorie"
