#!/usr/bin/env python3
"""Kleiner Webserver fuer den Looper, nur Python-Standardbibliothek.

    python3 serve.py                 # http://  auf Port 8000 (fuer den Cloudflare-Tunnel)
    python3 serve.py --https         # https:// mit cert.pem/key.pem aus diesem Ordner (mkcert)
    python3 serve.py --port 8443 --cert a.pem --key b.pem
"""
import argparse
import functools
import http.server
import os
import socket
import ssl

HIER = os.path.dirname(os.path.abspath(__file__))


def lan_ip():
    """IP des Laptops im WLAN (ohne Paket zu senden: UDP 'connect' waehlt nur die Route)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


class Handler(http.server.SimpleHTTPRequestHandler):
    def end_headers(self):
        # waehrend des Testens nichts zwischenspeichern, sonst haengt Safari an alten Dateien
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


def main():
    ap = argparse.ArgumentParser(description="Looper ausliefern")
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--https", action="store_true", help="mit Zertifikat (mkcert) ausliefern")
    ap.add_argument("--cert", default=os.path.join(HIER, "cert.pem"))
    ap.add_argument("--key", default=os.path.join(HIER, "key.pem"))
    ap.add_argument("--bind", default="0.0.0.0")
    a = ap.parse_args()

    port = a.port or (8443 if a.https else 8000)
    handler = functools.partial(Handler, directory=HIER)
    srv = http.server.ThreadingHTTPServer((a.bind, port), handler)
    proto = "http"
    if a.https:
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(a.cert, a.key)
        srv.socket = tls.wrap_socket(srv.socket, server_side=True)
        proto = "https"

    print("Looper laeuft:")
    print("  auf dem Laptop:  %s://localhost:%d/" % (proto, port))
    print("  im WLAN:         %s://%s:%d/" % (proto, lan_ip(), port))
    if not a.https:
        print("  Fuers iPad braucht es https: in einem zweiten Terminal")
        print("    cloudflared tunnel --url http://localhost:%d" % port)
    print("Beenden mit Strg+C")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
