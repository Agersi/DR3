#!/bin/bash
# Read-only: dump the byagersi.com vhost + any log_format defs. Needs root.
echo "## /etc/nginx/sites-available/byagersi.com ##"
cat -n /etc/nginx/sites-available/byagersi.com
echo
echo "## log_format definitions across nginx config ##"
grep -rnE 'log_format' /etc/nginx/nginx.conf /etc/nginx/conf.d/ /etc/nginx/sites-available/ 2>/dev/null
echo
echo "## is sites-enabled a symlink? ##"
ls -l /etc/nginx/sites-enabled/ 2>/dev/null | grep -i byagersi
