import pytest

from ytm_local.recommend import first_artist
from ytm_local.rules import counted, skip_weight


@pytest.mark.parametrize(
    "listened, duration, expected",
    [
        (30, 300, True),     # 30 s bastam numa faixa longa
        (29.9, 300, False),
        (20, 40, True),      # faixa curta: 50% vem antes dos 30 s
        (19, 40, False),
        (30, None, True),    # sem duração conhecida: só os 30 s
        (None, 200, False),  # linha antiga, sem tempo medido
    ],
)
def test_counted(listened, duration, expected):
    assert counted(listened, duration) is expected


@pytest.mark.parametrize(
    "listened, end, expected",
    [
        (200, "eof", 0.0),
        (200, "skip", 0.0),      # pulou depois de já ter ouvido: conta como ouvida
        (8, "skip", 1.0),
        (8, "replaced", 0.5),
        (8, "quit", None),       # fechou o app: não diz nada sobre o gosto
        (8, "error", None),
        (8, None, None),         # ainda tocando ou o app morreu
        (None, "skip", None),
    ],
)
def test_skip_weight(listened, end, expected):
    assert skip_weight(listened, 200, end) == expected


@pytest.mark.parametrize(
    "artists",
    ["Henrique, Juliano", "Henrique & Juliano", "Henrique e Juliano", "Henrique feat. Juliano", "  HENRIQUE "],
)
def test_first_artist(artists):
    assert first_artist(artists) == "henrique"
