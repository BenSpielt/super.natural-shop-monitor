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
            sparen = [False]
            ctx.route("**/*", lambda route: route.abort()
                      if any(h in (urlparse(route.request.url).hostname or "") for h in block)
                      or (sparen[0] and route.request.resource_type in ("image", "media", "font"))
                      else route.continue_())
            page = ctx.new_page()
            page.set_default_timeout(15000)
            errors, failed = [], []
            page.on("pageerror", lambda e: errors.append(str(e)[:200]))
            page.on("console", lambda m: errors.append(m.text[:200]) if m.type == "error"
                    and not any(x in m.text for x in ("Failed to load resource", "net::ERR", "ERR_FAILED", "ERR_BLOCKED")) else None)
            page.on("response", lambda r: failed.append(f"{r.status} {r.url[:120]}")
                    if r.status >= 400 and urlparse(r.url).hostname == shop_host else None)

            js_total, banner = 0, None
            gewicht = [0]
            page.on("response", lambda r: gewicht.__setitem__(0, gewicht[0] + int(r.headers.get("content-length") or 0)))
            mess = []   # (pfad, lcp_s, mb, überbreite_px, kleine_tippflächen)
            for path in bc.get("pages", []):
                errors.clear(); failed.clear()
                url = shop.url(path)
                try:
                    gewicht[0] = 0
                    t0 = time.time()
                    _gehe(page, url, bc)
                    load_s = time.time() - t0
                    closed = _dismiss_consent(page, bc)
                    if banner is None:
                        banner = closed
                    lcp = (page.evaluate(LCP_JS) or 0) / 1000
                    extra = page.evaluate(LAYOUT_JS) or {}
                    mess.append((path, lcp, gewicht[0] / 1e6, extra.get("ueber", 0), extra.get("klein", 0)))
                except Geblockt:
                    res.stats["browser_geblockt"] = res.stats.get("browser_geblockt", 0) + 1
                    continue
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
            res.step("17" + sfx, f"Keine JavaScript-Fehler ({label})", js_total == 0,
                     f"{js_total} Fehler auf {len(bc.get('pages', []))} Seiten" if js_total else "keine Fehler")

            _messwerte(shop, res, bc, label, sfx, mess)
            if sfx == "d":
                _a11y(shop, res, page, bc)
            sparen[0] = True
            for test, nrs in ((_menu_test, ("22",)), (_mehr_laden, ("19",)), (_wishlist_test, ("23", "25")), (_buy_test, ("15", "24"))):
                vorher = len(res.findings)
                test(shop, res, page, bc, label, sfx)
                # Klicktests können am Bot-Schutz oder an Ladezeiten scheitern: ein Fehler zählt erst nach dem zweiten Versuch
                if any(st[0] in {n + sfx for n in nrs} and st[2] is False for st in res.steps):
                    del res.findings[vorher:]
                    page.wait_for_timeout(int(1000 * bc.get("wiederholung_warten_s", 25)))
                    test(shop, res, page, bc, label, sfx)
                    for i, st in enumerate(res.steps):
                        if st[0] in {n + sfx for n in nrs} and st[2] is False:
                            res.steps[i] = (st[0], st[1], st[2], (st[3] + " (auch im 2. Versuch)")[:300])
            ctx.close()
            if sfx == "d":
                time.sleep(bc.get("pause_zwischen_geraeten_s", 40))
        try:
            _consent_test(browser, shop, res, bc)
        except Exception as e:  # noqa: BLE001
            res.check("R05", None, f"Test abgebrochen: {type(e).__name__}: {e}"[:160])
        browser.close()

    if res.stats.get("browser_geblockt"):
        res.add("MITTEL", "Monitor", f"Bot-Schutz des Shops hat den Browser-Test {res.stats['browser_geblockt']}-mal ausgesperrt (HTTP 403)",
                shop.base, "Betroffene Schritte stehen als „nicht prüfbar“ im Prüfkatalog. Der Shop zeigt dann eine Wartungsseite.",
                "Hosting/Agentur bitten, im Azure Application Gateway (WAF) den User-Agent „SuperNatural-ShopMonitor“ freizugeben.")
    _pagespeed(shop, res, bc)
    return res


LAYOUT_JS = """
() => {
  const w = window.innerWidth;
  const ueber = Math.max(0, document.documentElement.scrollWidth - w);
  let klein = 0;
  for (const e of document.querySelectorAll('a[href], button')) {
    const r = e.getBoundingClientRect();
    if (r.width === 0 || r.height === 0 || r.top > 3000 || r.bottom < 0) continue;
    const st = getComputedStyle(e);
    if (st.visibility === 'hidden' || st.display === 'none') continue;
    if (r.width < 24 || r.height < 24) klein++;
  }
  return {ueber, klein};
}
"""

TRACKER = ("google-analytics.com", "analytics.google.com", "doubleclick.net", "googleadservices.com", "googlesyndication.com",
           "facebook.com/tr", "connect.facebook.net", "tiktok.com", "pinterest.com", "pinimg.com/ct", "hotjar.com", "clarity.ms",
           "bing.com/action", "bat.bing.com", "klaviyo.com", "criteo.", "awin1.com", "snapchat.com", "linkedin.com/px")
