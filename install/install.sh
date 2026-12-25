#!/usr/bin/env bash
# O.D.I.N. Installer — curl -sfL https://raw.githubusercontent.com/HughKantsime/runsodin/master/install/install.sh | bash
set -euo pipefail
# An exported CDPATH makes `cd` print the resolved directory, which corrupts the
# $(cd ... && pwd -P) path resolution below.
unset CDPATH

# Windows detection: if running under Cygwin, MSYS2, or Git Bash, redirect to PowerShell installer
case "$(uname -s 2>/dev/null)" in
    CYGWIN*|MINGW*|MSYS*)
        echo ""
        echo "  This script is for Linux and macOS."
        echo "  On Windows, use the PowerShell installer instead:"
        echo ""
        echo "    irm https://raw.githubusercontent.com/HughKantsime/runsodin/master/install/install.ps1 | iex"
        echo ""
        echo "  See: install/WINDOWS_INSTALL.md for full instructions."
        echo ""
        exit 1
        ;;
esac

ODIN_VERSION="2.13.1"
ODIN_IMAGE="${ODIN_IMAGE:-ghcr.io/hughkantsime/odin:latest}"
ODIN_REPO="${ODIN_REPO:-https://raw.githubusercontent.com/HughKantsime/runsodin/master}"
ODIN_COMPOSE_SOURCE="${ODIN_COMPOSE_SOURCE:-${ODIN_REPO}/install/docker-compose.yml}"
ODIN_UPDATE_SOURCE="${ODIN_UPDATE_SOURCE:-${ODIN_REPO}/install/update.sh}"
ODIN_SKIP_IMAGE_PULL="${ODIN_SKIP_IMAGE_PULL:-0}"
ODIN_INSTALL_TEST_MODE="${ODIN_INSTALL_TEST_MODE:-0}"
ODIN_COMPOSE_PROJECT="${ODIN_COMPOSE_PROJECT:-odin}"
ODIN_CONTAINER_NAME="${ODIN_CONTAINER_NAME:-odin}"
ODIN_HTTP_PORT="${ODIN_HTTP_PORT:-8000}"
ODIN_GO2RTC_PORT="${ODIN_GO2RTC_PORT:-1984}"
ODIN_WEBRTC_PORT="${ODIN_WEBRTC_PORT:-8555}"
ODIN_READINESS_URL="${ODIN_READINESS_URL:-http://localhost:${ODIN_HTTP_PORT}/health/ready}"
INSTALL_DIR="${ODIN_INSTALL_DIR:-./odin}"

