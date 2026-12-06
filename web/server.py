"""Serve Retro Journal Cam.

  PC:    http://localhost:8000
  Phone: https://<this-pc-ip>:8443   (same Wi-Fi; accept the self-signed certificate warning once)

Phones only allow camera access over https, hence the second server.
"""
import functools
import http.server
import socket
import ssl
import threading
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
CERT, KEY = HERE / "cert.pem", HERE / "key.pem"
Handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(HERE))


class Quiet(http.server.ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        pass  # browsers drop TLS handshakes until the cert is accepted


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # no packet is sent; just picks the LAN interface
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def main():
    http_srv = Quiet(("127.0.0.1", 8000), Handler)
    threading.Thread(target=http_srv.serve_forever, daemon=True).start()
    print("PC:    http://localhost:8000")

    if CERT.exists() and KEY.exists():
        https_srv = Quiet(("0.0.0.0", 8443), Handler)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(CERT, KEY)
        https_srv.socket = ctx.wrap_socket(https_srv.socket, server_side=True)
        threading.Thread(target=https_srv.serve_forever, daemon=True).start()
        print(f"Phone: https://{lan_ip()}:8443  (same Wi-Fi, tap 'Advanced > Proceed')")
    else:
        print("No cert.pem/key.pem - phone (https) server disabled.")

    webbrowser.open("http://localhost:8000")
    print("Ctrl+C to stop.")
    threading.Event().wait()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
