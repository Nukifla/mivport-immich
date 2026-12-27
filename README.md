# mivport-immich

Finds the photos in your [Immich](https://immich.app) that were taken at
harbours, marinas and anchorages, and publishes the ones you choose on
[mivport](https://mivport.nukifla.com), an open database of places for boaters.

It runs on your own computer and opens as a page in your browser. Nothing is
published until you pick photos and press Upload.

## Run it

1. Install [uv](https://docs.astral.sh/uv/getting-started/installation/), a
   small program that fetches everything else, and
   [git](https://git-scm.com/downloads).
2. Run this in a terminal, now and every time you want to use it:

   ```
   uvx git+https://github.com/Nukifla/mivport-immich
   ```

3. The page opens by itself (else go to http://localhost:8765). Fill in the
   address of your Immich and an API key.

You need Immich 3.2 or newer. To make the key, open Immich, click your picture,
then **Account settings**, **API keys**, **New API key**, and give it these
permissions: `asset.read`, `asset.view`, `asset.download` and `user.read`. It
cannot change anything in Immich.

Stop with Ctrl+C. To update, add `--refresh` after `uvx` once.

## Use it

- **Pick or skip** the photos of each place. When all are decided, the next
  place opens. You can change a photo's place and write a caption.
- **Upload** asks which places, how many photos, and whether to publish where
  and when they were taken. You need a mivport account for this. mivport takes
  60 photos an hour; the rest wait, also when you stop the program. You can
  remove uploaded photos again.
- **Edit a place**: its details, position, reviews and photos.
  **Edits are public right away.**
- **Settings**: your Immich, which types of places are suggested and from how
  far, places never to suggest, and private zones. Photos in a private zone are
  never suggested or uploaded; open a photo to add a zone around it.
- **Check Immich** looks for new photos, **Check mivport** for changed places.

Uploaded photos must be your own. They are published under
[CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) with your
mivport username.

## Your data

Matching happens on your computer. mivport sees which areas and places are
looked up, but no photo or its position until you upload it. The map comes from
[OpenFreeMap](https://openfreemap.org), which sees the areas you look at.

Everything is kept in `mivport-immich/data` in your home folder: your choices,
settings, the Immich key and the mivport login. The last two are readable only
by you; don't share that folder. Delete it to start over.

## Development

```
git clone https://github.com/Nukifla/mivport-immich
cd mivport-immich
just dev     # or: uv run mivport-immich
just test    # or: uv run pytest
```

Run this way, the `data` folder is in the project (git ignores it).
`uv run mivport-immich --help` lists the options. The Immich login can also come
from `IMMICH_URL` and `IMMICH_API_KEY`, in the environment or a `.env` file.
Default settings are in `mivport_immich/config.toml`; a copy in `data` replaces them.

## Licence

GNU General Public License, version 2 only (see [LICENSE](LICENSE)). In
`mivport_immich/web/vendor`: icons from [Lucide](https://lucide.dev) (ISC) and
[MapLibre GL JS](https://maplibre.org) (BSD-3-Clause), with their licences.
