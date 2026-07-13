# Mixtape Bug Hunt: Submission

All five bugs found, reproduced, fixed, and documented.
One commit per fix on `bugfix/mixtape`, plus a regression-test commit (stretch).

## AI Usage

I worked with Claude Code throughout. The collaboration, honestly described:

1. **Codebase orientation.** I had it read every file (all ~1,500 lines) and summarize responsibilities and call chains before opening any issue. The codebase map below came out of that pass. This was the highest-value use: with the full service layer in context, it connected each issue report to a candidate root cause before any debugging started.
2. **Hypothesis first, verification always.** For each bug the workflow was: AI reads the code and names a suspected root cause, then we verify by running the code with controlled inputs (pytest, a Python REPL against the seeded database, and curl against the running app) before changing anything. Every fix was confirmed by re-running the original reproduction and checking the boundary cases on both sides.
3. **Where the AI's first read was incomplete.** The search bug (Issue #3) is the honest example. Reading `search_service.py`, the AI predicted the tag join would make a 3-tag song appear 3 times in `GET /songs/search`. The live endpoint returned it exactly once. The prediction was wrong at the HTTP layer: on this SQLAlchemy version (2.0.51), the legacy `Query.all()` API silently deduplicates full-entity rows. We only trusted the diagnosis after dropping to the SQL layer and observing that the underlying SELECT really does emit 3 rows for the 3-tag song. The lesson: a plausible explanation from reading code is not a diagnosis until the behavior is observed at the layer where it actually occurs.
4. **Seed-data archaeology.** For Issue #2, the seed data gave every one of nova's friends a listening event from today, so the reported behavior (a friend from yesterday evening showing up in the morning) could not appear with the data as seeded. The AI wrote a small script to set darius's latest event to yesterday 23:00 UTC, which reproduced the report exactly. Knowing what state the data must be in to trigger a conditional bug turned out to be half the reproduction work.

## Codebase Map

Written after the orientation pass and before any bug work.

### Files and responsibilities

- **`app.py`**: application factory (`create_app`) plus the shared `db = SQLAlchemy()` instance. Registers four blueprints with URL prefixes: `/songs`, `/playlists`, `/users`, `/feed`. Calls `db.create_all()` at startup. Running `python app.py` double-imports the models through the factory, which is why the project brief says to use `flask run`.
- **`models.py`**: seven entities. `User` (with `listening_streak` and `last_listened_at` denormalized onto the row), `Song` (shared by exactly one user via `shared_by`, which is what makes notifications possible), `ListeningEvent` (one row per listen, the raw material for streaks and feeds), `Rating` (unique constraint on user+song, so re-rating updates in place), `Playlist`, `Notification`, and `Tag`. Three plain association tables: `friendships` (symmetric pairs, both directions inserted), `song_tags`, and `playlist_entries` (a join table with extra columns: `position`, `added_by`, `added_at`, so playlist order is explicit, not insertion order).
- **`routes/*.py`**: thin blueprints. Every route parses input, delegates to exactly one service function, formats JSON, and maps `ValueError` to 400/404. No business logic lives here.
- **`services/streak_service.py`**: `record_listening_event()` creates the `ListeningEvent` and calls `update_listening_streak()`, which owns the consecutive-day rules.
- **`services/feed_service.py`**: `get_friends_listening_now()` (recency-filtered, deduplicated to the most recent event per friend) and `get_activity_feed()` (deliberately not recency-filtered, just the last N events).
- **`services/search_service.py`**: `search_songs()` does a case-insensitive `ilike` match on title and artist.
- **`services/notification_service.py`**: `create_notification()` plus the two actions that should produce notifications: `add_to_playlist()` and `rate_song()`. Notably this service owns playlist-adding and rating, not just notifications, which is exactly why a missing notification is an architectural question of which action functions call `create_notification()` and which forget to.
- **`services/playlist_service.py`**: playlist CRUD and `get_playlist_songs()`, ordered by the `position` column.
- **`seed_data.py`**: 5 users, 13 songs (deliberately 0, 1, and 3+ tags), 3 playlists of 7 songs, listening events both recent and days old, and one pre-made `song_added_to_playlist` notification as the working example for Issue #4.

### Data flow: a user rates a song

`POST /songs/<song_id>/rate` in `routes/songs.py` validates `user_id` and `score`, then calls `notification_service.rate_song(user_id, song_id, score)`.
That function validates the score range and the existence of both the song and the rater, then either updates the existing `Rating` row (the user+song unique constraint means one rating per user per song) or inserts a new one, and commits.
After the fix, it then mirrors `add_to_playlist()`: if the rater is not the song's sharer, it calls `create_notification(song.shared_by, "song_rated", ...)`, which the sharer later reads through `GET /users/<id>/notifications` → `get_notifications()`.

### Patterns noticed

- Route → single service call → JSON. All logic in `services/`, exactly as the README promises.
- All timestamps are stored naive but generated as UTC (`datetime.now(timezone.utc)`); `streak_service` re-attaches `tzinfo` defensively when reading `last_listened_at` back.
- Actions that notify follow one pattern: do the action, commit, then `create_notification()` guarded by "don't notify yourself." Any notification bug is therefore a deviation from that template.

