#!/usr/bin/env python3
"""
RAC1 Podcast Analyzer
Descarrega el darrer episodi sencer d'"El món a RAC1" (Xavi Bundó),
el transcriu amb Whisper i n'extreu un resum de temes i idees
interessants usant la API de Claude.

Ús:
    python rac1_analyzer.py
    python rac1_analyzer.py --whisper-model medium
    python rac1_analyzer.py --no-cache
    python rac1_analyzer.py --date 2026-04-02
"""

import argparse
import os
import sys
import xml.etree.ElementTree as ET
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path

import requests
from dotenv import load_dotenv
from tqdm import tqdm

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# URLs RSS candidates (es proven en ordre fins que una funcioni)
RSS_CANDIDATES = [
    "https://omny.fm/shows/el-mon-programa-sencer/rss",
    "https://omny.fm/shows/el-m-n-a-rac1/rss",
    "https://feeds.omny.fm/el-mon-programa-sencer",
]

# API interna de RAC1 Audioteca (no documentada públicament)
RAC1_API_URL = "https://api.audioteca.rac1.cat/piece/search"

# Fallback: scraping directe de RAC1.cat
RAC1_ALACARTA_URL = "https://www.rac1.cat/a-la-carta"
RAC1_PROGRAM_URL = "https://www.rac1.cat/programes/el-mon-a-rac1"

CACHE_DIR = Path.home() / ".cache" / "rac1_analyzer"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
    )
}

# ---------------------------------------------------------------------------
# 1. Obtenir el darrer episodi
# ---------------------------------------------------------------------------

def fetch_latest_episode_from_rss(rss_url: str | None = None) -> dict | None:
    """
    Prova totes les URLs RSS candidates fins que en troba una que funcioni.
    Retorna la informació del primer episodi (el més recent).
    """
    candidates = [rss_url] if rss_url else RSS_CANDIDATES
    for url in candidates:
        result = _try_rss_url(url)
        if result:
            return result
    return None


def _try_rss_url(rss_url: str) -> dict | None:
    """Intenta obtenir el darrer episodi d'una URL RSS concreta."""
    print(f"[1/4] Provant RSS: {rss_url}")
    try:
        resp = requests.get(rss_url, headers=HEADERS, timeout=30)
        resp.raise_for_status()
    except requests.RequestException as e:
        print(f"  [WARN] No s'ha pogut obtenir el RSS: {e}")
        return None

    root = ET.fromstring(resp.content)
    channel = root.find("channel")
    if channel is None:
        return None

    item = channel.find("item")
    if item is None:
        return None

    title = item.findtext("title", "").strip()
    pub_date_str = item.findtext("pubDate", "")
    enclosure = item.find("enclosure")
    audio_url = enclosure.get("url") if enclosure is not None else None

    if not audio_url:
        # Alguns feeds usen <media:content>
        ns = {"media": "http://search.yahoo.com/mrss/"}
        media = item.find("media:content", ns)
        if media is not None:
            audio_url = media.get("url")

    if not audio_url:
        print("  [WARN] No s'ha trobat URL d'àudio al RSS.")
        return None

    # Normalitzar la data
    episode_date = datetime.today().strftime("%Y-%m-%d")
    if pub_date_str:
        try:
            episode_date = parsedate_to_datetime(pub_date_str).strftime("%Y-%m-%d")
        except Exception:
            pass

    return {
        "title": title,
        "date": episode_date,
        "audio_url": audio_url,
        "source": "rss",
    }


