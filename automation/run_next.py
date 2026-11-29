"""Regista della pipeline.

  python automation/run_next.py make      -> legge Instagram, scrive il copione, crea immagini e video
  python automation/run_next.py publish   -> pubblica l'ultimo episodio (solo se auto_publish è true)
  python automation/run_next.py publish --force -> pubblica anche con auto_publish false

Se un passaggio si interrompe, rilanciando riparte da dove era arrivato.
"""
import os
import sys
from datetime import datetime, timedelta, timezone

from common import DATA, MOCK, ROOT, config, ep_folder, load_json, log, save_state, state

sys.path.insert(0, ROOT)


def final_stats(ep):
    st = dict(ep.get("stats") or {"home": "NO", "job": "NO"})
    for s in ep["scenes"]:
        st.update(s.get("stats") or {})
    return st


def make():
    import auto_anim
    import collect
    import images
    import render
    import write_episode

    st = state()
    last = st["episodes"][-1]
    n = last["episode"] + 1
    folder = ep_folder(n)
    if os.path.exists(os.path.join(ROOT, "output", f"ep{n:02d}.mp4")):
        log(f"L'episodio {n} è già pronto: pubblicalo prima di crearne un altro.")
        return None
    if last["episode"] > 1 and not last.get("media_id") and not MOCK:
        if config().get("auto_publish") and last.get("auto"):
            log(f"L'episodio {last['episode']} è pronto ma non ancora pubblicato: lo pubblica il passo successivo.")
            return None
        raise SystemExit(f"L'episodio {last['episode']} non risulta pubblicato: pubblicalo (workflow "
                         "'Pubblica episodio') prima di crearne uno nuovo.")
    gap = config().get("min_hours_between_episodes", 20)
    published = last.get("published_at")
    if not published and not MOCK:  # pubblicato a mano: l'ora la prende dal Reel su Instagram
        import ig
        lr = ig.latest_reel()
        known = {e.get("media_id") for e in st["episodes"][:-1] if e.get("media_id")}
        if lr and lr.get("timestamp") and lr["id"] not in known:
            published = lr["timestamp"].replace("+0000", "+00:00")
    if published and not MOCK and not os.environ.get("FZ_NOW"):
        now = datetime.now(timezone.utc)
        pub = datetime.fromisoformat(published)
        earliest = pub + timedelta(hours=gap)
        slot = config().get("publish_time_utc")  # es. "23:45" = 18:45 a New York (inverno)
        target = earliest
        if slot:
            hh, mm = (int(x) for x in str(slot).split(":"))
            target = earliest.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if target < earliest:
                target += timedelta(days=1)
        if now < target:
            log(f"Prossimo episodio dalle {target:%Y-%m-%d %H:%M} UTC (ultimo uscito {pub:%Y-%m-%d %H:%M} UTC): aspetto.")
            return None

    ep_json = os.path.join(folder, "episode.json")
    if not os.path.exists(ep_json):
        collect.collect(n)  # dati freschi finche' la puntata non e' scritta
    else:
        log(f"Copione gia' scritto: uso i dati Instagram gia' raccolti per l'episodio {n}")
    if not os.path.exists(ep_json):
        write_episode.write(n)
    else:
        log(f"Copione dell'episodio {n} già scritto")
    images.make_images(n)
    auto_anim.animate(n)
    os.environ.setdefault("KOKORO_DIR", os.path.join(ROOT, "kokoro"))
    render.render_episode(folder)
    try:  # storia con l'invito a guardare la puntata: se non riesce, la puntata esce lo stesso
        import story
        story.build(n)
    except Exception as e:  # noqa: BLE001
        log(f"  ATTENZIONE: storia non creata ({type(e).__name__}: {str(e)[:200]})")

    ep = load_json(ep_json)
    script = load_json(os.path.join(DATA, f"script_ep{n:02d}.json")) or {}
    st = state()
    col = load_json(os.path.join(DATA, f"collect_ep{n:02d}.json")) or {}
    st["episodes"][-1]["followers_counted"] = col.get("followers")
    for f in col.get("supporters", []):
        st.setdefault("featured", {}).setdefault(f["username"], []).append(n)
    st["episodes"].append({
        "episode": n, "folder": f"ep{n:02d}", "day_label": ep.get("day_label"), "title": ep.get("title"),
        "summary": script.get("summary", ""), "vote_options": next(
            ([o["label"] if isinstance(o, dict) else o for o in s["cta"]["options"]]
             for s in ep["scenes"] if s.get("cta")), []),
        "stats": final_stats(ep), "arc": ep.get("arc"),
        "final_net_worth": render.final_worth(ep), "media_id": None, "permalink": None,
        "published_at": None, "followers_at_publish": None, "auto": True,
    })
    save_state(st)
    log(f"Episodio {n} pronto: output/ep{n:02d}.mp4")
    return n


def publish(force=False):
    import publish as pub
    if not config().get("auto_publish") and not force:
        log("Pubblicazione automatica disattivata (auto_publish: false): guarda il video e usa "
            "il workflow 'Pubblica episodio'.")
        return
    st = state()
    last = st["episodes"][-1]
    if config().get("require_review") and not force and not last.get("media_id"):
        if adopt_manual(st, last):
            return
        log(f"Episodio {last['episode']} pronto: aspetta il secondo controllo (revisione) prima di uscire.")
        return
    if last.get("media_id") or not last.get("auto"):
        # gli episodi pubblicati a mano (come l'episodio 1) non vanno mai ripubblicati
        log("Niente da pubblicare.")
        return
    if adopt_manual(st, last):
        return
    pub.publish(last["episode"])


def adopt_manual(st, last):
    """Se l'episodio e' gia' stato pubblicato a mano dall'app, lo registra invece di ripubblicarlo."""
    if MOCK:
        return False
    import ig
    lr = ig.latest_reel()
    known = {e.get("media_id") for e in st["episodes"] if e.get("media_id")}
    if not lr or lr["id"] in known:
        return False
    info = ig.media_info(lr["id"])
    last["media_id"] = lr["id"]
    last["permalink"] = info.get("permalink") or lr.get("permalink")
    last["published_at"] = (lr.get("timestamp") or "").replace("+0000", "+00:00") or \
        datetime.now(timezone.utc).isoformat(timespec="seconds")
    last["followers_at_publish"] = ig.me().get("followers_count")
    last["manual"] = True
    save_state(st)
    log(f"Episodio {last['episode']} già pubblicato a mano: {last['permalink']} (non lo ripubblico)")
    return True


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "make"
    if cmd == "make":
        make()
    elif cmd == "publish":
        publish(force="--force" in sys.argv)
    else:
        raise SystemExit(__doc__)
