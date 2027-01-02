#!/usr/bin/env python3
"""Pubblica su Instagram i post in coda, al loro orario, con l'API ufficiale di Meta.

python3 pubblica.py aspetta    aspetta l'orario del prossimo post, se manca meno di un'ora
python3 pubblica.py prenota    segna "in corso" i post da pubblicare ora
python3 pubblica.py pubblica   pubblica i post prenotati
python3 pubblica.py controlla  verifica solo che il collegamento funzioni

La prenotazione si salva su GitHub prima di pubblicare: se qualcosa si interrompe
a metà, il post resta "in corso" e non viene mai pubblicato due volte.
"""
import datetime as dt
import json
import os
import pathlib
import subprocess
import sys
import time
import urllib.error
import urllib.request

QUI = pathlib.Path(__file__).resolve().parent
API = os.environ.get("IG_API", "https://graph.facebook.com/v25.0")
CARICA = os.environ.get("IG_CARICA", "https://rupload.facebook.com/ig-api-upload/v25.0")
ACCOUNT = "jnewsit"
RITARDO_MASSIMO = dt.timedelta(hours=3)   # oltre, la notizia è vecchia e non esce più
MASSIMO_24_ORE = 40
MASSIMO_PER_GIRO = 2
ATTESA_MASSIMA = dt.timedelta(minutes=55)
PAUSA = float(os.environ.get("IG_PAUSA", "10"))


def leggi_stato():
    f = QUI / "stato.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}