## Root Cause Analyses

### Issue #1: My listening streak keeps resetting

**How I reproduced it.**
The bundled test suite already fails on `test_streak_increments_on_sunday` (baseline run: 3 failed, 10 passed).
I then recreated kenji's exact report in a REPL against the seeded database: set his streak to 12 with `last_listened_at` on a Saturday night (2026-07-11 21:00 UTC), called `update_listening_streak()` with a Sunday-morning timestamp (2026-07-12 09:00 UTC), and got streak = 1 instead of 13.
Calling it again with Monday gave 2, matching his "it started counting again" detail.

**How I found the root cause.**
`GET /users/<id>/streak` in `routes/users.py` → `get_streak()`, which only reads the stored value, so the corruption had to happen at write time in `update_listening_streak()` (`services/streak_service.py`).
That function is 20 lines with one branch point, and the increment condition at line 73 contained a clause that had nothing to do with day-gaps: `today.weekday() != 6`.
Printing `weekday()` for the reproduction dates (Saturday = 5, Sunday = 6) made it certain: the clause is true every day except Sunday.

**The root cause.**
The increment branch was `days_since_last == 1 and today.weekday() != 6`.
Python's `weekday()` returns 6 for Sunday, so on Sundays the extra clause is false, the consecutive-day case falls through to the `else`, and the streak is reset to 1 even though the user listened on consecutive days.
The condition looks like someone's aborted attempt at week-boundary handling, but streak continuity depends only on the gap between listen dates, never on which weekday it is.

**Fix and side-effect check.**
Removed the `and today.weekday() != 6` clause so the branch is `elif days_since_last == 1:` (`services/streak_service.py`, commit `58af6a3`).
Verified both sides of the boundary: Saturday→Sunday now increments 12→13, and skipping a day still resets to 1.
All 5 streak tests pass, including same-day no-op and first-ever-listen cases.

### Issue #2: Friends Listening Now shows people from yesterday

**How I reproduced it.**
The seed data gives all of nova's friends a listening event from today, so the report could not reproduce as seeded.
I set all of darius's listening events to yesterday 23:00 UTC (exactly nova's report: his last listen was 11pm the night before), then called `GET /feed/<nova_id>/listening-now` at 07:37 UTC: darius appeared as "listening now" with a `listened_at` from the previous calendar day.

**How I found the root cause.**
`routes/feed.py` → `get_friends_listening_now()` in `services/feed_service.py`.
The recency filter was the first thing in the function: `cutoff = datetime.now(timezone.utc) - RECENT_THRESHOLD` with `RECENT_THRESHOLD = timedelta(hours=24)` at the top of the file.
The user's phrasing was the giveaway that this was the exact bug: "stuff from yesterday evening keeps hanging around until the same time the next day" is a literal description of a rolling 24-hour window.

**The root cause.**
The feed used elapsed-time recency (anything within the last 24 hours) while the feature's contract is calendar-day recency ("friends who have listened today").
An event at 23:00 yesterday is inside the rolling window until 23:00 today, so it survives all morning and afternoon.

**Fix and side-effect check.**
Replaced the rolling cutoff with midnight of the current UTC day: `datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)`, and removed the now-unused constant and `timedelta` import (`services/feed_service.py`, commit `346182e`).
Boundary-checked both sides: an event at exactly 00:00 today is included, an event at 23:59 yesterday is excluded.
Checked the sibling `get_activity_feed()`, which is documented as deliberately not recency-filtered: untouched and still returns older events (verified: 8 events).

### Issue #3: The same song keeps showing up twice in search

**How I reproduced it.**
This one taught the project's best lesson.
`GET /songs/search?q=Anthem` against the seeded app returned Crown Heights Anthem exactly once, not three times as reported.
So I dropped a layer down and ran the service's query both ways in a REPL: the legacy `db.session.query(Song).outerjoin(song_tags, ...)` path returned 1 row, but the identical statement executed 2.0-style (`db.session.execute(select(Song).outerjoin(...))`) returned 3 rows, and the raw SQL row count was 3.
The defect is real at the SQL layer; the current ORM call style masks it.

