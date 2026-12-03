"""Technik & Recht von außen (täglich, ohne Systemzugang)

- Soft-404: eine Zufalls-URL je Storefront muss 404/410 liefern
- Offene Debug-/Systempfade (/_profiler, /.env, /.git …) dürfen nie 200 liefern
- Security-Header (HSTS, X-Content-Type-Options) auf der Startseite
- Sprach-/Geo-Weiterleitungen: Storefront mit fremder Browser-Sprache darf nicht umleiten
- Domain-Ablauf (RDAP) und Mail-DNS (MX, SPF, DMARC) per DNS-over-HTTPS, Änderungen als Diff
- Rechtsseiten: veralteter Link auf die EU-OS-Plattform, Änderungen am Text als Info
"""
from __future__ import annotations

import hashlib
import re
import uuid
from datetime import datetime, timezone
from urllib.parse import urlparse

import requests

from .core import Result, Shop, soup

DEBUG_PFADE = ["/_profiler", "/_wdt/0", "/.env", "/.git/HEAD", "/phpinfo.php", "/composer.lock", "/var/log/"]


def _doh(name: str, typ: str):
    try:
        r = requests.get("https://dns.google/resolve", params={"name": name, "type": typ}, timeout=10)
        return sorted(a.get("data", "").strip('"') for a in r.json().get("Answer", []) or [])
    except Exception:  # noqa: BLE001
        return None