TRACK_COOKIES = ("_ga", "_gid", "_gcl_", "_fbp", "_fbc", "_ttp", "_uetsid", "_uetvid", "_hj", "_clck", "_pin_")


def _messwerte(shop, res, bc, label, sfx, mess):
    """Ladezeit (LCP im Testbrowser), Seitengewicht, Querscrollen und kleine Tipp-Flächen je Gerät."""
    if not mess:
        return
    name = lambda p: "Startseite" if p.rstrip("/") == shop.locale.rstrip("/") else p.rstrip("/").rsplit("/", 1)[-1][:28]
    lcp_max = max(m[1] for m in mess)
    key = "lcp_desktop_s" if sfx == "d" else "lcp_mobil_s"
    res.stats[key] = round(lcp_max, 2)
    gut, schlecht = bc.get("lcp_gut_s", 2.5), bc.get("lcp_schlecht_s", 4.0)
    det = " · ".join(f"{name(m[0])} {m[1]:.1f} s" for m in mess)
    res.check("G04" if sfx == "d" else "G05", True if lcp_max <= gut else "hinweis" if lcp_max <= schlecht else False,
              det + f" (Ziel ≤ {gut} s, Messung im Testbrowser)")
    if lcp_max > schlecht:
        lang = max(mess, key=lambda m: m[1])
        res.add("MITTEL", "Performance", f"[{label}] Seite baut sich langsam auf ({lang[1]:.1f} s bis zum größten Element)",
                shop.url(lang[0]), det, "Großes Bild/Slider oben optimieren (Format, Größe, Vorladen), Skripte reduzieren. Mit Agentur priorisieren.")
    mb_max = max(m[2] for m in mess)
    if sfx == "m":
        res.stats["seitengewicht_mb"] = round(mb_max, 2)
        grenze = bc.get("seitengewicht_max_mb", 4)
        res.check("G06", True if mb_max <= grenze else "hinweis",
                  " · ".join(f"{name(m[0])} {m[2]:.1f} MB" for m in mess) + f" (mobil, Richtwert ≤ {grenze} MB)")
        if mb_max > grenze:
            schwer = max(mess, key=lambda m: m[2])
            res.add("NIEDRIG", "Performance", f"Schwere Seite mobil: {schwer[2]:.1f} MB", shop.url(schwer[0]),
                    " · ".join(f"{name(m[0])} {m[2]:.1f} MB" for m in mess), "Bilder komprimieren/nachladen (Lazy Loading), ungenutzte Skripte entfernen.")
        breit = [m for m in mess if m[3] > 5]
        res.check("U03", not breit, ("Querscrollen auf: " + ", ".join(f"{name(m[0])} (+{m[3]} px)" for m in breit)) if breit
                  else f"{len(mess)} Seiten passen aufs iPhone-Display")
        if breit:
            res.add("MITTEL", "Browser", f"Seite ist am Handy breiter als das Display ({name(breit[0][0])}, +{breit[0][3]} px)",
                    shop.url(breit[0][0]), ", ".join(f"{name(m[0])} +{m[3]} px" for m in breit),
                    "Am Handy öffnen und seitlich wischen: ein Element ragt heraus (oft Tabelle, Slider oder Bild). Agentur.",
                    theme="Kaufprozess & Usability")
        kl = max(m[4] for m in mess)
        res.check("U06", True if kl <= bc.get("kleine_tippflaechen_max", 15) else "hinweis",
                  " · ".join(f"{name(m[0])}: {m[4]}" for m in mess) + " Links/Buttons kleiner als 24 px")


def _a11y(shop, res, page, bc):
    """Automatischer Barrierefreiheits-Basischeck mit axe-core (findet nur einen Teil der Probleme)."""
    try:
        src = requests.get(bc.get("axe_url", "https://cdn.jsdelivr.net/npm/axe-core@4/axe.min.js"), timeout=30).text
        if "axe" not in src[:2000]:
            raise RuntimeError("axe-core nicht ladbar")
    except Exception as e:  # noqa: BLE001
        res.check("U04", None, f"Prüfwerkzeug nicht ladbar: {type(e).__name__}")
        return
    funde, seiten = {}, 0
    for path in bc.get("pages", []):
        try:
            _gehe(page, shop.url(path), bc)
            _dismiss_consent(page, bc)
            page.evaluate(src)
            out = page.evaluate("""async () => {
              const r = await axe.run(document, {runOnly: {type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21aa']}, resultTypes: ['violations']});
              return r.violations.filter(v => ['critical', 'serious'].includes(v.impact)).map(v => ({id: v.id, help: v.help, impact: v.impact, n: v.nodes.length}));
            }""")
            seiten += 1
            for v in out:
                f = funde.setdefault(v["id"], {"help": v["help"], "impact": v["impact"], "n": 0, "seiten": 0})
                f["n"] += v["n"]; f["seiten"] += 1
        except Exception:  # noqa: BLE001
            continue
    if not seiten:
        res.check("U04", None, "keine Seite prüfbar")
        return
    res.stats["a11y_probleme"] = sum(f["n"] for f in funde.values())
    if not funde:
        res.check("U04", True, f"{seiten} Seiten: keine schweren Probleme gefunden (automatischer Teilcheck)")
        return
    top = sorted(funde.items(), key=lambda kv: -kv[1]["n"])
    det = "; ".join(f"{v['help']} ({v['n']}×)" for _, v in top[:6])
    res.check("U04", "hinweis", f"{len(funde)} Problemarten auf {seiten} Seiten: " + det)
    res.add("MITTEL", "Browser", f"Barrierefreiheit: {len(funde)} schwere Problemarten ({res.stats['a11y_probleme']} Stellen)",
            shop.url(bc.get("pages", ["/"])[0]), det,
            "An Agentur geben (Stichwort BFSG/WCAG 2.1 AA): Kontraste, Alt-Texte, Formular-Beschriftungen, Tastaturbedienung. "
            "Automatik findet nur einen Teil, ersetzt keine Prüfung durch Fachleute.", theme="Kaufprozess & Usability")


