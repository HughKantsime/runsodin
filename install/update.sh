#!/usr/bin/env bash
# O.D.I.N. Updater — run from your odin/ install directory
set -euo pipefail
# An exported CDPATH makes `cd` print the resolved directory, which corrupts the
# $(cd ... && pwd -P) path resolution below.
unset CDPATH

if [ -n "${ODIN_IMAGE+x}" ]; then
    ODIN_IMAGE_EXPLICIT=1
else
    ODIN_IMAGE_EXPLICIT=0
fi
if [ -n "${ODIN_COMPOSE_PROJECT+x}" ]; then ODIN_COMPOSE_PROJECT_EXPLICIT=1; else ODIN_COMPOSE_PROJECT_EXPLICIT=0; fi
if [ -n "${ODIN_CONTAINER_NAME+x}" ]; then ODIN_CONTAINER_NAME_EXPLICIT=1; else ODIN_CONTAINER_NAME_EXPLICIT=0; fi
if [ -n "${ODIN_HTTP_PORT+x}" ]; then ODIN_HTTP_PORT_EXPLICIT=1; else ODIN_HTTP_PORT_EXPLICIT=0; fi
ODIN_IMAGE="${ODIN_IMAGE:-ghcr.io/hughkantsime/odin:latest}"
ODIN_REPO="${ODIN_REPO:-https://raw.githubusercontent.com/HughKantsime/runsodin/master}"
ODIN_UPDATE_SOURCE="${ODIN_UPDATE_SOURCE:-${ODIN_REPO}/install/update.sh}"
ODIN_SKIP_IMAGE_PULL="${ODIN_SKIP_IMAGE_PULL:-0}"
ODIN_INSTALL_TEST_MODE="${ODIN_INSTALL_TEST_MODE:-0}"
ODIN_COMPOSE_PROJECT="${ODIN_COMPOSE_PROJECT:-odin}"
ODIN_CONTAINER_NAME="${ODIN_CONTAINER_NAME:-odin}"
ODIN_HTTP_PORT="${ODIN_HTTP_PORT:-8000}"
FORCE=false
NO_BACKUP=false
ROLLBACK=false
YES=false

usage() {
    echo "Usage: ./update.sh [--force|-f] [--no-backup] or ./update.sh --rollback [--yes]" >&2
    exit 2
}

for arg in "$@"; do
    case "$arg" in
        --force|-f) FORCE=true ;;
        --no-backup) NO_BACKUP=true ;;
        --rollback) ROLLBACK=true ;;
        --yes) YES=true ;;
        *) usage ;;
    esac
done
if [ "$ROLLBACK" = true ] && { [ "$FORCE" = true ] || [ "$NO_BACKUP" = true ]; }; then
    usage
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

lock_dir=.odin-update.lock
tmp_pid=""
lock_held=false
critical=false
starting=false
rollback_created=false
stopped_id=""
cleanup() {
    local exit_code=$? running containers
    # Losing the terminal must not abort recovery on a failed write or broken pipe.
    set +e
    trap '' PIPE INT TERM HUP
    spin_stop
    if [ "$critical" = true ]; then
        UPDATE_FAILED=1
        # A recovery spinner would inherit ignored TERM and never stop.
        IS_TTY=false
        if : >&2; then
            recover_stopped >&2
        else
            recover_stopped
        fi
    fi
    # Compose may fail or be interrupted after creating the stopped service.
    if [ "$rollback_created" = pending ]; then
        local identity='{{.Image}} {{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}}'
        if [ "$(docker inspect -f "$identity" "$ODIN_CONTAINER_NAME" 2>/dev/null)" = "$previous_id $ODIN_COMPOSE_PROJECT odin" ]; then
            rollback_created=true
        fi
    fi
    # Only skip removal when Docker confirms the container is gone.
    if [ "$rollback_created" = true ] &&
        ! running=$(docker inspect -f '{{.State.Running}}' "$ODIN_CONTAINER_NAME" 2>/dev/null) &&
        containers=$(docker ps -a --format '{{.Names}}') &&
        ! grep -Fxq -- "$ODIN_CONTAINER_NAME" <<< "$containers"; then
        rollback_created=false
    fi
    if [ "$rollback_created" = true ]; then
        if [ "$running" = true ]; then
            docker stop "$ODIN_CONTAINER_NAME" >/dev/null
        fi
        if docker rm "$ODIN_CONTAINER_NAME" >/dev/null; then
            dim "Removed the rollback container. No container existed before this rollback."
        else
            err "Could not remove the rollback container $ODIN_CONTAINER_NAME."
            UPDATE_FAILED=1
            exit_code=1
        fi
    fi
    [ -n "${tmp_self:-}" ] && rm -f "$tmp_self"
    [ -n "${tmp_state:-}" ] && rm -f "$tmp_state"
    [ -n "$tmp_pid" ] && rm -f "$tmp_pid"
    if [ "$lock_held" = true ] && [ "$(<"$lock_dir/pid")" = "$$" ]; then
        rm -f "$lock_dir/pid" && rmdir "$lock_dir"
    fi
    if [ "${UPDATE_FAILED:-}" = "1" ]; then
        printf "\n${RED}Update failed.${RESET}\n"
        dim "If the problem persists, open an issue at:"
        dim "https://github.com/HughKantsime/runsodin/issues"
    elif [ $exit_code -ne 0 ] && [ "${UPDATE_FAILED:-}" != "1" ]; then
        printf "\n${YELLOW}Interrupted.${RESET}\n"
    fi
    exit "$exit_code"
}