if [ "$ODIN_INSTALL_TEST_MODE" = "1" ]; then
    : "${ODIN_TEST_ROOT:?ODIN_TEST_ROOT is required in test mode}"
    : "${ODIN_TEST_RUN_ID:?ODIN_TEST_RUN_ID is required in test mode}"
    : "${ODIN_TEST_CONTAINER_NAME:?ODIN_TEST_CONTAINER_NAME is required in test mode}"
    : "${ODIN_TEST_NETWORK_NAME:?ODIN_TEST_NETWORK_NAME is required in test mode}"
    : "${ODIN_TEST_VOLUME_NAME:?ODIN_TEST_VOLUME_NAME is required in test mode}"
    : "${ODIN_TEST_DATA_PATH:?ODIN_TEST_DATA_PATH is required in test mode}"
    : "${ODIN_TEST_HTTP_PORT:?ODIN_TEST_HTTP_PORT is required in test mode}"
    : "${ODIN_TEST_GO2RTC_PORT:?ODIN_TEST_GO2RTC_PORT is required in test mode}"
    : "${ODIN_TEST_WEBRTC_PORT:?ODIN_TEST_WEBRTC_PORT is required in test mode}"
    : "${ODIN_TEST_COMPOSE_SOURCE:?ODIN_TEST_COMPOSE_SOURCE is required in test mode}"
    for test_name in "$ODIN_TEST_RUN_ID" "$ODIN_COMPOSE_PROJECT" "$ODIN_TEST_CONTAINER_NAME" "$ODIN_TEST_NETWORK_NAME" "$ODIN_TEST_VOLUME_NAME"; do
        case "$test_name" in ''|*[!a-z0-9_.-]*) echo "Invalid test resource name" >&2; exit 2 ;; esac
    done
    case "$ODIN_TEST_ROOT:$INSTALL_DIR:$ODIN_TEST_DATA_PATH" in
        *$'\n'*|*$'\r'*) echo "Invalid test path" >&2; exit 2 ;;
    esac
    case "$ODIN_TEST_ROOT" in /*) ;; *) echo "ODIN_TEST_ROOT must be absolute" >&2; exit 2 ;; esac
    case "$INSTALL_DIR" in "$ODIN_TEST_ROOT"/*) ;; *) echo "ODIN_INSTALL_DIR must be below ODIN_TEST_ROOT" >&2; exit 2 ;; esac
    case "$ODIN_TEST_DATA_PATH" in "$ODIN_TEST_ROOT"/*) ;; *) echo "ODIN_TEST_DATA_PATH must be below ODIN_TEST_ROOT" >&2; exit 2 ;; esac
    for test_port in "$ODIN_TEST_HTTP_PORT" "$ODIN_TEST_GO2RTC_PORT" "$ODIN_TEST_WEBRTC_PORT"; do
        case "$test_port" in ''|*[!0-9]*) echo "Invalid test port" >&2; exit 2 ;; esac
        [ "$test_port" -ge 1024 ] && [ "$test_port" -le 65535 ] || { echo "Test port out of range" >&2; exit 2; }
    done
    [ "$ODIN_TEST_HTTP_PORT" != "$ODIN_TEST_GO2RTC_PORT" ] && \
        [ "$ODIN_TEST_HTTP_PORT" != "$ODIN_TEST_WEBRTC_PORT" ] && \
        [ "$ODIN_TEST_GO2RTC_PORT" != "$ODIN_TEST_WEBRTC_PORT" ] || { echo "Test ports must be unique" >&2; exit 2; }
    ODIN_CONTAINER_NAME="$ODIN_TEST_CONTAINER_NAME"
    ODIN_HTTP_PORT="$ODIN_TEST_HTTP_PORT"
    ODIN_GO2RTC_PORT="$ODIN_TEST_GO2RTC_PORT"
    ODIN_WEBRTC_PORT="$ODIN_TEST_WEBRTC_PORT"
    ODIN_READINESS_URL="http://127.0.0.1:${ODIN_HTTP_PORT}/health/ready"
fi

# ─── Display Library ───────────────────────────────────────────────────────────

SPINNER_PID=""

if [ -t 1 ] && [ -t 2 ]; then
    IS_TTY=true
    CYAN=$'\033[36m'   BOLD=$'\033[1m'    GREEN=$'\033[32m'
    RED=$'\033[31m'    YELLOW=$'\033[33m'  DIM=$'\033[2m'
    RESET=$'\033[0m'
else
    IS_TTY=false
    CYAN="" BOLD="" GREEN="" RED="" YELLOW="" DIM="" RESET=""
fi

ok()   { printf "  ${GREEN}✓${RESET} %s\n" "$*"; }
err()  { printf "  ${RED}✗${RESET} %s\n" "$*" >&2; }
warn() { printf "  ${YELLOW}!${RESET} %s\n" "$*"; }
dim()  { printf "    ${DIM}%s${RESET}\n" "$*"; }
info() { printf "  ${CYAN}▸${RESET} %s" "$*"; }

spin_start() {
    if [ "$IS_TTY" = true ]; then
        local msg="$1"
        (
            local frames=('⠋' '⠙' '⠹' '⠸' '⠼' '⠴' '⠦' '⠧' '⠇' '⠏')
            local i=0
            while true; do
                printf "\r  ${CYAN}%s${RESET} %s" "${frames[$i]}" "$msg"
                i=$(( (i + 1) % ${#frames[@]} ))
                sleep 0.08
            done
        ) &
        SPINNER_PID=$!
        disown "$SPINNER_PID" 2>/dev/null
    fi
}

spin_stop() {
    if [ -n "$SPINNER_PID" ]; then
        kill "$SPINNER_PID" 2>/dev/null || true
        wait "$SPINNER_PID" 2>/dev/null || true
        SPINNER_PID=""
        printf "\r\033[K"
    fi
}

phase() {
    local num="$1" total="$2" name="$3"
    printf "\n${BOLD}[%s/%s] %s${RESET}\n" "$num" "$total" "$name"
}

draw_box() {
    # Usage: draw_box "Title" "key1|value1" "key2|value2" ...
    local title="$1"; shift
    local lines=("$@")
    local max_len=${#title}

    for line in "${lines[@]}"; do
        local key="${line%%|*}"
        local val="${line#*|}"
        local len=$(( ${#key} + ${#val} + 6 ))
        (( len > max_len )) && max_len=$len
    done

    local width=$(( max_len + 4 ))
    local bar=""
    for (( i = 0; i < width; i++ )); do bar+="═"; done

    printf "\n${CYAN}╔%s╗${RESET}\n" "$bar"
    local pad=$(( width - ${#title} ))
    printf "${CYAN}║${RESET}  ${BOLD}%s${RESET}%*s${CYAN}║${RESET}\n" "$title" "$pad" ""
    printf "${CYAN}╠%s╣${RESET}\n" "$bar"
    printf "${CYAN}║${RESET}%*s${CYAN}║${RESET}\n" "$(( width + 2 ))" ""

    for line in "${lines[@]}"; do
        local key="${line%%|*}"
        local val="${line#*|}"
        local content="  ${key}  ${val}"
        local pad=$(( width - ${#content} ))
        printf "${CYAN}║${RESET}  ${DIM}%-10s${RESET} %s%*s${CYAN}║${RESET}\n" "$key" "$val" "$(( pad + 2 ))" ""
    done

    printf "${CYAN}║${RESET}%*s${CYAN}║${RESET}\n" "$(( width + 2 ))" ""
    printf "${CYAN}╚%s╝${RESET}\n" "$bar"
}

cleanup() {
    local exit_code=$?
    spin_stop
    if [ "${INSTALL_FAILED:-}" = "1" ]; then
        printf "\n${RED}Installation failed.${RESET}\n"
        dim "If the problem persists, open an issue at:"
        dim "https://github.com/HughKantsime/runsodin/issues"
    elif [ $exit_code -ne 0 ] && [ "${INSTALL_FAILED:-}" != "1" ]; then
        printf "\n${YELLOW}Interrupted.${RESET}\n"
    fi
}

trap cleanup EXIT
trap 'INSTALL_FAILED=0; exit 130' INT

die() {
    spin_stop
    err "$1"
    [ -n "${2:-}" ] && dim "$2"
    [ -n "${3:-}" ] && dim "$3"
    INSTALL_FAILED=1
    exit 1
}

prompt() {
    local msg="$1" default="$2" var="$3"
    local answer=""
    if [ "$IS_TTY" = true ]; then
        printf "  ${CYAN}▸${RESET} %s ${DIM}[%s]${RESET}: " "$msg" "$default"
        read -r answer </dev/tty || answer=""
        answer="${answer:-$default}"
    else
        answer="$default"
    fi
    printf -v "$var" '%s' "$answer"
}

# ─── Banner ────────────────────────────────────────────────────────────────────

banner() {
    printf "${CYAN}${BOLD}"
    cat << 'ART'

     ██████╗ ██████╗ ██╗███╗   ██╗
    ██╔═══██╗██╔══██╗██║████╗  ██║
    ██║   ██║██║  ██║██║██╔██╗ ██║
    ██║   ██║██║  ██║██║██║╚██╗██║
    ╚██████╔╝██████╔╝██║██║ ╚████║
     ╚═════╝ ╚═════╝ ╚═╝╚═╝  ╚═══╝

ART
    printf "${RESET}"
    printf "    ${DIM}v%s — Orchestrated Dispatch & Inventory Network${RESET}\n" "$ODIN_VERSION"
    printf "    ${DIM}3D Print Farm Management${RESET}\n"
}

# ─── Utilities ─────────────────────────────────────────────────────────────────

detect_ip() {
    local ip=""
    # Try hostname -I first (Linux)
    if command -v hostname &>/dev/null; then
        ip=$(hostname -I 2>/dev/null | awk '{print $1}')
    fi
    # Fallback: ip route
    if [ -z "$ip" ] && command -v ip &>/dev/null; then
        ip=$(ip route get 1.1.1.1 2>/dev/null | awk '/src/ {for(i=1;i<=NF;i++) if($i=="src") print $(i+1)}')
    fi
    # Fallback: ifconfig
    if [ -z "$ip" ] && command -v ifconfig &>/dev/null; then
        ip=$(ifconfig 2>/dev/null | awk '/inet / && !/127.0.0.1/ {print $2; exit}')
    fi
    echo "${ip:-localhost}"
}

detect_timezone() {
    local tz=""
    # timedatectl
    if command -v timedatectl &>/dev/null; then
        tz=$(timedatectl show --property=Timezone --value 2>/dev/null || true)
    fi
    # /etc/timezone
    if [ -z "$tz" ] && [ -f /etc/timezone ]; then
        tz=$(cat /etc/timezone 2>/dev/null)
    fi
    # readlink /etc/localtime
    if [ -z "$tz" ]; then
        tz=$(readlink /etc/localtime 2>/dev/null | sed 's|.*/zoneinfo/||' || true)
    fi
    # TZ env var
    if [ -z "$tz" ]; then
        tz="${TZ:-}"
    fi
    echo "${tz:-America/New_York}"
}

