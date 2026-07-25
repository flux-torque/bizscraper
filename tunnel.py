"""Persistent public tunnel using the ngrok Python SDK (runs inside python.exe,
so it isn't blocked by Smart App Control like the standalone ngrok.exe).

Set NGROK_DOMAIN to your reserved free domain (e.g. my-scraper.ngrok-free.app)
for a permanent URL; leave it unset to get a random ngrok-free.app URL.
"""
import os
import time

import ngrok

AUTHTOKEN = os.environ.get("NGROK_AUTHTOKEN", "").strip()
DOMAIN = os.environ.get("NGROK_DOMAIN", "").strip()

opts = {"authtoken": AUTHTOKEN} if AUTHTOKEN else {"authtoken_from_env": True}
if DOMAIN:
    opts["domain"] = DOMAIN

listener = ngrok.forward(5000, **opts)
url = listener.url()
with open(os.path.join(os.path.dirname(__file__), "ngrok_url.txt"), "w") as f:
    f.write(url)
print("PUBLIC URL:", url, flush=True)

while True:
    time.sleep(3600)
