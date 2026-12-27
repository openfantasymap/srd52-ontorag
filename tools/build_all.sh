#!/bin/sh
# Rebuild the whole dataset from the SRD markdown, deterministically.
#   tools/build_all.sh [corpus-dir] [pdf]      (defaults: ../dndsrd5.2_markdown, no PDF)
# With a PDF path, the page map is recomputed first; otherwise the committed
# ontology/_extract/pages.json is used.
set -e
cd "$(dirname "$0")/.."
CORPUS=${1:-../dndsrd5.2_markdown}
PDF=${2:-}
PROVIDER=${PROVIDER:-hashed}
if [ -n "$PDF" ]; then python3 tools/page_map.py --pdf "$PDF" --corpus "$CORPUS"; fi
python3 tools/extract_srd.py --corpus "$CORPUS"
if [ -n "$PDF" ]; then
  python3 tools/verify_pdf.py --pdf "$PDF" --corpus "$CORPUS"
  python3 tools/extract_srd.py --corpus "$CORPUS"     # again, to flag the differences
fi
python3 tools/ttl_from_srd.py
python3 tools/build.py --corpus "$CORPUS" --provider "$PROVIDER" ${VERSION:+--version "$VERSION"}
python3 tools/provenance.py
python3 tools/compose.py --validate
