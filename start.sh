#!/bin/sh
# Starts PhotoTagger on this computer and opens it in your browser.
cd "$(dirname "$0")" && exec python3 -m phototagger --open "$@"
