"""
storage_boot.py - keeps Kite Algo Desk's data in a PRIVATE GitHub repo, so nothing is lost when the free host restarts.

What it does (nothing else in the app changes):
  * at start-up it downloads your saved files (settings, trade journal, open positions, signal log) if they are missing locally
  * while the app runs it uploads them again within ~30-60 seconds of any change
Your API key / secret / access token are NEVER uploaded.

Turn it on by adding two secrets (Streamlit: Manage app -> Settings -> Secrets; server: .env):
    GITHUB_DATA_REPO  = "yourname/kite-algo-data"      (a PRIVATE repo - create it with a README so it has a main branch)
    GITHUB_DATA_TOKEN = "github_pat_..."                (fine-grained token, only that repo, Contents: Read and write)
and put these two lines at the very top of kite_algo_desk.py:
    import storage_boot
    storage_boot.start()
"""
import os, json, time, base64, hashlib, threading, datetime as dt
import urllib.request, urllib.error

DATA_DIR = os.environ.get("ALGO_DATA_DIR", ".")
# file name -> minimum seconds between uploads of that file
FILES = {"algo_settings.json": 20, "trade_journal_v2.csv": 20, "state.json": 45, "signal_log.csv": 300}


def _secret(name):
    v = os.environ.get(name)
    if v: return str(v).strip()
    try:
        import streamlit as st
        return str(st.secrets.get(name, "")).strip()
    except Exception:
        return ""


class CloudStore:
    def __init__(self, repo, token, data_dir=DATA_DIR, branch="main", folder="data", http=None, files=None):
        self.repo, self.token, self.branch, self.folder = repo, token, branch, folder.strip("/")
        self.dir, self.files = data_dir, dict(files or FILES)
        self.http = http or self._http
        self.sha, self.pushed, self.last = {}, {}, {}
        self.status, self.last_ok, self.errors = "starting", None, 0
        self._lock = threading.Lock(); self._thread = None

    # ---- GitHub API (plain urllib, no extra packages)
    def _http(self, method, path, body=None):
        req = urllib.request.Request(f"https://api.github.com/repos/{self.repo}{path}", method=method,
                                     data=None if body is None else json.dumps(body).encode(),
                                     headers={"Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json",
                                              "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "kite-algo-desk"})
        try:
            with urllib.request.urlopen(req, timeout=25) as r:
                return r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            try: return e.code, json.loads(e.read() or b"null")
            except Exception: return e.code, None

    def _remote(self, name):
        return self.http("GET", f"/contents/{self.folder}/{name}?ref={self.branch}")

    def _local(self, name): return os.path.join(self.dir, name)

    # ---- download what is missing locally
    def pull(self):
        got = []
        for name in self.files:
            try:
                if os.path.exists(self._local(name)): continue                # the local copy (server / Drive) always wins
                st, j = self._remote(name)
                if st == 200 and isinstance(j, dict):
                    data = base64.b64decode(j["content"]) if j.get("content") else None
                    if data is None:                                          # file over 1 MB: fetch through the blob API
                        s2, b = self.http("GET", f"/git/blobs/{j['sha']}")
                        data = base64.b64decode(b["content"]) if s2 == 200 else None
                    if data is not None:
                        os.makedirs(self.dir, exist_ok=True)
                        with open(self._local(name) + ".tmp", "wb") as f: f.write(data)
                        os.replace(self._local(name) + ".tmp", self._local(name))
                        self.sha[name], self.pushed[name] = j["sha"], hashlib.md5(data).hexdigest(); got.append(name)
                elif st not in (404,):
                    self.status = f"restore problem for {name}: HTTP {st} {(j or {}).get('message', '') if isinstance(j, dict) else ''}"[:120]
            except Exception as e:
                self.status = f"restore problem: {type(e).__name__}"
        if got: self.status = f"restored {', '.join(got)}"
        return got

    # ---- upload what changed
    def push(self, name, force=False):
        p = self._local(name)
        if not os.path.exists(p): return False
        with open(p, "rb") as f: data = f.read()
        h = hashlib.md5(data).hexdigest()
        if self.pushed.get(name) == h: return False
        if not force and time.time() - self.last.get(name, 0) < self.files.get(name, 60): return False
        body = {"message": f"{name} {dt.datetime.now():%Y-%m-%d %H:%M:%S}", "content": base64.b64encode(data).decode(), "branch": self.branch}
        if name in self.sha: body["sha"] = self.sha[name]
        for attempt in range(2):
            st, j = self.http("PUT", f"/contents/{self.folder}/{name}", body)
            if st in (200, 201):
                self.sha[name], self.pushed[name], self.last[name] = j["content"]["sha"], h, time.time()
                self.last_ok, self.status, self.errors = dt.datetime.now(), "saved", 0
                return True
            if st in (409, 422) and attempt == 0:                              # remote changed / sha missing: look it up and retry once
                s2, r = self._remote(name)
                if s2 == 200 and isinstance(r, dict): body["sha"] = r["sha"]
                else: body.pop("sha", None)
                continue
            break
        self.errors += 1; self.last[name] = time.time()
        msg = (j or {}).get("message", "") if isinstance(j, dict) else ""
        self.status = f"upload problem ({name}): HTTP {st} {msg}"[:140]
        return False

    def flush(self):
        with self._lock:
            for name in self.files:
                try: self.push(name, force=True)
                except Exception as e: self.status = f"upload problem: {type(e).__name__}"

    def _loop(self):
        while True:
            time.sleep(5)
            with self._lock:
                for name in self.files:
                    try: self.push(name)
                    except Exception as e: self.status = f"upload problem: {type(e).__name__}"

    def start_thread(self):
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._loop, daemon=True); self._thread.start()


_store = None


def start():
    """Call once at the top of the app. Safe to call on every Streamlit rerun."""
    global _store
    if _store is not None: return _store
    repo, token = _secret("GITHUB_DATA_REPO"), _secret("GITHUB_DATA_TOKEN")
    if not (repo and token): return None
    s = CloudStore(repo, token, branch=_secret("GITHUB_DATA_BRANCH") or "main")
    s.pull(); s.start_thread(); _store = s
    try: open(os.path.join(DATA_DIR, "cloud_backup_status.txt"), "w").write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}  {s.status}\n")
    except Exception: pass
    return s


def status():
    return "off (no GITHUB_DATA_REPO / GITHUB_DATA_TOKEN)" if _store is None else f"{_store.status}" + (f" · last save {_store.last_ok:%H:%M:%S}" if _store.last_ok else "")
