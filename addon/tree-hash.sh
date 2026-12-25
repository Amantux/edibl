#!/bin/sh
# Print one sha256 fingerprint of the given files/directories' CONTENT.
#
#   tree-hash.sh backend docker-entrypoint.sh addon/run.sh      (in a checkout)
#   tree-hash.sh /app/backend /app/docker-entrypoint.sh /run.sh (in the image)
#
# Both calls print the same value exactly when the image holds the same bytes as
# the checkout. The release workflow computes it from the commit it is releasing
# and passes it in as a build-arg; addon/Dockerfile recomputes it from what it
# actually copied and fails the build on a mismatch. That turns "the published
# image contains some other commit's backend" (which shipped for months while the
# backend was a cached `git clone master` layer) into a red build, not a release.
#
# Paths inside a directory are hashed relative to that directory, a lone file by
# its basename, so the same tree hashes identically wherever it is mounted.
# __pycache__ is skipped: it is generated, never part of the commit.
set -eu
for p in "$@"; do
  if [ -d "$p" ]; then
    (cd "$p" && find . -type f ! -path '*/__pycache__/*' | LC_ALL=C sort \
      | while IFS= read -r f; do sha256sum "$f"; done)
  else
    printf '%s  ./%s\n' "$(sha256sum < "$p" | cut -d' ' -f1)" "$(basename "$p")"
  fi
done | sha256sum | cut -d' ' -f1
