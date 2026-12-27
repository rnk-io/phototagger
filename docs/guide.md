# PhotoTagger guide

Finds photos and videos with missing or doubtful dates and places, and helps you fix them. It runs on your own computer and opens in your browser.

**It asks before it writes.** Scanning only reads. Your photos change only when you press **Apply** and confirm, and **History** can undo it.

## Start it

You need Python 3.11 or newer and exiftool. ffmpeg is optional and gives faster previews, plus previews for videos.

```sh
sudo dnf install perl-Image-ExifTool   # Fedora
sudo apt install libimage-exiftool-perl   # Debian, Ubuntu
./start.sh
```

It opens http://127.0.0.1:8420. Choose your photo folder there, and the first scan starts. Only that folder and its subfolders are scanned, and its full path is always at the top of the page. The app remembers the folder. If its first scan never finished, the app shows the path and waits for your OK when you start it again. Press **Quit** to stop it. Closing the browser tab leaves it running.

Each photo folder gets its own database, so switching folders keeps your earlier work. `./start.sh --help` lists the options.

## How it works

1. The first scan records every file already there as **Existing**.
2. Files you add later are **New**. They appear in the review list if something is missing or doubtful.
3. It scans again every hour while running, or when you press **Scan now**. A file that changed in the last minute waits for the next scan, in case it is still copying.

The top of the page shows what the scan is doing, how far it is and roughly how long is left.

**Videos only** hides photos under New and Existing. Turn it on and press **No place** or **No date** to find the videos that need one. The gallery and suggestions still use your photos.

Rest the pointer on any button, or reach it with the Tab key, to read what it does.

| Button | Does |
| --- | --- |
| **Scan now** | Reads only new and changed files |
| **Rescan everything** | Reads every file again. Planned changes are kept |
| **Stop scan** | Stops after the files being read, up to 200, and keeps what it has read. Hourly scans pause until you scan again or restart the app |

If you stop the first scan, press **Continue first scan** before you add new photos. Until it finishes, everything it finds counts as Existing.

Moving, renaming or editing an old photo doesn't make it new. If you move a photo and change it between two scans, it does.

| Problem | Meaning |
| --- | --- |
| No date, No place | Nothing is stored in the file |
| Unusual date format | There is a date, but other apps may not read it |
| Dated after it was sent | The date is more than a day after the one in a WhatsApp, Signal or Telegram filename |
| Differs from filename | The date is more than a day from the one in the filename, or the time is exactly noon or midnight and the filename has another |
| Far from your phone | The place was set by hand and is more than 50 km from your phone at that time, by your Google Timeline |
| Year differs from folder | The folder name has a year and the photo has another |
| Date in the future | More than a day ahead |
| Exact copy | Same size, start and end as another file |
| Copy of a better photo | A new WhatsApp, Signal or Telegram photo that looks the same as a larger one you have |
| Can't be read | exiftool reported an error |

A place marked "may be set by hand" has no GPS time or altitude, which phones usually record. This is a guess.

Video dates are often stored in UTC, so a video taken late in the evening can show the next day.

## Suggestions

![New photos with suggested places and the reason for each](images/suggestions.jpg)

After each scan, the app suggests missing dates and places and shows the reason on each photo. It uses only times, places, folders and filenames on your computer.

- **Places** come from photos taken around the same time, then from the rest of the folder. A place the phone recorded wins over one that may be set by hand.
- **Dates** come from the filename, with its time if it has one, then from other files in the folder. A WhatsApp, Signal or Telegram filename gives the day it was sent or saved, so the photo could be older. A doubtful date gets a suggested correction too, and nothing changes unless you accept it. If only the day is known, the time is set to 12:00.
- **Strong, fair, weak** say how much supports the guess. One or two nearby photos count for less, and the reason says so. With nothing to go on, there is no suggestion.
- A time shared by 100 or more files is treated as a placeholder, not as evidence.

Press **Use suggestion** on one photo, or select several and press **Use suggestions**. They move to **Planned** and wait for you to apply them. Values you planned yourself are kept.

