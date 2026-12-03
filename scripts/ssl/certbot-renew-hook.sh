#!/bin/sh
# Reload exactly this Compose project's HTTP server after a successful renewal.
set -eu
project=$(docker inspect --format '{{ index .Config.Labels "com.docker.compose.project" }}' "$HOSTNAME")
[ -n "$project" ] && [ "$project" != '<no value>' ] || exit 1
containers=$(docker ps --filter "label=com.docker.compose.project=$project" \
    --filter "label=com.docker.compose.service=nginx" --format '{{.ID}}')
set -- $containers
[ "$#" -eq 1 ] || { echo 'Expected one running project nginx' >&2; exit 1; }
docker exec "$1" nginx -t
docker exec "$1" nginx -s reload