check_port() {
    local port="$1"
    if command -v ss &>/dev/null; then
        ss -tlnp 2>/dev/null | grep -E ":${port}\b" >/dev/null && return 1
    elif command -v lsof &>/dev/null; then
        lsof -iTCP:"$port" -sTCP:LISTEN &>/dev/null && return 1
    elif command -v netstat &>/dev/null; then
        netstat -tlnp 2>/dev/null | grep -E ":${port}\b" >/dev/null && return 1
    else
        warn "Cannot check port ${port} — no ss, lsof, or netstat found"
        return 0
    fi
    return 0
}

port_user() {
    local port="$1"
    if command -v ss &>/dev/null; then
        ss -tlnp 2>/dev/null | grep ":${port} " | head -1
    elif command -v lsof &>/dev/null; then
        lsof -iTCP:"$port" -sTCP:LISTEN 2>/dev/null | tail -1
    fi
}

# ─── Main ──────────────────────────────────────────────────────────────────────

START_TIME=$(date +%s)

banner

TOTAL=9

# ── Phase 1: Preflight ────────────────────────────────────────────────────────

phase 1 $TOTAL "Preflight checks"

# Docker
if ! command -v docker &>/dev/null; then
    err "Docker not found"
    if [ -f /etc/os-release ]; then
        . /etc/os-release
        case "${ID:-}" in
            ubuntu|debian) dim "Install: curl -fsSL https://get.docker.com | sh" ;;
            fedora|centos|rhel) dim "Install: sudo dnf install docker-ce" ;;
            arch) dim "Install: sudo pacman -S docker" ;;
            *) dim "Install: https://docs.docker.com/engine/install/" ;;
        esac
    else
        dim "Install: https://docs.docker.com/engine/install/"
    fi
    INSTALL_FAILED=1; exit 1
