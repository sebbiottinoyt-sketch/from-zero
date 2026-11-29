"""Pubblica un episodio già montato come Reel su Instagram.

Il video deve essere raggiungibile da Instagram: si usa il link "raw" di GitHub (repository pubblico).
Uso: python automation/publish.py 2
"""
import os
import subprocess
import sys
from datetime import datetime, timezone

import ig
from common import MOCK, ROOT, config, ep_folder, load_json, log, save_state, state


def video_url(name):
    repo = os.environ.get("GITHUB_REPOSITORY")
    if not repo and not MOCK:
        raise SystemExit("GITHUB_REPOSITORY non impostato (va eseguito su GitHub Actions)")
    try:
        sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    except Exception:
        sha = "main"
    return f"https://raw.githubusercontent.com/{repo or 'utente/from-zero'}/{sha or 'main'}/output/{name}.mp4"


def quality_check(name, caption):
    """Primo controllo automatico prima di pubblicare: se qualcosa non va, NON pubblica."""
    import json as _json
    path = os.path.join(ROOT, "output", f"{name}.mp4")
    problems = []
    try:
        pr = _json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                                         "stream=codec_type,width,height:format=duration", "-of", "json", path],
                                        capture_output=True, text=True).stdout or "{}")
        dur = float(pr.get("format", {}).get("duration", 0))
        kinds = {s.get("codec_type") for s in pr.get("streams", [])}
        vid = next((s for s in pr.get("streams", []) if s.get("codec_type") == "video"), {})
        if not 15 <= dur <= 90:
            problems.append(f"durata strana: {dur:.1f}s")
        if "audio" not in kinds:
            problems.append("manca l'audio")
        if (vid.get("width"), vid.get("height")) != (1080, 1920):
            problems.append(f"formato {vid.get('width')}x{vid.get('height')} invece di 1080x1920")
        for t in (0.0, 1.2):
            raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(t), "-i", path, "-frames:v", "1", "-vf",
                                  "scale=54:96,format=gray", "-f", "rawvideo", "-"], capture_output=True).stdout
            if raw and sum(raw) / len(raw) < 12:
                problems.append(f"fotogramma a {t}s quasi nero (copertina/gancio)")
    except FileNotFoundError:
        log("  (ffprobe non disponibile: salto il controllo del video)")
    if not caption.strip():
        problems.append("descrizione vuota")
    if len(caption) > 2200:
        problems.append("descrizione troppo lunga")
    if problems:
        raise SystemExit("Controllo qualità NON superato, non pubblico: " + "; ".join(problems))
    log("  Controllo qualità superato (durata, audio, formato, copertina, descrizione).")


def publish(n):
    cfg = config()
    st = state()
    rec = next((e for e in st["episodes"] if e["episode"] == n), None)
    if rec is None:
        raise SystemExit(f"L'episodio {n} non è nello stato: va prima creato")
    if rec.get("media_id") and not MOCK:
        log(f"Episodio {n} già pubblicato: {rec.get('permalink')}")
        return rec
    name = f"ep{n:02d}"
    if not os.path.exists(os.path.join(ROOT, "output", f"{name}.mp4")):
        raise SystemExit(f"Manca output/{name}.mp4")
    ep = load_json(os.path.join(ep_folder(n), "episode.json"))
    caption = ep.get("instagram_caption", "")
    quality_check(name, caption)
    url = video_url(name)
    cover = os.path.join(ROOT, "output", f"{name}_cover.jpg")
    cover_url = url.replace(f"/output/{name}.mp4", f"/output/{name}_cover.jpg") if os.path.exists(cover) else None
    log(f"Pubblico l'episodio {n} da {url}" + (" con copertina" if cover_url else ""))
    info = ig.publish_reel(url, caption, ai_label=cfg.get("ai_label", True),
                           video_path=os.path.join(ROOT, "output", f"{name}.mp4"), cover_url=cover_url)
    acct = ig.me()
    rec["media_id"] = info["id"]
    rec["permalink"] = info.get("permalink")
    rec["published_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rec["followers_at_publish"] = acct.get("followers_count")
    save_state(st)
    log(f"Pubblicato: {rec['permalink']}")
    story(n, rec, st)
    return rec


def story(n, rec, st):
    """Storia automatica con l'invito a guardare la puntata (fatta per poter essere sponsorizzata).
    Se non riesce, la puntata resta pubblicata lo stesso."""
    name = f"ep{n:02d}_story"
    path = os.path.join(ROOT, "output", f"{name}.mp4")
    if rec.get("story_id") or not os.path.exists(path):
        if not os.path.exists(path):
            log("  Storia: manca output/" + name + ".mp4, la salto")
        return
    try:
        url = video_url(name)
        log(f"Pubblico la storia da {url}")
        info = ig.publish_story(url, video_path=path)
        rec["story_id"] = info.get("id")
        save_state(st)
    except Exception as e:  # noqa: BLE001
        log(f"  ATTENZIONE: storia non pubblicata ({str(e)[:300]}). La puntata è comunque online.")


def publish_story_only(n):
    """Pubblica solo la storia di una puntata gia' uscita (workflow "Pubblica storia")."""
    st = state()
    rec = next((e for e in st["episodes"] if e["episode"] == n), None)
    if rec is None:
        raise SystemExit(f"L'episodio {n} non è nello stato")
    if not os.path.exists(os.path.join(ROOT, "output", f"ep{n:02d}_story.mp4")):
        raise SystemExit(f"Manca output/ep{n:02d}_story.mp4: va prima creata")
    if rec.get("story_id"):
        log(f"La storia dell'episodio {n} è già stata pubblicata ({rec['story_id']})")
        return
    story(n, rec, st)
    if not rec.get("story_id"):
        raise SystemExit("Storia non pubblicata: guarda il log sopra")


def last_published():
    eps = [e for e in state()["episodes"] if e.get("media_id")]
    return eps[-1]["episode"] if eps else state()["episodes"][-1]["episode"]


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if "--story" in sys.argv:
        publish_story_only(int(args[0]) if args else last_published())
    else:
        publish(int(args[0]) if args else state()["episodes"][-1]["episode"])
