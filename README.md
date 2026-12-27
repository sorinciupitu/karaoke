# Karaoke

Aplicație web self-hosted de karaoke. Introduci un link YouTube → obții
**negativul** (instrumental, fără voce) și **versurile** sincronizate, pe care
le poți corecta și re-sincroniza. Redare karaoke cu versuri evidențiate linie
cu linie, playlisturi cu ordine personalizată și crossfade între piese.

## Instalare (o singură comandă)

Rulează pe orice server Linux sau macOS:

```bash
curl -fsSL https://raw.githubusercontent.com/sorinciupitu/karaoke/main/install.sh | bash
```

Ce face scriptul:
- instalează Docker (pe Linux; pe macOS te îndrumă spre Docker Desktop sau Colima dacă lipsește);
- generează `.env` cu un `SECRET_KEY` aleator;
- **alege varianta de sistem** (CPU sau NVIDIA GPU);
- pornește totul cu `docker compose up -d --build`.

Aplicația va fi disponibilă pe **http://localhost:7777** (portul e configurabil
în `.env`, cheia `PORT`).

### Varianta de sistem (CPU / GPU)

Scriptul detectează singur dacă ai un GPU NVIDIA și descarcă doar ce e necesar.
Poți forța varianta cu un argument:

```bash
curl -fsSL https://raw.githubusercontent.com/sorinciupitu/karaoke/main/install.sh | bash -s -- --gpu
# sau, fără GPU:
curl -fsSL https://raw.githubusercontent.com/sorinciupitu/karaoke/main/install.sh | bash -s -- --cpu
```

- **CPU** — imagine mai mică, rulează oriunde (inclusiv Apple Silicon). Transcrierea `large-v3` e lentă (~20-40 min/piesă), dar piesa e redabilă imediat.
- **GPU (NVIDIA)** — folosește CUDA (Demucs + Whisper pe placă, mult mai rapid). Necesită driverul NVIDIA și [nvidia-container-toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html) pe server.

> **Atenție:** la prima pornire se descarcă modelele AI (Demucs + Whisper
> `large-v3`, câteva GB). Următoarele porniri sunt rapide (modelele sunt
> păstrate într-un volum Docker).

## Conturi

La prima pornire se creează contul de administrator din `.env`
(`ADMIN_USERNAME` / `ADMIN_PASSWORD` — schimbă-le înainte de prima pornire).

Din ecranul **Conturi** (vizibil doar pentru admin) poți crea alte conturi.
Fiecare cont are **biblioteca și playlisturile lui proprii**, complet izolate.

## Cum funcționează

1. **Bibliotecă** → lipești un link YouTube.
2. Aplicația descarcă audio-ul și separă vocea (Demucs). Piesa
   devine **redabilă imediat**, chiar înainte de versuri.
3. În fundal caută versurile originale — întâi prin **LyricsPlus** (versuri
   oficiale sincronizate din Apple Music / QQ Music, cu sincronizare pe cuvânt),
   apoi prin **LRCLIB** (căutare fuzzy, potrivită după titlu, artist și durată).
   Dacă nu găsește nicio potrivire plauzibilă, le transcrie cu AI (Whisper
   `large-v3`, doar pe voce) și le curăță de halucinații. Versurile **apar
   singure** când sunt gata, iar sub ele scrie de unde provin.
4. **Editează versurile** → corectezi textul, adaugi/ștergi versuri, ajustezi
   momentele; „Re-sincronizează" realiniază textul cu vocea.
5. **Playlisturi** → ordonezi piesele prin drag-and-drop; butonul **Crossfade**
   face trecerea fără pauză între piese.

## Configurare

| Variabilă | Implicit | Descriere |
|-----------|----------|-----------|
| `PORT` | `7777` | Portul pe care e expusă aplicația |
| `ADMIN_USERNAME` | `admin` | Utilizatorul de administrator |
| `ADMIN_PASSWORD` | `admin` | Parola de administrator |
| `WHISPER_MODEL` | `large-v3` | Modelul Whisper (`small` / `medium` / `large-v3`) |
| `WHISPER_LANGUAGE` | `ro` | Limba implicită a transcrierii |
| `DEVICE` | `auto` | Dispozitiv de calcul: `auto` / `cuda` / `cpu` |
| `WHISPER_COMPUTE_TYPE` | `auto` | Precizia Whisper: `auto` / `float16` / `int8_float16` / `int8` |
| `DEMUCS_MODEL` | `htdemucs` | Modelul implicit de separare a vocii (`htdemucs` / `htdemucs_ft` / `roformer` / `ensemble`) — schimbabil și din **Setări** |
| `LYRICS_PROVIDERS` | `lyricsplus,lrclib` | Sursele de versuri încercate, în ordine (transcrierea AI e fallback) |
| `LYRICSPLUS_URLS` | mirror public | Instanțe LyricsPlus, separate prin virgulă |
| `LYRICSPLUS_SOURCES` | `apple,qq` | Providerii upstream folosiți de LyricsPlus |
| `LYRICSPLUS_TIMEOUT` | `10.0` | Timeout (secunde) per cerere LyricsPlus |
| `OLLAMA_ENABLED` | `true` | Corectează versurile printr-un LLM local (Ollama) |
| `OLLAMA_URL` | `http://host.docker.internal:11434` | Adresa Ollama |
| `OLLAMA_MODEL` | `qwen2.5:7b` | Modelul Ollama folosit la corectare |
| `TORCH` | `cpu` | Varianta PyTorch: `cpu` / `cuda` (setată automat de install.sh) |
| `HF_TOKEN` | (gol) | Token Hugging Face pentru descărcarea weights DeFormer (gated, CC BY-NC 4.0) |