def run(shop: Shop) -> Result:
    res = Result("technik")
    tc = shop.cfg.get("technik") or {}
    sess = shop.session()
    stores = tc.get("storefronts", ["/de-de", "/at-de", "/ch-de"])
    ref = {}

    # --- Soft-404 -----------------------------------------------------------
    for sf in stores:
        p = f"{sf}/gibt-es-nicht-{uuid.uuid4().hex[:8]}"
        r, _, err = shop.get(sess, p, allow_redirects=True)
        if r is not None and r.status_code == 200:
            res.add("HOCH", "SEO", f"Soft-404: nicht existierende Seite liefert 200 ({sf})", shop.url(p),
                    f"Endet auf {r.url}", "Fehlerseite muss HTTP 404 liefern, sonst indexiert Google leere Seiten.")
        elif r is not None and r.status_code >= 500:
            res.add("HOCH", "Erreichbarkeit", f"404-Seite liefert Serverfehler ({sf})", shop.url(p), f"HTTP {r.status_code}")

    # --- Debug-/Systempfade ------------------------------------------------------
    # Im Lesemodus aus: Abrufe wie /.env oder /.git sehen im Server-Log aus wie ein Angriff und lösen die Firewall aus.
    for p in ([] if shop.lesemodus else tc.get("debug_pfade", DEBUG_PFADE)):
        r, _, err = shop.get(sess, p, allow_redirects=False)
        if r is not None and r.status_code == 200 and len(r.content) > 0 and "<html" not in r.text[:500].lower():
            res.add("KRITISCH", "Sicherheit", f"Systempfad öffentlich erreichbar: {p}", shop.url(p),
                    f"HTTP 200, {len(r.content)} Byte",
                    "Sofort Agentur informieren: Pfad sperren, ggf. Debug-Modus abschalten, Zugangsdaten rotieren.")
        elif r is not None and r.status_code == 200 and re.search(r"symfony profiler|stack ?trace|whoops", r.text[:20000], re.I):
            res.add("KRITISCH", "Sicherheit", f"Debug-Ausgabe öffentlich: {p}", shop.url(p), "",
                    "Shopware läuft vermutlich im Dev-Modus (APP_ENV). Sofort Agentur informieren.")

    # --- Security-Header -------------------------------------------------------
    r, _, err = shop.get(sess, shop.locale + "/")
    if r is not None and r.ok:
        h = {k.lower(): v for k, v in r.headers.items()}
        fehlt = [n for n in ("strict-transport-security", "x-content-type-options") if n not in h]
        if fehlt:
            res.add("NIEDRIG", "Sicherheit", "Security-Header fehlen: " + ", ".join(fehlt), shop.url(shop.locale + "/"), "",
                    "Agentur bitten, HSTS und X-Content-Type-Options zu setzen.")
        if re.search(r'(src|href)="http://', r.text):
            res.add("NIEDRIG", "Sicherheit", "Gemischte Inhalte (http://) auf der Startseite", shop.url(shop.locale + "/"),
                    "", "Ressourcen auf https umstellen.")

    # --- Sprach-/Geo-Weiterleitungen ----------------------------------------------
    for sf in stores:
        for lang in tc.get("fremdsprachen", ["en-US,en;q=0.9", "de-CH,de;q=0.9", "fr-FR,fr;q=0.9"]):
            rr, _, _err = shop.get(sess, sf + "/", headers={"Accept-Language": lang})
            if rr is None:
                continue
            ziel = urlparse(rr.url).path
            if not ziel.startswith(sf):
                res.add("HOCH", "SEO", f"{sf}/ leitet bei Browsersprache {lang.split(',')[0]} um", shop.url(sf + "/"),
                        f"landet auf {ziel}",
                        "Keine erzwungenen Sprach-/Geo-Weiterleitungen: Google crawlt aus den USA und würde die Storefront nie sehen. Hinweis-Banner statt Redirect.")
                break

    # --- Domain-Ablauf + Mail-DNS ---------------------------------------------------
    domain = urlparse(shop.base).netloc.replace("www.", "")
    try:
        rd = requests.get(f"https://rdap.org/domain/{domain}", timeout=15).json()
        exp = next((e["eventDate"] for e in rd.get("events", []) if e.get("eventAction") == "expiration"), None)
        if exp:
            tage = (datetime.fromisoformat(exp.replace("Z", "+00:00")) - datetime.now(timezone.utc)).days
            res.stats["domain_tage"] = tage
            if tage < tc.get("domain_kritisch_tage", 30):
                res.add("KRITISCH", "Erreichbarkeit", f"Domain {domain} läuft in {tage} Tagen ab", "", exp,
                        "Verlängerung beim Registrar sofort prüfen.")
            elif tage < tc.get("domain_warn_tage", 60):
                res.add("HOCH", "Erreichbarkeit", f"Domain {domain} läuft in {tage} Tagen ab", "", exp)
    except Exception:  # noqa: BLE001
        pass  # .com: RDAP liefert das Datum; bei .de gibt es keins (DENIC)
    mx = _doh(domain, "MX")
    txt = _doh(domain, "TXT")
    dmarc = _doh("_dmarc." + domain, "TXT")
    if mx is not None:
        spf = [t for t in (txt or []) if t.lower().startswith("v=spf1")]
        if not mx:
            res.add("HOCH", "Technik", f"Kein MX-Eintrag für {domain}", "", "", "Mailempfang prüfen (DNS).")
        if not spf:
            res.add("HOCH", "Technik", f"Kein SPF-Eintrag für {domain}", "", "",
                    "Bestell- und Newsletter-Mails landen sonst im Spam. SPF beim DNS-Anbieter setzen.")
        if not [t for t in (dmarc or []) if t.lower().startswith("v=dmarc1")]:
            res.add("MITTEL", "Technik", f"Kein DMARC-Eintrag für {domain}", "", "",
                    "DMARC setzen (Pflicht für Massenversand an Gmail/Yahoo).")
        ref["dns MX"] = "\n".join(mx)
        ref["dns SPF"] = "\n".join(spf)
        ref["dns DMARC"] = "\n".join(dmarc or [])

    # --- Rechtsseiten -------------------------------------------------------------
    for p in shop.cfg.get("legal_pages", []):
        r, _, err = shop.get(sess, p["path"])
        if r is None or not r.ok:
            continue
        doc = soup(r.text)
        main = doc.select_one("main, .cms-page, .content-main") or doc
        text = " ".join(main.get_text(" ").split())
        if re.search(r"ec\.europa\.eu/consumers/odr", r.text, re.I):
            res.add("MITTEL", "Recht", f"Veralteter Link zur EU-OS-Plattform auf „{p['name']}“", shop.url(p["path"]), "",
                    "Plattform wurde im Juli 2025 eingestellt. Link/Hinweis entfernen (rechtlich bestätigen lassen).")
        ref["recht " + p["name"]] = hashlib.sha1(text.encode()).hexdigest()[:16] + f" ({len(text)} Zeichen)"
    res.stats["referenz"] = ref
    return res
