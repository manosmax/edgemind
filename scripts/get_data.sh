#!/bin/sh
# Download the Intel Berkeley Research Lab sensor dataset (Bodik et al., 2004)
# into data/ (git-ignored). Source page: https://db.csail.mit.edu/labdata/labdata.html
#
#   data/data.txt.gz    ~34 MB, 2.3 million readings from 54 motes
#   data/mote_locs.txt  x/y position of each mote in the lab (metres)
set -eu

BASE_URL="https://db.csail.mit.edu/labdata"
DIR="$(cd "$(dirname "$0")/.." && pwd)/data"
mkdir -p "$DIR"

for f in data.txt.gz mote_locs.txt; do
    if [ -s "$DIR/$f" ]; then
        echo "already present: data/$f"
    else
        echo "downloading $BASE_URL/$f"
        curl -fsSL --retry 3 -o "$DIR/$f.part" "$BASE_URL/$f"
        mv "$DIR/$f.part" "$DIR/$f"
    fi
done

# Sanity check: the archive must be a valid gzip file.
gzip -t "$DIR/data.txt.gz"
echo "ok: $(du -h "$DIR/data.txt.gz" | cut -f1) in data/"
