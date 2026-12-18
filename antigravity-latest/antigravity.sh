#!/usr/bin/env bash
set -euo pipefail

XDG_CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
FLAGS_FILE="${XDG_CONFIG_HOME}/antigravity-flags.conf"

declare -a USER_FLAGS=()
if [[ -f "${FLAGS_FILE}" ]]; then
  while IFS= read -r line; do
    [[ -z "${line}" || "${line}" =~ ^[[:space:]]*# ]] && continue
    read -ra words <<< "${line}"
    USER_FLAGS+=("${words[@]}")
  done < "${FLAGS_FILE}"
fi

exec /opt/Antigravity/antigravity-app ${USER_FLAGS[@]+"${USER_FLAGS[@]}"} "$@"
