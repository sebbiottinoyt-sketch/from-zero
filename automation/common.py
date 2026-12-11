"""Funzioni condivise: percorsi, configurazione, stato, chiamate a OpenAI."""
import base64
import json
import os
import time

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EP_DIR = os.path.join(ROOT, "episodes")
DATA = os.path.join(ROOT, "data")
STATE_PATH = os.path.join(DATA, "state.json")
MOCK = os.environ.get("FZ_MOCK") == "1"  # prova senza Instagram/OpenAI


def load_json(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def config():
    return load_json(os.path.join(ROOT, "config.json"))


def state():
    return load_json(STATE_PATH)


def save_state(st):
    save_json(STATE_PATH, st)


def ep_folder(n):
    return os.path.join(EP_DIR, f"ep{n:02d}")


def log(msg):
    print(msg, flush=True)


# ----------------------------------------------------------------------------
# OpenAI (chiamate HTTP dirette, senza librerie extra)
# ----------------------------------------------------------------------------
def _key():
    k = os.environ.get("OPENAI_API_KEY")
    if not k:
        raise SystemExit("Manca OPENAI_API_KEY (secret di GitHub)")
    return k


def _post(url, retries=3, **kw):
    last = None
    for a in range(retries):
        try:
            r = requests.post(url, timeout=600, **kw)
            if r.status_code < 500 and r.status_code != 429:
                if r.status_code >= 400:
                    raise SystemExit(f"OpenAI errore {r.status_code}: {r.text[:800]}")
                return r.json()
            last = f"{r.status_code}: {r.text[:300]}"
        except requests.RequestException as e:
            last = str(e)
        time.sleep(5 * (a + 1))
    raise SystemExit(f"OpenAI non risponde: {last}")


def _image_part(path, detail="high"):
    with open(path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode()
    ext = "png" if path.lower().endswith(".png") else "jpeg"
    return {"type": "input_image", "image_url": f"data:image/{ext};base64,{b64}", "detail": detail}


def ask_json(model, system, user_text, schema, name, images=()):
    """Chiede al modello una risposta JSON che rispetta lo schema."""
    content = [{"type": "input_text", "text": user_text}]
    for p in images:
        content.append(p if isinstance(p, dict) else _image_part(p))
    body = {
        "model": model,
        "input": [{"role": "system", "content": [{"type": "input_text", "text": system}]},
                  {"role": "user", "content": content}],
        "text": {"format": {"type": "json_schema", "name": name, "schema": schema, "strict": True}},
    }
    data = _post("https://api.openai.com/v1/responses",
                 headers={"Authorization": f"Bearer {_key()}", "Content-Type": "application/json"}, json=body)
    text = data.get("output_text")
    if not text:
        for item in data.get("output", []):
            for c in item.get("content", []) or []:
                if c.get("type") in ("output_text", "text") and c.get("text"):
                    text = c["text"]
    if not text:
        raise SystemExit(f"Risposta senza testo: {str(data)[:500]}")
    return json.loads(text)


def make_image(model, prompt, refs, out_path, size="1024x1536", quality="medium"):
    """Crea un'immagine. Con refs usa le immagini di riferimento per tenere lo stesso personaggio."""
    headers = {"Authorization": f"Bearer {_key()}"}
    if refs:
        files = [("image[]", (os.path.basename(p), open(p, "rb"), "image/png")) for p in refs]
        data = {"model": model, "prompt": prompt, "size": size, "quality": quality, "n": "1"}
        res = _post("https://api.openai.com/v1/images/edits", headers=headers, data=data, files=files)
    else:
        res = _post("https://api.openai.com/v1/images/generations", headers=headers,
                    json={"model": model, "prompt": prompt, "size": size, "quality": quality, "n": 1})
    item = res["data"][0]
    if item.get("b64_json"):
        raw = base64.b64decode(item["b64_json"])
    else:
        raw = requests.get(item["url"], timeout=120).content
    with open(out_path, "wb") as f:
        f.write(raw)
    return out_path


# ----------------------------------------------------------------------------
# ElevenLabs (immagini con l'API Flows: POST /v1/flows/image, poi GET finche' e' pronta)
# ----------------------------------------------------------------------------
EL_API = "https://api.elevenlabs.io"


class ImageRefused(Exception):
    """Immagine rifiutata dal filtro (contenuto) o parametri non validi: non si riprova uguale."""


def el_key():
    k = os.environ.get("ELEVENLABS_API_KEY")
    if not k:
        raise SystemExit("Manca ELEVENLABS_API_KEY (secret di GitHub)")
    return k


def _el_ref(path):
    with open(path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode()
    low = path.lower()
    mime = "image/png" if low.endswith(".png") else "image/webp" if low.endswith(".webp") else "image/jpeg"
    return {"type": "inline_base64", "content_base64": b64, "mime_type": mime}


def el_make_image(model, prompt, refs, out_path, aspect_ratio="2:3", resolution="1K", quality="medium",
                  max_wait=900):
    """Crea un'immagine con ElevenLabs. Con refs (fino a 10) tiene lo stesso personaggio.
    Le generazioni fallite non vengono addebitate; in caso di errore temporaneo riprova (max 3 volte)."""
    headers = {"xi-api-key": el_key(), "Content-Type": "application/json"}
    body = {"model_id": model, "prompt": prompt, "aspect_ratio": aspect_ratio,
            "resolution": resolution, "quality": quality}
    if refs:
        body["images"] = [_el_ref(p) for p in refs[:10]]
    last = None
    for attempt in range(3):
        r = None
        for a in range(3):
            try:
                r = requests.post(f"{EL_API}/v1/flows/image", headers=headers, json=body, timeout=120)
                if r.status_code < 500 and r.status_code != 429:
                    break
                last = f"{r.status_code}: {r.text[:300]}"
            except requests.RequestException as e:
                last = str(e)
            time.sleep(10 * (a + 1))
        if r is None or r.status_code >= 400:
            raise SystemExit(f"ElevenLabs immagine errore: {last or (r.status_code, r.text[:800])}")
        gen_id = r.json()["id"]
        t0 = time.time()
        while time.time() - t0 < max_wait:
            time.sleep(6)
            try:
                g = requests.get(f"{EL_API}/v1/flows/image/{gen_id}", headers=headers, timeout=60)
            except requests.RequestException as e:
                last = str(e)
                continue
            if g.status_code >= 400:
                last = f"{g.status_code}: {g.text[:300]}"
                continue
            d = g.json()
            if d.get("status") == "completed":
                raw = requests.get(d["content_url"], timeout=180).content
                if "png" not in d.get("content_mime_type", "png") and out_path.lower().endswith(".png"):
                    # converte in PNG per il montaggio (stesso nome file di prima)
                    import io
                    from PIL import Image
                    buf = io.BytesIO()
                    Image.open(io.BytesIO(raw)).convert("RGB").save(buf, "PNG")
                    raw = buf.getvalue()
                with open(out_path, "wb") as f:
                    f.write(raw)
                return out_path
            if d.get("status") == "failed":
                last = f"{d.get('failure_reason')}: {d.get('error_message')}"
                if d.get("failure_reason") in ("moderated", "invalid_parameters"):
                    raise ImageRefused(f"ElevenLabs ha rifiutato l'immagine ({last})")
                break
        else:
            last = f"tempo scaduto per la generazione {gen_id}"
        log(f"  (immagine non riuscita, riprovo: {last})")
    raise SystemExit(f"ElevenLabs immagine non riuscita: {last}")