To measure how often places are right in your own library, run `python3 -m tests.evaluate_suggestions ~/.local/share/phototagger/phototagger.db`. It only reads.

Small pictures under a suggestion or a planned change show the photos it comes from. Click one to see it large. A date taken from the filename has no photo to show.

## Gallery: look through your photos and edit one

![A photo in large view with its date, place and phone location beside it](images/viewer.jpg)

**Gallery** shows every photo and video, with or without problems, newest first or by folder. The search box and **Videos only** work there too. Click a photo to see it large with its metadata beside it. **View and edit** on any other list opens the same view.

- Step through the list with **Previous**, **Next**, the arrow keys or the small pictures.
- Change the date and time, type coordinates, or click the small map. **Bigger map…** also shows your closest matching photos.
- **Save to plan** adds the change to Planned. As everywhere, nothing is written until you press Apply there.
- Date and place can be changed. The rest of the metadata is only shown.

## Map: see where your photos were taken

![The collection map with a group of photos open](images/map.jpg)

**Map** shows the whole collection on one map. Each circle says how many photos were taken there. Click one to zoom in and see its photos, and click a photo to open it. Type a folder name in the search box to see one trip. Planned places appear after you apply them.

## Copy a place or date from another photo

1. Click the photos you want to fix. Shift-click selects a range.
2. Press **Copy from another photo…**. For a single photo, press **Copy from…** on it.
3. The gallery shows photos taken closest in time first. **Same folder first** and the search box help you find others.
4. Click one to see it larger, with its date and its place on a map.
5. Tick **Place**, **Date and time** or both, then press **Plan this…**.

You can also go the other way: press **Copy to others** on a photo that is right, select the photos that should get its values, and press **Paste**. Photos with problems don't have this button.

**Pick on map** opens at the place of the photos closest in time, or in the same folder, with the pin already there. Those photos are shown above the map. Click one to use its place, click a dot or anywhere else on the map, or type coordinates.

| Key | Does |
| --- | --- |
| Ctrl+A | Selects every photo on the page |
| Ctrl+C | Copies from the one selected photo |
| Ctrl+V | Pastes to the selected photos |
| Esc | Clears the selection and what you copied |

Pasted values wait under **Planned**. Nothing is in your photos yet.

## Apply and undo

![Planned changes waiting for Apply](images/planned.jpg)

Open **Planned** and press **Apply**. For each file, the app:

1. checks that the file is unchanged since the last scan,
2. keeps an untouched copy in its data folder,
3. edits a separate copy and checks that the values are right and the picture itself is identical,
4. swaps the checked copy into place in one step.

If a check fails, that file is left as it was and the reason is shown.

Some editors leave a pointer to an embedded preview that no longer exists, and exiftool then refuses to write to the photo. For such JPEGs the app removes only the pointer, and checks that every other value stays the same. Undo brings back the exact original.

This works the same for new and existing photos. The confirmation says how many of them were there before the first scan.

**History** lists every change. **Undo** puts the untouched copies back and returns the values to Planned. A file that changed again after it was written is left alone.

- Written values get a tag in the file, `Inferred/Place` or `Inferred/Date`, so you can tell them from what a camera recorded.
- A new place replaces all old GPS details, including altitude and GPS time.
- The modified time updates, so backup and sync tools notice the change. If your folder syncs, the changes sync too.
- It writes to JPEG, HEIC, PNG, TIFF, WebP, DNG, MP4, MOV, M4V and 3GP. AVI, MPG, MKV, WMV and BMP files can't be edited. For those, the app saves the values in a small file beside the original, such as `clip.avi.xmp`, and never touches the original. Immich and digiKam use the same name. **Undo** removes the small file, or puts back the one that was there.
- Untouched copies stay in `originals` in the data folder until you undo or delete them. Deleting them removes the undo.

## Videos and time zones

Videos store dates in UTC, so a planned video date also needs a time zone. The app takes it from the video's place, using the town list in exiftool 12.78 or newer. Without a place, it uses your computer's time zone. The card shows which one, and **Change time zone…** lets you pick another. The local time with its offset and the UTC fields are both written, because apps differ in which they read.

## Copies

