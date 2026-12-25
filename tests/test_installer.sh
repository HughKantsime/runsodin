#!/usr/bin/env bash
# ============================================================================
# O.D.I.N. Installer & Updater Test Suite
#
# Tests the install.sh and update.sh scripts end-to-end.
#
# Usage:
#   bash tests/test_installer.sh              # all tests
#   bash tests/test_installer.sh --unit       # unit tests only (no Docker)
#   bash tests/test_installer.sh --integration # integration tests (needs Docker + network)
#
# Requirements:
#   - Docker (for integration tests)
#   - curl (for integration tests)
#   - No containers named 'odin' running (integration tests will manage lifecycle)
# ============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
INSTALL_SH="$REPO_DIR/install/install.sh"
UPDATE_SH="$REPO_DIR/install/update.sh"

# ─── Test Framework ────────────────────────────────────────────────────────────

PASS=0
FAIL=0
SKIP=0
FAILURES=()
MODE="all"

for arg in "$@"; do
    case "$arg" in
        --unit) MODE="unit" ;;
        --integration) MODE="integration" ;;
    esac
done

RED=$'\033[31m'
GREEN=$'\033[32m'
YELLOW=$'\033[33m'
CYAN=$'\033[36m'
DIM=$'\033[2m'
BOLD=$'\033[1m'
RESET=$'\033[0m'

pass() {
    PASS=$(( PASS + 1 ))
    printf "  ${GREEN}✓${RESET} %s\n" "$1"
}

fail() {
    FAIL=$(( FAIL + 1 ))
    FAILURES+=("$1: $2")
    printf "  ${RED}✗${RESET} %s\n" "$1"
    printf "    ${DIM}%s${RESET}\n" "$2"
}

skip() {
    SKIP=$(( SKIP + 1 ))
    printf "  ${YELLOW}⊘${RESET} %s ${DIM}(skipped)${RESET}\n" "$1"
}

section() {
    printf "\n${BOLD}${CYAN}━━━ %s ━━━${RESET}\n" "$1"
}

# ─── Temp Directory ────────────────────────────────────────────────────────────

TMPDIR_TEST=$(mktemp -d /tmp/odin-test-XXXXXX)
cleanup_test() {
    rm -rf "$TMPDIR_TEST"
}
trap cleanup_test EXIT

# ─── Source helpers from install.sh ────────────────────────────────────────────
# Extract pure functions for unit testing without running the full script.

extract_functions() {
    # Create a sourceable file with just the functions we need to test
    cat > "$TMPDIR_TEST/functions.sh" << 'EXTRACT'
# Stub out TTY detection
IS_TTY=false
CYAN="" BOLD="" GREEN="" RED="" YELLOW="" DIM="" RESET=""
SPINNER_PID=""

ok()   { printf "  ✓ %s\n" "$*"; }
err()  { printf "  ✗ %s\n" "$*" >&2; }
warn() { printf "  ! %s\n" "$*"; }
dim()  { printf "    %s\n" "$*"; }

spin_start() { :; }
spin_stop()  { :; }
EXTRACT

    # Extract detect_ip, detect_timezone, check_port from install.sh
    sed -n '/^detect_ip()/,/^}/p' "$INSTALL_SH" >> "$TMPDIR_TEST/functions.sh"
    sed -n '/^detect_timezone()/,/^}/p' "$INSTALL_SH" >> "$TMPDIR_TEST/functions.sh"
    sed -n '/^check_port()/,/^}/p' "$INSTALL_SH" >> "$TMPDIR_TEST/functions.sh"
    sed -n '/^draw_box()/,/^}/p' "$INSTALL_SH" >> "$TMPDIR_TEST/functions.sh"
    # prompt function
    sed -n '/^prompt()/,/^}/p' "$INSTALL_SH" >> "$TMPDIR_TEST/functions.sh"
}

extract_functions

# ============================================================================
# UNIT TESTS
# ============================================================================

if [ "$MODE" = "all" ] || [ "$MODE" = "unit" ]; then

section "Syntax Validation"

if bash -n "$INSTALL_SH" 2>/dev/null; then
    pass "install.sh syntax valid"
else
    fail "install.sh syntax valid" "bash -n failed"
fi