fi

docker_version=$(docker version --format '{{.Server.Version}}' 2>/dev/null || echo "")
if [ -z "$docker_version" ]; then
    err "Docker daemon not running"
    dim "Start it: sudo systemctl start docker"
    dim "Then re-run this installer."
    INSTALL_FAILED=1; exit 1
fi
ok "Docker $docker_version"

# Docker Compose
if docker compose version &>/dev/null; then
    COMPOSE_CMD=(docker compose)
    compose_version=$(docker compose version --short 2>/dev/null)
    ok "Docker Compose $compose_version"
elif command -v docker-compose &>/dev/null; then
    COMPOSE_CMD=(docker-compose)
    compose_version=$(docker-compose version --short 2>/dev/null)
    ok "Docker Compose $compose_version (standalone)"
else
    die "Docker Compose not found" \
        "Install: https://docs.docker.com/compose/install/"
fi

# curl
if ! command -v curl &>/dev/null; then
    die "curl not found" \
        "Install: sudo apt install curl (Debian/Ubuntu)" \
        "         sudo dnf install curl (Fedora/RHEL)"
fi
ok "curl available"

# Ports
# Ports published by this install's own running container (same compose project, started
# from this install directory) are not a conflict: a reinstall recreates that container
# on the same ports. Anything else holding a port still refuses the install.
own_ports=" "
if [ -f "${INSTALL_DIR}/docker-compose.yml" ]; then
    own_labels=$(docker inspect -f '{{.State.Running}}|{{index .Config.Labels "com.docker.compose.project"}}|{{index .Config.Labels "com.docker.compose.project.working_dir"}}' "$ODIN_CONTAINER_NAME" 2>/dev/null || true)
    own_running=${own_labels%%|*}
    own_rest=${own_labels#*|}
    own_project=${own_rest%%|*}
    own_dir=${own_rest#*|}
    install_dir_abs=$(cd "$INSTALL_DIR" 2>/dev/null && pwd -P || true)
    own_dir_abs=$(cd "$own_dir" 2>/dev/null && pwd -P || true)
    if [ "$own_running" = "true" ] && [ "$own_project" = "$ODIN_COMPOSE_PROJECT" ] \
        && [ -n "$install_dir_abs" ] && [ "$own_dir_abs" = "$install_dir_abs" ]; then
        own_ports=" $(docker port "$ODIN_CONTAINER_NAME" 2>/dev/null | sed -nE 's/.*:([0-9]+)$/\1/p' | sort -u | tr '\n' ' ' || true)"
    fi
fi
port_fail=0
accepted_ports=""
for port in "$ODIN_HTTP_PORT" "$ODIN_GO2RTC_PORT" "$ODIN_WEBRTC_PORT"; do
    case "$own_ports" in
        *" $port "*)
            dim "Port $port is held by this install's running O.D.I.N. container (${ODIN_CONTAINER_NAME}); it will be recreated"
            accepted_ports="${accepted_ports:+${accepted_ports}, }${port}"
            continue ;;
    esac
    if ! check_port "$port"; then
        err "Port $port in use"
        dim "$(port_user "$port")"
        port_fail=1
    fi
done
if [ "$port_fail" = "1" ]; then
    die "Required ports are in use" \
        "Free the ports above and re-run the installer."
fi

# v1.8.8 — public-exposure check.
#
# ODIN's first-user-wins onboarding (same invariant as WordPress /
# Ghost / Immich / Jellyfin / Portainer) opens setup routes until an
# admin is claimed. That's fine on a LAN, where racing the admin would
# require a hostile device on the same network. It's NOT fine on the
# public internet, where anyone can race the install.
#
# We probe: fetch the host's public IP, then attempt a TCP connect
# from this host back to that public IP on the configured HTTP port. If it succeeds
# the box is reachable from the internet — warn loudly and refuse
# unless FORCE_PUBLIC=1 is explicitly set.
#
# NAT'd boxes, air-gapped boxes, or hosts without curl/nc fall
# through silently (proceed normally). This is best-effort belt-and-
# suspenders, not a hard gate.
if [ "${ODIN_SKIP_PUBLIC_CHECK:-0}" != "1" ]; then
    PUBLIC_IP=""
    for svc in "https://api.ipify.org" "https://ifconfig.me/ip"; do
        PUBLIC_IP=$(curl -fsS --max-time 3 "$svc" 2>/dev/null | tr -d '[:space:]' || true)
        if [ -n "$PUBLIC_IP" ]; then break; fi
    done

    # Only probe if we got a public IP AND it differs from the LAN IP
    # (NAT case — same IP on both sides means we ARE the public host,
    # different IPs mean we're behind NAT).
    HOST_IP_FOR_CHECK="${HOST_IP:-}"
    if [ -z "$HOST_IP_FOR_CHECK" ] && command -v hostname &>/dev/null; then
        HOST_IP_FOR_CHECK=$(hostname -I 2>/dev/null | awk '{print $1}')
    fi

    if [ -n "$PUBLIC_IP" ] && [ "$PUBLIC_IP" != "$HOST_IP_FOR_CHECK" ]; then
        # Attempt a TCP connect back to the public IP on the configured port. If it
        # succeeds the box is publicly reachable on that port.
        if timeout 3 bash -c "</dev/tcp/$PUBLIC_IP/$ODIN_HTTP_PORT" 2>/dev/null; then
            if [ "${FORCE_PUBLIC:-0}" != "1" ]; then
                printf "\n"
                printf "  ${RED}${BOLD}============================================================${RESET}\n"
                printf "  ${RED}${BOLD}  PUBLIC EXPOSURE DETECTED${RESET}\n"
                printf "  ${RED}${BOLD}============================================================${RESET}\n"
                printf "\n"
                printf "  This host appears to be reachable from the public internet\n"
                printf "  on port %s (public IP: ${BOLD}%s${RESET}).\n" "$ODIN_HTTP_PORT" "$PUBLIC_IP"
                printf "\n"
                printf "  ODIN uses a first-user-wins setup flow (same model as\n"
                printf "  WordPress, Ghost, Immich). Until you create an admin\n"
                printf "  account, anyone on the internet can reach the setup\n"
                printf "  wizard and race you to claim admin.\n"
                printf "\n"
                printf "  ${GREEN}Recommended:${RESET}\n"
                printf "    * Bind ODIN to your LAN only by editing the port map\n"
                printf "      in docker-compose.yml:\n"
                printf "          ports:\n"
                printf "            - \"${BOLD}192.168.x.y${RESET}:%s:8000\"\n" "$ODIN_HTTP_PORT"
                printf "    * Or put ODIN behind a reverse proxy on a private\n"
                printf "      interface (Tailscale, Cloudflare Tunnel, Wireguard).\n"
                printf "\n"
                printf "  To proceed anyway, re-run with FORCE_PUBLIC=1:\n"
                printf "    FORCE_PUBLIC=1 %s\n" "$0"
                printf "\n"
                printf "  To skip this check entirely (CI / air-gap):\n"
                printf "    ODIN_SKIP_PUBLIC_CHECK=1 %s\n" "$0"
                printf "\n"
                exit 1
            else
                printf "  ${YELLOW}! FORCE_PUBLIC=1 set — proceeding despite public exposure${RESET}\n"
            fi
        fi
    fi
fi
if [ -n "$accepted_ports" ]; then
    ok "Ports ${ODIN_HTTP_PORT}, ${ODIN_GO2RTC_PORT}, ${ODIN_WEBRTC_PORT} usable (${accepted_ports} held by this install's ${ODIN_CONTAINER_NAME} container, which will be recreated)"
else
    ok "Ports ${ODIN_HTTP_PORT}, ${ODIN_GO2RTC_PORT}, ${ODIN_WEBRTC_PORT} free"
fi

# Architecture
arch=$(uname -m)
case "$arch" in
    x86_64|amd64) ok "Architecture: amd64" ;;
    aarch64|arm64) warn "Architecture: arm64 (experimental — amd64 recommended)" ;;
    *) warn "Architecture: $arch (untested — amd64 recommended)" ;;
