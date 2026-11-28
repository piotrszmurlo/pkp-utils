"""Log in to ebilet.intercity.pl with email/password, save OAuth tokens, fetch ticket list.
Usage: login.py EMAIL_FILE PASSWORD_FILE DATA_DIR
"""
import asyncio, base64, json, os, sys, time
from playwright.async_api import async_playwright

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/155.0.0.0 Safari/537.36"
email = open(sys.argv[1]).read().strip()
password = open(sys.argv[2]).read().rstrip("\n")
data_dir = sys.argv[3]

def jwt_exp(tok):
    try:
        p = tok.split(".")[1]; p += "=" * (-len(p) % 4)
        return json.loads(base64.urlsafe_b64decode(p)).get("exp")
    except Exception:
        return None

def write_private(path, obj):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f: json.dump(obj, f, ensure_ascii=False, indent=2)

LIST_JS = """async (body) => {
  const tok = JSON.parse(sessionStorage.getItem('eic2Token')).access_token;
  const r = await fetch('https://api-gateway.intercity.pl/server/private/endpoint/Sprzedaz', {
    method: 'POST', headers: {'Content-Type':'application/json', Accept:'application/json', Authorization:'Bearer '+tok},
    body: JSON.stringify(body)});
  return {status: r.status, body: await r.text()};
}"""

async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(executable_path="/usr/bin/chromium", headless=True,
                                    args=["--disable-blink-features=AutomationControlled"])
        ctx = await b.new_context(locale="pl-PL", user_agent=UA, viewport={"width": 1280, "height": 900})
        pg = await ctx.new_page()
        await pg.goto("https://ebilet.intercity.pl/profil", wait_until="domcontentloaded", timeout=60000)
        try: await pg.click("#CybotCookiebotDialogBodyButtonDecline", timeout=15000)
        except Exception: pass
        await pg.get_by_role("button", name="Zaloguj się").first.click()
        await pg.wait_for_url("**sso.intercity.pl/**", timeout=30000)
        await pg.fill("#username", email)
        await pg.fill("#password", password)
        await pg.wait_for_timeout(800)
        await pg.click("#submit-btn")
        try:
            await pg.wait_for_url("https://ebilet.intercity.pl/**", timeout=45000)
            await pg.wait_for_function("() => sessionStorage.getItem('eic2Token')", timeout=30000)
        except Exception:
            print("LOGIN FAILED, url:", pg.url)
            err = await pg.evaluate("() => [...document.querySelectorAll('.alert, .error, .invalid-feedback, [class*=error]')].map(e=>e.innerText.trim()).filter(Boolean)")
            print("page messages:", err)
            await pg.screenshot(path=os.path.join(data_dir, "login_failed.png"))
            await b.close(); sys.exit(2)
        tok = json.loads(await pg.evaluate("() => sessionStorage.getItem('eic2Token')"))
        tok["saved_at"] = int(time.time())
        write_private(os.path.join(data_dir, "token.json"), tok)
        now = time.time()
        print("token keys:", sorted(tok))
        for k in ("access_token", "refresh_token"):
            e = jwt_exp(tok.get(k, ""))
            print(f"{k}: expires in", f"{(e-now)/3600:.1f} h" if e else "unknown (not JWT)")
        if "expires_in" in tok: print("expires_in:", tok["expires_in"])

        results = {}
        for name, body in {"upcoming": {"biletTyp":1,"historia":0},"history": {"biletTyp":1,"historia":1}}.items():
            body.update(wynikowNaStronie=20, listaTyp=2, sortowanie=0, numerStrony=1, urzadzenieNr="956", metoda="pobierzIdentyfikatoryBiletow")
            r = await pg.evaluate(LIST_JS, body)
            print(name, "HTTP", r["status"], "bytes", len(r["body"]))
            try: results[name] = json.loads(r["body"])
            except Exception: results[name] = r["body"]
        write_private(os.path.join(data_dir, "ticket_list.json"), results)
        def shape(o, d=0):
            if isinstance(o, dict): return {k: shape(v, d+1) for k, v in o.items()} if d < 4 else "{...}"
            if isinstance(o, list): return [shape(o[0], d+1), f"len={len(o)}"] if o else []
            return type(o).__name__
        print(json.dumps(shape(results), indent=1)[:3000])
        await b.close()

asyncio.run(main())