if bash -n "$UPDATE_SH" 2>/dev/null; then
    pass "update.sh syntax valid"
else
    fail "update.sh syntax valid" "bash -n failed"
fi

# ── Shellcheck (if available) ──────────────────────────────────────────────

section "Static Analysis"

if command -v shellcheck &>/dev/null; then
    sc_out=$(shellcheck -S warning "$INSTALL_SH" 2>&1 || true)
    if [ -z "$sc_out" ]; then
        pass "install.sh shellcheck clean"
    else
        # Count issues, allow informational
        issue_count=$(echo "$sc_out" | grep -c "^In " || true)
        fail "install.sh shellcheck" "$issue_count issue(s) found"
    fi

    sc_out=$(shellcheck -S warning "$UPDATE_SH" 2>&1 || true)
    if [ -z "$sc_out" ]; then
        pass "update.sh shellcheck clean"
    else
        issue_count=$(echo "$sc_out" | grep -c "^In " || true)
        fail "update.sh shellcheck" "$issue_count issue(s) found"
    fi
else
    skip "shellcheck (not installed)"
fi

# ── Script Structure ───────────────────────────────────────────────────────

section "Script Structure"

# Shebang
if head -1 "$INSTALL_SH" | grep -q '#!/usr/bin/env bash'; then
    pass "install.sh has correct shebang"
else
    fail "install.sh shebang" "Expected #!/usr/bin/env bash"
fi

if head -1 "$UPDATE_SH" | grep -q '#!/usr/bin/env bash'; then
    pass "update.sh has correct shebang"
else
    fail "update.sh shebang" "Expected #!/usr/bin/env bash"
fi

# set -euo pipefail
if grep -q 'set -euo pipefail' "$INSTALL_SH"; then
    pass "install.sh uses strict mode"
else
    fail "install.sh strict mode" "Missing set -euo pipefail"
fi

if grep -q 'set -euo pipefail' "$UPDATE_SH"; then
    pass "update.sh uses strict mode"
else
    fail "update.sh strict mode" "Missing set -euo pipefail"
fi

# EXIT trap
if grep -q 'trap cleanup EXIT' "$INSTALL_SH"; then
    pass "install.sh has EXIT trap"
else
    fail "install.sh EXIT trap" "Missing trap cleanup EXIT"
fi

if grep -q 'trap cleanup EXIT' "$UPDATE_SH"; then
    pass "update.sh has EXIT trap"
else
    fail "update.sh EXIT trap" "Missing trap cleanup EXIT"
fi

# INT trap
if grep -q "trap.*INT" "$INSTALL_SH"; then
    pass "install.sh has INT trap"
else
    fail "install.sh INT trap" "Missing SIGINT handler"
fi

if grep -q "trap.*INT" "$UPDATE_SH"; then
    pass "update.sh has INT trap"
else
    fail "update.sh INT trap" "Missing SIGINT handler"
fi

# Executable
if [ -x "$INSTALL_SH" ]; then
    pass "install.sh is executable"
else
    fail "install.sh executable" "Missing +x permission"
fi

if [ -x "$UPDATE_SH" ]; then
    pass "update.sh is executable"
else
    fail "update.sh executable" "Missing +x permission"
fi

# ── Security Checks ───────────────────────────────────────────────────────

section "Security"

# No eval
if grep -q '\beval\b' "$INSTALL_SH"; then
    fail "install.sh no eval" "Found eval — use printf -v instead"
else
    pass "install.sh no eval"
fi

if grep -q '\beval\b' "$UPDATE_SH"; then
    fail "update.sh no eval" "Found eval — use printf -v instead"
else
    pass "update.sh no eval"
fi

# .env permissions
if grep -q 'chmod 600.*\.env' "$INSTALL_SH"; then
    pass "install.sh sets .env to 600"
else
    fail "install.sh .env permissions" "Missing chmod 600 on .env file"
fi

# HTTPS for all remote URLs (exclude localhost/LAN/template refs)
install_urls=$(grep -oE 'https?://[^ "]+' "$INSTALL_SH" | grep -v '^https://' | grep -vE 'localhost|127\.0\.0\.\|0\.0\.0\.0|\$\{' || true)
if [ -z "$install_urls" ]; then
    pass "install.sh uses HTTPS for all remote URLs"
