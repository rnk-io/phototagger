#!/bin/sh
# Starts PhotoTagger from this folder. The first start on a computer unpacks its tools into ~/.cache/phototagger.
#   sh start.sh          start it and open the browser
#   sh start.sh remove   take those tools and the menu entry off this computer
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P) || exit 1

say() {
  echo "PhotoTagger: $1" >&2
  if [ ! -t 2 ] && command -v notify-send >/dev/null; then notify-send PhotoTagger "$1"; fi
}

[ "$(uname -s)-$(uname -m)" = Linux-x86_64 ] || { say "This folder works on 64-bit Intel and AMD computers with Linux only."; exit 1; }
cache=${XDG_CACHE_HOME:-$HOME/.cache}/phototagger
tools=$cache/tools-$(cat "$here/app/tools.id") || exit 1

if [ ! -f "$tools/ready" ]; then
  say "Setting up on this computer. This happens once and takes a minute."
  new=$tools.$$
  trap 'rm -rf "$new"' EXIT INT TERM
  rm -rf "$cache"/tools-*
  mkdir -p "$new" && tar -xzf "$here/app/tools.tar.gz" -C "$new" && touch "$new/ready" && mv "$new" "$tools" \
    || { say "Could not unpack the tools into $cache. Is the disk full?"; exit 1; }
  trap - EXIT INT TERM
fi

export PATH="$tools/bin:$PATH" PYTHONPATH="$here/app" PYTHONDONTWRITEBYTECODE=1
unset PYTHONHOME PERL5LIB PERL5OPT
if [ "$1" = remove ]; then
  "$tools/python/bin/python3" -P -m phototagger uninstall --portable "$here"
  rm -rf "$cache"
  exit
fi
cd / && exec "$tools/python/bin/python3" -P -m phototagger --portable "$here" --open "$@"
