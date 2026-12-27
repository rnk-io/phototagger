"""Measure how often place suggestions are right, using photos whose place came from the phone.

Each place is hidden and guessed from photos by other cameras. Reads the app's database only:
    python3 -m tests.evaluate_suggestions ~/.local/share/phototagger/phototagger.db
"""

import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime

from phototagger import suggest


def main(path: str) -> None:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    cameras, records = {}, []
    for row in con.execute("SELECT * FROM files WHERE gone = 0"):
        taken = datetime.fromisoformat(row["taken"]) if row["taken"] else None
        records.append(suggest.Record(row["id"], row["path"], row["kind"], taken, row["lat"], row["lon"], row["place_trust"] == "recorded"))
        cameras[row["id"]] = row["camera"]
    library = suggest.Library(records)

    results: dict[str, Counter] = defaultdict(Counter)
    for r in library.placed:
        if not r.recorded:
            continue
        when = suggest.DateGuess(r.taken, suggest.STRONG, "", day_only=False)
        guess = suggest.guess_place(library, r, when, skip=lambda other: cameras[other.id] == cameras[r.id])
        level = guess.level if guess else "no suggestion"
        results[level]["photos"] += 1
        if guess:
            away = suggest.distance_km(r, suggest.Record(0, "", lat=guess.lat, lon=guess.lon))
            results[level]["within 50 km"] += away <= suggest.SAME_AREA_KM
    for level, counts in results.items():
        print(level, dict(counts))


if __name__ == "__main__":
    main(sys.argv[1])