New photos from WhatsApp, Signal and Telegram are compared with your photos from the month before they were sent. This needs ffmpeg, and works for photos only. New exact copies of any file are found too.

A copy shows the other photo beside it. **Move this copy out** plans it, and it happens when you apply. The file moves to `originals` in the data folder, so **Undo** can put it back. Nothing moves unless the other photo is still there and unchanged. If two photos only look alike, press **Not a copy**.

If your folder syncs, the moved file disappears from the other devices too.

## Google Timeline

Your phone's location history can suggest places. Export it on the phone, copy the file to this computer (not into the photo folder, which may be synced), and add it with **Google Timeline…**:

- **Android:** Settings > Location > Location services > Timeline > Export Timeline data (`Timeline.json`).
- **iPhone:** Google Maps > your profile picture > Your Timeline > three dots > Location and privacy settings > Export Timeline data (`location-history.json`).

Older Google Takeout files (`Records.json` and the monthly files) work too, up to 1 GB.

| Suggestion | When |
| --- | --- |
| Strong | The phone was at a visited place then, or gave its location within 30 minutes |
| Fair | The fixes before and after are from one area, or only the day is known and the phone stayed in one area |
| Weak | The phone was in several areas that day, or your other photos point somewhere else |

Your phone wasn't always where a family member took a photo, so check those. The app works out the time zone from the place, which needs exiftool 12.78 or newer.

The history is kept in `timeline.db` in the data folder, readable only by you, and is never sent anywhere. The app doesn't keep the exported file. **Remove timeline** deletes the history.

### Beside a photo

When you open a photo large, **Your phone around then** says how far your phone was from the photo's place, and the small map shows its path in blue. Click a blue dot to use that spot, or press **Use phone's place**. **Check this day** opens the whole day.

### Day check

![Day check with a mismatch and the right-click menu](images/day-check.jpg)

**Day check** shows one day's photos on a map beside your phone's path. A photo more than 50 km from your phone gets a red border and a dashed line to where your phone was. **Later mismatch** and **Earlier mismatch** jump between days with such photos. They are also listed under **Far from your phone** in New and Existing.

Only places set by hand are listed as mismatches. A place recorded by the camera is taken as right, because someone else may have taken the photo.

## Fix by pointing

- Right-click any photo to use a suggestion, your phone's place, a place from the map or another photo's values. Right-click one of several selected photos to fix them all.
- In **Day check**, drag a photo to where it belongs, or right-click the map to put the selected photos there.

All of these go to Planned. Nothing is written until you press Apply.

## When there is no suggestion

The card then shows the last photo with a place before this one, and the first one after it, from your whole library. Press **Use this place** on the one that fits.

**Ask Google…** searches the web with the picture. It sends a smaller copy to Google, without its name, date or place, and only when you press the button. The question "Where was this picture taken?" is copied, so you can paste it into Google's search box. This uses a Google address that isn't an official interface, so it may stop working.

## Remove a folder's records

**Change folder** lists the folders you scanned before. **Remove records…** deletes what the app remembers about one of them: its scan, previews, plans and undo. It never touches your photos, and the untouched copies stay in the data folder. If you scan that folder again, every photo in it counts as Existing.

Scan your whole photo folder first. If you then open a folder inside it, you see only that folder, but suggestions use the whole library.

## Your data

The database and previews are in `~/.local/share/phototagger`. Your photos and their metadata stay on your computer, except the picture you send yourself with **Ask Google…**.

The map background comes from OpenStreetMap, so its servers see which area you look at while a map is open, including the small one in the gallery. Set `PHOTOTAGGER_TILES` to use another map server.

The page answers only to your own computer, unless you set `PHOTOTAGGER_PASSWORD` and use `--host`. That connection is not encrypted, so use it only on a network you trust.

Deleting the data folder resets everything, including the untouched copies needed for undo. The next scan then counts all photos as Existing.

## Tests

```sh
python3 -m unittest
```

They use generated pictures, and need exiftool and ffmpeg.

## Included software

[Leaflet](https://leafletjs.com) 1.9.4 draws the map. Its license is in `phototagger/static/leaflet/LICENSE`.
