"""Regras de leitura do histórico, compartilhadas por stats e recommend (aplicadas na leitura, não na gravação)."""

MIN_SECONDS = 30
MIN_FRACTION = 0.5


def counted(listened: float | None, duration: float | None) -> bool:
    """Uma reprodução 'conta' com 30 s ou 50% da faixa, o que vier primeiro."""
    if listened is None:
        return False
    need = MIN_SECONDS if not duration else min(MIN_SECONDS, MIN_FRACTION * duration)
    return listened >= need


REPLACED_WEIGHT = 0.5  # trocar por outra faixa sem ouvir é um sinal mais fraco que pular


def skip_weight(listened: float | None, duration: float | None, end_reason: str | None) -> float | None:
    """Quanto uma reprodução conta como pulo: 0 = ouvida, 1 = pulada, 0.5 = trocada por outra sem ouvir.

    None = não diz nada sobre o gosto (fechou o app, erro, ainda tocando, linha antiga sem tempo medido).
    Pulo é terminar por 'skip' (próxima, anterior, faixa da fila) antes de contar como ouvida."""
    if listened is None:
        return None
    if counted(listened, duration):
        return 0.0
    if end_reason == "skip":
        return 1.0
    if end_reason == "replaced":
        return REPLACED_WEIGHT
    return None