def _consent_test(browser, shop, res, bc):
    """R05/R06: Lädt Tracking, bevor jemand zugestimmt hat bzw. nach „Ablehnen“? Eigener Browser ohne Tracking-Sperre."""
    ctx = browser.new_context(viewport={"width": 1366, "height": 900}, locale="de-DE",
                              user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                                         "Chrome/131.0 Safari/537.36 " + shop.ua)
    page = ctx.new_page()
    treffer = []
    page.on("request", lambda r: treffer.append(r.url) if any(t in r.url for t in TRACKER) else None)
    url = shop.url(shop.locale + "/")

    def stand():
        hosts = sorted({urlparse(u).hostname or u[:40] for u in treffer})
        cookies = sorted({c["name"] for c in ctx.cookies() if c["name"].startswith(TRACK_COOKIES)})
        return hosts, cookies

    try:
        _gehe(page, url, bc)
        page.wait_for_timeout(4000)
        hosts, cookies = stand()
        banner_da = _consent_knopf(page, bc) is not None
        if not banner_da:
            hinweis = ("Im Testbrowser wurde kein Cookie-Banner mit Ablehnen-Knopf gefunden, deshalb nicht prüfbar"
                       + (" · dort geladen: " + ", ".join(hosts[:4]) if hosts else ""))
            res.check("R05", None, hinweis)
            res.check("R06", None, "kein Cookie-Banner angezeigt")
            res.step("14", "Cookie-Banner lässt sich schließen", None, "im Testbrowser kein Cookie-Banner gefunden")
            return
        def urteil(cid, wann, hosts, cookies):
            if not hosts and not cookies:
                res.check(cid, True, f"{wann} keine Tracking-Aufrufe und keine Tracking-Cookies")
                return
            det = ("Aufrufe an: " + ", ".join(hosts[:6]) if hosts else "") + (" · Cookies: " + ", ".join(cookies[:6]) if cookies else "")
            det = det.strip(" ·")
            nur_google_ohne_cookie = not cookies and all("google" in h or "doubleclick" in h for h in hosts)
            if nur_google_ohne_cookie:
                res.check(cid, "hinweis", det + " (ohne Cookies, vermutlich Google Consent Mode)")
                res.add("MITTEL", "Recht", f"Google-Aufrufe {wann}", url, det,
                        "Mit Agentur/Datenschutz klären: Der Shop sendet schon ohne Zustimmung cookielose Signale an Google "
                        "(Consent Mode „erweitert“). Verbreitet, rechtlich aber umstritten. Entscheidung dokumentieren oder auf „einfach“ umstellen.")
            else:
                res.check(cid, False, det)
                res.add("HOCH", "Recht", f"Tracking lädt {wann}", url, det,
                        "Mit Agentur/Datenschutz klären: Tags im Consent-Tool bzw. Tag Manager erst nach Zustimmung feuern (TDDDG/DSGVO, Abmahnrisiko).")

        urteil("R05", "vor der Cookie-Einwilligung", hosts, cookies)
        treffer.clear()
        zu = _dismiss_consent(page, bc)
        res.step("14", "Cookie-Banner lässt sich schließen", bool(zu), "„Ablehnen“ geklickt, Banner geschlossen" if zu else "Ablehnen-Knopf reagiert nicht")
        if not zu:
            res.check("R06", None, "Cookie-Banner ließ sich nicht schließen")
        else:
            _gehe(page, url, bc)
            page.wait_for_timeout(4000)
            hosts, cookies = stand()
            urteil("R06", "nach „Ablehnen“ im Cookie-Banner", hosts, cookies)
    finally:
        ctx.close()


class Geblockt(Exception):
    """Der Bot-Schutz des Shops (Azure Application Gateway) hat den Testbrowser ausgesperrt (HTTP 403/429)."""


def _gehe(page, url, bc):
    """Seite öffnen: kurze Pause davor (schont den Shop), bei 403/429 einmal warten und wiederholen."""
    page.wait_for_timeout(int(1000 * bc.get("pause_s", 2.5)))
    rsp = page.goto(url, wait_until="load", timeout=45000)
    if rsp is not None and rsp.status in (403, 429):
        page.wait_for_timeout(int(1000 * bc.get("block_warten_s", 50)))
        rsp = page.goto(url, wait_until="load", timeout=45000)
        if rsp is not None and rsp.status in (403, 429):
            raise Geblockt(f"HTTP {rsp.status}")
    return rsp


