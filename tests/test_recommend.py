import random
from datetime import datetime

from conftest import add_play, add_track, local_time

from ytm_local.recommend import (
    day_period,
    recent_artists,
    recommend_now,
    saturation,
    skip_penalty,
    time_affinity,
)


def heard(conn, artist, n, **kw):
    for i in range(n):
        add_play(conn, f"{artist}{i}", artist, **kw)


def skipped(conn, artist, n, end="skip", **kw):
    for i in range(n):
        add_play(conn, f"{artist}-s{i}", artist, listened=8, end=end, **kw)


# --- skip_penalty ---------------------------------------------------------------------------------------------

def test_skip_penalty_vazio(conn):
    assert skip_penalty(conn) == {}


def test_skip_penalty_ordena_e_ignora_quem_pula_pouco(conn):
    heard(conn, "Ouvido", 20)
    skipped(conn, "Sempre", 8)
    skipped(conn, "Pouco", 2)
    heard(conn, "Pouco", 1)
    pen = skip_penalty(conn)
    assert "ouvido" not in pen  # abaixo da taxa geral: sem penalidade
    assert pen["sempre"] > pen["pouco"] > 0
    assert all(0 < v <= 1 for v in pen.values())


def test_skip_penalty_suaviza_poucos_pulos(conn):
    heard(conn, "Ouvido", 20)
    skipped(conn, "Um", 1)
    skipped(conn, "Dez", 10)
    pen = skip_penalty(conn)
    assert pen["um"] < 0.3 < pen["dez"]


def test_skip_penalty_ignora_fechar_o_app(conn):
    heard(conn, "Ouvido", 10)
    skipped(conn, "Fechado", 5, end="quit")
    assert "fechado" not in skip_penalty(conn)


def test_skip_penalty_troca_pesa_menos_que_pulo(conn):
    heard(conn, "Ouvido", 20)
    skipped(conn, "Pulado", 4)
    skipped(conn, "Trocado", 4, end="replaced")
    pen = skip_penalty(conn)
    assert pen["pulado"] > pen["trocado"] > 0


def test_skip_penalty_pulos_antigos_pesam_menos(conn):
    heard(conn, "Ouvido", 20)
    skipped(conn, "Novo", 4)
    skipped(conn, "Velho", 4, days_ago=365)
    pen = skip_penalty(conn)
    assert pen["novo"] > pen.get("velho", 0)


# --- saturation -----------------------------------------------------------------------------------------------

def test_saturation_cresce_com_repeticao_e_ignora_pulos(conn):
    for d in range(60):  # ritmo habitual: uma faixa diferente por dia
        add_play(conn, f"fundo{d}", "Fundo", days_ago=d + 0.5)
    for _ in range(2):
        add_play(conn, "pouco", "A", days_ago=1)
    for _ in range(6):
        add_play(conn, "muito", "A", days_ago=1)
    for _ in range(6):
        add_play(conn, "pulada", "A", listened=5, end="skip", days_ago=1)
    sat = saturation(conn)
    assert sat["muito"] > sat["pouco"] > 0
    assert "pulada" not in sat


def test_saturation_fora_da_janela(conn):
    add_play(conn, "antiga", "A", days_ago=100)
    assert saturation(conn) == {}


# --- recent_artists ---------------------------------------------------------------------------------------------

def test_recent_artists_mais_novo_pesa_mais(conn):
    for i in range(10):
        add_play(conn, f"v{i}", "Velho", days_ago=2 - i * 0.01)
    for i in range(10):
        add_play(conn, f"n{i}", "Novo", days_ago=1 - i * 0.01)
    w = recent_artists(conn)
    assert w["novo"] > w["velho"] > 0


def test_recent_artists_pulos_e_autoplay(conn):
    add_play(conn, "m", "Manual", days_ago=0.02)
    add_play(conn, "a", "Auto", start="auto", days_ago=0.01)
    add_play(conn, "p", "Pulado", listened=5, end="skip")
    w = recent_artists(conn)
    assert "pulado" not in w
    assert w["auto"] < w["manual"]  # mesmo sendo a mais nova, a fila automática pesa menos


def test_recent_artists_conta_cada_faixa_uma_vez(conn):
    for i in range(5):
        add_play(conn, "repetida", "Rep", days_ago=0.1 - i * 0.01)
    add_play(conn, "outra", "Outro", days_ago=0.2)
    w = recent_artists(conn)
    assert w["rep"] == 1.0  # a primeira posição, uma vez só


# --- time_affinity ----------------------------------------------------------------------------------------------

def test_day_period():
    assert [day_period(h) for h in (3, 8, 14, 21)] == ["madrugada", "manhã", "tarde", "noite"]


def test_time_affinity_suavizado(conn):
    for d in range(20):
        add_play(conn, f"m{d}", "Manha", at=local_time(9, d + 1))
        add_play(conn, f"n{d}", "Noite", at=local_time(21, d + 1))
    for d in range(2):
        add_play(conn, f"x{d}", "Pouco", at=local_time(9, d + 1))
    manha, noite = time_affinity(conn, "manhã"), time_affinity(conn, "noite")
    assert manha["manha"] > manha["pouco"] > 0  # poucas reproduções sobem menos
    assert noite["manha"] < 0 < noite["noite"]
    assert all(-0.5 <= v <= 1.0 for v in manha.values())


# --- recommend_now ----------------------------------------------------------------------------------------------

def test_recommend_now_escopo_e_shows_longos(conn):
    add_track(conn, "disco", "A", local=True)
    add_track(conn, "nuvem", "B")
    add_track(conn, "show", "C", duration=3 * 3600, local=True)
    pick = lambda scope: {t["video_id"] for t in recommend_now(conn, n=10, scope=scope, rng=random.Random(1))}
    assert pick("local") == {"disco"}
    assert pick("cloud") == {"nuvem"}
    assert pick("all") == {"disco", "nuvem"}


def test_recommend_now_tocada_agora_desce(conn):
    for i in range(6):
        add_track(conn, f"t{i}", f"Artista {i}", local=True)
    add_play(conn, "t0", "Artista 0", listened=5, end="skip")  # pulada: não dá momento ao artista, só a repetição
    recs = recommend_now(conn, n=6, temperature=0, rng=random.Random(1), now=datetime(2026, 1, 1, 15))
    assert recs[-1]["video_id"] == "t0"
    assert any(w.startswith("tocada há") for w in recs[-1]["why"])


def test_recommend_now_diversidade(conn):
    for i in range(5):
        add_track(conn, f"a{i}", "Grande", local=True)
    add_track(conn, "b", "Pequeno", local=True)
    recs = recommend_now(conn, n=2, temperature=0, rng=random.Random(1))
    assert {r["artist"] for r in recs} == {"grande", "pequeno"}