else
    fail "install.sh HTTPS" "Found non-HTTPS remote URLs: $install_urls"
fi

update_urls=$(grep -oE 'https?://[^ "]+' "$UPDATE_SH" | grep -v '^https://' | grep -vE 'localhost|127\.0\.0\.\|0\.0\.0\.0|\$\{' || true)
if [ -z "$update_urls" ]; then
    pass "update.sh uses HTTPS for all remote URLs"
else
    fail "update.sh HTTPS" "Found non-HTTPS remote URLs: $update_urls"
fi

# No hardcoded secrets
for script in "$INSTALL_SH" "$UPDATE_SH"; do
    name=$(basename "$script")
    if matches=$(grep -iE '(password|secret|token)\s*=' "$script" | grep -vE '(JWT_SECRET_KEY|ENCRYPTION_KEY|API_KEY).*\$\{' | grep -vc '^\s*#') && (( matches > 0 )); then
        fail "$name no hardcoded secrets" "Found potential hardcoded credentials"
    else
        pass "$name no hardcoded secrets"
    fi
done

# ── Function Unit Tests ───────────────────────────────────────────────────

section "Function: detect_ip"

ip_result=$(bash -c "source '$TMPDIR_TEST/functions.sh'; detect_ip")
if [[ "$ip_result" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] || [ "$ip_result" = "localhost" ]; then
    pass "detect_ip returns valid IP or localhost ($ip_result)"
else
    fail "detect_ip return value" "Got: $ip_result"
fi

section "Function: detect_timezone"

tz_result=$(bash -c "source '$TMPDIR_TEST/functions.sh'; detect_timezone")
if [ -n "$tz_result" ]; then
    pass "detect_timezone returns non-empty ($tz_result)"
else
    fail "detect_timezone return value" "Got empty string"
fi

section "Function: check_port"

# Port that's definitely free
free_port=59999
if bash -c "source '$TMPDIR_TEST/functions.sh'; check_port $free_port"; then
    pass "check_port returns 0 for free port $free_port"
else
    fail "check_port free port" "Returned non-zero for port $free_port"
fi

# An early match must not close the pipe while ss is still writing.
cat > "$TMPDIR_TEST/ss" <<'STUB'
#!/bin/sh
exec awk 'BEGIN {
    print "LISTEN 0 128 0.0.0.0:59998 0.0.0.0:*"
    for (i = 0; i < 200000; i++) print "LISTEN 0 128 0.0.0.0:80 0.0.0.0:*"
}'
STUB
chmod +x "$TMPDIR_TEST/ss"
port_status=0
# The marker proves the functions loaded: only check_port's own answer may pass.
# shellcheck disable=SC2016
port_out=$(PATH="$TMPDIR_TEST:$PATH" bash -euo pipefail -c 'source "$1"; echo functions-loaded; check_port 59998' _ "$TMPDIR_TEST/functions.sh" 2>/dev/null) || port_status=$?
if [ "$port_status" -eq 1 ] && [ "${port_out%%$'\n'*}" = "functions-loaded" ]; then
    pass "check_port detects a busy port at the start of a long ss listing"
else
    fail "check_port busy port" "Expected exit 1, got $port_status"
fi

section "Function: prompt (non-TTY mode)"