GEBLOCKT_TXT = "nicht prüfbar: der Bot-Schutz des Shops hat den Testbrowser ausgesperrt (HTTP 403)"


def _consent_knopf(page, bc):
    """Ablehnen-Knopf des Cookie-Banners (CookieFirst liegt in einem <dialog>, deshalb auch per Text suchen)."""
    for txt in bc.get("consent_buttons", []):
        for loc in (page.get_by_role("button", name=txt, exact=False), page.locator(f'button:has-text("{txt}")')):
            try:
                for i in range(min(loc.count(), 4)):
                    if loc.nth(i).is_visible():
                        return loc.nth(i)
            except Exception:  # noqa: BLE001
                pass
    return None


def _dismiss_consent(page, bc):
    btn = _consent_knopf(page, bc)
    if btn is None:
        return False
    try:
        btn.click(timeout=3000)
        page.wait_for_timeout(600)
        return True
    except Exception:  # noqa: BLE001
        return False


DIAG_JS = """
() => {
  const kurz = (e) => e ? (e.tagName.toLowerCase() + (e.id ? '#' + e.id : '') + (typeof e.className === 'string' && e.className ? '.' + e.className.trim().split(/\\s+/).slice(0, 2).join('.') : '')) : '-';
  const mitte = document.elementFromPoint(innerWidth / 2, innerHeight / 2);
  let top = mitte; for (let i = 0; i < 12 && top && top.parentElement && top.parentElement !== document.body; i++) top = top.parentElement;
  const dialoge = [...document.querySelectorAll('.modal.show, [role=dialog], [aria-modal=true], .offcanvas.show, [class*=cookie], [id*=cookie], [class*=consent], [id*=consent], [id*=usercentrics], [id*=onetrust], [id*=CybotCookiebot]')]
    .filter((e) => { const r = e.getBoundingClientRect(); return r.width > 50 && r.height > 30 && getComputedStyle(e).display !== 'none' && getComputedStyle(e).visibility !== 'hidden'; })
    .slice(0, 3).map((e) => kurz(e) + ' „' + (e.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 50) + '“');
  const knoepfe = [...document.querySelectorAll('dialog button, [class*=cookiefirst] button')].slice(0, 6).map((b) => (b.innerText || '').trim().slice(0, 22)).filter(Boolean);
  const text = (document.body.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 90);
  return 'Titel: ' + document.title.slice(0, 40) + ' · Text: ' + text + (knoepfe.length ? ' · Knöpfe: ' + knoepfe.join(' | ') : '') + ' · vorn: ' + kurz(top) + ' > ' + kurz(mitte) + (dialoge.length ? ' · Overlays: ' + dialoge.join(' | ') : ' · keine Overlays') + ' · Seite: ' + location.host + location.pathname.slice(0, 40);
}
"""


def _diagnose(page) -> str:
    try:
        return str(page.evaluate(DIAG_JS))[:400]
    except Exception:  # noqa: BLE001
        return "Diagnose nicht möglich"


def _bereit(page, bc):
    """Nach dem Laden: Cookie-Banner und sonstige Dialoge schließen, damit Klicks ankommen."""
    zu = _dismiss_consent(page, bc)
    for _ in range(2):
        try:
            x = page.locator(".modal.show [data-bs-dismiss='modal']:visible, .modal.show .btn-close:visible, "
                             ".modal.show .js-modal-close:visible, [role=dialog] [aria-label*='chließen']:visible")
            if x.count() == 0:
                break
            x.first.click(timeout=2000)
            page.wait_for_timeout(400)
        except Exception:  # noqa: BLE001
            break
    return zu


def _fail(res, nr, name, label, url, err, titel, todo, sev="HOCH", page=None):
    if isinstance(err, Geblockt):
        res.step(nr, f"{name} ({label})", None, GEBLOCKT_TXT)
        res.stats["browser_geblockt"] = res.stats.get("browser_geblockt", 0) + 1
        return
    kurz = str(err).split("Call log")[0].strip()[:110]
    diag = _diagnose(page) if page is not None else ""
    res.step(nr, f"{name} ({label})", False, kurz.replace("Locator.", "").replace("Page.", "").replace("Timeout", "Zeitüberschreitung")[:140])
    res.add(sev, "Kaufprozess", f"[{label}] {titel}", url, (kurz + " · " + diag)[:400], todo)


def _menu_test(shop, res, page, bc, label, sfx):
    """22: Menü öffnet sich und führt zu einer Kategorie (Desktop: Hauptmenü, Mobil: Burger-Menü)."""
    url = shop.url(shop.locale + "/")
    nr, name = "22" + sfx, "Menü öffnet und führt zur Kategorie"
    try:
        _gehe(page, url, bc)
        _bereit(page, bc)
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
            offen = ".main-navigation-menu .dropdown-menu.show a[href]:not([href='#']), .navigation-flyout.is-open a[href], .navigation-flyout a[href]"
            sichtbar = []
            for t in tops[1:4]:
                if (t.get_attribute("href") or "") not in ("#", ""):
                    continue
                t.click()
                page.wait_for_timeout(900)
                sichtbar = [l for l in sichtbare(offen) if (l.get_attribute("href") or "").rstrip("/").count("/") >= 4]
                if sichtbar:
                    break
            if not sichtbar:
                sichtbar = sichtbare(".main-navigation-menu " + kat_sel)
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
              "Selbst testen (Burger-Menü am Handy bzw. Hauptmenü am Desktop). Häufig: JS-Fehler oder Theme-Update.", page=page)


