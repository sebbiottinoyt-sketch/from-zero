"""Instagram API: follower, like, commenti, pubblicazione Reel.

Funziona con il token del "login unificato" di Meta (graph.facebook.com + ID dell'account Instagram,
token che non scade) e con il vecchio "login di Instagram" (graph.instagram.com, token da 60 giorni).
"""
import json
import re
import os
import time

import requests

from common import MOCK, ROOT, config, load_json, log

MOCK_DIR = os.path.join(ROOT, "automation", "mock")


def hide(text):
    """Non mostrare mai il token nei log (il repository e' pubblico)."""
    import re
    return re.sub(r"(EAA|IG)[A-Za-z0-9_\-]{10,}", "[TOKEN NASCOSTO]", str(text))


_HOST = None  # per provare un altro indirizzo dell'API senza cambiare config.json


def _cfg():
    c = config()["instagram"]
    return (_HOST or c["api_host"]).rstrip("/"), c["api_version"]


def unified():
    return "graph.facebook.com" in config()["instagram"]["api_host"]


def ig_id():
    """ID dell'account Instagram (serve con il login unificato)."""
    v = os.environ.get("IG_USER_ID") or str(config()["instagram"].get("user_id") or "").strip()
    if not v and unified() and not MOCK:
        raise SystemExit("Manca l'ID dell'account Instagram: mettilo in config.json -> instagram -> user_id")
    return v or "me"


def token():
    t = "".join((os.environ.get("IG_TOKEN") or "").split())
    if not t and not MOCK:
        raise SystemExit("Manca IG_TOKEN (secret di GitHub)")
    return t


def _get(path, params=None):
    host, ver = _cfg()
    p = dict(params or {})
    p["access_token"] = token()
    url = path if path.startswith("http") else f"{host}/{ver}/{path.lstrip('/')}"
    for a in range(3):
        r = requests.get(url, params=p if not path.startswith("http") else None, timeout=60)
        if r.status_code < 500:
            break
        time.sleep(4 * (a + 1))
    if r.status_code >= 400:
        raise SystemExit(f"Instagram errore {r.status_code} su {path}: {hide(r.text[:600])}")
    return r.json()


def _post(path, params):
    host, ver = _cfg()
    p = dict(params)
    p["access_token"] = token()
    r = requests.post(f"{host}/{ver}/{path.lstrip('/')}", data=p, timeout=120)
    if r.status_code >= 400:
        raise RuntimeError(f"Instagram errore {r.status_code} su {path}: {hide(r.text[:600])}")
    return r.json()


def refresh_token():
    """Rinnova il token (vale 60 giorni). Restituisce il nuovo token o None."""
    if MOCK or unified():  # il token di sistema del login unificato non scade
        return None
    host, _ = _cfg()
    r = requests.get(f"{host}/refresh_access_token",
                     params={"grant_type": "ig_refresh_token", "access_token": token()}, timeout=60)
    if r.status_code != 200:
        log(f"  (token non rinnovato: {r.text[:200]})")
        return None
    return r.json().get("access_token")


def me():
    if MOCK:
        return load_json(os.path.join(MOCK_DIR, "me.json"))
    if unified():
        d = _get(ig_id(), {"fields": "id,username,followers_count,media_count"})
        d["user_id"] = d.get("id")
        return d
    return _get("me", {"fields": "user_id,username,followers_count,media_count"})


def media_info(media_id):
    if MOCK:
        return load_json(os.path.join(MOCK_DIR, "media.json"))
    return _get(media_id, {"fields": "id,like_count,comments_count,permalink,timestamp,media_product_type"})


def latest_reel():
    if MOCK:
        return load_json(os.path.join(MOCK_DIR, "media.json"))
    data = _get(f"{ig_id()}/media", {"fields": "id,media_product_type,timestamp,permalink", "limit": 10})
    for m in data.get("data", []):
        if m.get("media_product_type") == "REELS":
            return m
    return None


