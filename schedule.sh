#!/bin/bash
# ═══════════════════════════════════════════════════════
#  Life Management Tool — Schedule Manager
#
#  Manages a macOS launchd job that runs life_manager.py
#  automatically every morning.
#
#  Usage:
#    ./schedule.sh install    — Enable daily automatic runs
#    ./schedule.sh uninstall  — Remove the daily schedule
#    ./schedule.sh status     — Check if scheduled job is running
#    ./schedule.sh run        — Run immediately (manual trigger)
# ═══════════════════════════════════════════════════════

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Use the system Python explicitly — avoids picking up Xcode's sandboxed Python,
# which can't open files outside Xcode's scope when launched via launchd.
PYTHON=/usr/bin/python3
PLIST_NAME="com.$(whoami).life-manager.daily"
PLIST_PATH="$HOME/Library/LaunchAgents/$PLIST_NAME.plist"
LOG_DIR="$SCRIPT_DIR/logs"
COMMAND="$1"

# ── CONFIGURE YOUR SCHEDULE ──────────────────────────────────────────────────
# Set the hour and minute you want the tool to run each morning (24-hour format)
SCHEDULE_HOUR=7
SCHEDULE_MINUTE=30

# Set your email address to receive the daily summary (leave empty to disable)
USER_EMAIL=""
# ─────────────────────────────────────────────────────────────────────────────

# Detect shell config for API key
SHELL_CONFIG="$HOME/.zshrc"
[[ "$SHELL" == *"bash"* ]] && SHELL_CONFIG="$HOME/.bash_profile"

print_header() {
    echo ""
    echo "╔══════════════════════════════════════════╗"
    echo "║   Life Management Tool — Scheduler       ║"
    echo "╚══════════════════════════════════════════╝"
    echo ""
}

install_schedule() {
    print_header
    echo "Installing daily ${SCHEDULE_HOUR}:$(printf '%02d' $SCHEDULE_MINUTE) schedule..."
    echo ""

    # Prompt for email if not set
    if [[ -z "$USER_EMAIL" ]]; then
        read -r -p "   Enter your email address for daily summaries (or press Enter to skip): " USER_EMAIL
    fi

    mkdir -p "$LOG_DIR"
    mkdir -p "$HOME/Library/LaunchAgents"

    # Get the API key from shell config
    API_KEY=$(grep "ANTHROPIC_API_KEY" "$SHELL_CONFIG" 2>/dev/null | grep -oP '(?<=")[^"]+' | head -1)
    if [[ -z "$API_KEY" ]]; then
        API_KEY="${ANTHROPIC_API_KEY:-}"
    fi

    # Build the command string that bash -c will execute.
    EMAIL_FLAG=""
    [[ -n "$USER_EMAIL" ]] && EMAIL_FLAG="--email ${USER_EMAIL}"

    CMD="source ~/.zshrc 2>/dev/null; source ~/.bash_profile 2>/dev/null; /usr/bin/python3 \"${SCRIPT_DIR}/life_manager.py\" --days 1 --all-notes --yes ${EMAIL_FLAG}"

    cat > "$PLIST_PATH" << PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
    "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>${PLIST_NAME}</string>

    <!-- Use /bin/bash -l -c so the job runs in a login shell that loads
         ~/.zshrc (and therefore ANTHROPIC_API_KEY) automatically.
         /bin/bash is a system binary with broad file-system access,
         avoiding the sandbox restrictions that affect Xcode's python3. -->
    <key>ProgramArguments</key>
    <array>
        <string>/bin/bash</string>
        <string>-l</string>
        <string>-c</string>
        <string>${CMD}</string>
    </array>

    <key>EnvironmentVariables</key>
    <dict>
        <key>ANTHROPIC_API_KEY</key>
        <string>${API_KEY}</string>
        <key>HOME</key>
        <string>${HOME}</string>
        <key>PATH</key>
        <string>/usr/local/bin:/usr/bin:/bin:/opt/homebrew/bin</string>
    </dict>

    <key>WorkingDirectory</key>
    <string>${SCRIPT_DIR}</string>

    <key>StartCalendarInterval</key>
    <dict>
        <key>Hour</key>
        <integer>${SCHEDULE_HOUR}</integer>
        <key>Minute</key>
        <integer>${SCHEDULE_MINUTE}</integer>
    </dict>

    <key>StandardOutPath</key>
    <string>${LOG_DIR}/life_manager.log</string>

    <key>StandardErrorPath</key>
    <string>${LOG_DIR}/life_manager_error.log</string>

    <key>RunAtLoad</key>
    <false/>
</dict>
</plist>
PLIST

    # Load using bootstrap gui/ — attaches to the user's GUI session so the job
    # has the same Automation access (Notes, Calendar, Reminders) as interactive apps.
    launchctl bootout gui/$(id -u) "$PLIST_PATH" 2>/dev/null || true
    launchctl bootstrap gui/$(id -u) "$PLIST_PATH"

    echo "✅  Daily schedule installed!"
    echo ""
    echo "   Runs every day at ${SCHEDULE_HOUR}:$(printf '%02d' $SCHEDULE_MINUTE) (looking back 1 day, fully automated)"
    [[ -n "$USER_EMAIL" ]] && echo "   Summary email → ${USER_EMAIL}"
    echo "   Logs: $LOG_DIR/life_manager.log"
    echo ""
    echo "   To check status:   ./schedule.sh status"
    echo "   To run now:        ./schedule.sh run"
    echo "   To uninstall:      ./schedule.sh uninstall"
    echo ""
}