def _mehr_laden(shop, res, page, bc, label, sfx):
    """19: Klick auf „Mehr laden“ in einer Kategorie lädt weitere Artikel nach."""
    kats = (shop.cfg.get("journey") or {}).get("categories") or []
    if not kats:
        return
    path = kats[0]["path"] if isinstance(kats[0], dict) else kats[0]
    url = shop.url(path)
    nr, name = "19" + sfx, "„Mehr laden“ funktioniert"
    try:
        _gehe(page, url, bc)
        _bereit(page, bc)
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
              "Kategorie öffnen und „Mehr laden“ klicken. Agentur: Listing-Plugin/JS prüfen.", page=page)


def _testartikel_url(shop, bc):
    pdp = bc.get("buy_test_pdp")
    return shop.url(pdp) if pdp else None


def _wishlist_test(shop, res, page, bc, label, sfx):
    """23: Merkzettel-Herz auf der Produktseite; 25: Merkzettel zeigt Artikel und Entfernen leert ihn."""
    url = _testartikel_url(shop, bc)
    if not url:
        return
    try:
        _gehe(page, url, bc)
        _bereit(page, bc)
        btn = page.locator(".product-wishlist-action:visible").first
        btn.scroll_into_view_if_needed()
        btn.click()
        page.wait_for_selector(".product-wishlist-action.product-wishlist-added", state="attached")
        res.step("23" + sfx, f"Auf den Merkzettel legen ({label})", True, "Herz aktiv, Artikel gemerkt")
    except Exception as e:  # noqa: BLE001
        _fail(res, "23" + sfx, "Auf den Merkzettel legen", label, url, e, "Merkzettel-Herz auf der Produktseite funktioniert nicht",
              "Selbst testen: Herz auf der Produktseite anklicken. Agentur: Wishlist-Plugin/JS prüfen.", "MITTEL", page=page)
        return
    wl = shop.url(shop.locale + "/wishlist")
    try:
        _gehe(page, wl, bc)
        page.wait_for_selector(".product-wishlist-btn-remove, .product-box", state="attached")
        if page.locator(".product-box").count() == 0:
            raise RuntimeError("Merkzettel-Seite zeigt den gemerkten Artikel nicht")
        page.locator(".product-wishlist-btn-remove:visible").first.click()
        page.wait_for_function("document.querySelectorAll('.product-wishlist-btn-remove').length === 0", timeout=15000)
        res.step("25" + sfx, f"Merkzettel zeigen und Artikel entfernen ({label})", True, "Artikel sichtbar, nach Entfernen leer")
    except Exception as e:  # noqa: BLE001
        _fail(res, "25" + sfx, "Merkzettel zeigen und Artikel entfernen", label, wl, e,
              "Merkzettel: Artikel wird nicht angezeigt oder lässt sich nicht entfernen",
              "Merkzettel-Seite selbst testen. Agentur: Wishlist-Plugin prüfen.", "MITTEL", page=page)


def _buy_test(shop, res, page, bc, label, sfx):
    """15: Klick auf „In den Warenkorb“; 24: Artikel im Warenkorb wieder entfernen."""
    url = _testartikel_url(shop, bc)
    if not url:
        return
    try:
        _gehe(page, url, bc)
        _bereit(page, bc)
        page.locator(".btn-buy:visible").first.click(timeout=10000)
        page.wait_for_selector(".offcanvas.show .line-item-product, .offcanvas.show .line-item", timeout=15000)
        res.ok("Kaufprozess & Usability", f"[{label}] Warenkorb-Button funktioniert (Offcanvas mit Produkt)")
        res.stats[f"atc_{label.lower()}"] = 1
        res.step("15" + sfx, f"Klick auf „In den Warenkorb“ ({label})", True, "Warenkorb öffnet sich mit Produkt")
    except Geblockt:
        res.step("15" + sfx, f"Klick auf „In den Warenkorb“ ({label})", None, GEBLOCKT_TXT)
        res.stats["browser_geblockt"] = res.stats.get("browser_geblockt", 0) + 1
        return
    except Exception as e:  # noqa: BLE001
        res.add("KRITISCH", "Kaufprozess", f"[{label}] Klick auf 'In den Warenkorb' funktioniert im Browser nicht",
                url, str(e)[:250],
                "Sofort selbst testen (Desktop + Handy). Häufig: JS-Fehler nach Plugin-/Theme-Update.")
        res.stats[f"atc_{label.lower()}"] = 0
        res.step("15" + sfx, f"Klick auf „In den Warenkorb“ ({label})", False,
                 "Warenkorb öffnet sich nach dem Klick nicht")
        try:
            page.screenshot(path=f"reports/buytest_fail_{label}.png", full_page=False)
        except Exception:  # noqa: BLE001
            pass
        return
    cart = shop.url(f"{shop.locale}/checkout/cart")
    try:
        _gehe(page, cart, bc)
        vorher = page.locator(".line-item-product").count()
        if vorher == 0:
            raise RuntimeError("Warenkorb-Seite zeigt den Artikel nicht")
        weg = "form[action*='line-item/delete'] button:visible, .line-item-remove-button:visible, .line-item-product .js-btn-minus:visible"
        if page.locator(weg).count() == 0:
            raise RuntimeError("weder Entfernen- noch Minus-Button im Warenkorb")
        for _ in range(6):
            if page.locator(".line-item-product").count() == 0:
                break
            page.locator(weg).first.click(timeout=5000)
            page.wait_for_timeout(2500)   # Shop sendet die Änderung verzögert ab
            try:
                page.wait_for_load_state("load", timeout=10000)
            except Exception:  # noqa: BLE001
                pass
        rest = page.locator(".line-item-product").count()
        if rest:
            raise RuntimeError(f"nach dem Entfernen noch {rest} Artikel im Warenkorb")
        res.step("24" + sfx, f"Artikel aus dem Warenkorb entfernen ({label})", True, f"{vorher} Position(en) entfernt, Warenkorb leer")
    except Exception as e:  # noqa: BLE001
        _fail(res, "24" + sfx, "Artikel aus dem Warenkorb entfernen", label, cart, e,
              "Artikel lässt sich im Warenkorb per Klick nicht entfernen",
              "Bitte selbst gegenprüfen: Im Warenkorb gibt es keinen eigenen Entfernen-Knopf, nur „Minus“ bei Menge 1. "
              "Am Handy testen, ob das den Artikel wirklich löscht. Falls nicht: Agentur.", "MITTEL", page=page)
        try:   # Testkorb trotzdem leeren
            for u in page.evaluate("() => [...document.querySelectorAll('[data-line-item-remove-url]')].map(e => e.dataset.lineItemRemoveUrl)"):
                page.request.post(shop.url(u))
        except Exception:  # noqa: BLE001
            pass


