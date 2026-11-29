"""Storia Instagram automatica di una puntata (10-15 secondi), fatta per poter essere sponsorizzata.

Prende l'apertura della puntata (la scena forte) e il colpo di scena, poi chiude con l'invito a guardare la
puntata intera sul profilo. Niente soldi per follower/like, niente "tag your friends", niente premi: passa le
regole spam degli Standard pubblicitari di Meta anche nelle puntate normali.
Uso: python automation/story.py 4   -> output/ep04_story.mp4
"""
import copy
import json
import os
import shutil
import sys
import tempfile

from common import ROOT, config, ep_folder, load_json, log
from write_episode import AUDIENCE_WORDS, ad_safe

NUMBERS = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven",
           "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen", "twenty"]
KEEP_OVERLAYS = ("hook", "card", "dm", "say", "tag", "alert")


def _clean_scene(sc):
    """Copia della scena senza niente che parli di follower, like, tag, voti o commenti del pubblico."""
    if not ad_safe(sc.get("narration", "")):
        return None
    s = copy.deepcopy(sc)
    s.pop("cta", None)
    s["money"] = [m for m in s.get("money", [])
                  if not any(w in (m.get("label") or "").upper() for w in AUDIENCE_WORDS)]
    if not s["money"]:
        s.pop("money")
    ovs = [o for o in s.get("overlays", []) if o.get("type") in KEEP_OVERLAYS
           and ad_safe(" ".join(str(v) for v in o.values()))]
    if ovs:
        s["overlays"] = ovs
    else:
        s.pop("overlays", None)
    s.pop("timer", None)
    return s


def _cash_before(ep, idx):
    v = ep.get("net_worth", 0)
    for s in ep["scenes"][:idx]:
        v += sum(m["amount"] for m in s.get("money", []))
    return v


def build_story_json(ep, username):
    n = ep["episode"]
    scenes = [s for s in ep["scenes"] if not s.get("cta")]
    if not scenes:
        return None
    first = _clean_scene(scenes[0])
    if first is None:
        return None
    # colpo di scena: le 2 scene intorno al 60-65% della puntata (lì c'è il twist), se sono "pulite"
    t = max(3, round(len(scenes) * 0.62))
    picks = [s for s in (_clean_scene(x) for x in scenes[t:t + 2]) if s]
    word = NUMBERS[n] if n < len(NUMBERS) else str(n)
    end = {
        "image": first["image"], "darken": 0.5, "blur": 3, "duration": 3.2,
        "narration": f"Part {word} is out now. Watch it on my profile.",
        "camera": {"zoom": [1.08, 1.14]},
        "overlays": [{"type": "hook", "text": f"PART {n} IS OUT\nWATCH IT NOW\n@{username.upper()}", "at": 0.0}],
        "show_episodes": False,
    }
    first["show_episodes"] = False
    for s in picks:
        s["show_episodes"] = False
    story = {k: v for k, v in ep.items() if k not in ("scenes", "instagram_caption", "hud_labels")}
    story["scenes"] = [first] + picks + [end]
    # il contatore mostra i soldi del momento del colpo di scena (l'apertura è un salto in avanti a quel momento)
    story["net_worth"] = _cash_before(ep, t) if picks else _cash_before(ep, 1)
    story["ad_safe"] = True
    story["is_story"] = True
    return story


def build(n):
    cfg = config()
    folder = ep_folder(n)
    ep = load_json(os.path.join(folder, "episode.json"))
    if not ep:
        raise SystemExit(f"Manca episodes/ep{n:02d}/episode.json")
    story = build_story_json(ep, cfg["instagram"]["username"])
    if not story:
        log("  Storia: nessuna scena adatta, la salto")
        return None
    sys.path.insert(0, ROOT)
    import render
    base = tempfile.mkdtemp()
    work = os.path.join(base, f"ep{n:02d}_story")
    os.makedirs(work)
    try:
        # immagini e animazioni della puntata (non la cartella delle voci: gli indici delle scene cambiano)
        for f in os.listdir(folder):
            if f in ("episode.json", "voice"):
                continue
            os.symlink(os.path.join(folder, f), os.path.join(work, f))
        with open(os.path.join(work, "episode.json"), "w", encoding="utf-8") as f:
            json.dump(story, f, ensure_ascii=False, indent=1)
        render.render_episode(work)
    finally:
        shutil.rmtree(base, ignore_errors=True)
    out = os.path.join(ROOT, "output", f"ep{n:02d}_story.mp4")
    for extra in (f"ep{n:02d}_story_cover.jpg", f"ep{n:02d}_story_caption.txt"):
        p = os.path.join(ROOT, "output", extra)
        if os.path.exists(p):
            os.remove(p)
    if os.path.exists(out):
        log(f"  Storia pronta: output/ep{n:02d}_story.mp4")
        return out
    return None


if __name__ == "__main__":
    from common import state
    if len(sys.argv) > 1 and sys.argv[1].strip():
        num = int(sys.argv[1])
    else:  # l'ultima puntata pubblicata
        eps = [e for e in state()["episodes"] if e.get("media_id")] or state()["episodes"]
        num = eps[-1]["episode"]
    print(f"EPISODIO={num}")
    if not build(num):
        raise SystemExit("Storia non creata")