# In non-TTY mode, should use default
prompt_result=$(bash -c "
    source '$TMPDIR_TEST/functions.sh'
    IS_TTY=false
    prompt 'Test' 'default_val' RESULT
    echo \"\$RESULT\"
" < /dev/null 2>&1)
if [ "$prompt_result" = "default_val" ]; then
    pass "prompt uses default in non-TTY mode"
else
    fail "prompt non-TTY default" "Expected 'default_val', got '$prompt_result'"
fi

section "Function: draw_box"

box_output=$(bash -c "source '$TMPDIR_TEST/functions.sh'; draw_box 'Test Title' 'Key|Value'" 2>&1)
if [[ "$box_output" == *"Test Title"* && "$box_output" == *"Value"* ]]; then
    pass "draw_box renders title and content"
else
    fail "draw_box rendering" "Missing title or content in output"
fi

if [[ "$box_output" == *'╔'* && "$box_output" == *'╚'* ]]; then
    pass "draw_box has box-drawing characters"
else
    fail "draw_box characters" "Missing box-drawing characters"
fi

# ── Non-TTY / Pipe Mode ───────────────────────────────────────────────────

section "Non-TTY Mode"

# Verify color stripping when piped
# No input pipe: the inner bash never reads stdin, so `echo | bash` could SIGPIPE the echo
# under load and, with pipefail, kill this whole script with exit 141. $(...) already
# makes stdout a pipe, which is what this check is about.
color_check=$(bash -c '
    if [ -t 1 ] && [ -t 2 ]; then echo "tty"; else echo "pipe"; fi
' </dev/null)
if [ "$color_check" = "pipe" ]; then
    pass "TTY detection works (pipe mode detected)"
else
    fail "TTY detection" "Expected pipe mode, got: $color_check"
fi

# Verify install.sh runs in non-TTY through every prompt without blocking.
# stdin stays open with nothing to read, so a prompt reading it would hang rather than
# see EOF. The docker stub passes preflight and refuses the image pull, which is the
# first step after configuration: this is hermetic, and nothing is pulled or started.
nontty_dir="$TMPDIR_TEST/nontty"
mkdir -p "$nontty_dir/bin" "$nontty_dir/cwd"
cat > "$nontty_dir/bin/docker" <<'STUB'
#!/bin/sh
echo "$*" >> "$DOCKER_STUB_LOG"
case "$*" in
    "version --format {{.Server.Version}}") echo 29.0.0 ;;
    "compose version") echo "Docker Compose version v5.0.0" ;;
    "compose version --short") echo 5.0.0 ;;
    pull*) exit 1 ;;
    *) exit 1 ;;
esac
STUB
printf '#!/bin/sh\nexit 1\n' > "$nontty_dir/bin/curl"
chmod +x "$nontty_dir/bin/docker" "$nontty_dir/bin/curl"
mkfifo "$nontty_dir/stdin"
sleep 60 > "$nontty_dir/stdin" &
nontty_stdin_pid=$!
(
    cd "$nontty_dir/cwd"
    # Free high ports, local sources, no network: only the prompts are under test.
    exec env PATH="$nontty_dir/bin:$PATH" DOCKER_STUB_LOG="$nontty_dir/docker.log" \
        ODIN_SKIP_PUBLIC_CHECK=1 ODIN_HTTP_PORT=59180 ODIN_GO2RTC_PORT=59181 ODIN_WEBRTC_PORT=59182 \
        ODIN_COMPOSE_SOURCE="$REPO_DIR/install/docker-compose.yml" ODIN_UPDATE_SOURCE="$UPDATE_SH" \
        bash "$INSTALL_SH"
) < "$nontty_dir/stdin" > "$nontty_dir/output" 2>&1 &
nontty_pid=$!
nontty_waited=0
while kill -0 "$nontty_pid" 2>/dev/null && [ "$nontty_waited" -lt 120 ]; do
    sleep 0.25
    nontty_waited=$(( nontty_waited + 1 ))
done
nontty_hung=0
if kill -0 "$nontty_pid" 2>/dev/null; then
    nontty_hung=1
    kill "$nontty_pid" 2>/dev/null || true
fi
wait "$nontty_pid" 2>/dev/null || true
kill "$nontty_stdin_pid" 2>/dev/null || true
wait "$nontty_stdin_pid" 2>/dev/null || true
if [ "$nontty_hung" = 1 ]; then
    fail "install.sh non-TTY hangs" "Script hung (timeout) — likely blocking on a prompt"
elif ! grep -q "Configuration" "$nontty_dir/output" \
    || ! grep -q "Failed to pull" "$nontty_dir/output" \
    || ! grep -q "^pull " "$nontty_dir/docker.log" \
    || ! grep -q "^ODIN_HOST_IP=." "$nontty_dir/cwd/odin/.env" \
    || ! grep -q "^TZ=." "$nontty_dir/cwd/odin/.env"; then
    fail "install.sh non-TTY" "Did not reach the image pull with prompt defaults: $(tail -3 "$nontty_dir/output" | tr '\n' ' ')"
elif grep -qE "^(compose (up|create)|run|start) " "$nontty_dir/docker.log"; then
    fail "install.sh non-TTY" "The stubbed run tried to start something: $(tr '\n' ' ' < "$nontty_dir/docker.log")"
