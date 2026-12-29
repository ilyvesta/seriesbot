# Cue

Original three-round daily series image game, using the already-matched TMDB metadata and backdrop sidecars. No episode downloads, catalogue writes or new API credentials. Days use Africa/Lagos. 100, 70 or 40 points for identifying a show at each progressively wider crop; one final answer or pass per round. Participation and correct-answer streaks are independent, with a weekly pseudonymous leaderboard.

After deployment, run /playadmin on and /play from an admin account. Cue is off and private by default. Check that the three clues are recognizable and that the full artwork has no title overlay; the current sidecar does not certify title-free imagery. Use /playadmin public only after the pilot, and only if the application has the rights required to use the artwork. /playadmin private or off disables public access without erasing scores. /playadmin time 19 adjusts the opt-in reminder hour. /play_on and /play_off are available; no unsolicited public invitations.

Artwork attribution is in the game's Credits button. TMDB's notice is not repeated on every clue. The game metadata is separate from the catalogue; images are bounded and held only in memory, and no write occurs from opening an ordinary clue. A day board is shared and immutable once issued. At most one result is recorded per player per round; reveal updates are persistent and stale controls cannot award points. No scores on expired days.

Before making Cue public, review the artwork supply and any underlying third-party rights. TMDB does not claim ownership of every image in its API: https://developer.themoviedb.org/docs/faq.
