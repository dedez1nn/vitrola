"""Seções da tela inicial, abaixo do 'Ouvir agora': fileiras de faixas, nunca playlists.

recent, top, because, forgotten e variety usam só o banco local; 'new' consulta a rádio do YT Music.
"""

import math
import random
import re
import sqlite3
from collections import Counter
from itertools import zip_longest

from ytmusicapi import YTMusic

from .download import MAX_SECONDS
from .recommend import first_artist, recent_artists
from .rules import counted
from .similar import similar

SIZE = 30  # o app mostra 5 por vez e percorre o resto com as setas
FRESH_DAYS = 14  # 'esquecida' / 'ainda não voltou': sem reprodução no app nesse período
TOP_DAYS = 30
MIN_REPEATS = 2
SEEDS = 3  # quantas faixas recentes servem de ponto de partida para as novas


def _item(r, known: bool = True) -> dict:
    local = r["status"] == "done" and r["path"] is not None
    return {
        "video_id": r["video_id"], "title": r["title"], "artists": r["artists"] or "",
        "local": local, "path": r["path"] if local else None, "thumbnail": r["thumbnail"], "known": known,
    }


def _in_scope(item: dict, scope: str) -> bool:
    return scope == "all" or item["local"] == (scope == "local")


def _credits(artists: str) -> str:
    """'Henrique, Juliano' e 'Henrique & Juliano' ficam iguais."""
    return re.sub(r"\s*(?:,|&| e )\s*", ",", artists.lower().strip())