def comments(media_id):
    """Tutti i commenti (con risposte) di un Reel."""
    if MOCK:
        return load_json(os.path.join(MOCK_DIR, "comments.json"))
    out = []
    data = _get(f"{media_id}/comments", {
        "fields": "id,text,username,like_count,timestamp,replies{id,text,username,like_count,timestamp}",
        "limit": 50})
    while True:
        for c in data.get("data", []):
            reps = (c.pop("replies", None) or {}).get("data", [])
            out.append(c)
            out.extend(reps)
        nxt = data.get("paging", {}).get("next")
        if not nxt:
            break
        r = requests.get(nxt, timeout=60)
        if r.status_code >= 400:
            break
        data = r.json()
    return out


def _make_container(uid, params, video_path=None):
    """Crea il contenitore: dal link pubblico, oppure caricando direttamente il file (upload "resumable")."""
    p = dict(params)
    if video_path:
        p.pop("video_url", None)
        p["upload_type"] = "resumable"
    try:
        cont = _post(f"{uid}/media", p)
    except RuntimeError as e:
        if "is_ai_generated" in p and "is_ai_generated" in str(e):
            p.pop("is_ai_generated")
            cont = _post(f"{uid}/media", p)
        else:
            raise
    cid = cont["id"]
    if video_path:
        _, ver = _cfg()
        size = os.path.getsize(video_path)
        with open(video_path, "rb") as f:
            r = requests.post(cont.get("uri") or f"https://rupload.facebook.com/ig-api-upload/{ver}/{cid}",
                              headers={"Authorization": f"OAuth {token()}", "offset": "0",
                                       "file_size": str(size)}, data=f, timeout=600)
        if r.status_code >= 400:
            raise RuntimeError(f"caricamento del file non riuscito {r.status_code}: {hide(r.text[:300])}")
        log(f"  file caricato direttamente su Instagram ({size // 1024 // 1024} MB)")
    log(f"  contenitore {cid}: attendo l'elaborazione del video...")
    for _ in range(60):
        st = _get(cid, {"fields": "status_code,status"})
        code = st.get("status_code")
        if code == "FINISHED":
            return cid
        if code in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram non ha accettato il video: {json.dumps(st)}")
        time.sleep(10)
    raise RuntimeError("Instagram ci mette troppo a elaborare il video")


def _try_publish(uid, cid, started, tries):
    last = None
    for attempt in range(tries):
        try:
            pub = _post(f"{uid}/media_publish", {"creation_id": cid})
            return _get(pub["id"], {"fields": "id,permalink,timestamp"}), None
        except RuntimeError as e:
            last = e
            log(f"    pubblicazione non riuscita ({attempt + 1}/{tries}): {str(e)[:220]}")
        # a volte Instagram risponde "errore" ma il Reel esce lo stesso: controllo prima di riprovare
        time.sleep(45)
        done = _published_since(cid, started)
        if done:
            log("    Instagram aveva dato errore, ma il Reel risulta pubblicato.")
            return done, None
    return None, last


def diagnose(uid):
    """Scrive nel log cosa dice Meta del token e dell'account (non mostra mai il token)."""
    host, ver = _cfg()
    log("  --- DIAGNOSI ---")
    try:
        r = requests.get(f"https://graph.facebook.com/{ver}/debug_token",
                         params={"input_token": token(), "access_token": token()}, timeout=60)
        d = r.json().get("data", r.json())
        log(f"  token: tipo={d.get('type')} valido={d.get('is_valid')} scade={d.get('expires_at')} "
            f"permessi={d.get('scopes')}")
        for g in d.get("granular_scopes", []) or []:
            log(f"    {g.get('scope')}: {g.get('target_ids')}")
    except Exception as e:  # noqa: BLE001
        log(f"  token: non leggibile ({hide(str(e))[:150]})")
    for path, params in ((uid, {"fields": "id,username,followers_count,media_count"}),
                         (f"{uid}/content_publishing_limit", {"fields": "config,quota_usage"})):
        try:
            log(f"  {path.split('/')[-1]}: {json.dumps(_get(path, params))[:300]}")
        except (RuntimeError, SystemExit) as e:
            log(f"  {path.split('/')[-1]}: ERRORE {str(e)[:300]}")
    log("  ---------------")