esac

# Disk space
if command -v df &>/dev/null; then
    free_kb=$(df -k . 2>/dev/null | awk 'NR==2 {print $4}')
    if [ -n "$free_kb" ]; then
        free_gb=$(( free_kb / 1048576 ))
        if [ "$free_gb" -lt 2 ]; then
            warn "Disk space: ${free_gb} GB free (2 GB minimum recommended)"
        else
            ok "Disk space: ${free_gb} GB free"
        fi
    fi
fi

# Existing install
if [ -f "${INSTALL_DIR}/docker-compose.yml" ]; then
    warn "Existing installation found at ${INSTALL_DIR}/"
    if [ "$IS_TTY" = true ]; then
        printf "  ${CYAN}▸${RESET} Reinstall? Existing data in odin-data/ will be preserved. ${DIM}[y/N]${RESET}: "
        read -r answer </dev/tty || answer=""
        case "$answer" in
            [yY]*) ok "Reinstalling..." ;;
            *)
                printf "\n  Use ${BOLD}cd odin && ./update.sh${RESET} to update instead.\n\n"
                exit 0
                ;;
        esac
    else
        dim "Existing install detected in non-interactive mode. Re-installing."
    fi
fi

# ── Phase 2: Configuration ────────────────────────────────────────────────────

phase 2 $TOTAL "Configuration"