def _pagespeed(shop: Shop, res: Result, bc: dict | None = None):
    """Google PageSpeed Insights (mobil) für Startseite, Kategorie und Produktseite. Mit PSI_API_KEY zuverlässig,
    ohne Schlüssel nur ein Versuch (Google drosselt anonyme Abfragen)."""
    key = os.environ.get("PSI_API_KEY")
    pc = shop.cfg.get("pagespeed", {})
    kat = (pc.get("urls") or [shop.locale + "/", ""])[1] if len(pc.get("urls") or []) > 1 else ""
    pdp = (bc or {}).get("buy_test_pdp") or ""
    seiten = [("G01", "Startseite", shop.locale + "/"), ("G02", "Kategorie", kat), ("G03", "Produktseite", pdp)]
    domain_stat: dict = {}
    roh: dict = {}   # (gerät, seite) -> Antwort von Google, für den Bericht im Stil von PageSpeed Insights
    for cid, typ, path in seiten:
        if not path:
            res.check(cid, None, "keine Seite konfiguriert")
            continue
        url = shop.url(path)
        params = {"url": url, "strategy": "mobile", "category": "performance", "locale": "de"}
        if key:
            params["key"] = key
        try:
            r = requests.get("https://www.googleapis.com/pagespeedonline/v5/runPagespeed", params=params, timeout=120)
            data = r.json()
        except Exception as e:  # noqa: BLE001
            res.check(cid, None, f"Google-Abfrage fehlgeschlagen ({type(e).__name__})")
            continue
        if "error" in data:
            res.check(cid, None, ("Google hat die Abfrage abgelehnt (ohne Schlüssel gedrosselt): Secret PSI_API_KEY anlegen"
                                  if not key else "Google-Fehler: " + str(data["error"].get("message", ""))[:120]))
            continue
        roh[("Mobil", typ)] = (url, data)
        le = data.get("loadingExperience") or {}
        domain_daten = bool(le.get("origin_fallback"))  # Seite hat zu wenig Besucher -> Google liefert Werte der ganzen Domain
        if not domain_daten and not le.get("metrics"):
            le = {}
        if domain_daten:  # ganze Domain: einmal bewerten (als eigener Befund), nicht der einzelnen Seite anlasten
            le = data.get("originLoadingExperience") or le
        m = le.get("metrics") or {}
        lcp = m.get("LARGEST_CONTENTFUL_PAINT_MS", {}).get("percentile")
        inp = m.get("INTERACTION_TO_NEXT_PAINT", {}).get("percentile")
        cls = m.get("CUMULATIVE_LAYOUT_SHIFT_SCORE", {}).get("percentile")
        fcp = m.get("FIRST_CONTENTFUL_PAINT_MS", {}).get("percentile")
        ttfb = m.get("EXPERIMENTAL_TIME_TO_FIRST_BYTE", {}).get("percentile")
        lh = data.get("lighthouseResult") or {}
        a = lh.get("audits", {})
        score = ((lh.get("categories") or {}).get("performance") or {}).get("score")
        score = round(score * 100) if score is not None else None
        lab_lcp = (a.get("largest-contentful-paint") or {}).get("numericValue")
        lab_tbt = (a.get("total-blocking-time") or {}).get("numericValue")
        lab_fcp = (a.get("first-contentful-paint") or {}).get("numericValue")
        lab_srv = (a.get("server-response-time") or {}).get("numericValue")
        lab_cls = (a.get("cumulative-layout-shift") or {}).get("numericValue")
        if score is not None:
            res.stats[{"G01": "psi_start", "G02": "psi_kategorie", "G03": "psi_produkt"}[cid]] = score

        def _schlecht(l, i, c):
            b = []
            if l is not None and l / 1000 > pc.get("lcp_s", 2.5):
                b.append(f"LCP {l / 1000:.1f} s")
            if i is not None and i > pc.get("inp_ms", 200):
                b.append(f"INP {i} ms")
            if c is not None and c > pc.get("cls", 0.1):
                b.append(f"CLS {c:.2f}")
            return b

        feld_txt, feld_bad, hilfs_txt = "", [], ""
        if lcp is not None or inp is not None:
            c = cls / 100 if cls is not None else None
            feld_bad = _schlecht(lcp, inp, c)
            werte = [f"LCP {lcp / 1000:.1f} s" if lcp is not None else "", f"INP {inp} ms" if inp is not None else "",
                     f"CLS {c:.2f}" if c is not None else ""]
            feld_txt = " · ".join(w for w in werte if w)
            hilfs_txt = " · ".join(w for w in [f"FCP {fcp / 1000:.1f} s" if fcp is not None else "",
                                                f"Server {ttfb / 1000:.2f} s" if ttfb is not None else ""] if w)
            if domain_daten or cid == "G01":
                if not domain_stat.get("fertig"):
                    domain_stat["fertig"] = True
                    if lcp is not None:
                        res.stats["cwv_lcp_s"] = round(lcp / 1000, 2)
                    if inp is not None:
                        res.stats["cwv_inp_ms"] = inp
                    if c is not None:
                        res.stats["cwv_cls"] = round(c, 3)
                    if fcp is not None:
                        res.stats["cwv_fcp_s"] = round(fcp / 1000, 2)
                    if ttfb is not None:
                        res.stats["cwv_ttfb_s"] = round(ttfb / 1000, 2)
                    # Hilfswerte (kein Ranking-Faktor): erklären, ob Langsamkeit vom Server oder vom Frontend kommt
                    hilfe = []
                    if fcp is not None and fcp / 1000 > pc.get("fcp_s", 1.8):
                        hilfe.append(f"FCP {fcp / 1000:.1f} s (Ziel < {pc.get('fcp_s', 1.8)} s)")
                    if ttfb is not None and ttfb / 1000 > pc.get("ttfb_s", 0.8):
                        hilfe.append(f"Server {ttfb / 1000:.2f} s (Ziel < {pc.get('ttfb_s', 0.8)} s): Hosting/Caching prüfen")
                    if hilfs_txt:
                        res.check("G09", "hinweis" if hilfe else True,
                                  (" · ".join(hilfe) if hilfe else hilfs_txt) + f" (Google-Felddaten, 28 Tage, "
                                  f"{'ganze Domain' if domain_daten else 'Startseite'})")
                    res.check("G08", not feld_bad, f"{feld_txt} (Google-Felddaten, letzte 28 Tage, "
                              f"{'ganze Domain' if domain_daten else 'Startseite'})")
                    if domain_daten and feld_bad:
                        res.add("MITTEL", "Core Web Vitals", "Echte Nutzer (ganze Domain, mobil) nicht im grünen Bereich: "
                                + ", ".join(feld_bad), shop.base, "Google-Felddaten, letzte 28 Tage",
                                "Zählt für das Google-Ranking. Mit Agentur angehen: Skripte/Plugins und Bilder reduzieren.")
        lab_txt = " · ".join(w for w in [f"Score {score}/100" if score is not None else "",
                                          f"LCP {lab_lcp / 1000:.1f} s" if lab_lcp is not None else "",
                                          f"FCP {lab_fcp / 1000:.1f} s" if lab_fcp is not None else "",
                                          f"Blockierzeit {round(lab_tbt)} ms" if lab_tbt is not None else "",
                                          f"Server {lab_srv / 1000:.2f} s" if lab_srv is not None else "",
                                          f"CLS {lab_cls:.2f}" if lab_cls is not None else ""] if w)
        teile = [f"Google-Test: {lab_txt}"] if lab_txt else []
        if feld_txt and domain_daten:
            teile.append("Echte Nutzer: zu wenig eigene Besucher, Werte des ganzen Shops siehe G08/G09")
        elif feld_txt:
            teile.append(f"Echte Nutzer ({'ganze Domain' if domain_daten else 'diese Seite'}, 28 Tage): {feld_txt}"
                         + (f" · {hilfs_txt}" if hilfs_txt else ""))
        detail = " | ".join(teile)
        # Bewertung der Seite: eigene Nutzerdaten, wenn Google welche hat, sonst der Google-Score
        if feld_txt and not domain_daten:
            ok = not feld_bad
            grund = ", ".join(feld_bad)
        elif score is not None:
            ok = score >= pc.get("score_min", 50)
            grund = f"Google-Score {score}/100"
        else:
            res.check(cid, None, detail or "keine Werte von Google")
            continue
        res.check(cid, ok, detail)
        if not ok:
            # Eigene Nutzerdaten zählen fürs Ranking (MITTEL); der Google-Score ist eine Labor-Messung mit gedrosseltem Handy (NIEDRIG)
            res.add("MITTEL" if feld_txt and not domain_daten else "NIEDRIG", "Core Web Vitals", f"{typ} mobil langsam: {grund}",
                    url, detail[:300], "Bilder (WebP/AVIF, feste Maße), Skripte/Plugins reduzieren. Mit Agentur priorisieren.")
        else:
            res.ok("Performance", f"Ladezeit ok: {path} ({grund or 'Werte im grünen Bereich'})")

    # Computer-Ansicht dazu holen (nur für den Bericht, ohne eigene Befunde) und alles als Tabelle ablegen
    for cid, typ, path in seiten:
        if not path or ("Mobil", typ) not in roh:
            continue
        url = shop.url(path)
        params = {"url": url, "strategy": "desktop", "category": "performance", "locale": "de"}
        if key:
            params["key"] = key
        try:
            d = requests.get("https://www.googleapis.com/pagespeedonline/v5/runPagespeed", params=params, timeout=120).json()
            if "error" not in d:
                roh[("Computer", typ)] = (url, d)
        except Exception:  # noqa: BLE001
            pass
    if roh:
        res.stats["psi_rows"] = psi_tabelle(roh)