def publish_reel(video_url, caption, ai_label=True, video_path=None, cover_url=None):
    """Pubblica il Reel. Se Instagram rifiuta, prova strade diverse e scrive nel log quale funziona."""
    global _HOST
    if MOCK:
        log(f"  [prova] pubblicherei {video_url}")
        return {"id": "MOCK_MEDIA", "permalink": "https://instagram.com/p/mock"}
    acct = me()
    uid = acct["user_id"]
    diagnose(uid)
    base = {"media_type": "REELS", "video_url": video_url, "caption": caption, "share_to_feed": "true"}
    if cover_url:
        base["cover_url"] = cover_url
    if ai_label:
        base["is_ai_generated"] = "true"
    no_ai = {k: v for k, v in base.items() if k != "is_ai_generated"}
    plain = dict(no_ai, caption=re.sub(r"@([A-Za-z0-9._]+)", r"\1", caption))
    short = dict(no_ai, caption=caption.strip().splitlines()[0][:150] if caption.strip() else "")
    has_file = bool(video_path and os.path.exists(video_path))
    other_host = "https://graph.instagram.com" if unified() else "https://graph.facebook.com"
    ways = [("link pubblico", base, None, None, 1),
            ("senza etichetta IA", no_ai, None, None, 1),
            ("senza etichetta IA e senza @menzioni", plain, None, None, 1),
            ("descrizione di una sola riga", short, None, None, 1),
            (f"indirizzo API {other_host.split('//')[1]}", short, None, other_host, 1)]
    if has_file:
        ways.append(("file caricato direttamente", short, video_path, None, 1))
    started = time.time()
    errors = []
    for i, (name, params, path, host, tries) in enumerate(ways, 1):
        log(f"  Strada {i}/{len(ways)}: {name}")
        if i > 1:
            done = _published_since(None, started)
            if done:
                return done
        _HOST = host
        try:
            cid = _make_container(uid, params, path)
            info, err = _try_publish(uid, cid, started, tries)
        except (RuntimeError, SystemExit) as e:
            info, err = None, e
            log(f"    non riuscita: {str(e)[:220]}")
        finally:
            _HOST = None
        if info:
            log(f"  PUBBLICATO con la strada: {name}")
            return info
        errors.append(f"{name}: {str(err)[:150]}")
    raise SystemExit("Instagram non pubblica il Reel in nessun modo:\n" + "\n".join(errors))


def publish_story(video_url, video_path=None):
    """Pubblica un video come storia (24 ore). Prima dal link pubblico, poi caricando il file."""
    if MOCK:
        log(f"  [prova] pubblicherei la storia {video_url}")
        return {"id": "MOCK_STORY"}
    uid = me()["user_id"]
    ways = [("link pubblico", None)]
    if video_path and os.path.exists(video_path):
        ways.append(("file caricato direttamente", video_path))
    errors = []
    for name, path in ways:
        try:
            cid = _make_container(uid, {"media_type": "STORIES", "video_url": video_url}, path)
            pub = _post(f"{uid}/media_publish", {"creation_id": cid})
            log(f"  Storia pubblicata ({name})")
            return {"id": pub["id"]}
        except (RuntimeError, SystemExit) as e:
            log(f"    storia non riuscita ({name}): {str(e)[:220]}")
            errors.append(f"{name}: {str(e)[:150]}")
    raise RuntimeError("Instagram non pubblica la storia: " + " | ".join(errors))


def _published_since(cid, started):
    """Il Reel di questo contenitore e' gia' online? (evita doppioni quando si riprova)"""
    try:
        if cid and _get(cid, {"fields": "status_code"}).get("status_code") == "PUBLISHED":
            lr = latest_reel()
            if lr:
                return _get(lr["id"], {"fields": "id,permalink,timestamp"})
        lr = latest_reel()
        if lr and lr.get("timestamp"):
            from datetime import datetime
            ts = datetime.fromisoformat(lr["timestamp"].replace("+0000", "+00:00")).timestamp()
            if ts >= started - 600:
                return _get(lr["id"], {"fields": "id,permalink,timestamp"})
    except (RuntimeError, SystemExit) as e:
        log(f"  (controllo pubblicazione non riuscito: {str(e)[:200]})")
    return None