### De unde vin versurile

Ordinea o stabilește `LYRICS_PROVIDERS` (implicit `lyricsplus,lrclib`):

1. **LyricsPlus** — agregator open-source ([ibratabian17/lyricsplus](https://github.com/ibratabian17/lyricsplus))
   care aduce versuri sincronizate la nivel de cuvânt din Apple Music, QQ Music,
   Spotify, Deezer și Musixmatch. Aplicația folosește mirror-urile publice
   (fără cont, fără chei); le poți schimba din `LYRICSPLUS_URLS`.
2. **LRCLIB** — bază comunitară de fișiere LRC, căutată fuzzy și potrivită după
   titlu + artist + durată (o potrivire pentru altă versiune a piesei e
   ignorată).
3. **Whisper** — doar dacă nu există versuri publicate: transcriere din stem-ul
   vocal, cu detecție de voce (fără halucinații pe pauze) și diacritice românești.

Titlul și artistul primite de la YouTube sunt curățate înainte de căutare
(„(Videoclip Oficial)”, „[Official Video]”, „feat.”, canale „- Topic”/VEVO), iar
„Artist - Titlu” e împărțit automat — altfel aproape nicio piesă nu se potrivea.

Dacă vrei să nu depinzi de mirror-urile publice, poți rula LyricsPlus local:

```bash
git clone https://github.com/ibratabian17/lyricsplus && cd lyricsplus
docker compose up -d --build   # http://localhost:3000
```

apoi setează `LYRICSPLUS_URLS=http://host.docker.internal:3000` în `.env`.

### Corectarea versurilor cu Ollama (opțional)

Dacă pe mașină rulează [Ollama](https://ollama.com), aplicația trece automat
versurile transcrise printr-un LLM local care corectează ortografia și
diacriticele (fără să adauge cuvinte). Dacă Ollama nu e instalat, se sare peste
— versurile rămân cum le-a scris Whisper.

```bash
ollama pull qwen2.5:7b   # sau alt model, apoi setează OLLAMA_MODEL în .env
```

### Alegerea modelului de separare

Din **Setări** poți alege modelul folosit la scoaterea vocii pentru piesele noi.
Dacă o piesă deja procesată sună prost, deschide pagina piesei și folosește
**„Re-procesează instrumentalul”** ca să refaci separarea cu alt model:

- **Demucs (original)** — `htdemucs`, rapid, general.
- **Demucs FT (fine-tuned)** — `htdemucs_ft`, bun la aranjamente acustice complexe.
- **RoFormer (BS-RoFormer)** — `roformer`, instrumental natural, calitate ridicată (necesită descărcarea modelului la prima folosire; recomandat pe GPU).
- **Ensemble** — `ensemble`, combină RoFormer + Demucs FT (algoritm Max Spec) pentru calitate maximă (procesare dublă, mai lent).
- **DeFormer** — `deformer`, model Meta (ICLR 2027) care separă în 12 stemuri (instrumental = suma celorlalte 11); necesită GPU NVIDIA și acces la weights gated pe Hugging Face (CC BY-NC 4.0).

## Expunere publică (port forwarding)

Aplicația rulează pe HTTP (portul 7777). Pentru a o expune pe internet,
folosește un tunel precum:

```bash
cloudflared tunnel --url http://localhost:7777
```

sau un port-forwarding de la routerul tău. Recomandat: expune prin
HTTPS (Cloudflare Tunnel, Tailscale etc.), fiindcă autentificarea se face
printr-un cookie de sesiune.

## Notă legală

Această aplicație este destinată **uzului strict personal**. Descărcarea de
conținut de pe YouTube poate încălca termenii de utilizare YouTube; nu
distribui conținutul procesat.

## Dezvoltare

```bash
# backend
cd backend && python3 -m venv .venv && .venv/bin/pip install -e . pytest
.venv/bin/python -m pytest

# frontend
cd frontend && npm install && npm run test && npm run build
```