def fetch_latest_episode_from_audioteca(target_date: str | None = None) -> dict | None:
    """
    Segon fallback: API interna de RAC1 Audioteca.
    Cerca el darrer 'programa sencer' d'"El món a RAC1".
    """
    import json

    print("[1/4] Provant API Audioteca RAC1 ...")
    params = {
        "text": "el mon a rac1",
        "programId": "el-mon-a-rac1",
        "typeId": "programa-sencer",
        "pageNumber": "0",
        "pageSize": "5",
    }
    if target_date:
        params["date"] = target_date

    try:
        resp = requests.get(RAC1_API_URL, headers=HEADERS, params=params, timeout=15)
        if resp.status_code != 200:
            return None
        data = resp.json()
    except Exception:
        return None

    items = data.get("items") or data.get("results") or data.get("data") or []
    if not items:
        return None

    item = items[0]
    audio_url = (
        item.get("pathMp3") or item.get("path") or
        item.get("audioUrl") or item.get("url") or ""
    )
    if not audio_url:
        return None

    pub_date = item.get("publicationDate") or item.get("date") or ""
    episode_date = target_date or datetime.today().strftime("%Y-%m-%d")
    if pub_date:
        try:
            episode_date = pub_date[:10]
        except Exception:
            pass

    return {
        "title": item.get("title") or f"El món a RAC1 — {episode_date}",
        "date": episode_date,
        "audio_url": audio_url,
        "source": "audioteca_api",
    }


def fetch_latest_episode_from_rac1(target_date: str | None = None) -> dict | None:
    """
    Tercer fallback: scraping de rac1.cat/a-la-carta.
    Cerca episodis de 'El món a RAC1' amb el tag 'programa-sencer'.
    """
    import re

    print("[1/4] Fallback: scraping rac1.cat/a-la-carta ...")
    params = {"programId": "el-mon-a-rac1", "typeId": "programa-sencer"}
    if target_date:
        params["date"] = target_date

    try:
        resp = requests.get(RAC1_ALACARTA_URL, headers=HEADERS, params=params, timeout=30)
        resp.raise_for_status()
        html = resp.text
    except requests.RequestException as e:
        print(f"  [ERROR] No s'ha pogut accedir a rac1.cat: {e}")
        return None

    # Buscar URLs d'àudio (patró habitual de RAC1 / audioteca)
    audio_pattern = re.compile(
        r'"(https://[^"]*audioteca[^"]*\.mp3[^"]*)"', re.IGNORECASE
    )
    matches = audio_pattern.findall(html)
    if not matches:
        # Patró alternatiu (omny/traffic)
        audio_pattern2 = re.compile(
            r'"(https://traffic\.omny\.fm/[^"]+\.mp3[^"]*)"', re.IGNORECASE
        )
        matches = audio_pattern2.findall(html)

    if not matches:
        print("  [ERROR] No s'ha trobat cap URL d'àudio al HTML de rac1.cat.")
        return None

    audio_url = matches[0]
    episode_date = target_date or datetime.today().strftime("%Y-%m-%d")
    return {
        "title": f"El món a RAC1 — {episode_date}",
        "date": episode_date,
        "audio_url": audio_url,
        "source": "rac1_scrape",
    }


def fetch_episode(target_date: str | None = None) -> dict:
    """
    Obté la informació de l'episodi: primer prova el RSS,
    si falla fa scraping directe.
    """
    if target_date:
        episode = (
            fetch_latest_episode_from_rss()
            or fetch_latest_episode_from_audioteca(target_date)
            or fetch_latest_episode_from_rac1(target_date)
        )
    else:
        episode = (
            fetch_latest_episode_from_rss()
            or fetch_latest_episode_from_audioteca()
            or fetch_latest_episode_from_rac1()
        )

    if episode is None:
        sys.exit(
            "[ERROR] No s'ha pogut obtenir l'episodi. "
            "Comprova la connexió a internet i torna-ho a intentar."
        )

    print(f"  Episodi: {episode['title']} ({episode['date']})")
    print(f"  Àudio URL: {episode['audio_url'][:80]}...")
    return episode


# ---------------------------------------------------------------------------
# 2. Descarregar l'àudio
# ---------------------------------------------------------------------------