trap cleanup EXIT
restore_interrupts() {
    critical=false
    trap 'UPDATE_FAILED=0; exit 130' INT
    trap 'UPDATE_FAILED=0; exit 143' TERM
    trap 'UPDATE_FAILED=0; exit 129' HUP
}
restore_interrupts

stop_for_copy() {
    dim "O.D.I.N. will stop for a moment. This step cannot be interrupted."
    trap '' INT TERM HUP
    critical=true
    docker stop "$ODIN_CONTAINER_NAME" >/dev/null || die "$1 Could not stop O.D.I.N."
}

die() {
    spin_stop
    err "$1"
    [ -n "${2:-}" ] && dim "$2"
    [ -n "${3:-}" ] && dim "$3"
    UPDATE_FAILED=1
    exit 1
}

detect_ip() {
    # Read from .env first
    if [ -f .env ]; then
        local env_ip
        env_ip=$(grep -E '^ODIN_HOST_IP=' .env 2>/dev/null | cut -d= -f2 | tr -d '"' || true)
        if [ -n "$env_ip" ]; then
            echo "$env_ip"
            return
        fi
    fi
    # Auto-detect
    local ip=""
    if command -v hostname &>/dev/null; then
        ip=$(hostname -I 2>/dev/null | awk '{print $1}')
    fi
    if [ -z "$ip" ] && command -v ip &>/dev/null; then
        ip=$(ip route get 1.1.1.1 2>/dev/null | awk '/src/ {for(i=1;i<=NF;i++) if($i=="src") print $(i+1)}')
    fi
    echo "${ip:-localhost}"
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
    printf "    ${DIM}Updater — Orchestrated Dispatch & Inventory Network${RESET}\n"
}

# ─── Main ──────────────────────────────────────────────────────────────────────

# Resolve this script's absolute path before changing directory: the self-update
# below diffs, overwrites and re-executes it, and a relative $0 (e.g. `bash odin/update.sh`
# run from the parent directory) would no longer resolve after the cd.
SELF_DIR="$(cd "$(dirname "$0")" && pwd -P)"
SELF="${SELF_DIR}/$(basename "$0")"
# A local update source given relative to the caller's directory must survive the cd too.
if [ -f "${ODIN_UPDATE_SOURCE}" ]; then
    ODIN_UPDATE_SOURCE="$(cd "$(dirname "${ODIN_UPDATE_SOURCE}")" && pwd -P)/$(basename "${ODIN_UPDATE_SOURCE}")"
fi
cd "$SELF_DIR"