uninstall_schedule() {
    print_header
    echo "Removing daily schedule..."

    if [[ -f "$PLIST_PATH" ]]; then
        launchctl bootout gui/$(id -u) "$PLIST_PATH" 2>/dev/null || true
        rm -f "$PLIST_PATH"
        echo "✅  Schedule removed."
    else
        echo "   No schedule found (already uninstalled)."
    fi
    echo ""
}

check_status() {
    print_header
    echo "Schedule status:"
    echo ""

    if [[ -f "$PLIST_PATH" ]]; then
        echo "   ✓ Scheduled job is INSTALLED"
        echo "   ✓ Runs daily at ${SCHEDULE_HOUR}:$(printf '%02d' $SCHEDULE_MINUTE)"
        echo "   Plist: $PLIST_PATH"

        if launchctl list | grep -q "$PLIST_NAME"; then
            echo "   ✓ Currently LOADED by launchd"
        else
            echo "   ⚠️  Installed but NOT loaded"
            echo "      Run: launchctl bootstrap gui/\$(id -u) $PLIST_PATH"
        fi
    else
        echo "   ✗ No schedule installed"
        echo "   Run './schedule.sh install' to enable daily runs"
    fi

    echo ""
    if [[ -f "$LOG_DIR/life_manager.log" ]]; then
        echo "   Last run output (last 20 lines):"
        echo "   ─────────────────────────────"
        tail -20 "$LOG_DIR/life_manager.log" | sed 's/^/   /'
    else
        echo "   No logs yet (tool hasn't run automatically yet)"
    fi
    echo ""
}

run_now() {
    print_header
    echo "Running Life Manager now..."
    echo ""
    source "$SHELL_CONFIG" 2>/dev/null || true
    $PYTHON "$SCRIPT_DIR/life_manager.py" "$@"
}

case "$COMMAND" in
    install)
        install_schedule
        ;;
    uninstall)
        uninstall_schedule
        ;;
    status)
        check_status
        ;;
    run)
        run_now "${@:2}"
        ;;
    *)
        print_header
        echo "Usage: ./schedule.sh [install|uninstall|status|run]"
        echo ""
        echo "  install    — Enable daily automatic run"
        echo "  uninstall  — Remove the daily schedule"
        echo "  status     — Check schedule and view recent logs"
        echo "  run        — Run the tool right now"
        echo ""
        echo "Examples:"
        echo "  ./schedule.sh install"
        echo "  ./schedule.sh run --days 7 --dry-run"
        echo ""
        ;;
esac