else
    pass "install.sh runs in non-TTY without hanging"
fi

# ── Version Consistency ───────────────────────────────────────────────────

section "Version Consistency"

version_file=$(cat "$REPO_DIR/VERSION" 2>/dev/null | tr -d '[:space:]')
install_version=$(grep -m1 '^ODIN_VERSION=' "$INSTALL_SH" | cut -d'"' -f2)

if [ "$version_file" = "$install_version" ]; then
    pass "install.sh ODIN_VERSION matches VERSION file ($version_file)"
else
    fail "install.sh version mismatch" "VERSION=$version_file, install.sh=$install_version"
fi

# ── Image Reference Consistency ───────────────────────────────────────────

section "Image References"

install_image=$(grep -m1 '^ODIN_IMAGE=' "$INSTALL_SH" | cut -d'"' -f2)
update_image=$(grep '^ODIN_IMAGE=' "$UPDATE_SH" | head -1 | cut -d'"' -f2)
compose_image=$(grep -m1 'image:' "$REPO_DIR/install/docker-compose.yml" | awk '{print $2}')

if [ "$install_image" = "$update_image" ]; then
    pass "install.sh and update.sh reference same image ($install_image)"
else
    fail "image mismatch" "install=$install_image, update=$update_image"
fi

if [ "$install_image" = "$compose_image" ]; then
    pass "scripts and docker-compose.yml reference same image"
else
    fail "compose image mismatch" "scripts=$install_image, compose=$compose_image"
fi

# ── Repo URL Consistency ──────────────────────────────────────────────────

section "Repository URLs"

install_repo=$(grep '^ODIN_REPO=' "$INSTALL_SH" | head -1 | cut -d'"' -f2)
update_repo=$(grep '^ODIN_REPO=' "$UPDATE_SH" | head -1 | cut -d'"' -f2)

if [ "$install_repo" = "$update_repo" ]; then
    pass "install.sh and update.sh use same repo URL"
else
    fail "repo URL mismatch" "install=$install_repo, update=$update_repo"
fi

# ── Self-Update Mechanism ─────────────────────────────────────────────────

section "Update Script Features"

if grep -q 'ODIN_SELF_UPDATED' "$UPDATE_SH"; then
    pass "update.sh has self-update mechanism"
else
    fail "update.sh self-update" "Missing ODIN_SELF_UPDATED logic"
fi

if grep -q '\-\-force' "$UPDATE_SH"; then
    pass "update.sh supports --force flag"
else
    fail "update.sh --force" "Missing --force support"
fi

# The restart must use the absolute path resolved before the script cd's into its own
# directory; a relative "$0" no longer resolves after the cd (F22-22.4-02).
if grep -q 'SELF="\${SELF_DIR}/' "$UPDATE_SH" && grep -q 'exec bash "\$SELF"' "$UPDATE_SH" \
    && ! grep -Eq '(cp|diff -q|exec)[^#]*"\$0"' "$UPDATE_SH"; then
    pass "update.sh exec's itself after self-update"
else
    fail "update.sh exec self" "Missing absolute-path exec for self-update restart"
fi

if grep -q 'Rollback' "$UPDATE_SH"; then
    pass "update.sh provides rollback instructions on failure"
else
    fail "update.sh rollback" "No rollback instructions found"
fi

# ── Compose File Validation ───────────────────────────────────────────────

section "Docker Compose File"

compose_file="$REPO_DIR/install/docker-compose.yml"

if grep -q 'http://localhost:8000/health/ready' "$compose_file"; then
    pass "docker-compose.yml has database-backed readiness healthcheck"
else
    fail "compose healthcheck" "Missing /health/ready healthcheck configuration"
fi

if grep -q 'restart: unless-stopped' "$compose_file"; then
    pass "docker-compose.yml has restart policy"
else
    fail "compose restart" "Missing restart policy"
fi

for mapping in '${ODIN_HTTP_PORT:-8000}:8000' '${ODIN_WEBRTC_PORT:-8555}:8555'; do
    if grep -Fq "$mapping" "$compose_file"; then
        pass "docker-compose.yml exposes parameterized mapping $mapping"
    else
        fail "compose port mapping" "Mapping $mapping not exposed"
    fi
