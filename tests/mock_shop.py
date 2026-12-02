"""Minimaler Shopware-ähnlicher Testserver, um den Monitor offline zu testen.
Start: python tests/mock_shop.py 8765   (eingebaute Fehler: 1x 404 in Sitemap, 1x kaputter Link, 1 Topseller ausverkauft)
"""
import gzip
import sys
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PID = "0191db69ed2e73e9aee51e45c5b67f06"
CARTS = {}
FOOTER = '<footer><a href="/de-de/Support/Impressum/">Impressum</a> <a href="/de-de/Support/AGB/">AGB</a> ' \
         '<a href="/de-de/Support/Datenschutz/">Datenschutz</a> <a href="/de-de/Support/Widerrufsrecht-formular/">Widerruf</a>' \
         ' <a href="/de-de/kaputter-link/">kaputt</a></footer>'
BOX = '<div class="product-box"><a href="/de-de/TUNDRA175-LS/SNK001020W01110">x</a></div>'


NAV = '<nav class="main-navigation-menu"><a href="/de-de/Bekleidung/Damen/">Damen</a> <a href="/de-de/Bekleidung/Herren/">Herren</a> <a href="#">Highlights</a></nav>'


def page(body, title="t"):
    return f'<html><head><title>{title}</title><meta name="robots" content="index,follow"></head><body>{NAV}{body}{FOOTER}</body></html>'


def pdp(avail="InStock"):
    return page(f'''<link rel="canonical" href="http://127.0.0.1:8765/de-de/TUNDRA175-LS/SNK001020W01110"><h1>TUNDRA175 LS</h1><img itemprop="image" src="/x.jpg" alt="x"><div class="product-detail-configurator"><input type="radio" name="g" value="S"></div><div itemscope itemtype="https://schema.org/Product">
<meta itemprop="sku" content="SNK001020W01110"><div itemprop="offers" itemscope itemtype="https://schema.org/Offer">
<meta itemprop="priceCurrency" content="EUR"><meta itemprop="price" content="38.5">
<link itemprop="availability" href="https://schema.org/{avail}"></div></div>
<form id="productDetailPageBuyProductForm" action="/de-de/checkout/line-item/add" method="post">
<input type="hidden" name="lineItems[{PID}][id]" value="{PID}"><input type="hidden" name="lineItems[{PID}][type]" value="product">
<input type="hidden" name="lineItems[{PID}][referencedId]" value="{PID}"><input type="hidden" name="lineItems[{PID}][quantity]" value="1">
<button class="btn-buy">In den Warenkorb</button></form>''')


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _cart_id(self):
        c = self.headers.get("Cookie", "")
        for part in c.split(";"):
            if part.strip().startswith("sid="):
                return part.strip()[4:]
        return None

    def send(self, code, body, ctype="text/html; charset=utf-8", headers=None):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        sid = self._cart_id() or uuid.uuid4().hex
        self.send_header("Set-Cookie", f"sid={sid}; Path=/")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(n)
        sid = self._cart_id()
        if self.path.endswith("/checkout/line-item/add"):
            CARTS[sid] = 1
            return self.send(302, "", headers={"Location": "/de-de/TUNDRA175-LS/SNK001020W01110"})
        if "/line-item/delete/" in self.path:
            CARTS.pop(sid, None)
            return self.send(302, "", headers={"Location": "/de-de/checkout/cart"})
        self.send(404, "nf")

    def do_GET(self):
        p = self.path
        base = f"http://{self.headers['Host']}"
        if p == "/robots.txt":
            return self.send(200, "User-agent: *\nAllow: /\nDisallow: */checkout/\n", "text/plain")
        if p.endswith("sitemap.xml"):
            return self.send(200, f'<?xml version="1.0"?><sitemapindex><sitemap><loc>{base}/sitemap/s1.xml.gz</loc></sitemap></sitemapindex>', "text/xml")
        if p == "/sitemap/s1.xml.gz":
            urls = ["/de-de/", "/de-de/Bekleidung/Damen/", "/de-de/TUNDRA175-LS/SNK001020W01110", "/de-de/geloescht/",
                    "/de-de/alt-weiterleitung/"]
            xml = "<urlset>" + "".join(f"<url><loc>{base}{u}</loc></url>" for u in urls) + "</urlset>"
            return self.send(200, gzip.compress(xml.encode()), "application/gzip")
        if p in ("/", "/de-de/", "/at-de/", "/ch-de/", "/eu-de/"):
            teaser = ('<div class="cms-block"><h2>Powder to the People</h2><a href="/de-de/ausverkauft-teaser/"><img alt="Powder Teaser" src="/x.jpg"></a></div>'
                      '<a href="/de-de/alt-weiterleitung/">Neuheiten</a>'
                      '<a href="/de-de/tundra175-ls/snk001020w01110">Tundra klein geschrieben</a>'
                      '<a href="https://example.invalid/">Partner</a>')
            return self.send(200, page("<h1>Home</h1>" + teaser + BOX))
        if p == "/de-de/tundra175-ls/snk001020w01110":
            return self.send(200, pdp())
        if p.startswith("/de-de/search"):
            if "socken" in p:
                return self.send(200, page("<p>Keine Treffer</p>"))
            return self.send(200, page(BOX * 3))
        if p.startswith("/de-de/Bekleidung/"):
            return self.send(200, page(BOX * 5))
        if p == "/de-de/TUNDRA175-LS/SNK001020W01110":
            return self.send(200, pdp())
        if p == "/de-de/TUNDRA175-TIGHTS/SNK001030W01110":
            return self.send(200, pdp("OutOfStock"))
        if p == "/de-de/alt-weiterleitung/":
            return self.send(301, "", headers={"Location": "/de-de/"})
        if p == "/de-de/checkout/cart":
            items = '<div class="line-item line-item-product">TUNDRA175 LS</div>' if CARTS.get(self._cart_id()) else ""
            return self.send(200, page(items or '<div class="cart-empty">leer</div>'))
        if p == "/de-de/checkout/confirm":
            return self.send(302, "", headers={"Location": "/de-de/checkout/register"})
        if p == "/de-de/checkout/register":
            return self.send(200, page('<form class="register-form"><input name="guest" type="checkbox"></form>'))
        if p.startswith(("/de-de/Support/", "/de-de/Hilfe-Support/", "/de-de/account/login")):
            return self.send(200, page("<h1>Info</h1>"))
        return self.send(404, page("Nicht gefunden"))


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1]) if len(sys.argv) > 1 else 8765), H).serve_forever()