**How I found the root cause.**
`routes/songs.py` → `search_songs()` in `services/search_service.py`, a single query.
The filter uses only `Song.title` and `Song.artist`, yet the query outer-joins `song_tags`.
A join used by no filter and no selected column is a red flag: its only possible effect is row multiplication.
The masked reproduction confirmed the mechanism and also explained why the report says "some songs" duplicate: the join produces one row per tag, so only songs with 2+ tags (the seed's `song_data_multi_tags` set) fan out, while 0-tag and 1-tag songs come back once. That is the conditional trigger.

**The root cause.**
`search_songs()` outer-joined the `song_tags` association table without using it, so the SELECT emits one row per (song, tag) pair: a 3-tag song matches 3 rows.
Tags never needed the join at all; they are serialized through the `Song.tags` relationship inside `to_dict()`.
On SQLAlchemy 2.0.51 the legacy `Query.all()` API happens to deduplicate full-entity rows, hiding the fan-out at the HTTP layer, but the underlying query is wrong and any migration to the 2.0-style `session.execute(select(...))` (which does not deduplicate) surfaces the triplicates exactly as the issue describes.

**Fix and side-effect check.**
Removed the outerjoin and the now-unused `Tag`/`song_tags` imports (`services/search_service.py`, commit `1449867`).
Verified the SELECT now emits exactly 1 row for the 3-tag song at the raw SQL layer, that `search_songs("Anthem")` still returns the song with all 3 tags intact (the relationship loads them, proving the join was dead weight), and that all 5 search tests pass, including no-tag and one-tag songs and the empty-result case.

### Issue #4: Notified on playlist add but not on rating

**How I reproduced it.**
`POST /songs/<song_id>/rate` as darius on a song nova shared: the rating was saved (201, and the score shows on the song), but `GET /users/<nova_id>/notifications` contained only the seeded `song_added_to_playlist` notification.
No `song_rated` notification existed for anyone.

**How I found the root cause.**
The hint that the root cause was architectural made the strategy obvious: put the working path and the broken path side by side.
Both live in `services/notification_service.py`.
`add_to_playlist()` ends with the notification block: after committing the action, it calls `create_notification()` for `song.shared_by`, guarded by `song.shared_by != added_by_user_id`.
`rate_song()` validates, saves the rating, commits, and returns.
The diff between the two functions is the entire bug: the rating path is simply missing the final step of the do-action-then-notify pattern.

**The root cause.**
`rate_song()` never calls `create_notification()`.
There is no broken code to point at, which is what makes it architectural: the pattern this codebase uses is that each action function is itself responsible for notifying (there is no event system or hook that could have caught it), so an action function that forgets the call fails silently and completely.
Ratings were saved correctly; notifications were never created, for anyone, matching the report.

**Fix and side-effect check.**
Added the same post-commit block `add_to_playlist()` uses, adapted to ratings: if `song.shared_by != user_id`, create a `song_rated` notification with the body "`{rater.username} rated your song '{song.title}' {score} stars.`" (`services/notification_service.py`, commit `88d2aa2`).
Side effects checked: re-rating the same song still updates the one existing `Rating` row (the user+song unique constraint holds), self-ratings create no notification (same guard semantics as the playlist path), and the notification appears in `GET /users/<id>/notifications` ordered newest first.

### Issue #5: The last song in a playlist never shows up

**How I reproduced it.**
`GET /playlists/<friday_energy_id>/songs` returned `count: 6` for a playlist seeded with 7 songs, and the missing one was Harlem Renaissance, the song with the highest `position` value (the most recently added).
The bundled tests also fail on exactly this (`test_playlist_returns_all_songs`, `test_playlist_returns_songs_in_order`).

**How I found the root cause.**
`routes/playlists.py` → `get_playlist_songs()` in `services/playlist_service.py`.
The query itself is correct: join through `playlist_entries`, filter by playlist, order ascending by `position`.
The last line is `return [song.to_dict() for song in songs[:-1]]`.
The `[:-1]` slice drops the final element of a list, and since the list is ordered ascending by position, the dropped element is always the newest song.
That single character sequence explains every detail of the report, including the weird one: adding a new song gives the previous victim the second-highest position, "freeing" it, and the new song becomes the one that is hidden.

**The root cause.**
An off-by-one slice: `songs[:-1]` returns everything except the last element.
Combined with ascending position order, the endpoint structurally always hides exactly the most recently added song, regardless of playlist size.
The function's own docstring says "returns all songs in the playlist," so the slice contradicts the documented contract on the very next line.

**Fix and side-effect check.**
Changed the return to iterate `songs` (`services/playlist_service.py`, commit `1c0d3f9`).
Verified Friday Energy now returns all 7 songs with Harlem Renaissance last (order preserved), the empty-playlist case still returns `[]` (slicing was the only change), and both previously failing playlist tests now pass.

## Stretch: All 5 Bugs Plus Regression Tests

- All five issues are fixed above (stretch covered the 4th and 5th).
- **Regression tests** (commit `c7d8156`): `tests/test_feed.py` and `tests/test_notifications.py`, covering the two fixed behaviors that had no existing test coverage.
  `test_friend_from_yesterday_evening_does_not_appear` pins the calendar-day contract (with a midnight-boundary companion test), and `test_rating_creates_notification_for_sharer` pins the rating notification (with self-rating and re-rating companions).
  Both key tests were verified to fail against the pre-fix service code (checked out from the initial commit) and pass after the fixes.
  Full suite after all fixes: 19 passed, 0 failed (baseline before fixes: 3 failed, 10 passed).

## Git Log

```
$ git log --oneline
c7d8156 test: add regression tests for feed day-boundary and rating notifications
1c0d3f9 fix: stop dropping the last song from playlist listings
88d2aa2 fix: create a notification when a shared song gets rated
1449867 fix: drop tag join in search that produced one row per tag
346182e fix: scope Friends Listening Now to the current calendar day
58af6a3 fix: remove weekday exclusion that reset streaks on Sundays
7b64551 initial commit
```

![git log screenshot](git-log.png)
