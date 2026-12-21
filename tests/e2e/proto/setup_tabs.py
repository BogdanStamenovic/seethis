# Opens the standard test tabs in a Chrome on DevTools PORT and fills the form; prints the snapshot JSON.
import json, sys, time
from seethis.adapters import cdp
P = int(sys.argv[1]); B = sys.argv[2]; YT = sys.argv[3] if len(sys.argv) > 3 else ""
assert cdp.wait_up(P, 30)
token = __import__("secrets").token_hex(6)
first = cdp.pages(P)[0]["id"]  # the video tab from the command line
t = cdp.open_tab(P, B + "/login?user=alice"); time.sleep(0.7)
cdp.evaluate(P, t, f"localStorage.setItem('tok','{token}'); sessionStorage.setItem('st','s-{token}'); 1")
for n in (1, 2, 3):
    cdp.evaluate(P, t, f"location.href='{B}/page/{n}'; 1"); time.sleep(0.6)
cdp.evaluate(P, t, "history.back(); 1"); time.sleep(0.6)  # now on page/2, with forward history to page/3
cdp.evaluate(P, t, "window.scrollTo(0, 800); 1")
f = cdp.open_tab(P, B + "/form"); time.sleep(0.7)
cdp.evaluate(P, f, f"""document.getElementById('name').value='Ana Petrović'; document.getElementById('email').value='ana@example.org';
document.getElementById('qty').value='3'; document.getElementById('notes').value='first line\\nsecond ✓ {token}';
document.getElementById('size').value='L'; document.getElementById('terms').checked=true; document.getElementById('pay_cash').checked=true;
document.getElementById('extras').options[2].selected=true; document.getElementById('rich').innerHTML='<b>bold</b> {token}';
window.__live='live-{token}'; const n=document.getElementById('notes'); n.focus(); n.setSelectionRange(4,9); window.scrollTo(0,40); 1""")
if YT:
    y = cdp.open_tab(P, YT)
print(json.dumps({"token": token}))
