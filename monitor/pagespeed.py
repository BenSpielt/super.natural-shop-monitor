"""Google PageSpeed Insights ohne eigenen Browser (für den Lesemodus).
Die Messung macht Google von seinen eigenen Servern aus: 3 Abrufe am Tag, kein Testbrowser beim Shop."""
from __future__ import annotations

from .core import Result, Shop


def run(shop: Shop) -> Result:
    from .browser import _pagespeed
    from .journey import testartikel
    res = Result("pagespeed")
    bc = dict(shop.cfg.get("browser") or {})
    live = [t for t in testartikel(shop, shop.session()) if not t.get("fehler")]
    if live:
        bc["buy_test_pdp"] = live[0]["path"]
    _pagespeed(shop, res, bc)
    return res