def download_audio(audio_url: str, cache_path: Path, no_cache: bool = False) -> Path:
    """Descarrega el MP3 a cache_path (amb barra de progrés). Si ja existeix, reutilitza."""
    if cache_path.exists() and not no_cache:
        size_mb = cache_path.stat().st_size / 1024 / 1024
        print(f"[2/4] Àudio en caché: {cache_path} ({size_mb:.1f} MB)")
        return cache_path

    print(f"[2/4] Descarregant àudio → {cache_path}")
    CACHE_DIR.mkdir(parents=True, exist_ok=True)

    # Alguns URLs d'Omny porten paràmetres de tracking, netegem el ?utm_* però
    # mantenim la URL intacta per a la descàrrega directa.
    try:
        resp = requests.get(audio_url, headers=HEADERS, stream=True, timeout=60)
        resp.raise_for_status()
    except requests.RequestException as e:
        sys.exit(f"[ERROR] No s'ha pogut descarregar l'àudio: {e}")

    total = int(resp.headers.get("content-length", 0))
    with open(cache_path, "wb") as f, tqdm(
        total=total,
        unit="B",
        unit_scale=True,
        unit_divisor=1024,
        desc="  Descàrrega",
    ) as bar:
        for chunk in resp.iter_content(chunk_size=8192):
            f.write(chunk)
            bar.update(len(chunk))

    size_mb = cache_path.stat().st_size / 1024 / 1024
    print(f"  Fitxer descarregat: {size_mb:.1f} MB")
    return cache_path


# ---------------------------------------------------------------------------
# 3. Transcriure amb Whisper
# ---------------------------------------------------------------------------

def transcribe_audio(
    audio_path: Path,
    transcript_path: Path,
    whisper_model: str = "small",
    no_cache: bool = False,
) -> str:
    """
    Transcriu l'àudio amb OpenAI Whisper (model local).
    Retorna el text transcrit. Utilitza caché de transcript.
    """
    if transcript_path.exists() and not no_cache:
        print(f"[3/4] Transcript en caché: {transcript_path}")
        return transcript_path.read_text(encoding="utf-8")

    print(f"[3/4] Transcrivint amb Whisper (model='{whisper_model}', idioma='ca') ...")
    print("  Això pot trigar uns minuts depenent del hardware disponible.")

    try:
        import whisper
    except ImportError:
        sys.exit(
            "[ERROR] openai-whisper no està instal·lat. "
            "Executa: pip install openai-whisper"
        )

    model = whisper.load_model(whisper_model)
    result = model.transcribe(str(audio_path), language="ca", task="transcribe")
    transcript = result["text"].strip()

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    transcript_path.write_text(transcript, encoding="utf-8")
    print(f"  Transcript guardat: {transcript_path}")
    print(f"  Paraules transcrites: ~{len(transcript.split())}")
    return transcript


# ---------------------------------------------------------------------------
# 4. Anàlisi amb Claude
# ---------------------------------------------------------------------------

ANALYSIS_PROMPT = """\
Ets un periodista expert en anàlisi d'actualitat catalana i espanyola.
A continuació trobaràs la transcripció del programa de ràdio "El món a RAC1",
presentat per Xavi Bundó, emès a RAC1 el dia {date}.

La teva tasca és analitzar el contingut del programa i produir:

1. **RESUM DE TEMES** (màxim 15 frases)
   - Cada frase ha de descriure un tema o titular important tractat al programa.
   - Ordena'ls per rellevància o ordre d'aparició.
   - Escriu en català, de manera clara i periodística.

2. **IDEES I POSTULATS INTERESSANTS**
   - Identifica les opinions, reflexions, dades o arguments rellevants que hagin
     aparegut al programa: frases memorables, positions dels convidats, dades
     sorprenents, previsions o qualsevol idea que valgui la pena destacar.
   - Presenta-les en forma de llista de punts.
   - Escriu en català.

Format de resposta:

## Resum de temes (màx. 15 frases)

1. ...
2. ...
...

## Idees i postulats interessants

- ...
- ...

---

TRANSCRIPCIÓ:
{transcript}
"""