def _plays(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Todas as reproduções, da mais nova para a mais antiga, inclusive de faixas fora da biblioteca."""
    return conn.execute(
        "SELECT p.video_id, p.listened_s, p.duration_s, julianday('now') - julianday(p.played_at) AS days, "
        "COALESCE(t.title, p.title) AS title, COALESCE(t.artists, p.artists) AS artists, "
        "t.path, t.status, t.thumbnail, t.video_id IS NOT NULL AS known "
        "FROM plays p LEFT JOIN tracks t USING (video_id) ORDER BY p.played_at DESC, p.rowid DESC"
    ).fetchall()


def _heard(plays: list[sqlite3.Row]) -> list[sqlite3.Row]:
    """Só as que contaram. Linhas antigas, sem tempo medido, contam (como na saturação)."""
    return [r for r in plays if r["listened_s"] is None or counted(r["listened_s"], r["duration_s"])]


def _weighted(items: list, weight, rng: random.Random) -> list:
    """Embaralha favorecendo os pesos maiores (amostragem sem reposição)."""
    return sorted(items, key=lambda x: rng.random() ** (1 / max(weight(x), 1e-6)), reverse=True)


def _spread(items: list[dict], n: int) -> list[dict]:
    """Uma faixa de cada artista antes de repetir algum, mantendo a ordem dentro de cada rodada."""
    by_artist: dict[str, list[dict]] = {}
    for t in items:
        by_artist.setdefault(first_artist(t["artists"]), []).append(t)
    return [t for turn in zip_longest(*by_artist.values()) for t in turn if t][:n]


def local_sections(
    conn: sqlite3.Connection, scope: str = "all", n: int = SIZE, rng: random.Random | None = None,
) -> list[dict]:
    rng = rng or random.Random()
    plays = _plays(conn)
    heard = [r for r in _heard(plays) if r["title"]]
    out: list[dict] = []

    def add(key: str, title: str, subtitle: str, tracks: list[dict]) -> None:
        if tracks:
            out.append({"id": key, "title": title, "subtitle": subtitle, "tracks": tracks[:n]})

    latest: dict[str, dict] = {}
    for r in heard:
        latest.setdefault(r["video_id"], _item(r, bool(r["known"])))
    add("recent", "Tocadas recentemente", "As últimas que você ouviu",
        [t for t in latest.values() if _in_scope(t, scope)])

    # empate na contagem: a ouvida por último vem antes (a ordem de `latest`)
    repeats = Counter(r["video_id"] for r in heard if r["days"] <= TOP_DAYS)
    top = sorted((v for v in latest if repeats[v] >= MIN_REPEATS), key=lambda v: -repeats[v])
    add("top", "Mais ouvidas do mês", f"As que você mais repetiu nos últimos {TOP_DAYS} dias",
        [latest[v] for v in top if _in_scope(latest[v], scope)])

    library = conn.execute(
        "SELECT video_id, title, artists, path, duration, status, thumbnail FROM tracks"
    ).fetchall()
    artist_count = Counter(first_artist(r["artists"]) for r in library)
    liked = {r[0] for r in conn.execute("SELECT video_id FROM sources WHERE source = 'liked'")}
    played_lately = {r["video_id"] for r in plays if r["days"] <= FRESH_DAYS}
    # curtidas que não tocaram no app nas últimas semanas (nem em outra versão da mesma música)
    songs_lately = {_song_key(r["title"], r["artists"]) for r in plays if r["title"] and r["video_id"] in played_lately}
    unique: dict[tuple[str, str], dict] = {}
    for r in library:
        song = _song_key(r["title"], r["artists"])
        if r["video_id"] not in liked or r["video_id"] in played_lately or song in songs_lately:
            continue
        if r["duration"] is not None and r["duration"] > MAX_SECONDS:
            continue
        t = _item(r)
        if _in_scope(t, scope) and (song not in unique or t["local"]):
            unique[song] = t
    waiting = list(unique.values())
    used: set[str] = set()

    recent = recent_artists(conn)
    # nome mais comum de cada artista: mostra a dupla inteira, e 'Hugo & Tiago' não entra em 'Hugo & Guilherme'
    names: dict[str, Counter] = {}
    for r in library:
        names.setdefault(first_artist(r["artists"]), Counter())[r["artists"]] += 1
    by_artist: dict[str, list[dict]] = {}
    for t in waiting:
        artist = first_artist(t["artists"])
        if artist in recent and _credits(t["artists"]).startswith(_credits(names[artist].most_common(1)[0][0])):
            by_artist.setdefault(artist, []).append(t)
    eligible = [a for a, ts in by_artist.items() if len(ts) >= min(3, n)]
    if eligible:
        artist = _weighted(eligible, recent.get, rng)[0]
        picks = rng.sample(by_artist[artist], min(n, len(by_artist[artist])))
        used.update(t["video_id"] for t in picks)
        name = names[artist].most_common(1)[0][0]
        add("because", f"Porque você ouviu {name}", "Outras curtidas desse artista", picks)

    times = Counter(first_artist(r["artists"]) for r in heard)
    forgotten = [t for t in waiting if times[first_artist(t["artists"])] and t["video_id"] not in used]
    forgotten = _spread(_weighted(forgotten, lambda t: math.log1p(times[first_artist(t["artists"])]), rng), n)
    used.update(t["video_id"] for t in forgotten)
    add("forgotten", "Esquecidas", "Curtidas de artistas que você ouve, paradas há semanas", forgotten)

    variety = [t for t in waiting if first_artist(t["artists"]) not in recent and t["video_id"] not in used]
    variety = _weighted(variety, lambda t: math.log1p(artist_count[first_artist(t["artists"])]), rng)
    add("variety", "Para variar", "Curtidas de artistas fora do seu momento", _spread(variety, n))

    order = ["recent", "top", "forgotten", "because", "variety"]
    return sorted(out, key=lambda s: order.index(s["id"]))


def _song_key(title: str, artists: str) -> tuple[str, str]:
    """Mesma música com outro video_id ('Ao Vivo', clipe...) não conta como nova."""
    return re.split(r"[(\[]| - ", title.lower(), maxsplit=1)[0].strip(), first_artist(artists)


def new_section(
    conn: sqlite3.Connection, yt: YTMusic, scope: str = "all", n: int = SIZE, rng: random.Random | None = None,
) -> list[dict]:
    """Faixas fora da biblioteca, tiradas da rádio das últimas que você ouviu. Nunca estão no disco."""
    if scope == "local":
        return []
    rng = rng or random.Random()
    seeds: dict[str, str] = {}  # artista -> faixa mais recente dele
    for r in _heard(_plays(conn)):
        seeds.setdefault(first_artist(r["artists"]), r["video_id"])
        if len(seeds) == SEEDS:
            break

    owned = {_song_key(r["title"], r["artists"]) for r in conn.execute("SELECT title, artists FROM tracks")}
    radios = []
    for seed in seeds.values():
        try:
            found = similar(conn, yt, seed, n=60)
        except Exception:  # uma rádio que falha não derruba as outras
            continue
        fresh = [t for t in found if not t["known"] and _song_key(t["title"], t["artists"]) not in owned]
        # embaralha, mas artistas que você costuma pular tendem a ficar para o fim
        radios.append(sorted(fresh, key=lambda t: rng.random() + t["skip_penalty"]))

    # intercala as rádios, para a fileira não vir toda de uma faixa só
    mixed = [t for turn in zip_longest(*radios) for t in turn if t]
    tracks = _spread(list({t["video_id"]: t for t in mixed}.values()), n)
    if not tracks:
        return []
    return [{"id": "new", "title": "Novas no seu estilo", "subtitle": "Fora das suas curtidas, pela rádio do YT Music",
             "tracks": tracks}]
