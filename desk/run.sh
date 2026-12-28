#!/usr/bin/env bash
# Start the desktop for the owner: ./run.sh
# The ports listen on this machine only; the outside world comes through the login service.
#
#   DESK_IMAGE    image                       (agent-desktop:dev)
#   DESK_NAME     container name              (agent-desktop)
#   DESK_VOLUME   volume with the home folder (<name>-home)
#   DESK_PORT     http port, https is next    (3200)
#   DESK_ORIGIN   the one page that may open the desktop, scheme://host[:port] without a slash
#                 at the end                  (http://127.0.0.1:<port>)
#   DESK_MEMORY   memory limit                (5g)
#   DESK_TZ       time zone until the owner chooses one (Etc/GMT-3, which is UTC+3)
set -euo pipefail

readonly IMAGE="${DESK_IMAGE:-agent-desktop:dev}"
readonly NAME="${DESK_NAME:-agent-desktop}"
readonly VOLUME="${DESK_VOLUME:-${NAME}-home}"
readonly PORT="${DESK_PORT:-3200}"
readonly ORIGIN="${DESK_ORIGIN:-http://127.0.0.1:${PORT}}"
readonly ZONE="${DESK_TZ:-Etc/GMT-3}"

if [[ ! "${ORIGIN}" =~ ^https?://[A-Za-z0-9.-]+(:[0-9]+)?$ ]]; then
  echo "[run] DESK_ORIGIN must be one address like https://desk.example.com, got «${ORIGIN}»" >&2
  exit 2
fi

if docker container inspect "${NAME}" >/dev/null 2>&1; then
  echo "[run] container ${NAME} already exists. Nothing is changed." >&2
  echo "[run] to replace it: docker stop ${NAME} && docker rm ${NAME}" >&2
  echo "[run] the home folder stays in ${VOLUME}; programs installed with apt and changes in /etc are lost" >&2
  exit 1
fi

docker volume create --label project=agent-desktop "${VOLUME}" >/dev/null
cores=$(nproc)
args=(
  --cap-drop NET_RAW --cap-drop MKNOD
  --cpus "$((cores > 1 ? cores - 1 : 1))"
  --detach
  --name "${NAME}"
  --restart unless-stopped
  # Chrome keeps pages in shared memory; Docker gives only 64 MB by default.
  --pids-limit 1024
  --memory "${DESK_MEMORY:-5g}"
  --shm-size 1g
  --volume "${VOLUME}:/config"
  --publish "127.0.0.1:${PORT}:3000"
  --publish "127.0.0.1:$((PORT + 1)):3001"
  --env PUID=1000 --env PGID=1000 --env "TZ=${ZONE}"
  --env "SELKIES_ALLOWED_ORIGINS=${ORIGIN}"
  # Logs must not eat the disk of a small machine.
  --log-opt max-size=10m --log-opt max-file=2
)

docker run "${args[@]}" "${IMAGE}" >/dev/null
echo "[run] ${NAME} started: http://127.0.0.1:${PORT}, https://127.0.0.1:$((PORT + 1))"
echo "[run] pages allowed to open it: ${ORIGIN}"