def analyze_with_claude(
    transcript: str,
    episode_info: dict,
    api_key: str,
) -> str:
    """Envia el transcript a Claude i retorna l'anàlisi."""
    print("[4/4] Analitzant amb Claude ...")

    try:
        import anthropic
    except ImportError:
        sys.exit(
            "[ERROR] anthropic no està instal·lat. "
            "Executa: pip install anthropic"
        )

    client = anthropic.Anthropic(api_key=api_key)

    # Tallar el transcript si és molt llarg (límit ~150k tokens ≈ ~500k caràcters)
    MAX_CHARS = 450_000
    if len(transcript) > MAX_CHARS:
        print(f"  [WARN] Transcript truncat a {MAX_CHARS} caràcters per límits de l'API.")
        transcript = transcript[:MAX_CHARS] + "\n[...transcript truncat...]"

    prompt = ANALYSIS_PROMPT.format(
        date=episode_info["date"],
        transcript=transcript,
    )

    message = client.messages.create(
        model="claude-sonnet-4-6",
        max_tokens=4096,
        messages=[{"role": "user", "content": prompt}],
    )

    return message.content[0].text


# ---------------------------------------------------------------------------
# Sortida formatada
# ---------------------------------------------------------------------------

def print_results(episode_info: dict, analysis: str) -> None:
    """Mostra els resultats per pantalla amb format llegible."""
    width = 70
    title_line = f"  El món a RAC1 — {episode_info['date']} — RESUM I ANÀLISI  "
    print()
    print("╔" + "═" * width + "╗")
    print("║" + title_line.center(width) + "║")
    print("╚" + "═" * width + "╝")
    print()
    print(analysis)
    print()


# ---------------------------------------------------------------------------
# CLI principal
# ---------------------------------------------------------------------------

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Descarrega i analitza el darrer episodi sencer d'"
            "El món a RAC1 (Xavi Bundó)."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--date",
        metavar="YYYY-MM-DD",
        help="Analitzar un episodi d'una data concreta (per defecte: avui/últim).",
    )
    parser.add_argument(
        "--whisper-model",
        default="small",
        choices=["tiny", "base", "small", "medium", "large"],
        help="Model de Whisper (per defecte: small).",
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="Forçar re-descàrrega i re-transcripció (ignora la caché).",
    )
    parser.add_argument(
        "--transcript-only",
        action="store_true",
        help="Només transcriure sense enviar a Claude.",
    )
    parser.add_argument(
        "--output",
        metavar="FITXER",
        help="Desar l'anàlisi en un fitxer de text.",
    )
    return parser.parse_args()


def main() -> None:
    load_dotenv()
    args = parse_args()

    # Clau API (necessària per a l'anàlisi, no per a la transcripció)
    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key and not args.transcript_only:
        sys.exit(
            "[ERROR] Cal definir ANTHROPIC_API_KEY.\n"
            "  Crea un fitxer .env amb: ANTHROPIC_API_KEY=sk-ant-...\n"
            "  O exporta la variable: export ANTHROPIC_API_KEY=sk-ant-..."
        )

    # 1. Obtenir episodi
    episode = fetch_episode(args.date)

    # Rutes de caché
    audio_path = CACHE_DIR / f"{episode['date']}.mp3"
    transcript_path = CACHE_DIR / f"{episode['date']}.txt"

    # 2. Descarregar àudio
    download_audio(episode["audio_url"], audio_path, no_cache=args.no_cache)

    # 3. Transcriure
    transcript = transcribe_audio(
        audio_path,
        transcript_path,
        whisper_model=args.whisper_model,
        no_cache=args.no_cache,
    )

    if args.transcript_only:
        print("\n--- TRANSCRIPT ---\n")
        print(transcript[:2000], "..." if len(transcript) > 2000 else "")
        return

    # 4. Analitzar amb Claude
    analysis = analyze_with_claude(transcript, episode, api_key)

    # 5. Mostrar resultats
    print_results(episode, analysis)

    # Desar en fitxer si s'ha demanat
    if args.output:
        output_path = Path(args.output)
        output_path.write_text(analysis, encoding="utf-8")
        print(f"Anàlisi desada a: {output_path}")


if __name__ == "__main__":
    main()
