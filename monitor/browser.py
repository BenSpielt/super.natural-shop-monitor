"""Täglicher Test im echten Browser (Desktop + Mobil): JS-Fehler, Warenkorb-Klick, Ladezeit.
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
            ctx_args = {**ctx_args, "locale": "de-DE"}
            ctx_args["user_agent"] = ctx_args.get("user_agent", "") + " " + shop.ua
            ctx = browser.new_context(**ctx_args)
            ctx.route("**/*", lambda route: route.abort()
                      if any(h in (urlparse(route.request.url).hostname or "") for h in block)
                      else route.continue_())
            page = ctx.new_page()
            errors, failed = [], []
            page.on("pageerror", lambda e: errors.append(str(e)[:200]))
            page.on("console", lambda m: errors.append(m.text[:200]) if m.type == "error" else None)
            page.on("response", lambda r: failed.append(f"{r.status} {r.url[:120]}")
                    if r.status >= 400 and urlparse(r.url).hostname == shop_host else None)

            for path in bc.get("pages", []):
                errors.clear(); failed.clear()
                url = shop.url(path)
                try:
                    t0 = time.time()
                    page.goto(url, wait_until="load", timeout=45000)
                    load_s = time.time() - t0
                    closed = _dismiss_consent(page, bc)
                    if label == "Desktop" and not any(s[0] == "14" for s in res.steps):
                        res.step("14", "Cookie-Banner lässt sich schließen", True if closed else None,
                                 "„nur notwendige“ geklickt" if closed else "kein Banner gefunden")
                    lcp = (page.evaluate(LCP_JS) or 0) / 1000
                except Exception as e:  # noqa: BLE001
                    res.add("HOCH", "Browser", f"[{label}] Seite lädt nicht im Browser", url, str(e)[:200])
                    continue
                errs = [e for e in errors if not any(i in e.lower() for i in ignore)]
                res.stats["js_fehler"] = res.stats.get("js_fehler", 0) + len(errs)
                res.step("17", "Seiten ohne JavaScript-Fehler (Browser)", res.stats["js_fehler"] == 0,
                         f"{res.stats['js_fehler']} Fehler" if res.stats["js_fehler"] else "keine Fehler")
                if errs:
                    res.add("MITTEL", "Browser", f"[{label}] {len(errs)} JavaScript-Fehler", url,
                            " | ".join(dict.fromkeys(errs))[:400],
                            "An Agentur geben: JS-Fehler können Filter, Galerie oder Warenkorb lahmlegen.")
                if failed:
                    res.add("NIEDRIG", "Browser", f"[{label}] {len(failed)} fehlerhafte Ressourcen (4xx/5xx)", url,
                            " | ".join(dict.fromkeys(failed))[:400], "Fehlende Bilder/Skripte prüfen.")
                res.ok("Erreichbarkeit & Technik", f"[{label}] {path}: geladen in {load_s:.1f}s, LCP≈{lcp:.1f}s")

            _buy_test(shop, res, page, bc, label)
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


def _buy_test(shop, res, page, bc, label):
    pdp = bc.get("buy_test_pdp")
    if not pdp:
        return
    url = shop.url(pdp)
    try:
        page.goto(url, wait_until="load", timeout=45000)
        _dismiss_consent(page, bc)
        page.locator(".btn-buy").first.click(timeout=10000)
        page.wait_for_selector(".offcanvas.show .line-item-product, .offcanvas.show .line-item",
                               timeout=15000)
        res.ok("Kaufprozess & Usability", f"[{label}] Warenkorb-Button funktioniert (Offcanvas mit Produkt)")
        res.stats[f"atc_{label.lower()}"] = 1
        res.step("15" if label == "Desktop" else "16", f"Klick auf „In den Warenkorb“ im Browser ({label})", True,
                 "Warenkorb öffnet sich mit Produkt")
    except Exception as e:  # noqa: BLE001
        res.add("KRITISCH", "Kaufprozess", f"[{label}] Klick auf 'In den Warenkorb' funktioniert im Browser nicht",
                url, str(e)[:250],
                "Sofort selbst testen (Desktop + Handy). Häufig: JS-Fehler nach Plugin-/Theme-Update.")
        res.stats[f"atc_{label.lower()}"] = 0
        res.step("15" if label == "Desktop" else "16", f"Klick auf „In den Warenkorb“ im Browser ({label})", False,
                 str(e)[:120])
        try:
            page.screenshot(path=f"reports/buytest_fail_{label}.png", full_page=False)
        except Exception:  # noqa: BLE001
            pass
        return
    # Aufräumen
    try:
        page.goto(shop.url(f"{shop.locale}/checkout/cart"))
        for b in page.locator("form[action*='line-item/delete'] button").all():
            b.click(timeout=3000)
            page.wait_for_timeout(800)
    except Exception:  # noqa: BLE001
        pass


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