def salva_stato(stato):
    (QUI / "stato.json").write_text(json.dumps(stato, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def adesso():
    return dt.datetime.now(dt.timezone.utc)


def invia(r, attesa=60):
    try:
        with urllib.request.urlopen(r, timeout=attesa) as risposta:
            return json.load(risposta)
    except urllib.error.HTTPError as err:
        corpo = err.read().decode("utf-8", "replace")
        try:
            e = json.loads(corpo)["error"]
            corpo = f"{e['message']} (codice {e.get('code')}, sottocodice {e.get('error_subcode')}, {e.get('type')})"
        except (ValueError, KeyError, TypeError):
            corpo = corpo[:200]
        raise RuntimeError(f"Instagram ha risposto {err.code}: {corpo}") from None


def chiama(metodo, percorso, dati=None):
    return invia(urllib.request.Request(
        f"{API}/{percorso}", method=metodo,
        data=json.dumps(dati).encode() if dati is not None else None,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {os.environ['IG_TOKEN']}"}))


def carica_video(contenitore, file):
    video = file.read_bytes()
    invia(urllib.request.Request(
        f"{CARICA}/{contenitore}", method="POST", data=video,
        headers={"Authorization": f"OAuth {os.environ['IG_TOKEN']}", "offset": "0", "file_size": str(len(video)),
                 "Content-Type": "application/octet-stream"}), attesa=300)


def account():
    # Chiave "Unified login" di Meta: appartiene al portfolio, che può contenere più account.
    trovati = chiama("GET", "me/assigned_instagram_accounts?fields=id,username&limit=100").get("data", [])
    for a in trovati:
        if a.get("username") == ACCOUNT:
            return a["id"]
    nomi = ", ".join("@" + str(a.get("username")) for a in trovati) or "nessun account"
    raise RuntimeError(f"la chiave non dà accesso a @{ACCOUNT}: vede {nomi}")


def problema(p):
    """Restituisce il motivo per cui un post non può uscire, oppure None."""
    if p.get("approvazione") not in ("automatica", "ok"):
        return "manca l'approvazione"
    if not p.get("fonti"):
        return "manca la fonte"
    if p.get("tipo") == "reel":
        f = (QUI / p["video"]).resolve()
        if QUI not in f.parents or f.suffix != ".mp4" or not f.is_file():
            return f"video non valido: {p['video']}"
        if len(p["immagini"]) != 1:
            return "serve una copertina"
    elif not 1 <= len(p["immagini"]) <= 10:
        return "servono da 1 a 10 immagini"
    if len(p["didascalia"]) > 2200:
        return "didascalia troppo lunga"
    for i in p.get("immagini", []):
        f = (QUI / i).resolve()
        if QUI not in f.parents or f.suffix != ".jpg" or not f.is_file():
            return f"immagine non valida: {i}"
    return None


def prossimo():
    """L'orario del primo post che può ancora uscire, oppure None."""
    if (QUI / "FERMA").exists():
        return None
    stato = leggi_stato()
    coda = [json.loads(f.read_text(encoding="utf-8")) for f in (QUI / "coda").glob("*.json")]
    orari = [dt.datetime.fromisoformat(p["quando"]) for p in coda if p["id"] not in stato and not problema(p)]
    return min(orari, default=None)


def aspetta():
    # GitHub fa partire i giri in ritardo: chi arriva prima dell'orario aspetta qui.
    # A ogni passo rilegge la coda, così valgono anche le modifiche e il file FERMA.
    fine = adesso() + ATTESA_MASSIMA
    while True:
        quando = prossimo()
        if quando is None or quando <= adesso() or quando > fine:
            print("Prossimo post:", quando)
            return
        time.sleep(min(60, max(1, (quando - adesso()).total_seconds())))
        subprocess.run(["git", "pull", "--quiet", "--rebase"], cwd=QUI, check=False)


def continua():
    # Vero se un'altra uscita cade entro la prossima attesa: il giro ne fa partire subito un altro.
    quando = prossimo()
    recenti = sum(v["stato"] in ("pubblicato", "in corso") and adesso() - dt.datetime.fromisoformat(v["quando"]) < dt.timedelta(days=1)
                  for v in leggi_stato().values())
    si = quando is not None and quando <= adesso() + ATTESA_MASSIMA and recenti < MASSIMO_24_ORE
    print("si" if si else "no")


def prenota():
    if (QUI / "FERMA").exists():
        print("Pubblicazione ferma: c'è il file FERMA.")
        return
    stato, ora = leggi_stato(), adesso()
    recenti = sum(v["stato"] in ("pubblicato", "in corso") and ora - dt.datetime.fromisoformat(v["quando"]) < dt.timedelta(days=1)
                  for v in stato.values())
    presi = 0
    coda = [json.loads(f.read_text(encoding="utf-8")) for f in sorted((QUI / "coda").glob("*.json"))]
    for p in sorted(coda, key=lambda p: dt.datetime.fromisoformat(p["quando"])):
        quando = dt.datetime.fromisoformat(p["quando"])
        if p["id"] in stato or quando > ora:
            continue
        if ora - quando > RITARDO_MASSIMO:
            stato[p["id"]] = {"stato": "scaduto", "quando": ora.isoformat()}
            print(p["id"], "scaduto")
            continue
        motivo = problema(p)
        if motivo:
            print(p["id"], "non esce:", motivo)
            continue
        if presi >= MASSIMO_PER_GIRO or recenti >= MASSIMO_24_ORE:
            continue
        stato[p["id"]] = {"stato": "in corso", "quando": ora.isoformat(), "giro": os.environ.get("GITHUB_RUN_ID", "locale")}
        presi, recenti = presi + 1, recenti + 1
        print(p["id"], "prenotato")
    salva_stato(stato)


def attendi(contenitore):
    for _ in range(30):
        s = chiama("GET", f"{contenitore}?fields=status_code").get("status_code")
        if s == "FINISHED":
            return
        if s in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram non ha accettato la grafica ({s})")
        time.sleep(PAUSA)
    raise RuntimeError("Instagram non ha finito di elaborare la grafica in tempo")


def pubblica_uno(utente, p):
    base = f"https://raw.githubusercontent.com/{os.environ['GITHUB_REPOSITORY']}/{os.environ.get('COMMIT') or os.environ['GITHUB_SHA']}/"
    if p.get("tipo") == "reel":
        contenitore = chiama("POST", f"{utente}/media", {
            "media_type": "REELS", "upload_type": "resumable", "caption": p["didascalia"], "share_to_feed": True,
            "cover_url": base + p["immagini"][0], "is_ai_generated": bool(p.get("ia"))})["id"]
        carica_video(contenitore, QUI / p["video"])
        attendi(contenitore)
        return chiama("POST", f"{utente}/media_publish", {"creation_id": contenitore})["id"]
    url = [base + i for i in p["immagini"]]
    if len(url) == 1:
        dati = {"image_url": url[0], "caption": p["didascalia"]}
        if p.get("tipo") == "storia":
            dati = {"image_url": url[0], "media_type": "STORIES"}
    else:
        figli = []
        for u in url:
            figli.append(chiama("POST", f"{utente}/media", {"image_url": u, "is_carousel_item": True})["id"])
        for f in figli:
            attendi(f)
        dati = {"media_type": "CAROUSEL", "children": ",".join(figli), "caption": p["didascalia"]}
    invitati = p.get("collaboratori") if p.get("tipo") != "storia" else None
    try:
        contenitore = chiama("POST", f"{utente}/media", {**dati, "collaborators": invitati} if invitati else dati)["id"]
        attendi(contenitore)
    except RuntimeError as err:
        if not invitati:
            raise
        # L'invito non deve mai bloccare il post: si riprova una volta senza.
        print(p["id"], "invito non riuscito, esce senza:", err)
        contenitore = chiama("POST", f"{utente}/media", dati)["id"]
        attendi(contenitore)
    return chiama("POST", f"{utente}/media_publish", {"creation_id": contenitore})["id"]


def pubblica():
    stato, giro, errori = leggi_stato(), os.environ.get("GITHUB_RUN_ID", "locale"), 0
    miei = [i for i, v in stato.items() if v["stato"] == "in corso" and v.get("giro") == giro]
    if not miei:
        print("Niente da pubblicare ora.")
        return 0
    try:
        utente = account()
    except Exception as err:
        for i in miei:
            stato[i].update(stato="errore", motivo=str(err))
        salva_stato(stato)
        print("Collegamento non riuscito:", err)
        return 1
    for i in miei:
        p = json.loads((QUI / "coda" / f"{i}.json").read_text(encoding="utf-8"))
        try:
            stato[i].update(stato="pubblicato", media=pubblica_uno(utente, p), quando=adesso().isoformat())
            print(i, "pubblicato")
        except Exception as err:
            stato[i].update(stato="errore", motivo=str(err))
            errori += 1
            print(i, "ERRORE:", err)
        salva_stato(stato)
    return 1 if errori else 0


if __name__ == "__main__":
    comando = sys.argv[1] if len(sys.argv) > 1 else ""
    if comando == "aspetta":
        aspetta()
    elif comando == "continua":
        continua()
    elif comando == "prenota":
        prenota()
    elif comando == "pubblica":
        sys.exit(pubblica())
    elif comando == "controlla":
        utente = account()
        print(f"Collegamento a @{ACCOUNT} riuscito. Ultimi post:")
        for m in chiama("GET", f"{utente}/media?fields=caption,timestamp,media_type,permalink&limit=5").get("data", []):
            print("-", m["timestamp"], m.get("media_type"), m.get("permalink"), (m.get("caption") or "")[:70].replace("\n", " "))
        for m in chiama("GET", f"{utente}/stories?fields=timestamp,media_type,permalink").get("data", []):
            print("- Storia", m.get("timestamp"), m.get("media_type"), m.get("permalink"))
    else:
        sys.exit(__doc__)
