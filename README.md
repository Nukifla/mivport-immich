# mivport-immich

Finds which of your Immich photos were taken at places in
[mivport](https://github.com/Nukifla/mivport). You review them on a
local page and choose which ones to publish.

1. Copy `.env.example` to `.env` and fill it in. The Immich API key needs
   `asset.read`, `asset.view`, `asset.download` and `user.read`.
   Immich 3.2 or newer.
2. `uv run mivport-immich scan` reads Immich and writes `data/report.html`
   and `data/matches.csv`.
3. `just dev` (or `uv run mivport-immich review`) opens the review page on
   http://localhost:8765 (this computer only). Pick or skip photos, change
   their place, write captions. Settings there changes which types of places
   are suggested and from how far, and lists private zones and places never
   to suggest.

   Each place also shows what mivport knows about it. Log in (top of the page)
   to edit its details, position, reviews and photos, or to undo changes.
   **These edits are public on mivport right away.** The login token is kept
   in `data/mivport.json`, never in the browser.

   **Upload** publishes picked photos, after asking which places, how many
   photos and whether to include their position and time. mivport takes 60 an hour; the rest wait.
   It goes on where it stopped after a restart, never sends a photo twice, and
   can remove an upload again.

   **Check Immich** looks for new photos. **Check mivport** takes over what
   changed there, up to the last edit.

Settings are saved in `config.toml` and private zones in `data/private.toml`.
Both can also be edited by hand; `uv run mivport-immich report` then matches
again without rescanning. Your picks are in `data/state.sqlite`.

Matching runs on this computer. mivport sees which map squares and places are
fetched, but no photo or its position until you upload it. The map on the
review page loads its background from OpenFreeMap, like any web map.

Tests: `just test`
