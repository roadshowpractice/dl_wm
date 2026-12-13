#!/usr/bin/env python3
"""Existence check for @latterdayavenger. Written by Ziggy (Muse), a robot, at Justin direction, Dec 12 2026.
Distinguishes: public page reachable / login wall / not found. A single check is a snapshot, not proof of deletion.
Usage: python3 check_latterdayavenger.py [--user latterdayavenger]
Exit 0 = page reachable or login-walled (cannot confirm absence); 2 = explicit not-found; 1 = inconclusive."""
import argparse, sys, urllib.request, urllib.error
p=argparse.ArgumentParser(); p.add_argument("--user",default="latterdayavenger"); a=p.parse_args()
url=f"https://www.instagram.com/{a.user}/"
req=urllib.request.Request(url,headers={"User-Agent":"Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36"})
try:
    with urllib.request.urlopen(req,timeout=30) as r:
        body=r.read(200000).decode("utf-8","ignore"); final=r.geturl(); code=r.status
except urllib.error.HTTPError as e:
    print(f"HTTP {e.code} {url}"); sys.exit(2 if e.code==404 else 1)
except Exception as e:
    print(f"INCONCLUSIVE {type(e).__name__}: {e}"); sys.exit(1)
markers={"page_isnt_available":"Sorry, this page isn't available" in body,
"login_wall":"login" in final.lower(),
"username_in_page":a.user in body}
print(f"HTTP {code} final={final} markers={markers}")
if markers["page_isnt_available"]:
    print("RESULT: not available to this viewpoint (gone, renamed, or hidden) - not proof of deletion"); sys.exit(2)
print("RESULT: reachable or login-walled; absence NOT confirmed"); sys.exit(0)
