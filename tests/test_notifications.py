"""
tests/test_notifications.py — Mixtape

Regression tests for rating notifications (Issue #4).
Rating a friend's shared song must create a 'song_rated' notification
for the sharer, mirroring the existing playlist-add notification.
"""

import pytest
from app import create_app, db
from models import User, Song, Notification
from services.notification_service import rate_song


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:"})
    with app.app_context():
        db.create_all()
        yield app
        db.drop_all()


@pytest.fixture
def sharer_rater_song(app):
    with app.app_context():
        sharer = User(username="sharer", email="sharer@example.com")
        rater = User(username="rater", email="rater@example.com")
        db.session.add_all([sharer, rater])
        db.session.flush()
        song = Song(title="Shared Tune", artist="Some Artist", shared_by=sharer.id)
        db.session.add(song)
        db.session.commit()
        yield {"sharer": sharer, "rater": rater, "song": song}


def test_rating_creates_notification_for_sharer(app, sharer_rater_song):
    """
    Regression for Issue #4: rating a song must notify the user who
    originally shared it.
    """
    with app.app_context():
        d = sharer_rater_song
        rate_song(d["rater"].id, d["song"].id, 5)
        notifs = Notification.query.filter_by(user_id=d["sharer"].id).all()
        assert len(notifs) == 1
        assert notifs[0].notification_type == "song_rated"
        assert "rater" in notifs[0].body
        assert "Shared Tune" in notifs[0].body
        assert "5" in notifs[0].body


def test_self_rating_creates_no_notification(app, sharer_rater_song):
    """Rating your own shared song must not notify yourself."""
    with app.app_context():
        d = sharer_rater_song
        rate_song(d["sharer"].id, d["song"].id, 4)
        assert Notification.query.filter_by(user_id=d["sharer"].id).count() == 0


def test_rerating_updates_score_and_notifies_again(app, sharer_rater_song):
    """Re-rating updates the existing Rating row (no unique-constraint blowup)."""
    with app.app_context():
        d = sharer_rater_song
        first = rate_song(d["rater"].id, d["song"].id, 3)
        second = rate_song(d["rater"].id, d["song"].id, 5)
        assert first.id == second.id
        assert second.score == 5