updater_is_live() {
    local owner="$1" args
    [[ $owner =~ ^[0-9]+$ ]] && kill -0 "$owner" 2>/dev/null || return 1
    # A PID can be reused after a reboot. If ps is unavailable, keep the lock.
    args=$(ps -p "$owner" -o args= 2>/dev/null) || return 0
    [[ -z ${args//[[:space:]]/} || $args == *"${SELF##*/}"* ]]
}

take_update_lock() {
    if ! mkdir "$lock_dir" 2>/dev/null; then
        [ -d "$lock_dir" ] && [ ! -L "$lock_dir" ] || return 1
        # Self-update uses exec, so the replacement already owns this lock.
        if [ -f "$lock_dir/pid" ] && [ "$(<"$lock_dir/pid")" = "$$" ]; then
            lock_held=true
            return 0
        fi
        # Stay in the old directory while checking and removing a stale PID.
        # A concurrent takeover must never remove the new owner's PID.
        (
            cd "$lock_dir" || exit 1
            if [ -f pid ]; then
                owner=$(<pid) || exit 1
                if updater_is_live "$owner"; then exit 1; fi
                rm -f pid
            fi
        ) || return 1
        rmdir "$lock_dir" && mkdir "$lock_dir" || return 1
    fi
    # Publish a complete PID without overwriting a competing claimant. An
    # empty PID file could otherwise be mistaken for a stale lock.
    if ! tmp_pid=$(mktemp .odin-update.pid.XXXXXX) ||
        ! printf '%s\n' "$$" > "$tmp_pid" ||
        ! ln "$tmp_pid" "$lock_dir/pid"; then
        # rmdir leaves a competing claimant's published PID alone.
        rmdir "$lock_dir"
        return 1
    fi
    lock_held=true
    rm -f "$tmp_pid"
    tmp_pid=""
}
if ! take_update_lock 2>/dev/null; then
    # A competing updater may have won mkdir or ln during stale lock takeover.
    if [ ! -L "$lock_dir" ] && [ -f "$lock_dir/pid" ] && updater_is_live "$(<"$lock_dir/pid")"; then
        die "Another update or rollback is running." \
            "If none is running, remove the folder $lock_dir in $(pwd) and run again."
    fi
    die "Could not create the update lock in $(pwd)."
fi

if [ "${ODIN_IMAGE_EXPLICIT}" = "0" ] && [ -f .env ]; then
    configured_image=$(grep -E '^ODIN_IMAGE=' .env 2>/dev/null | tail -1 | cut -d= -f2- || true)
    if [ -n "${configured_image}" ]; then
        if ! printf '%s' "${configured_image}" | grep -E '^[A-Za-z0-9._/@:-]+$' >/dev/null; then
            die "Invalid ODIN_IMAGE value in .env"
        fi
        ODIN_IMAGE="${configured_image}"
    fi
fi

if [ -f .env ]; then
    if [ "$ODIN_COMPOSE_PROJECT_EXPLICIT" = "0" ]; then
        configured_project=$(grep -E '^ODIN_COMPOSE_PROJECT=' .env 2>/dev/null | tail -1 | cut -d= -f2- || true)
        if [ -n "$configured_project" ]; then
            case "$configured_project" in *[!a-z0-9_.-]*) die "Invalid ODIN_COMPOSE_PROJECT value in .env" ;; esac
            ODIN_COMPOSE_PROJECT="$configured_project"
        fi
    fi
    if [ "$ODIN_CONTAINER_NAME_EXPLICIT" = "0" ]; then
        configured_container=$(grep -E '^ODIN_CONTAINER_NAME=' .env 2>/dev/null | tail -1 | cut -d= -f2- || true)
        if [ -n "$configured_container" ]; then
            case "$configured_container" in *[!a-zA-Z0-9_.-]*) die "Invalid ODIN_CONTAINER_NAME value in .env" ;; esac
            ODIN_CONTAINER_NAME="$configured_container"
        fi
    fi
    if [ "$ODIN_HTTP_PORT_EXPLICIT" = "0" ]; then
        configured_http_port=$(grep -E '^ODIN_HTTP_PORT=' .env 2>/dev/null | tail -1 | cut -d= -f2- || true)
        if [ -n "$configured_http_port" ]; then
            case "$configured_http_port" in ''|*[!0-9]*) die "Invalid ODIN_HTTP_PORT value in .env" ;; esac
            [ "$configured_http_port" -ge 1 ] && [ "$configured_http_port" -le 65535 ] || die "Invalid ODIN_HTTP_PORT value in .env"
            ODIN_HTTP_PORT="$configured_http_port"
        fi
    fi
fi

START_TIME=$(date +%s)

banner

if docker compose version &>/dev/null; then
    COMPOSE_CMD=(docker compose)
elif command -v docker-compose &>/dev/null; then
    COMPOSE_CMD=(docker-compose)
else
    die "Docker Compose not found" "Install Docker Compose and re-run the updater."
fi

# Verify we're in the right directory
if [ ! -f docker-compose.yml ]; then
    die "docker-compose.yml not found in $(pwd)" \
        "Run this script from your odin/ install directory."
fi

compose_cmd=("${COMPOSE_CMD[@]}" -p "$ODIN_COMPOSE_PROJECT" -f docker-compose.yml)
[ "$ODIN_INSTALL_TEST_MODE" = "1" ] && compose_cmd+=(-f docker-compose.test.yml)
[ -f .env ] && compose_cmd+=(--env-file .env)

max_attempts=60
wait_for_ready() {
    local readiness_url readiness_json attempts
    attempts=0
    readiness_url="${ODIN_READINESS_URL:-http://localhost:${ODIN_HTTP_PORT}/health/ready}"

    # A spinner started during rollback would inherit ignored TERM.
    if [ "$critical" = false ]; then spin_start "Waiting for health check..."; fi
    while [ $attempts -lt $max_attempts ]; do
        readiness_json=$(curl -sf --connect-timeout 2 --max-time 5 "${readiness_url}" 2>/dev/null || true)

        if printf '%s' "${readiness_json}" | grep -E '"ready"[[:space:]]*:[[:space:]]*true' >/dev/null; then
            spin_stop
            ok "O.D.I.N. is healthy"
            return 0
        fi

        attempts=$(( attempts + 1 ))
        sleep 1
    done
    spin_stop
    return 1
}