DEFAULT_IP=$(detect_ip)
DEFAULT_TZ=$(detect_timezone)

prompt "Host IP for camera streaming" "$DEFAULT_IP" HOST_IP
prompt "Timezone" "$DEFAULT_TZ" TIMEZONE

ok "Host IP: $HOST_IP"
ok "Timezone: $TIMEZONE"

# ── Phase 3: Install directory ─────────────────────────────────────────────────

phase 3 $TOTAL "Creating install directory"

mkdir -p "${INSTALL_DIR}"
ok "Created ${INSTALL_DIR}/"

# ── Phase 4: Download configuration ───────────────────────────────────────────

phase 4 $TOTAL "Downloading configuration"

spin_start "Downloading docker-compose.yml..."
if [ -f "${ODIN_COMPOSE_SOURCE}" ]; then
    cp "${ODIN_COMPOSE_SOURCE}" "${INSTALL_DIR}/docker-compose.yml"
elif ! curl -sfL "${ODIN_COMPOSE_SOURCE}" -o "${INSTALL_DIR}/docker-compose.yml"; then
    spin_stop
    die "Failed to download docker-compose.yml" \
        "Check your internet connection and try again." \
        "Source: ${ODIN_COMPOSE_SOURCE}"
fi
spin_stop
ok "docker-compose.yml"

