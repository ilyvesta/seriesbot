# Media preservation v2

The production deployment remains on main. These changes do not send any Telegram media, reparse existing identities, delete records, or automatically run a full backfill.

## Before starting
- Back up MongoDB and the existing recovery checkpoint.
- Make the current bot an administrator of the appropriate authorized storage channels.
- Never copy another bot's reusable ID into the current bot's delivery field. The file_unique_id is the exact identity key; the saved tg_file_id comes from the current authenticated bot.
- The audit pauses when the observed database data plus index size reaches 480 MB to reserve space on the 512 MB free tier. Storage metrics are approximate, not a guarantee that the quota cannot be reached.

## SeriesBot
Run the dedicated audit/backfill instead of a full reparse or re-index. It matches existing source messages to exact UIDs and updates reference fields only. No show merges or count changes. Existing bot usage can continue while the backfill runs.

## Admin commands (private bot chat)
- /mediaaudit status : total indexed records, saved reusable IDs, last source observation, unknown records and checkpoint per channel.
- /mediaaudit CHANNEL 1 200 : bounded first test, existing indexed references only.
- /mediaaudit CHANNEL 1 : full audit/backfill from the beginning to the maximum indexed message ID observed at start.
- /mediaaudit CHANNEL : resume from the last durable checkpoint.
- /mediaaudit stop : stop at a safe batch boundary; FloodWait is respected.

A missing reply or inaccessible channel is not proof that media was deleted. The audit only records missing when Telegram explicitly returns an empty message for the requested ID. A source last verified is historical evidence and may subsequently disappear. Neither source checks nor saved IDs guarantee a successful send. Audit writes only observation fields and eligible IDs. It never sends media or deletes a record. It does not auto-restart after a process restart; resume with the same command.