# Only the image needs Python. The helper sees the stopped container's volumes,
# never its environment. The presence check also runs before stopping for rollback.
helper_name="odin-update-$$-$RANDOM"
database_helper() {
    if docker run --rm -i --network none --volumes-from "$ODIN_CONTAINER_NAME" --name "$helper_name-$1" \
        --entrypoint python3 "$previous_id" - "$1" "$database_path" "$copy_path" "${2:-}" "$starting" <<'PY'
import json
import os
import shutil
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

action, database_path, copy_path, failed_path, start_attempted = sys.argv[1:]
data = Path(os.environ.get("ODIN_UPDATE_DATA_DIR", "/data"))


def local_path(name):
    path = Path(name)
    if Path("/data") in path.parents:
        return data / path.relative_to("/data")
    return path


database = local_path(database_path)
copy = local_path(copy_path)
folder = database.parent / "pre-update"
os.umask(0o077)


def check(path):
    # A finished copy stands alone. Never create or replay side files beside it.
    if path.stat().st_size == 0:
        sys.exit("The database copy is empty.")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            sys.exit("The database copy failed its integrity check.")


def flush_part(part, owner, mode):
    os.chown(part, owner.st_uid, owner.st_gid)
    part.chmod(mode)
    with part.open("rb") as file:
        os.fsync(file.fileno())


def backup():
    owner = database.stat()
    folder.mkdir(exist_ok=True)
    os.chown(folder, owner.st_uid, owner.st_gid)
    for stale in folder.glob("odin_pre_update_*.db.part"):
        if stale.is_file() and not stale.is_symlink():
            stale.unlink()
    wal = Path(str(database) + "-wal")
    needed = owner.st_size + (wal.stat().st_size if wal.exists() else 0) + 100 * 1024**2
    if shutil.disk_usage(folder).free < needed:
        sys.exit("Not enough free space for the database copy. Allow space for the database, its write log and 100 MB more.")
    if os.path.lexists(copy):
        sys.exit("A database copy with this name already exists.")
    part = copy.with_suffix(".db.part")
    part.touch(exist_ok=False)
    try:
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as source:
            with closing(sqlite3.connect(part)) as dest:
                source.backup(dest)
                dest.execute("PRAGMA journal_mode=DELETE")
        check(part)
        flush_part(part, owner, 0o600)
        part.rename(copy)
    finally:
        part.unlink(missing_ok=True)

    older = [p for p in folder.glob("odin_pre_update_*.db")
             if p != copy and not p.is_symlink() and p.is_file()]
    for old in sorted(older, key=lambda p: p.stat().st_mtime_ns, reverse=True)[2:]:
        old.unlink()
    print(json.dumps({"path": copy_path, "size": copy.stat().st_size, "integrity": "ok"}))


side_files = ("-wal", "-shm", "-journal")


def restore():
    part = Path(str(database) + ".part")
    part.unlink(missing_ok=True)
    check(copy)
    owner = database.stat() if database.exists() else copy.stat()
    part.touch(exist_ok=False)
    try:
        shutil.copyfile(copy, part)
        flush_part(part, owner, owner.st_mode & 0o777)
        # Keep the live path absent while its write logs are being moved.
        # Otherwise a killed helper could leave a startable database without its WAL.
        for suffix in ("", *side_files):
            current = Path(str(database) + suffix)
            saved = local_path(failed_path + suffix)
            if current.exists():
                if os.path.lexists(saved):
                    sys.exit("A saved database with this name already exists.")
                current.rename(saved)
        part.rename(database)
    finally:
        part.unlink(missing_ok=True)


def undo():
    saved = local_path(failed_path)
    if saved.is_file():
        # Only a completed restore can have a live main file here. Its logs
        # belong to the attempted start. A partial restore still has old logs.
        if database.exists():
            database.unlink()
            for suffix in side_files:
                Path(str(database) + suffix).unlink(missing_ok=True)
        for suffix in side_files:
            log = local_path(failed_path + suffix)
            if log.exists():
                log.rename(Path(str(database) + suffix))
        saved.rename(database)
    elif start_attempted == "true" or not database.is_file():
        # After compose was attempted the live file is the restored copy.
        sys.exit("The original database is missing.")


try:
    if folder.is_symlink() or database.is_symlink() or copy.is_symlink():
        sys.exit("The database and its copies must not be symbolic links.")
    if action == "undo":
        undo()
    elif action == "backup":
        backup()
    elif not copy.is_file():
        sys.exit("The pre-update database copy is missing.")
    elif action == "present":
        # Never mistake files from an earlier rollback for this one's undo data.
        if any(os.path.lexists(local_path(failed_path + suffix)) for suffix in ("", *side_files)):
            sys.exit("A saved database with this name already exists. Try again in a moment.")
    elif action == "restore":
        restore()
except sqlite3.Error:
    sys.exit("Could not read or check the database. It may be damaged.")
except OSError as error:
    sys.exit(f"Could not save or restore the database: {error.strerror}.")
PY
    then
        return 0
    fi
    docker rm -f "$helper_name-$1" >/dev/null 2>&1 || true
    return 1
}

state_file=.odin-update-rollback
copy_path=""
copy_time=""
database_path=/data/odin.db

save_state() {
    tmp_state=$(mktemp "$state_file.XXXXXX") || return 1
    chmod 600 "$tmp_state" && printf '%s\n' \
        "previous_id=$previous_id" "previous_image=$previous_image" "previous_version=$previous_version" \
        "database_kind=$database_kind" "database_path=$database_path" "copy_path=$copy_path" \
        "copy_time=$copy_time" "project=$ODIN_COMPOSE_PROJECT" "container=$ODIN_CONTAINER_NAME" \
        > "$tmp_state" && mv -f "$tmp_state" "$state_file" || return 1
    tmp_state=""
}

