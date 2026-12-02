"""Täglicher Test im echten Browser (Desktop + Mobil): Cookie-Banner, Menü, „Mehr laden“, Merkzettel,
Warenkorb legen/entfernen, JS-Fehler, Ladezeit. Schritte mit Endung d (Desktop) bzw. m (Mobil).
Tracking wird blockiert, damit GA4/Google Ads nicht verfälscht werden.
"""
from __future__ import annotations

import os
import time
from urllib.parse import urlparse

import requests

from .core import Result, Shop

LCP_JS = """
() => new Promise(resolve => {
  let v = 0;
  try {
    new PerformanceObserver(l => { for (const e of l.getEntries()) v = e.startTime; })
      .observe({type: 'largest-contentful-paint', buffered: true});
  } catch (e) {}
  setTimeout(() => resolve(v), 1500);
})
"""


def run(shop: Shop) -> Result:
    res = Result("browser")
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        res.add("INFO", "Browser", "Playwright nicht installiert – Browser-Test übersprungen")
        return res

    bc = shop.cfg.get("browser", {})
    block = tuple(bc.get("block_hosts", []))
    ignore = [s.lower() for s in bc.get("ignore_console", [])]
    shop_host = urlparse(shop.base).hostname

    # Testartikel wie in der Journey: erster lieferbarer Live-Artikel (Damen/Herren)
    try:
        from .journey import testartikel
        live = [t for t in testartikel(shop, shop.session()) if not t.get("fehler")]
    except Exception:  # noqa: BLE001
        live = []
    if live:
        bc = {**bc, "buy_test_pdp": live[0]["path"],
              "pages": list(bc.get("pages", [])) + [live[0]["path"]]}

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for label, ctx_args in (
            ("Desktop", {"viewport": {"width": 1366, "height": 900},
                         "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                       "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"}),
            ("Mobil", {**pw.devices["iPhone 13"]}),
        ):
            sfx = "d" if label == "Desktop" else "m"
            ctx_args = {**ctx_args, "locale": "de-DE"}
            ctx_args["user_agent"] = ctx_args.get("user_agent", "") + " " + shop.ua
            ctx = browser.new_context(**ctx_args)
            ctx.route("**/*", lambda route: route.abort()
                      if any(h in (urlparse(route.request.url).hostname or "") for h in block)
                      else route.continue_())
            page = ctx.new_page()
            page.set_default_timeout(15000)
            errors, failed = [], []
            page.on("pageerror", lambda e: errors.append(str(e)[:200]))
            page.on("console", lambda m: errors.append(m.text[:200]) if m.type == "error" else None)
            page.on("response", lambda r: failed.append(f"{r.status} {r.url[:120]}")
                    if r.status >= 400 and urlparse(r.url).hostname == shop_host else None)

            js_total, banner = 0, None
            for path in bc.get("pages", []):
                errors.clear(); failed.clear()
                url = shop.url(path)
                try:
                    t0 = time.time()
                    page.goto(url, wait_until="load", timeout=45000)
                    load_s = time.time() - t0
                    closed = _dismiss_consent(page, bc)
                    if banner is None:
                        banner = closed
                    lcp = (page.evaluate(LCP_JS) or 0) / 1000
                except Exception as e:  # noqa: BLE001
                    res.add("HOCH", "Browser", f"[{label}] Seite lädt nicht im Browser", url, str(e)[:200])
                    continue
                errs = [e for e in errors if not any(i in e.lower() for i in ignore)]
                js_total += len(errs)
                if errs:
                    res.add("MITTEL", "Browser", f"[{label}] {len(errs)} JavaScript-Fehler", url,
                            " | ".join(dict.fromkeys(errs))[:400],
                            "An Agentur geben: JS-Fehler können Filter, Galerie oder Warenkorb lahmlegen.")
                if failed:
                    res.add("NIEDRIG", "Browser", f"[{label}] {len(failed)} fehlerhafte Ressourcen (4xx/5xx)", url,
                            " | ".join(dict.fromkeys(failed))[:400], "Fehlende Bilder/Skripte prüfen.")
                res.ok("Erreichbarkeit & Technik", f"[{label}] {path}: geladen in {load_s:.1f}s, LCP≈{lcp:.1f}s")
            res.stats[f"js_fehler_{sfx}"] = js_total
            res.stats["js_fehler"] = res.stats.get("js_fehler", 0) + js_total
            res.step("14" + sfx, f"Cookie-Banner schließen ({label})", True if banner else None,
                     "Banner per „nur notwendige“ geschlossen" if banner else "kein Banner gefunden")
            res.step("17" + sfx, f"Keine JavaScript-Fehler ({label})", js_total == 0,
                     f"{js_total} Fehler auf {len(bc.get('pages', []))} Seiten" if js_total else "keine Fehler")

            _menu_test(shop, res, page, bc, label, sfx)
            _mehr_laden(shop, res, page, bc, label, sfx)
            _wishlist_test(shop, res, page, bc, label, sfx)
            _buy_test(shop, res, page, bc, label, sfx)
            ctx.close()
        browser.close()

    _pagespeed(shop, res)
    return res


def _dismiss_consent(page, bc):
    for txt in bc.get("consent_buttons", []):
        try:
            btn = page.get_by_role("button", name=txt, exact=False)
            if btn.count() and btn.first.is_visible():
                btn.first.click(timeout=2000)
                page.wait_for_timeout(500)
                return True
        except Exception:  # noqa: BLE001
            pass
    return False


def _fail(res, nr, name, label, url, err, titel, todo, sev="HOCH"):
    res.step(nr, f"{name} ({label})", False, str(err)[:120])
    res.add(sev, "Kaufprozess", f"[{label}] {titel}", url, str(err)[:250], todo)


def _menu_test(shop, res, page, bc, label, sfx):
    """22: Menü öffnet sich und führt zu einer Kategorie (Desktop: Hauptmenü, Mobil: Burger-Menü)."""
    url = shop.url(shop.locale + "/")
    nr, name = "22" + sfx, "Menü öffnet und führt zur Kategorie"
    try:
        page.goto(url, wait_until="load", timeout=45000)
        _dismiss_consent(page, bc)
        def sichtbare(sel):
            loc = page.locator(sel)
            return [loc.nth(i) for i in range(min(loc.count(), 80)) if loc.nth(i).is_visible()]
        kat_sel = "a[href*='/Bekleidung/']"
        if sfx == "m":
            page.locator(".nav-main-toggle-btn").first.click()
            page.wait_for_selector(".offcanvas.show a[href]", state="visible")
            for _ in range(3):  # Akkordeon aufklappen (Bekleidung → Damen …), bis echte Kategorie-Links sichtbar sind
                if sichtbare(".offcanvas.show " + kat_sel):
                    break
                tg = sichtbare(".offcanvas.show .js-offcanvas-accordion-toggle.collapsed")
                if not tg:
                    break
                tg[0].click()
                page.wait_for_timeout(700)
            sichtbar = sichtbare(".offcanvas.show " + kat_sel)
        else:
            tops = sichtbare(".main-navigation-menu a.main-navigation-link")
            if len(tops) < 2:
                raise RuntimeError(f"Hauptmenü zeigt nur {len(tops)} Einträge")
            for t in tops[1:4]:  # Hover/Klick auf Hauptpunkt öffnet das Flyout
                t.hover()
                page.wait_for_timeout(600)
                if sichtbare(".navigation-flyout " + kat_sel):
                    break
                if (t.get_attribute("href") or "") in ("#", ""):
                    t.click()
                    page.wait_for_timeout(600)
                    if sichtbare(".navigation-flyout " + kat_sel):
                        break
            sichtbar = sichtbare(".navigation-flyout " + kat_sel) or sichtbare(".main-navigation-menu " + kat_sel)
        if not sichtbar:
            raise RuntimeError("keine Kategorie im geöffneten Menü sichtbar")
        ziel = sichtbar[0]
        href = ziel.get_attribute("href") or ""
        ziel.click()
        page.wait_for_load_state("load")
        if page.locator(".product-box").count() == 0:
            raise RuntimeError(f"Klick auf {urlparse(href).path} zeigt keine Produkte")
        res.step(nr, f"{name} ({label})", True, f"{len(sichtbar)} Menü-Links sichtbar, Klick → {urlparse(page.url).path}")
    except Exception as e:  # noqa: BLE001
        _fail(res, nr, name, label, url, e, "Menü lässt sich nicht bedienen",
              "Selbst testen (Burger-Menü am Handy bzw. Hauptmenü am Desktop). Häufig: JS-Fehler oder Theme-Update.")


def _mehr_laden(shop, res, page, bc, label, sfx):
    """19: Klick auf „Mehr laden“ in einer Kategorie lädt weitere Artikel nach."""
    kats = (shop.cfg.get("journey") or {}).get("categories") or []
    if not kats:
        return
    path = kats[0]["path"] if isinstance(kats[0], dict) else kats[0]
    url = shop.url(path)
    nr, name = "19" + sfx, "„Mehr laden“ funktioniert"
    try:
        page.goto(url, wait_until="load", timeout=45000)
        _dismiss_consent(page, bc)
        btn = page.locator("button.load-more:visible, [data-load-more]:visible").first
        if btn.count() == 0:
            res.step(nr, f"{name} ({label})", None, "kein „Mehr laden“-Button in " + path)
            return
        vorher = page.locator(".product-box").count()
        btn.scroll_into_view_if_needed()
        btn.click()
        page.wait_for_function(f"document.querySelectorAll('.product-box').length > {vorher}", timeout=15000)
        nachher = page.locator(".product-box").count()
        res.step(nr, f"{name} ({label})", True, f"{vorher} → {nachher} Artikel nach Klick")
    except Exception as e:  # noqa: BLE001
        _fail(res, nr, name, label, url, e, "„Mehr laden“ lädt keine weiteren Artikel",
              "Kategorie öffnen und „Mehr laden“ klicken. Agentur: Listing-Plugin/JS prüfen.")


def _testartikel_url(shop, bc):
    pdp = bc.get("buy_test_pdp")
    return shop.url(pdp) if pdp else None


def _wishlist_test(shop, res, page, bc, label, sfx):
    """23: Merkzettel-Herz auf der Produktseite; 25: Merkzettel zeigt Artikel und Entfernen leert ihn."""
    url = _testartikel_url(shop, bc)
    if not url:
        return
    try:
        page.goto(url, wait_until="load", timeout=45000)
        _dismiss_consent(page, bc)
        btn = page.locator(".product-wishlist-action:visible").first
        btn.scroll_into_view_if_needed()
        btn.click()
        page.wait_for_selector(".product-wishlist-action.product-wishlist-added", state="attached")
        res.step("23" + sfx, f"Auf den Merkzettel legen ({label})", True, "Herz aktiv, Artikel gemerkt")
    except Exception as e:  # noqa: BLE001
        _fail(res, "23" + sfx, "Auf den Merkzettel legen", label, url, e, "Merkzettel-Herz auf der Produktseite funktioniert nicht",
              "Selbst testen: Herz auf der Produktseite anklicken. Agentur: Wishlist-Plugin/JS prüfen.", "MITTEL")
        return
    wl = shop.url(shop.locale + "/wishlist")
    try:
        page.goto(wl, wait_until="load", timeout=45000)
        page.wait_for_selector(".product-wishlist-btn-remove, .product-box", state="attached")
        if page.locator(".product-box").count() == 0:
            raise RuntimeError("Merkzettel-Seite zeigt den gemerkten Artikel nicht")
        page.locator(".product-wishlist-btn-remove:visible").first.click()
        page.wait_for_function("document.querySelectorAll('.product-wishlist-btn-remove').length === 0", timeout=15000)
        res.step("25" + sfx, f"Merkzettel zeigen und Artikel entfernen ({label})", True, "Artikel sichtbar, nach Entfernen leer")
    except Exception as e:  # noqa: BLE001
        _fail(res, "25" + sfx, "Merkzettel zeigen und Artikel entfernen", label, wl, e,
              "Merkzettel: Artikel wird nicht angezeigt oder lässt sich nicht entfernen",
              "Merkzettel-Seite selbst testen. Agentur: Wishlist-Plugin prüfen.", "MITTEL")


def _buy_test(shop, res, page, bc, label, sfx):
    """15: Klick auf „In den Warenkorb“; 24: Artikel im Warenkorb wieder entfernen."""
    url = _testartikel_url(shop, bc)
    if not url:
        return
    try:
        page.goto(url, wait_until="load", timeout=45000)
        _dismiss_consent(page, bc)
        page.locator(".btn-buy:visible").first.click(timeout=10000)
        page.wait_for_selector(".offcanvas.show .line-item-product, .offcanvas.show .line-item", timeout=15000)
        res.ok("Kaufprozess & Usability", f"[{label}] Warenkorb-Button funktioniert (Offcanvas mit Produkt)")
        res.stats[f"atc_{label.lower()}"] = 1
        res.step("15" + sfx, f"Klick auf „In den Warenkorb“ ({label})", True, "Warenkorb öffnet sich mit Produkt")
    except Exception as e:  # noqa: BLE001
        res.add("KRITISCH", "Kaufprozess", f"[{label}] Klick auf 'In den Warenkorb' funktioniert im Browser nicht",
                url, str(e)[:250],
                "Sofort selbst testen (Desktop + Handy). Häufig: JS-Fehler nach Plugin-/Theme-Update.")
        res.stats[f"atc_{label.lower()}"] = 0
        res.step("15" + sfx, f"Klick auf „In den Warenkorb“ ({label})", False, str(e)[:120])
        try:
            page.screenshot(path=f"reports/buytest_fail_{label}.png", full_page=False)
        except Exception:  # noqa: BLE001
            pass
        return
    cart = shop.url(f"{shop.locale}/checkout/cart")
    try:
        page.goto(cart, wait_until="load", timeout=45000)
        vorher = page.locator(".line-item-product, .line-item").count()
        btns = page.locator("form[action*='line-item/delete'] button, .line-item-remove-button")
        if btns.count() == 0:
            raise RuntimeError("kein Entfernen-Button im Warenkorb")
        for _ in range(min(btns.count(), 5)):
            page.locator("form[action*='line-item/delete'] button, .line-item-remove-button").first.click(timeout=5000)
            page.wait_for_load_state("load")
            page.wait_for_timeout(800)
        rest = page.locator(".line-item-product").count()
        if rest:
            raise RuntimeError(f"nach dem Entfernen noch {rest} Artikel im Warenkorb")
        res.step("24" + sfx, f"Artikel aus dem Warenkorb entfernen ({label})", True, f"{vorher} Position(en) entfernt, Warenkorb leer")
    except Exception as e:  # noqa: BLE001
        _fail(res, "24" + sfx, "Artikel aus dem Warenkorb entfernen", label, cart, e,
              "Artikel lässt sich im Warenkorb nicht entfernen",
              "Warenkorb selbst testen (Papierkorb/Entfernen). Agentur informieren.")


def _pagespeed(shop: Shop, res: Result):
    key = os.environ.get("PSI_API_KEY")
    pc = shop.cfg.get("pagespeed", {})
    if not key or not pc.get("urls"):
        res.ok("Performance", "PageSpeed Insights übersprungen (kein PSI_API_KEY)")
        return
    for path in pc["urls"]:
        url = shop.url(path)
        try:
            r = requests.get("https://www.googleapis.com/pagespeedonline/v5/runPagespeed",
                             params={"url": url, "strategy": "mobile", "key": key, "category": "performance"},
                             timeout=120)
            data = r.json()
        except Exception as e:  # noqa: BLE001
            res.add("INFO", "Core Web Vitals", "PageSpeed-Abfrage fehlgeschlagen", url, str(e)[:150])
            continue
        m = (data.get("loadingExperience") or {}).get("metrics") or {}
        src = "Felddaten (echte Nutzer, 28 Tage)"
        lcp = m.get("LARGEST_CONTENTFUL_PAINT_MS", {}).get("percentile")
        inp = m.get("INTERACTION_TO_NEXT_PAINT", {}).get("percentile")
        cls = m.get("CUMULATIVE_LAYOUT_SHIFT_SCORE", {}).get("percentile")
        if lcp is None:  # keine Felddaten -> Labordaten
            src = "Labordaten (Lighthouse)"
            a = (data.get("lighthouseResult") or {}).get("audits", {})
            lcp = (a.get("largest-contentful-paint") or {}).get("numericValue")
            cls_v = (a.get("cumulative-layout-shift") or {}).get("numericValue")
            cls = cls_v * 100 if cls_v is not None else None
        if path == pc["urls"][0] and "cwv_lcp_s" not in res.stats:
            if lcp is not None:
                res.stats["cwv_lcp_s"] = round(lcp / 1000, 2)
            if inp is not None:
                res.stats["cwv_inp_ms"] = inp
            if cls is not None:
                res.stats["cwv_cls"] = round(cls / 100, 3)
        bad = []
        if lcp is not None and lcp / 1000 > pc.get("lcp_s", 2.5):
            bad.append(f"LCP {lcp / 1000:.1f}s")
        if inp is not None and inp > pc.get("inp_ms", 200):
            bad.append(f"INP {inp}ms")
        if cls is not None and cls / 100 > pc.get("cls", 0.1):
            bad.append(f"CLS {cls / 100:.2f}")
        if bad:
            res.add("MITTEL", "Core Web Vitals", "Mobil nicht im grünen Bereich: " + ", ".join(bad), url, src,
                    "Bilder (WebP/AVIF, feste Maße), Skripte/Plugins reduzieren. Mit Agentur priorisieren.")
        else:
            res.ok("Performance", f"Core Web Vitals ok: {path} ({src})")
