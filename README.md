![PhotoTagger: give your photos back their when and where](docs/images/banner.jpg)

![Version 0.16.0](https://img.shields.io/badge/version-0.16.0-17624a) ![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3572a5) ![Linux](https://img.shields.io/badge/runs%20on-Linux-f2775e) [![MIT license](https://img.shields.io/badge/license-MIT-e08a3c)](LICENSE) ![Built with Claude](https://img.shields.io/badge/built%20with-Claude-33307a)

**WhatsApp ate the date. The old camera never knew the place. That beach is somehow filed under 1970.**

PhotoTagger finds the photos and videos with missing or wrong dates and places, works out what they should be from the rest of your library and your phone's location history, and writes the fix into the file. It runs on your own computer, and nothing is written until you approve it.

[See it](#see-it) · [Features](#features) · [What is supported](#what-is-supported) · [Install](#install) · [Privacy](#privacy) · [Full guide](docs/guide.md)

> **Built with Claude.** The code, tests, documentation and sample pictures were made by [Claude](https://claude.com/claude-code), Anthropic's AI model, directed by the repository owner. Keep a backup of your photos and try it on a copy first.

## See it

### It suggests, and says why

Every suggestion comes with a reason, a confidence level and the photos it is based on.

![New photos without a place, each with a strong suggestion and its reason](docs/images/suggestions.jpg)

### It catches photos that are in the wrong place

Day check puts one day's photos beside your phone's path. This one claims to be 346 km from where the phone was. Drag it to the right spot, or right-click and choose **Use phone's place**.

![Day check: a red dashed line links a misplaced photo to the phone's location, with the right-click menu open](docs/images/day-check.jpg)

### You look through everything and fix it on the spot

![A photo in large view, with its date, place, map and phone location beside it](docs/images/viewer.jpg)

| Gallery | Map |
| --- | --- |
| ![Gallery of photos grouped by month](docs/images/gallery.jpg) | ![Map of the collection with photo counts](docs/images/map.jpg) |

### Nothing happens until you press Apply

![Planned changes waiting for approval](docs/images/planned.jpg)

<sub>Real screenshots of the app with drawn sample pictures and an invented trip. The map in them is drawn from [Natural Earth](https://www.naturalearthdata.com) data. The app itself shows OpenStreetMap.</sub>

## Features

**🔎 Find problems**
- Missing dates and places
- Dates that contradict the filename or folder, or lie in the future
- Hand-set places more than 50 km from where your phone was
- Exact duplicates, and WhatsApp, Signal or Telegram copies of a better photo
- Files that can't be read

**💡 Suggest fixes**
- Places from photos taken around the same time, or from a Google Timeline export
- Dates from filenames and from other files in the folder
- Strong, fair or weak confidence, always with the reason
- The nearest photos before and after when there is nothing to go on

**🖱️ Look and correct**
- Gallery with large view, metadata and editing
- Map of the whole collection, and Day check against your phone's path
- Right-click or drag to fix, one photo or many at once
- Copy a date or place from another photo, pick a place on the map, or type coordinates
- Ask Google where one picture was taken, only when you press the button

**🛟 Stay safe**
- Every change waits under Planned until you press Apply
- An untouched copy of each changed file is kept, and History can undo the change
- The picture itself is compared after writing, and a file that fails the check is left as it was
- Values you approve are tagged `Inferred/Date` or `Inferred/Place`, so you can tell them from what a camera recorded

## What is supported

### Files

| Type | Finds problems | Writes fixes |
| --- | --- | --- |
| JPEG, HEIC/HEIF, PNG, TIFF, WebP, DNG | Yes | Into the file |
| MP4, MOV, M4V, 3GP | Yes | Into the file, with the time zone |
| AVI, MPG/MPEG, MKV, WMV, BMP | Yes | Into an `.xmp` file beside it, which Immich and digiKam can read |
| GIF | Yes | No |
| Other raw formats (CR2, NEF, ARW…) | No | No |

### Google Timeline exports

| From | File |
| --- | --- |
| Android | `Timeline.json` |
| iPhone | `location-history.json` |
| Older Google Takeout | `Records.json` and the monthly files, up to 1 GB |

### Your computer

| | |
| --- | --- |
| System | Linux. macOS and Windows are untested, and the app menu entry is for Linux only |
| Python | 3.11 or newer, with no packages to install |
| exiftool | 12.78 or newer, required |
| ffmpeg | Optional. Without it there are no video or HEIC previews, and chat copies of a better photo aren't found |
| Browser | Tested in Chromium. Other current browsers should work |

### Not supported yet

- Removing a date or place, or editing titles, descriptions and tags
- Recognizing faces or landmarks. Suggestions use times, places, folders and filenames, not what is in the picture
- Known weak spots: most testing used generated files, HEIC writing needs more real-world use, and the Timeline formats come from public descriptions and may change

## Install

1. Install exiftool, and ffmpeg if you want it:

   ```sh
   sudo dnf install perl-Image-ExifTool                 # Fedora
   sudo apt install libimage-exiftool-perl ffmpeg       # Debian, Ubuntu
   ```

   `exiftool -ver` shows the version you got.

2. Download PhotoTagger and add it to your app menu:

   ```sh
   git clone https://github.com/rnk-io/phototagger.git
   cd phototagger
   ./start.sh install
   ```

3. Open **PhotoTagger** from the menu, choose your photo folder, and let the first scan finish. Scanning only reads.

It opens in your browser, and **Quit** stops it. `./start.sh` starts it from a terminal, and `./start.sh uninstall` removes the menu entry.

## How a fix travels

```mermaid
flowchart LR
    A[Scan<br>reads only] --> B[Problem found]
    B --> C[Suggestion<br>or your own pick]
    C --> D[Planned]
    D -->|you press Apply| E[Written<br>and checked]
    E -->|Undo| D
```

## Run it from a shared folder

The portable version is one folder for 64-bit Linux that holds everything, including Python, exiftool and ffmpeg. Keep it on a NAS or a USB drive, open `PhotoTagger.html` on any laptop and press **Start**. The first time on a laptop, run the command shown on that page once.

It scans only the folder you choose. **Quit** clears the session: scans, planned changes, undo history and Google Timeline. Changes you applied stay in your photos. Build it with:

```sh
python3 portable/build.py PhotoTagger
```

## Privacy

There is no account, and the app collects nothing. Your photos, their metadata and your location history stay on your computer. Two things use the internet:

- **Maps** load from OpenStreetMap, so its servers see which area you look at. You can set another map server.
- **Ask Google…** sends one smaller picture, without its metadata, each time you press it. It uses an address that Google doesn't document, so it may stop working.

## Tests

```sh
python3 -m unittest
```

They use generated pictures, and need exiftool and ffmpeg.

## Support

If PhotoTagger rescued your holiday photos, you can [buy me a coffee on Ko-fi](https://ko-fi.com/rnkio). ☕

## License

[MIT](LICENSE). The included [Leaflet](https://leafletjs.com) 1.9.4 has its own [license](phototagger/static/leaflet/LICENSE).