if [ "$ODIN_INSTALL_TEST_MODE" = "1" ]; then
    if [ ! -f "$ODIN_TEST_COMPOSE_SOURCE" ]; then
        die "Test compose overlay is missing" "$ODIN_TEST_COMPOSE_SOURCE"
    fi
    cp "$ODIN_TEST_COMPOSE_SOURCE" "${INSTALL_DIR}/docker-compose.test.yml"
    ok "docker-compose.test.yml"
fi

spin_start "Downloading update.sh..."
if [ -f "${ODIN_UPDATE_SOURCE}" ]; then
    cp "${ODIN_UPDATE_SOURCE}" "${INSTALL_DIR}/update.sh"
elif ! curl -sfL "${ODIN_UPDATE_SOURCE}" -o "${INSTALL_DIR}/update.sh"; then
    spin_stop
    die "Failed to download update.sh" \
        "Check your internet connection and try again."
fi
chmod +x "${INSTALL_DIR}/update.sh"
spin_stop
ok "update.sh"

# ── Phase 5: Generate environment ─────────────────────────────────────────────

phase 5 $TOTAL "Generating environment"

cat > "${INSTALL_DIR}/.env" << EOF
# O.D.I.N. Environment — generated by installer
ODIN_HOST_IP=${HOST_IP}
TZ=${TIMEZONE}
CORS_ORIGINS=http://${HOST_IP}:${ODIN_HTTP_PORT},http://localhost:${ODIN_HTTP_PORT},http://localhost:3000
ODIN_IMAGE=${ODIN_IMAGE}
ODIN_COMPOSE_PROJECT=${ODIN_COMPOSE_PROJECT}
ODIN_CONTAINER_NAME=${ODIN_CONTAINER_NAME}
ODIN_HTTP_PORT=${ODIN_HTTP_PORT}
ODIN_GO2RTC_PORT=${ODIN_GO2RTC_PORT}
ODIN_WEBRTC_PORT=${ODIN_WEBRTC_PORT}
EOF

if [ "$ODIN_INSTALL_TEST_MODE" = "1" ]; then
cat >> "${INSTALL_DIR}/.env" << EOF
ODIN_INSTALL_TEST_MODE=1
ODIN_TEST_RUN_ID=${ODIN_TEST_RUN_ID}
ODIN_TEST_CONTAINER_NAME=${ODIN_TEST_CONTAINER_NAME}
ODIN_TEST_NETWORK_NAME=${ODIN_TEST_NETWORK_NAME}
ODIN_TEST_VOLUME_NAME=${ODIN_TEST_VOLUME_NAME}
ODIN_TEST_DATA_PATH=${ODIN_TEST_DATA_PATH}
ODIN_TEST_HTTP_PORT=${ODIN_TEST_HTTP_PORT}
ODIN_TEST_GO2RTC_PORT=${ODIN_TEST_GO2RTC_PORT}
ODIN_TEST_WEBRTC_PORT=${ODIN_TEST_WEBRTC_PORT}
EOF
fi

chmod 600 "${INSTALL_DIR}/.env"
ok ".env written"

# ── Phase 6: Pull image ───────────────────────────────────────────────────────

phase 6 $TOTAL "Pulling Docker image"

