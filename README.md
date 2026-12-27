# PhotoTagger

Find and fix missing or wrong dates and places in your photos and videos. PhotoTagger runs on your own computer, suggests values from the rest of your library and your Google Timeline, and writes nothing until you approve it.

> **Built with Claude.** The code, tests and documentation were written by [Claude](https://claude.com/claude-code), Anthropic's AI model, directed by the repository owner. Keep a backup of your photos and try it on a copy first.

## Features

**Find problems**
- Missing dates and places, dates that contradict the filename or folder, dates in the future, unreadable files
- Hand-set places that are far from where your phone was
- Exact duplicates, and WhatsApp, Signal or Telegram copies of a better photo

**Suggest fixes**
- Dates and places from photos taken around the same time, from filenames and folders, with a reason and a confidence level
- Places from a Google Timeline export (Android, iPhone or old Takeout)

**Look and correct**
- Gallery with large view, metadata and editing, and a map of the whole collection
- Day check: one day's photos beside your phone's path
- Right-click or drag to fix, one photo or many at once
- Copy a date or place from another photo, or pick a place on the map

**Stay safe**
- Every change waits under Planned until you press Apply
- An untouched copy of each file is kept, the picture data is checked after writing, and History can undo every change
- JPEG, HEIC, PNG, TIFF, WebP and DNG photos, and MP4, MOV and 3GP videos, are edited directly. AVI, MPG, MKV, WMV and BMP get an `.xmp` file beside them

## Install

You need Linux, Python 3.11 or newer and [exiftool](https://exiftool.org) 12.78 or newer. ffmpeg is optional, for faster previews and previews of videos. There are no Python packages to install.

```sh
sudo dnf install perl-Image-ExifTool                 # Fedora
sudo apt install libimage-exiftool-perl ffmpeg       # Debian, Ubuntu
```

Then download this repository and add PhotoTagger to your app menu:

```sh
cd phototagger
./start.sh install
```

Open **PhotoTagger** from the menu. It opens in your browser, and **Quit** stops it. `./start.sh` starts it from a terminal, and `./start.sh uninstall` removes the menu entry.

The [guide](docs/guide.md) explains every part.

## Privacy

Your photos, their metadata and your location history stay on your computer. Two things use the internet:

- **Maps** load from OpenStreetMap, so its servers see which area you look at.
- **Ask Google…** sends one smaller picture, without its metadata, each time you press it. It uses an address that Google doesn't document, so it may stop working.

## Known limits

- It can set a date or place, but not remove one or edit titles and tags.
- Most testing used generated files. HEIC writing in particular needs more real-world use.
- The Google Timeline formats come from public descriptions and may change.

## Tests

```sh
python3 -m unittest
```

They use generated pictures, and need exiftool and ffmpeg.

## License

[MIT](LICENSE). The included [Leaflet](https://leafletjs.com) 1.9.4 has its own [license](phototagger/static/leaflet/LICENSE).
