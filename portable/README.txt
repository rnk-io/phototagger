PhotoTagger, in one folder
==========================

Works on 64-bit Linux laptops. Nothing has to be installed.
Keep this folder anywhere the laptop can reach, such as a NAS, but not inside your photo folder.

START
1. Open PhotoTagger.html and press Start.
2. The first time on a laptop, the button can't work yet. Open a terminal and run the
   command shown on that page once. It ends in: PhotoTagger/start.sh
   This unpacks the tools (about 1 minute) and lets the button work from then on.
3. In the page that opens, choose the folder to scan: one album or everything.
   Only that folder and its subfolders are read. Nothing is scanned until you ask.

QUIT
Closing the browser tab leaves PhotoTagger running. Press Quit in the page to end it.
Quit clears the whole session: scans, planned changes, undo history and Google Timeline.
Changes you applied stay in your photos, but can't be undone after that.
Copies you moved out of your photos are saved in "Set aside", in this folder.
If the laptop crashes or turns off first, the session is still there at the next start.

WHAT IT PUTS ON A LAPTOP
~/.cache/phototagger                 the tools (Python, exiftool, ffmpeg)
~/.local/state/phototagger-session   the session, until you press Quit
A menu entry, "PhotoTagger (shared folder)"
To remove the tools and the entry: sh start.sh remove

GOOD TO KNOW
- An installed PhotoTagger on the same laptop is separate and keeps its own records.
- The first scan of a session counts every photo as Existing. Chat copies that only look
  like another photo are searched for among photos added after that scan.
