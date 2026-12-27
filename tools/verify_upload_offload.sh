#!/bin/bash
# Decisive routing proof for the upload offload: with dr3-upload stopped,
# /rally/upload* must fail (502) while the rest of the site stays 200 —
# i.e. nginx really routes uploads to the isolated pool, not the main one.
echo '=== stop upload pool ==='
systemctl stop dr3-upload.service
sleep 1
curl -sk -o /dev/null -w 'upload page (pool stopped): %{http_code} (502 expected)\n' https://byagersi.com/rally/upload
curl -sk -o /dev/null -w 'rally root   (pool stopped): %{http_code} (200 expected)\n' https://byagersi.com/rally/
curl -sk -o /dev/null -w 'leaderboard  (pool stopped): %{http_code} (200 expected)\n' https://byagersi.com/rally/leaderboard
echo '=== restart upload pool ==='
systemctl start dr3-upload.service
sleep 4
systemctl is-active dr3-upload.service
curl -sk -o /dev/null -w 'upload page (pool back): %{http_code} (302 expected)\n' https://byagersi.com/rally/upload
