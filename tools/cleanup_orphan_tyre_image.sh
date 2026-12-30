#!/bin/bash
# Remove the orphaned compound-12 fallback image from a previous deploy:
# redeploy.sh extracts over the existing tree, so a file deleted from the
# tarball survives until explicitly removed.
rm -f /opt/dr3/web/static/dr2/tyres/unknown.png
ls /opt/dr3/web/static/dr2/tyres/ | sort -V