spin_start "Pulling ${ODIN_IMAGE}..."
if [ "${ODIN_SKIP_IMAGE_PULL}" = "1" ]; then
    if ! docker image inspect "${ODIN_IMAGE}" > /dev/null 2>&1; then
        spin_stop
        die "Candidate image is not present: ${ODIN_IMAGE}" \
            "ODIN_SKIP_IMAGE_PULL=1 never falls back to a remote image."
    fi
elif ! docker pull "$ODIN_IMAGE" > /dev/null 2>&1; then
        spin_stop
        die "Failed to pull ${ODIN_IMAGE}" \
            "Check your internet connection and registry access." \
            "Try manually: docker pull ${ODIN_IMAGE}"
fi
spin_stop

image_size=$(docker image inspect "$ODIN_IMAGE" --format='{{.Size}}' 2>/dev/null || echo "0")
image_mb=$(( image_size / 1048576 ))
ok "Pulled ${ODIN_IMAGE} (${image_mb} MB)"

# ── Phase 7: Start container ──────────────────────────────────────────────────

phase 7 $TOTAL "Starting O.D.I.N."

compose_args=("${COMPOSE_CMD[@]}" -p "$ODIN_COMPOSE_PROJECT" -f "${INSTALL_DIR}/docker-compose.yml")
[ "$ODIN_INSTALL_TEST_MODE" = "1" ] && compose_args+=(-f "${INSTALL_DIR}/docker-compose.test.yml")
compose_args+=(--env-file "${INSTALL_DIR}/.env")
compose_output=$("${compose_args[@]}" up -d 2>&1) || {
    die "Failed to start container" \
        "$compose_output" \
        "Check: docker compose -f ${INSTALL_DIR}/docker-compose.yml logs"
}
ok "Container started"

# ── Phase 8: Health check ─────────────────────────────────────────────────────

phase 8 $TOTAL "Waiting for healthy"

messages=("Initializing database..." "Starting services..." "Loading configuration..." "Almost ready...")
msg_idx=0
attempts=0
max_attempts=60

spin_start "${messages[$msg_idx]}"
while [ $attempts -lt $max_attempts ]; do
    readiness_json=$(curl -sf "${ODIN_READINESS_URL}" 2>/dev/null || true)

    if printf '%s' "${readiness_json}" | grep -E '"ready"[[:space:]]*:[[:space:]]*true' >/dev/null; then
        spin_stop
        ok "O.D.I.N. is healthy"
        break
    fi

    # Rotate status messages
    new_idx=$(( attempts / 15 ))
    if [ $new_idx -ne $msg_idx ] && [ $new_idx -lt ${#messages[@]} ]; then
        msg_idx=$new_idx
        spin_stop
        spin_start "${messages[$msg_idx]}"
    fi

    attempts=$(( attempts + 1 ))
    sleep 1
done

if [ $attempts -ge $max_attempts ]; then
    spin_stop
    die "Container did not become healthy within ${max_attempts}s" \
        "Check logs: docker compose -f ${INSTALL_DIR}/docker-compose.yml logs" \
        "The container may still be starting — wait and check: docker ps"
fi

# Verify API
readiness_json=$(curl -sf "${ODIN_READINESS_URL}" 2>/dev/null || true)
if printf '%s' "${readiness_json}" | grep -E '"ready"[[:space:]]*:[[:space:]]*true' >/dev/null; then
    ok "API responding on port ${ODIN_HTTP_PORT}"
else
    die "API readiness was not confirmed on localhost:${ODIN_HTTP_PORT}" \
        "Check logs: docker compose -f ${INSTALL_DIR}/docker-compose.yml logs" \
        "The installation was started but is not ready for use."
fi

# ── Phase 9: Complete ─────────────────────────────────────────────────────────

phase 9 $TOTAL "Complete!"

ELAPSED=$(( $(date +%s) - START_TIME ))

draw_box "O.D.I.N. is ready!" \
    "URL|http://${HOST_IP}:${ODIN_HTTP_PORT}" \
    "Setup|Create your admin account in the browser" \
    "Data|${INSTALL_DIR}/odin-data/" \
    "Logs|cd odin && docker compose logs -f" \
    "Update|cd odin && ./update.sh"

printf "\n  ${DIM}Installed in %s seconds.${RESET}\n\n" "$ELAPSED"
