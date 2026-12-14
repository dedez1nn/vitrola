from conftest import add_play, add_track

from ytm_local.similar import similar
from ytm_local.stats import load, origin_table, report, skip_rate


class FakeYT:
    """Rádio fixa no lugar da API do YouTube Music."""

    def __init__(self, tracks):
        self.tracks = tracks

    def get_watch_playlist(self, videoId, radio, limit):
        return {"tracks": self.tracks}


def radio(*items):
    return FakeYT([
        {"videoId": vid, "title": vid, "artists": [{"name": artist}], "length": length, "thumbnail": []}
        for vid, artist, length in items
    ])


def test_similar_biblioteca_primeiro_e_filtros(conn):
    add_track(conn, "lib", "Lib")
    yt = radio(("semente", "X", "3:00"), ("nova", "Y", "3:00"), ("show", "Z", "1:30:00"), ("lib", "Lib", "3:00"))
    out = similar(conn, yt, "semente")
    assert [t["video_id"] for t in out] == ["lib", "nova"]  # sem a própria faixa e sem show longo
    assert [t["known"] for t in out] == [True, False]
    assert [t["video_id"] for t in similar(conn, yt, "semente", library_only=True)] == ["lib"]


def test_similar_artista_pulado_recua_sem_sumir(conn):
    for i in range(20):
        add_play(conn, f"o{i}", "Ouvido")
    for i in range(10):
        add_play(conn, f"p{i}", "Pulado", listened=5, end="skip")
    yt = radio(*[(f"r{i}", "Pulado" if i == 0 else f"Outro {i}", "3:00") for i in range(10)])
    out = similar(conn, yt, "semente")
    ids = [t["video_id"] for t in out]
    assert ids[0] == "r1" and "r0" in ids  # o 1º da rádio era do pulado: desceu
    assert ids.index("r0") > 5
    assert out[ids.index("r0")]["skip_penalty"] > 0.5
    assert out[0]["skip_penalty"] == 0
    assert all("_pos" not in t for t in out)


def test_stats_por_origem(conn):
    add_play(conn, "a", "A", origin="radio")
    add_play(conn, "b", "B", origin="radio", listened=5, end="skip")
    add_play(conn, "c", "C", origin="recommend")
    add_play(conn, "d", "D", origin="radio", listened=5, end="quit")  # sem sinal: fica fora da taxa
    add_play(conn, "e", "E", origin="radio", days_ago=8, listened=5, end="skip")
    add_play(conn, "f", "F")  # linhas de antes da coluna existir
    rows = load(conn)
    by = {o: [r for r in rows if r["origin"] == o] for o in ("radio", "recommend")}
    assert skip_rate(by["radio"]) == 2 / 3
    assert skip_rate(by["recommend"]) == 0
    assert skip_rate([r for r in rows if r["skip"] is None]) is None

    table = origin_table(rows, weeks=2)
    radio_line = next(l for l in table if l.strip().startswith("radio"))
    # 4 reproduções, 67% no total; semana passada 100% de 1, esta 50% de 3 (a 'quit' conta na quantidade)
    assert radio_line.split() == ["radio", "4", "67%", "100%", "1", "50%", "3"]
    assert any(l.strip().startswith("(sem origem)") for l in table)


def test_stats_report_roda(conn):
    assert "Ainda não há reproduções" in report(conn)
    add_play(conn, "a", "A", origin="radio")
    text = report(conn)
    assert "Por origem" in text and "Taxa de pulo geral" in text