# --- Bericht im Stil von PageSpeed Insights -------------------------------------------------------
PSI_FELD = [("LARGEST_CONTENTFUL_PAINT_MS", "LCP", "ms"), ("INTERACTION_TO_NEXT_PAINT", "INP", "ms"),
            ("CUMULATIVE_LAYOUT_SHIFT_SCORE", "CLS", ""), ("FIRST_CONTENTFUL_PAINT_MS", "FCP", "ms"),
            ("EXPERIMENTAL_TIME_TO_FIRST_BYTE", "TTFB", "ms")]
PSI_LABOR = [("first-contentful-paint", "FCP", "ms"), ("largest-contentful-paint", "LCP", "ms"),
             ("total-blocking-time", "TBT", "ms"), ("cumulative-layout-shift", "CLS", ""), ("speed-index", "SI", "ms")]
PSI_KAT = {"FAST": "gut", "AVERAGE": "mittel", "SLOW": "schlecht"}


def _psi_feld(gerat, seite, url, bereich, le) -> list:
    rows = []
    for key, kurz, einheit in PSI_FELD:
        m = (le.get("metrics") or {}).get(key)
        if not m or m.get("percentile") is None:
            continue
        wert = m["percentile"] / 100 if kurz == "CLS" else m["percentile"]
        ds = [round(100 * float(x.get("proportion", 0)), 1) for x in (m.get("distributions") or [])][:3]
        ds += [""] * (3 - len(ds))
        rows.append([gerat, seite, url, bereich, kurz, wert, einheit, PSI_KAT.get(m.get("category"), ""), *ds])
    if rows:
        rows.append([gerat, seite, url, bereich, "Bewertung", "", "", PSI_KAT.get(le.get("overall_category"), ""), "", "", ""])
    return rows


