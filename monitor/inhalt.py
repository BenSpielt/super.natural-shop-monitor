"""Inhalte stimmen? (stündlich, ohne Systemzugang)

- Preise: > 0, Streichpreis höher als Verkaufspreis, Rabatt-Badge rechnerisch richtig,
  sichtbarer Preis = strukturierte Daten auf den Topseller-PDPs
- Währung und Preisangaben je Storefront (CHF in CH, € sonst, Hinweis „inkl. MwSt.“)
- Kampagnen-Aktualität: Aktionsbegriffe auf den Startseiten nach ihrem Enddatum
"""
from __future__ import annotations

import re
from datetime import date

from .core import Result, Shop, soup

NUM = re.compile(r"(\d{1,3}(?:[.,']\d{3})*(?:[.,]\d{2})|\d+)")


def _preis(txt: str):
    m = NUM.search(txt or "")
    if not m:
        return None
    s = m.group(1).replace("'", "")
    if re.search(r"[.,]\d{2}$", s):
        s = re.sub(r"[.,](?=\d{3}\b)", "", s[:-3]) + "." + s[-2:]
    else:
        s = re.sub(r"[.,]", "", s)
    try:
        return float(s)
    except ValueError:
        return None


def _boxen(doc):
    out = []
    for b in doc.select(".product-box"):
        pe = b.select_one(".product-price")
        if not pe:
            continue
        lp = pe.select_one(".list-price-price")
        own = "".join(t for t in pe.find_all(string=True, recursive=False)).strip()
        name = b.select_one(".product-name")
        badge = b.select_one(".badge-discount")
        out.append({"name": " ".join((name.get_text(" ", strip=True) if name else "?").split())[:60],
                    "preis_txt": own, "preis": _preis(own), "liste": _preis(lp.get_text()) if lp else None,
                    "badge": _preis(badge.get("aria-label") or badge.get_text()) if badge else None})
    return out


def run(shop: Shop) -> Result:
    res = Result("inhalt")
    ic = shop.cfg.get("inhalt") or {}
    sess = shop.session()
    geprueft = 0
    # --- Listings je Storefront: Preise, Währung, MwSt-Hinweis ---------------
    for sf in ic.get("listings", []):
        path, waehrung = sf["path"], sf["waehrung"]
        r, _, err = shop.get(sess, path)
        if r is None or r.status_code >= 400:
            continue
        doc = soup(r.text)
        boxen = _boxen(doc)
        if not boxen:
            continue
        txt = doc.get_text(" ")
        if not re.search(r"inkl\.?\s*(gesetzl\.?\s*)?(MwSt|Mehrwertsteuer)", txt, re.I):
            res.add("HOCH", "Preise", f"Hinweis „inkl. MwSt.“ fehlt ({path})", shop.url(path), "",
                    "Preisangaben-Pflicht (PAngV): Hinweis auf MwSt. und Versandkosten wiederherstellen.")
        falsch = [b for b in boxen if b["preis_txt"] and (waehrung == "CHF") != ("CHF" in b["preis_txt"])]
        if falsch:
            res.add("HOCH", "Preise", f"Falsche Währung auf {path} (erwartet {waehrung})", shop.url(path),
                    "; ".join(f"{b['name']}: {b['preis_txt']}" for b in falsch[:5]),
                    "Währung/Preisliste des Verkaufskanals prüfen.")
        for b in boxen:
            geprueft += 1
            if b["preis"] is not None and b["preis"] <= 0:
                res.add("KRITISCH", "Preise", f"Preis 0 bei „{b['name']}“", shop.url(path), b["preis_txt"],
                        "Preis im Backend sofort korrigieren oder Artikel deaktivieren.")
            if b["liste"] and b["preis"] and b["liste"] <= b["preis"]:
                res.add("HOCH", "Preise", f"Streichpreis nicht höher als Verkaufspreis bei „{b['name']}“",
                        shop.url(path), f"Verkaufspreis {b['preis']}, Streichpreis {b['liste']}",
                        "Listenpreis/Streichpreis im Backend prüfen (Abmahnrisiko bei falschen Streichpreisen).")
            if b["badge"] and b["liste"] and b["preis"]:
                soll = round(100 * (1 - b["preis"] / b["liste"]))
                if abs(soll - b["badge"]) > 1:
                    res.add("HOCH", "Preise", f"Rabatt-Badge falsch bei „{b['name']}“", shop.url(path),
                            f"Badge {b['badge']:.0f} %, rechnerisch {soll} % ({b['preis']} statt {b['liste']})",
                            "Rabatt-Anzeige bzw. Preise im Backend prüfen.")
    # --- Topseller-PDPs: sichtbarer Preis = strukturierte Daten -----------------
    for t in (shop.cfg.get("journey") or {}).get("topseller", []):
        r, _, err = shop.get(sess, t["path"])
        if r is None or r.status_code >= 400:
            continue
        doc = soup(r.text)
        md = doc.find(attrs={"itemprop": "price"})
        shown = doc.select_one(".product-detail-price")
        if md and shown:
            p_md, p_sh = _preis(md.get("content") or md.get_text()), _preis(shown.get_text())
            if p_md is not None and p_sh is not None and abs(p_md - p_sh) > 0.01:
                res.add("HOCH", "Preise", f"Preis auf PDP ≠ strukturierte Daten bei „{t['name']}“", shop.url(t["path"]),
                        f"sichtbar {p_sh}, strukturierte Daten {p_md}",
                        "Google Shopping/Merchant Center lehnt abweichende Preise ab. Theme/Cache prüfen.")
            if p_sh is not None and p_sh <= 0:
                res.add("KRITISCH", "Preise", f"Preis 0 auf Topseller „{t['name']}“", shop.url(t["path"]))
    res.stats["preise_geprueft"] = geprueft
    # --- Kampagnen-Aktualität ---------------------------------------------------
    heute = date.today()
    for sf in ic.get("kampagnen_seiten", []):
        r, _, err = shop.get(sess, sf)
        if r is None or r.status_code >= 400:
            continue
        txt = " ".join(soup(r.text).get_text(" ").split())
        for k in ic.get("kampagnen", []):
            if len(k["bis"]) == 10:
                bis = date.fromisoformat(k["bis"])
            else:
                mo, ta = map(int, k["bis"].split("-"))
                bis = date(heute.year, mo, ta)
                if bis >= heute:
                    bis = date(heute.year - 1, mo, ta)
            aktiv_falsch = 0 < (heute - bis).days <= int(k.get("warnen_tage", 90))
            if aktiv_falsch and re.search(k["muster"], txt, re.I):
                m = re.search(k["muster"], txt, re.I)
                ctx = txt[max(0, m.start() - 40): m.end() + 40]
                res.add("MITTEL", "Kampagnen", f"Abgelaufene Aktion noch sichtbar: „{m.group(0)}“ auf {sf}",
                        shop.url(sf), f"…{ctx}… (Aktion lief bis {bis.strftime('%d.%m.')})",
                        "Banner/Teaser im CMS austauschen (veraltete Aktionen wirken unglaubwürdig, UWG-Risiko).")
    return res
