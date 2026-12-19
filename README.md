# Kite Algo Desk Pro - always-on hosting

GitHub only **stores** the code; something has to **run** it. Two ways:

| | A) Streamlit Community Cloud | B) Your own small server (recommended) |
|---|---|---|
| Cost | free | free (Oracle Cloud "Always Free") to ~₹300-500/month |
| Runs while your laptop is off | only while the page is awake - it **sleeps** when nobody opens it, so the algo stops | **yes, 24x7** |
| Journal / settings kept | **no** - files are wiped on restart | yes (`data/` folder) |
| Static IP for REAL orders | no (Zerodha will reject orders) | **yes** - whitelist it in Kite |
| Good for | trying the page / PAPER with the tab open | daily trading, PAPER and REAL |

## Step 1 - put the code on GitHub (both options)
1. github.com -> **New repository** -> name `kite-algo-desk` -> **Private** (important).
2. Upload everything in this folder (Add file -> Upload files). `.env` and `data/` are ignored automatically.

## Step 2 - Zerodha (Kite Connect developer console)
* **Redirect URL** = the address of your page: `https://YOURNAME.duckdns.org/` (option B) or your `https://....streamlit.app/` (option A). Exactly as in the browser bar.
* REAL orders only: **Primary static IP** = your server's public IP (SEBI rule). Not possible on option A.

## Option B - server (recommended)
1. Create a Linux server (Ubuntu 22.04/24.04) in a **Mumbai** region: Oracle Cloud Always Free, AWS Lightsail, DigitalOcean, etc. Reserve/keep its public IP.
2. Free domain: duckdns.org -> create `yourname.duckdns.org` pointing to the server IP. Open ports 80 and 443 in the provider's firewall.
3. On the server:
   ```bash
   curl -fsSL https://get.docker.com | sh
   git clone https://github.com/YOURUSER/kite-algo-desk.git && cd kite-algo-desk
   cp .env.example .env && nano .env        # API key/secret, a long APP_PASSWORD, your DOMAIN
   docker compose up -d --build
   ```
4. Open `https://yourname.duckdns.org` -> password -> choose PAPER/REAL -> **Login with Zerodha**. Done: it connects by itself and keeps running when you close the tab.
5. Update later: `cd kite-algo-desk && git pull && docker compose up -d --build` (data is kept).

Daily routine: Zerodha logins expire every morning, so each day open the link, enter the password and press **Login with Zerodha** once (about 10 seconds). PAPER sessions also resume by themselves after a server restart; REAL always asks you.

## Option A - Streamlit Community Cloud (quick try only)
share.streamlit.io -> **New app** -> pick the repo, main file `kite_algo_desk.py` -> Advanced settings -> **Secrets**: paste `.streamlit/secrets.toml.example` with your values. Remember: it sleeps when idle, forgets files, and has no static IP.

## Safety
* Always set `APP_PASSWORD` - the page can place real orders.
* Keep the repo **private**; never commit `.env` or your API secret.
* Start with PAPER. REAL needs the static IP whitelisted and funds available.