done

# go2rtc's API (1984) listens on loopback inside the container and is never published.
if grep -Eq '^[[:space:]]*-[[:space:]]*"?[^#]*:1984"?' "$compose_file"; then
    fail "compose go2rtc API" "docker-compose.yml publishes go2rtc's API port 1984"
else
    pass "docker-compose.yml does not publish go2rtc's API port 1984"
fi

if grep -Fq '${ODIN_DATA_PATH:-./odin-data}:/data' "$compose_file"; then
    pass "docker-compose.yml mounts data volume"
else
    fail "compose volume" "Missing /data volume mount"
fi

fi # end unit tests

# ============================================================================
# INTEGRATION TESTS
# ============================================================================

if [ "$MODE" = "all" ] || [ "$MODE" = "integration" ]; then

section "Integration: Prerequisites"

if ! command -v docker &>/dev/null; then
    skip "Docker not available — skipping all integration tests"
else
if ! docker info &>/dev/null 2>&1; then
    skip "Docker daemon not running — skipping all integration tests"
else

# Check if odin container already exists
if container_names=$(docker ps -a --format '{{.Names}}') && grep -qx 'odin' <<<"$container_names"; then
    skip "Container 'odin' already exists — skipping integration tests to avoid disruption"
else

section "Integration: Fresh Install"

INTEGRATION_DIR="$TMPDIR_TEST/integration"
mkdir -p "$INTEGRATION_DIR"
cd "$INTEGRATION_DIR"

# Run installer in non-interactive mode (will use auto-detected defaults)
install_output=$(bash "$INSTALL_SH" < /dev/null 2>&1) || install_exit=$?
install_exit=${install_exit:-0}

if [ $install_exit -eq 0 ]; then
    pass "install.sh exits 0"
else
    fail "install.sh exit code" "Exited with $install_exit"
    echo "$install_output" | tail -20
fi

# Verify created files
if [ -f "$INTEGRATION_DIR/odin/docker-compose.yml" ]; then
    pass "docker-compose.yml downloaded"
else
    fail "docker-compose.yml missing" "Not found at odin/docker-compose.yml"
fi

if [ -f "$INTEGRATION_DIR/odin/update.sh" ] && [ -x "$INTEGRATION_DIR/odin/update.sh" ]; then
    pass "update.sh downloaded and executable"
else
    fail "update.sh missing/not executable" "Check odin/update.sh"
fi

if [ -f "$INTEGRATION_DIR/odin/.env" ]; then
    pass ".env file created"

    # Verify .env permissions
    env_perms=$(stat -c '%a' "$INTEGRATION_DIR/odin/.env" 2>/dev/null || stat -f '%Lp' "$INTEGRATION_DIR/odin/.env" 2>/dev/null)
    if [ "$env_perms" = "600" ]; then
        pass ".env has restrictive permissions (600)"
    else
        fail ".env permissions" "Expected 600, got $env_perms"
    fi

    # Verify .env contents
    if grep -q 'ODIN_HOST_IP=' "$INTEGRATION_DIR/odin/.env"; then
        pass ".env contains ODIN_HOST_IP"
    else
        fail ".env ODIN_HOST_IP" "Missing ODIN_HOST_IP"
    fi

    if grep -q 'CORS_ORIGINS=' "$INTEGRATION_DIR/odin/.env"; then
        pass ".env contains CORS_ORIGINS"
    else
        fail ".env CORS_ORIGINS" "Missing CORS_ORIGINS"
    fi

    if grep -q 'TZ=' "$INTEGRATION_DIR/odin/.env"; then
        pass ".env contains TZ"
    else
        fail ".env TZ" "Missing TZ"
    fi
else
    fail ".env missing" "Not found at odin/.env"
fi