def psi_tabelle(roh: dict) -> list:
    """Zeilen für den Tab „Pagespeed“: Nutzerdaten (Seite und ganzer Shop), Labortest und die größten Chancen."""
    out, ursprung = [], set()
    for (gerat, seite), (url, d) in roh.items():
        le = d.get("loadingExperience") or {}
        if le.get("metrics") and not le.get("origin_fallback"):
            out += _psi_feld(gerat, seite, url, "Nutzer: diese URL", le)
        ole = d.get("originLoadingExperience") or {}
        if ole.get("metrics") and gerat not in ursprung:
            ursprung.add(gerat)
            out += _psi_feld(gerat, "Ganzer Shop", ole.get("id") or url, "Nutzer: Ursprung", ole)
        lh = d.get("lighthouseResult") or {}
        a = lh.get("audits") or {}
        score = ((lh.get("categories") or {}).get("performance") or {}).get("score")
        if score is not None:
            out.append([gerat, seite, url, "Labor", "Score", round(score * 100), "/100",
                        "gut" if score >= 0.9 else "mittel" if score >= 0.5 else "schlecht", "", "", ""])
        for aid, kurz, einheit in PSI_LABOR:
            x = a.get(aid) or {}
            if x.get("numericValue") is None:
                continue
            sc = x.get("score")
            bew = "" if sc is None else "gut" if sc >= 0.9 else "mittel" if sc >= 0.5 else "schlecht"
            out.append([gerat, seite, url, "Labor", kurz, round(x["numericValue"], 3 if kurz == "CLS" else 0), einheit, bew, "", "", ""])
        chancen = []
        for aid, x in a.items():
            det = x.get("details") or {}
            ms = x.get("metricSavings") or {}
            spar = det.get("overallSavingsMs") or max([ms.get(k) or 0 for k in ("LCP", "FCP", "TBT")] or [0])
            if x.get("score") is not None and x.get("score") < 0.9 and spar and spar >= 100:
                chancen.append((spar, x.get("title") or aid, x.get("displayValue") or ""))
        for spar, titel, anzeige in sorted(chancen, reverse=True)[:6]:
            out.append([gerat, seite, url, "Chance", titel[:150], round(spar), "ms", anzeige[:80], "", "", ""])
    return out
