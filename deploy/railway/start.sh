#!/bin/sh
# Railway entrypoint: one image, the ROLE variable picks the service (doc 25 topology on a single host).
#   ROLE=worker    -> migrations, then server role (radar, recorder, chat, scoring, scheduler, publishers) + renderer
#   ROLE=dashboard -> migrations, then the dashboard / policy pages / OAuth callbacks on $PORT
set -e
clip db migrate
case "${ROLE:-worker}" in
  dashboard) exec clip dashboard serve --host 0.0.0.0 --port "${PORT:-8000}" ;;
  worker) exec clip worker all ;;
  *) exec clip worker "$ROLE" ;;
esac