# Check container is running
if container_names=$(docker ps --format '{{.Names}}') && grep -qx 'odin' <<<"$container_names"; then
    pass "odin container is running"

    # Wait for healthy
    healthy=false
    for i in $(seq 1 90); do
        health=$(docker inspect --format='{{.State.Health.Status}}' odin 2>/dev/null || echo "starting")
        if [ "$health" = "healthy" ]; then
            healthy=true
            break
        fi
        sleep 1
    done

    if [ "$healthy" = true ]; then
        pass "container reached healthy state"
    else
        fail "container health" "Did not become healthy within 90s (status: $health)"
    fi

    # API readiness check
    readiness_json=$(curl -sf http://localhost:8000/health/ready 2>/dev/null || true)
    if grep -Eq '"ready"[[:space:]]*:[[:space:]]*true' <<<"$readiness_json"; then
        pass "API /health/ready returns ready=true"
    else
        fail "API readiness" "curl to /health/ready did not return ready=true"
    fi

    # Version endpoint
    api_version=$(curl -sf http://localhost:8000/api/version 2>/dev/null | python3 -c "import sys,json; print(json.load(sys.stdin).get('version',''))" 2>/dev/null || echo "")
    if [ -n "$api_version" ]; then
        pass "API /api/version responds ($api_version)"
    else
        skip "API /api/version (endpoint may not exist)"
    fi

    # ── Update: Already Current ────────────────────────────────────────

    section "Integration: Update (already current)"

    cd "$INTEGRATION_DIR/odin"
    update_output=$(bash update.sh 2>&1) || update_exit=$?
    update_exit=${update_exit:-0}

    if grep -qi "up to date\|Already" <<<"$update_output"; then
        pass "update.sh detects already current"
    else
        # Might pull anyway if version detection differs
        skip "update.sh already-current detection (version mismatch between local and remote)"
    fi

    # ── Update: --force ────────────────────────────────────────────────

    section "Integration: Update --force"

    force_output=$(bash update.sh --force 2>&1) || force_exit=$?
    force_exit=${force_exit:-0}

    if [ $force_exit -eq 0 ]; then
        pass "update.sh --force exits 0"
    else
        fail "update.sh --force exit code" "Exited with $force_exit"
    fi

    if grep -qi "Pulled\|updated\|Force" <<<"$force_output"; then
        pass "update.sh --force pulled image"
    else
        fail "update.sh --force pull" "Expected pull output"
    fi

    # Verify still ready after update
    sleep 5
    readiness_json=$(curl -sf http://localhost:8000/health/ready 2>/dev/null || true)
    if grep -Eq '"ready"[[:space:]]*:[[:space:]]*true' <<<"$readiness_json"; then
        pass "API ready after update"
    else
        # Give it more time
        sleep 15
        readiness_json=$(curl -sf http://localhost:8000/health/ready 2>/dev/null || true)
        if grep -Eq '"ready"[[:space:]]*:[[:space:]]*true' <<<"$readiness_json"; then
            pass "API ready after update (slow start)"
        else
            fail "API readiness after update" "Not ready after update"
        fi
    fi

    # ── Cleanup ────────────────────────────────────────────────────────

    section "Integration: Cleanup"

    cd "$INTEGRATION_DIR"
    docker compose -f "$INTEGRATION_DIR/odin/docker-compose.yml" down -v 2>/dev/null && \
        pass "container cleaned up" || \
        fail "cleanup" "docker compose down failed"

else
    fail "container not running" "odin container not found in docker ps"
    skip "all container-dependent integration tests"
fi

fi # odin not already running
fi # docker daemon
fi # docker command
fi # integration mode

# ============================================================================
# Summary
# ============================================================================

TOTAL_TESTS=$(( PASS + FAIL + SKIP ))

printf "\n${BOLD}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${RESET}\n"
printf "${BOLD}Results:${RESET} %s tests\n" "$TOTAL_TESTS"
printf "  ${GREEN}✓ %s passed${RESET}\n" "$PASS"
if [ "$FAIL" -gt 0 ]; then
    printf "  ${RED}✗ %s failed${RESET}\n" "$FAIL"
fi
if [ "$SKIP" -gt 0 ]; then
    printf "  ${YELLOW}⊘ %s skipped${RESET}\n" "$SKIP"
fi

if [ "$FAIL" -gt 0 ]; then
    printf "\n${RED}Failures:${RESET}\n"
    for f in "${FAILURES[@]}"; do
        printf "  ${RED}•${RESET} %s\n" "$f"
    done
    printf "\n"
    exit 1
fi

printf "\n${GREEN}All tests passed.${RESET}\n\n"
exit 0