valid_identity() {
    [[ $previous_id =~ ^sha256:[0-9a-f]{64}$ && $previous_image =~ ^[a-zA-Z0-9._/@:-]+$ &&
       $previous_image != *://* && $previous_version =~ ^[a-zA-Z0-9._+-]+$ &&
       $ODIN_COMPOSE_PROJECT =~ ^[a-z0-9][a-z0-9_.-]*$ && $ODIN_CONTAINER_NAME =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]*$ &&
       $database_path == /* && $database_path != *://* && $database_path != *$'\n'* &&
       $database_path != */../* && $database_path != /data/pre-update/* ]]
}

read_state() {
    local key value project="" container=""
    [ -f "$state_file" ] || die "No rollback information found in $state_file."
    previous_id="" previous_image="" previous_version="" database_kind="" database_path=""
    # Read as data only. Never run shell commands from this file.
    while IFS='=' read -r key value; do
        case "$key" in
            previous_id) previous_id=$value ;;
            previous_image) previous_image=$value ;;
            previous_version) previous_version=$value ;;
            database_kind) database_kind=$value ;;
            database_path) database_path=$value ;;
            copy_path) copy_path=$value ;;
            copy_time) copy_time=$value ;;
            project) project=$value ;;
            container) container=$value ;;
            *) die "Invalid rollback information in $state_file." ;;
        esac
    done < "$state_file"
    if [ "$database_kind" = postgresql ]; then
        die "Restore your own backup into the database with PostgreSQL's tools, then start the previous version." \
            "The previous version alone will not start on the changed database."
    fi
    [ "$database_kind" = sqlite ] || die "Rollback needs a saved SQLite database."
    [ -n "$copy_path" ] || die "There is no database copy for this update. Restore your own backup first."
    if ! valid_identity || [ "$project" != "$ODIN_COMPOSE_PROJECT" ] || [ "$container" != "$ODIN_CONTAINER_NAME" ] ||
        ! [[ $copy_time =~ ^[0-9]{8}T[0-9]{6}Z$ ]] ||
        [ "$copy_path" != "${database_path%/*}/pre-update/odin_pre_update_$(previous_label)_${copy_time}.db" ]; then
        die "The rollback information is incomplete or does not match this installation."
    fi
}

previous_label() {
    if [ "$previous_version" = unknown ]; then
        printf '%s' "$previous_id"
    else
        printf 'v%s' "$previous_version"
    fi
}

start_previous_image() {
    ODIN_IMAGE="$previous_id" "${compose_cmd[@]}" up -d
}

undo_restore() {
    local id
    if [ "$starting" = true ]; then
        # Even a failed compose up may have started a replacement. Stop it
        # before touching SQLite, or recreate the missing volume holder.
        if id=$(docker inspect -f '{{.Id}}' "$ODIN_CONTAINER_NAME" 2>/dev/null); then
            if ! docker stop "$ODIN_CONTAINER_NAME" >/dev/null; then
                err "Could not stop the container. It may still be running on the restored pre-update copy."
                err "Do not move any files while it runs."
                return 1
            fi
            if [ "$id" != "$stopped_id" ]; then recreate=true; fi
        else
            ODIN_IMAGE="$stopped_image" "${compose_cmd[@]}" up --no-start || return 1
        fi
    fi
    database_helper undo "$failed_path"
}

recover_rollback() {
    local suffix recreate=false
    if [ "$restoring" = true ] && ! undo_restore; then
        err "Could not undo the restore."
        dim "Stop the container $ODIN_CONTAINER_NAME if it is running. Confirm it has stopped before changing any files."
        dim "If $failed_path is missing, stop here. Files from earlier attempts may be in ${failed_path%/*}/odin_failed_update_*."
        dim "Leave the pre-update copy at $copy_path in place."
        dim "If $database_path is missing, keep its side files and skip the removal steps."
        dim "Otherwise, remove the restored copy and its side files as follows."
        for suffix in "" -wal -shm -journal; do
            dim "Remove $database_path$suffix if present."
        done
        for suffix in -wal -shm -journal ""; do
            dim "Move $failed_path$suffix back to $database_path$suffix if present."
        done
        dim "Start O.D.I.N. only after the original database and all its side files are back in place."
        return
    fi
    if [ "$rollback_created" = true ]; then return; fi
    if [ "$recreate" = true ]; then
        ODIN_IMAGE="$stopped_image" "${compose_cmd[@]}" up -d
    else
        docker start "$ODIN_CONTAINER_NAME" >/dev/null
    fi && wait_for_ready && {
        ok "O.D.I.N. was started again with the original database."
        return
    }
    err "Could not confirm that the original version is ready."
}

recover_stopped() {
    local id running=false
    if [ "$ROLLBACK" = true ]; then
        recover_rollback
        return
    fi
    if [ "$starting" = true ]; then
        if ! id=$(docker inspect -f '{{.Id}}' "$ODIN_CONTAINER_NAME" 2>/dev/null) ||
            ! running=$(docker inspect -f '{{.State.Running}}' "$ODIN_CONTAINER_NAME" 2>/dev/null); then
            err "Could not find the container."
            rollback_hint
            return
        fi
    fi
    if [ "$running" != true ] && ! docker start "$ODIN_CONTAINER_NAME" >/dev/null; then
        err "Could not start O.D.I.N."
    elif [ "$starting" = true ] && [ "$id" != "$stopped_id" ]; then
        ok "The new version was started."
        if wait_for_ready; then return; fi
        err "The new version did not become ready."
    elif wait_for_ready; then
        if [ "$starting" = true ]; then
            ok "Update not applied. The previous version is running again."
        else
            ok "O.D.I.N. was started again. The database was not changed."
        fi
        return
    else
        err "Could not confirm that the original container is ready."
    fi
    if [ "$starting" = true ]; then rollback_hint; fi
}

inspect_database() {
    local database_format
    # The entrypoint derives DATABASE_PATH after container creation. Extract only
    # the SQLite path here. The final | preserves trailing newlines for validation.
    # shellcheck disable=SC2016  # $prefix and $scheme belong to the Docker template.
    database_format='{{range .Config.Env -}}
        {{ $prefix := print "DATABASE_URL=sqlite:" "///" -}}
        {{ $scheme := index (split . ":") 0 -}}
        {{if or (eq $scheme "DATABASE_URL=postgresql") (eq $scheme "DATABASE_URL=postgres") -}}
            postgresql
        {{- else if ge (len .) (len $prefix) -}}
            {{if eq (slice . 0 (len $prefix)) $prefix -}}
                {{slice . (len $prefix)}}|
            {{- end -}}
        {{- end -}}
    {{end}}'
    database=$(docker inspect -f "$database_format" "$ODIN_CONTAINER_NAME" 2>/dev/null) || database=""
}

container_exists() {
    local containers
    containers=$(docker ps -a --format '{{.Names}}') || die "Could not list the installed containers."
    if grep -Fxq -- "$ODIN_CONTAINER_NAME" <<< "$containers"; then return 0; fi
    containers=$("${compose_cmd[@]}" ps -aq) || die "Could not list the Compose project containers."
    if [ -n "$containers" ]; then
        containers=$(docker ps -aq --filter "label=com.docker.compose.project=$ODIN_COMPOSE_PROJECT" \
            --filter label=com.docker.compose.service=odin --filter label=com.docker.compose.oneoff=False) ||
            die "Could not identify the O.D.I.N. service."
        [ -z "$containers" ] || die "An O.D.I.N. container exists under another name. Set ODIN_CONTAINER_NAME to that name."
    fi
    return 1
}

prepare_update() {
    local database answer
    if ! container_exists; then
        dim "No existing O.D.I.N. container found. There is no database to copy."
        rm -f "$state_file"
        return
    fi

    stopped_id=$(docker inspect -f '{{.Id}}' "$ODIN_CONTAINER_NAME") || die "Update not applied. Could not identify the container."
    previous_id=$(docker inspect -f '{{.Image}}' "$ODIN_CONTAINER_NAME") ||
        die "Update not applied. Could not find the previous image."
    previous_image=$(docker inspect -f '{{.Config.Image}}' "$ODIN_CONTAINER_NAME") ||
        die "Update not applied. Could not read the previous image name."
    # A pulled tag may already have moved. Read VERSION from the actual container,
    # including when it is stopped and docker exec is unavailable.
    previous_version=$container_version
    if [ -z "$previous_version" ]; then
        previous_version=$(docker cp "$ODIN_CONTAINER_NAME:/app/VERSION" - 2>/dev/null | tar -xO 2>/dev/null || echo unknown)
        previous_version=${previous_version:-unknown}
    fi

    inspect_database
    if [[ $database == /*'|' && $database != *'?'* && $database != *$'\n'* && $database != *$'\r'* ]]; then
        database_kind=sqlite
        database_path=${database%|}
    elif [ "$database" = postgresql ]; then
        database_kind=postgresql
        warn "This installation uses PostgreSQL. The updater takes no database copy."
    else
        database_kind=unknown
        warn "The updater could not tell which database is in use and takes no copy."
    fi
    valid_identity || die "Update not applied. Could not verify the previous image or database path."

    if [ "$database_kind" != sqlite ]; then
        warn "Without your own backup there is no way back. The previous version will not start on a database changed by the new version."
        if [ "$NO_BACKUP" = false ]; then
            [ -t 0 ] || die "Take your own backup first, then run again with --no-backup to continue."
            read -r -p "Continue without a copy? [y/N] " answer || exit 0
            [[ $answer =~ ^[Yy]([Ee][Ss])?$ ]] || exit 0
        fi
    fi
    if [ "$NO_BACKUP" = true ] || [ "$database_kind" != sqlite ]; then
        if [ "$NO_BACKUP" = true ]; then
            warn "No database copy will be made. You cannot go back to the previous version with today's data using this updater."
        fi
        save_state || die "Update not applied. Could not save the rollback information."
        return
    fi

    stop_for_copy "Update not applied."
    copy_time=$(date -u +%Y%m%dT%H%M%SZ)
    copy_path="${database_path%/*}/pre-update/odin_pre_update_$(previous_label)_${copy_time}.db"
    database_helper backup >/dev/null || die "Update not applied. Could not copy and check the database." \
        "Fix the cause and try again, or take your own backup and run ./update.sh --no-backup."
    save_state || die "Update not applied. Could not save the rollback information."
}

rollback_hint() {
    if [ -n "$copy_path" ]; then
        dim "To go back to $(previous_label) with your data as it was before this update: ./update.sh --rollback"
    else
        dim "There is no database copy. Restore your own backup first. The previous version alone may refuse to start on the changed database."
    fi
}

rollback() {
    local database answer version pin
    read_state
    docker image inspect "$previous_id" >/dev/null 2>&1 || die "The previous image is no longer on this machine."
    if ! container_exists; then
        rollback_created=pending
        ODIN_IMAGE="$previous_id" "${compose_cmd[@]}" up --no-start || die "Could not create the rollback container."
        rollback_created=true
    fi
    inspect_database
    [ "$database" = "$database_path|" ] || die "The current database path does not match the saved SQLite database path."
    stopped_id=$(docker inspect -f '{{.Id}}' "$ODIN_CONTAINER_NAME") || die "Could not identify the current container."
    stopped_image=$(docker inspect -f '{{.Image}}' "$ODIN_CONTAINER_NAME") || die "Could not identify the current image."
    failed_path="${database_path%/*}/pre-update/odin_failed_update_$(date -u +%Y%m%dT%H%M%SZ).db"
    database_helper present "$failed_path" || die "Could not verify the pre-update database copy at $copy_path."
    warn "Rollback will restore $(previous_label) and $copy_path from $copy_time (UTC)."
    warn "Everything recorded since then will be absent from the restored database."
    dim "The present database will be kept at $failed_path."
    if [ -t 0 ]; then
        read -r -p "Restore this copy? [y/N] " answer || exit 0
        [[ $answer =~ ^[Yy]([Ee][Ss])?$ ]] || exit 0
    elif [ "$YES" != true ]; then
        die "Run ./update.sh --rollback --yes to confirm without a terminal."
    fi

    restoring=false
    stop_for_copy "Rollback not applied."
    restoring=true
    database_helper restore "$failed_path" || die "Rollback not applied. Could not restore the database copy."
    starting=true
    start_previous_image || die "Rollback not applied. The previous version could not start."
    dim "Waiting for O.D.I.N. to become ready..."
    wait_for_ready || die "Rollback not applied. The previous version did not become ready."
    version=$(docker exec "$ODIN_CONTAINER_NAME" cat /app/VERSION 2>/dev/null || true)
    if [ "$previous_version" = unknown ]; then
        [ "$(docker inspect -f '{{.Image}}' "$ODIN_CONTAINER_NAME")" = "$previous_id" ] ||
            die "Rollback not applied. Could not verify the previous image after rollback."
        pin=$previous_id
    else
        [ "$version" = "$previous_version" ] || die "Rollback not applied. The running version does not match $(previous_label)."
        pin="ghcr.io/hughkantsime/odin:v$previous_version"
    fi
    rollback_created=false
    restore_interrupts
    ok "Restored $(previous_label) and the pre-update database."
    dim "To stay on this version, set ODIN_IMAGE=$pin in .env."
    dim "Otherwise the next update or docker compose up with :latest will use the newest version again."
}

if [ "$ROLLBACK" = true ]; then
    rollback
    exit 0
fi

TOTAL=6

# ── Phase 1: Self-update ──────────────────────────────────────────────────────

if [ "${ODIN_SELF_UPDATED:-}" != "1" ]; then
    spin_start "Checking for updater updates..."
    tmp_update=$(mktemp)
    update_fetched=false
    if [ -f "${ODIN_UPDATE_SOURCE}" ]; then
        cp "${ODIN_UPDATE_SOURCE}" "$tmp_update"
        update_fetched=true
    elif curl -sfL "${ODIN_UPDATE_SOURCE}" -o "$tmp_update" 2>/dev/null; then
        update_fetched=true
    fi
    if [ "$update_fetched" = true ]; then
        if ! diff -q "$SELF" "$tmp_update" > /dev/null 2>&1; then
            spin_stop
            dim "Updater has a new version, restarting..."
            # Replace atomically: stage next to the script (same filesystem), then rename
            # over it, so an interrupted or failed copy never leaves a truncated updater.
            tmp_self=$(mktemp "${SELF_DIR}/.update.sh.XXXXXX")
            cp "$tmp_update" "$tmp_self"
            chmod 755 "$tmp_self"
            mv -f "$tmp_self" "$SELF"
            tmp_self=""
            rm -f "$tmp_update"
            export ODIN_SELF_UPDATED=1
            exec bash "$SELF" "$@"
        fi
    fi
    rm -f "$tmp_update"
    spin_stop
fi

# ── Phase 1: Current version ─────────────────────────────────────────────────

phase 1 $TOTAL "Checking current version"

CURRENT_VERSION=""
if docker ps --format '{{.Names}}' 2>/dev/null | grep -Fx "$ODIN_CONTAINER_NAME" >/dev/null; then
    CURRENT_VERSION=$(docker exec "$ODIN_CONTAINER_NAME" cat /app/VERSION 2>/dev/null || echo "")
fi

container_version=$CURRENT_VERSION
if [ -z "$CURRENT_VERSION" ]; then
    CURRENT_VERSION=$(docker inspect "$ODIN_IMAGE" --format='{{index .Config.Labels "org.opencontainers.image.version"}}' 2>/dev/null || echo "unknown")
fi

ok "Current: ${CURRENT_VERSION}"

# Candidate/local-image mode is a provenance contract: validate the exact
# requested image before any "already current" short-circuit can return
# success. This mode never falls back to a registry pull.
if [ "${ODIN_SKIP_IMAGE_PULL}" = "1" ]; then
    if ! docker image inspect "${ODIN_IMAGE}" > /dev/null 2>&1; then
        die "Candidate image is not present: ${ODIN_IMAGE}" \
            "ODIN_SKIP_IMAGE_PULL=1 never falls back to a remote image."
    fi
fi

# ── Phase 2: Check for updates ────────────────────────────────────────────────

phase 2 $TOTAL "Checking for updates"

spin_start "Fetching latest version..."
LATEST_VERSION=""
# Check GitHub for the latest VERSION file
LATEST_VERSION=$(curl -sfL "${ODIN_REPO}/VERSION" 2>/dev/null || echo "")
spin_stop

if [ -z "$LATEST_VERSION" ]; then
    warn "Could not determine latest version, pulling anyway"
    LATEST_VERSION="unknown"
elif [ "$CURRENT_VERSION" = "$LATEST_VERSION" ] && [ "$FORCE" = false ]; then
    ok "Already up to date! (${CURRENT_VERSION})"
    printf "\n  ${DIM}Use --force to pull anyway.${RESET}\n\n"
    exit 0
fi

ok "Latest:  ${LATEST_VERSION}"

if [ "$CURRENT_VERSION" != "$LATEST_VERSION" ]; then
    ok "Update available: ${CURRENT_VERSION} → ${LATEST_VERSION}"
elif [ "$FORCE" = true ]; then
    ok "Force pulling (${CURRENT_VERSION})"
fi

# ── Phase 3: Pull image ──────────────────────────────────────────────────────

phase 3 $TOTAL "Pulling new image"

spin_start "Pulling ${ODIN_IMAGE}..."
if [ "${ODIN_SKIP_IMAGE_PULL}" = "1" ]; then
    ok "Using local candidate image ${ODIN_IMAGE}"
elif ! docker pull "$ODIN_IMAGE" > /dev/null 2>&1; then
        spin_stop
        die "Failed to pull ${ODIN_IMAGE}" \
            "Check your internet connection." \
            "Try manually: docker pull ${ODIN_IMAGE}"
fi
spin_stop

image_size=$(docker image inspect "$ODIN_IMAGE" --format='{{.Size}}' 2>/dev/null || echo "0")
image_mb=$(( image_size / 1048576 ))
ok "Pulled (${image_mb} MB)"

prepare_update

# ── Phase 4: Restart ─────────────────────────────────────────────────────────

phase 4 $TOTAL "Restarting O.D.I.N."

starting=true
compose_output=$("${compose_cmd[@]}" up -d 2>&1) || {
    err "Failed to restart container"
    dim "$compose_output"
    if [ "$critical" = false ]; then recover_stopped; fi
    UPDATE_FAILED=1
    exit 1
}
restore_interrupts
ok "Container restarted"

# ── Phase 5: Health check ────────────────────────────────────────────────────

phase 5 $TOTAL "Waiting for healthy"

if ! wait_for_ready; then
    spin_stop
    err "Container did not become healthy within ${max_attempts}s"
    dim "Check logs: docker compose logs"
    rollback_hint
    UPDATE_FAILED=1
    exit 1
fi

# ── Phase 6: Verify ──────────────────────────────────────────────────────────

phase 6 $TOTAL "Verifying update"

NEW_VERSION=$(docker exec "$ODIN_CONTAINER_NAME" cat /app/VERSION 2>/dev/null || echo "unknown")
ok "Version: ${NEW_VERSION}"

# Never report an update that did not happen: the pulled image tag can lag the
# announced release (for example :latest still pointing at the previous version).
if [ "$NEW_VERSION" = "$CURRENT_VERSION" ] && [ "$FORCE" = false ]; then
    err "The running version is still ${CURRENT_VERSION}; ${LATEST_VERSION} was announced but the pulled image does not contain it yet."
    dim "Nothing was changed. Try again later, or run with --force to reinstall ${CURRENT_VERSION}."
    UPDATE_FAILED=1
    exit 3
fi
if [ "$NEW_VERSION" != "$LATEST_VERSION" ]; then
    warn "Running ${NEW_VERSION}, but ${LATEST_VERSION} is the announced release."
fi

# ── Success ───────────────────────────────────────────────────────────────────

ELAPSED=$(( $(date +%s) - START_TIME ))
HOST_IP=$(detect_ip)

draw_box "O.D.I.N. updated!" \
    "Version|${CURRENT_VERSION} → ${NEW_VERSION}" \
    "URL|http://${HOST_IP}:${ODIN_HTTP_PORT}" \
    "Changelog|github.com/HughKantsime/runsodin/releases"

if [ -n "$copy_path" ]; then
    dim "Database copy kept at $copy_path. Run ./update.sh --rollback to go back."
fi

printf "\n  ${DIM}Updated in %s seconds.${RESET}\n\n" "$ELAPSED"
