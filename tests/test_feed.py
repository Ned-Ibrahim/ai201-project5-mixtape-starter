"""
tests/test_feed.py — Mixtape

Regression tests for the "Friends Listening Now" feed (Issue #2).
The feed must only include friends whose most recent listen happened
during the current UTC calendar day, not within a rolling 24-hour window.
"""

import pytest
from datetime import datetime, timedelta, timezone
from app import create_app, db
from models import User, Song, ListeningEvent, friendships
from services.feed_service import get_friends_listening_now


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:"})
    with app.app_context():
        db.create_all()
        yield app
        db.drop_all()


@pytest.fixture
def users_and_song(app):
    with app.app_context():
        viewer = User(username="viewer", email="viewer@example.com")
        friend = User(username="friend", email="friend@example.com")
        db.session.add_all([viewer, friend])
        db.session.flush()
        db.session.execute(
            friendships.insert().values(user_id=viewer.id, friend_id=friend.id)
        )
        song = Song(title="Test Track", artist="Test Artist", shared_by=friend.id)
        db.session.add(song)
        db.session.commit()
        yield {"viewer": viewer, "friend": friend, "song": song}


def _add_event(user_id, song_id, listened_at):
    event = ListeningEvent(user_id=user_id, song_id=song_id, listened_at=listened_at)
    db.session.add(event)
    db.session.commit()


def test_friend_who_listened_today_appears(app, users_and_song):
    """A friend whose last listen was earlier today shows up in the feed."""
    with app.app_context():
        d = users_and_song
        _add_event(d["friend"].id, d["song"].id, datetime.now(timezone.utc) - timedelta(minutes=30))
        feed = get_friends_listening_now(d["viewer"].id)
        assert [e["friend"]["username"] for e in feed] == ["friend"]


def test_friend_from_yesterday_evening_does_not_appear(app, users_and_song):
    """
    Regression for Issue #2: a friend whose last listen was yesterday
    evening must NOT appear this morning, even if it was under 24h ago.
    """
    with app.app_context():
        d = users_and_song
        today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        yesterday_evening = today_start - timedelta(hours=1)  # 11pm yesterday
        _add_event(d["friend"].id, d["song"].id, yesterday_evening)
        feed = get_friends_listening_now(d["viewer"].id)
        assert feed == []


def test_event_at_exact_midnight_counts_as_today(app, users_and_song):
    """Boundary check: a listen at exactly 00:00 UTC today is included."""
    with app.app_context():
        d = users_and_song
        midnight = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        _add_event(d["friend"].id, d["song"].id, midnight)
        feed = get_friends_listening_now(d["viewer"].id)
        assert len(feed) == 1
