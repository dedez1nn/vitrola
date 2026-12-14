"""Banco de teste e atalhos para montar biblioteca e histórico de reprodução."""

from datetime import datetime, timedelta, timezone

import pytest

from ytm_local.db import connect, upsert_track


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path / "state.db")
    yield c
    c.close()


def add_track(conn, video_id, artists, title=None, duration=200, source="liked", local=False):
    upsert_track(
        conn,
        {"video_id": video_id, "title": title or video_id, "artists": artists, "album": "", "duration": duration},
        source,
    )
    if local:
        conn.execute("UPDATE tracks SET status='done', path=? WHERE video_id=?", (f"/m/{video_id}.m4a", video_id))
    conn.commit()


def add_play(
    conn, video_id, artists, listened=200.0, duration=200.0, end="eof", start="card",
    days_ago=0.0, at=None, origin=None,
):
    """Uma reprodução; `at` é um datetime local (vira UTC, como o SQLite grava), senão agora - days_ago."""
    when = (at.astimezone(timezone.utc) if at else datetime.now(timezone.utc) - timedelta(days=days_ago))
    conn.execute(
        "INSERT INTO plays (video_id, played_at, listened_s, duration_s, start_reason, end_reason, artists, origin) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (video_id, when.strftime("%Y-%m-%d %H:%M:%S"), listened, duration, start, end, artists, origin),
    )
    conn.commit()


def local_time(hour, days_ago=1):
    """Um horário local de alguns dias atrás (o bônus por horário lê a hora local)."""
    d = datetime.now().astimezone() - timedelta(days=days_ago)
    return d.replace(hour=hour, minute=0, second=0, microsecond=0)
