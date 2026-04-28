#!/bin/bash
# Run this in Terminal to diagnose screenshot issues:
#   bash diagnose_screenshot.sh

echo ""
echo "╔══════════════════════════════════════════╗"
echo "║   Screenshot Diagnostic                  ║"
echo "╚══════════════════════════════════════════╝"
echo ""

# ── Step 1: Open the first available Note ───────────────────
echo "1️⃣  Opening a note in Notes..."
RESULT=$(osascript << 'APPL'
tell application "Notes"
    activate
    set allNotes to every note
    if (count of allNotes) > 0 then
        set firstNote to item 1 of allNotes
        show firstNote
        return "ok:" & (name of firstNote)
    else
        return "no_notes"
    end if
end tell
APPL)
echo "   Result: $RESULT"

if [[ "$RESULT" == no_notes* ]]; then
    echo "   ❌ No notes found in Notes app."
    exit 1
fi
echo "   ✓ Notes opened successfully."
sleep 2.5

# ── Step 2: Read window bounds via System Events ─────────────
echo ""
echo "2️⃣  Reading Notes window bounds via System Events..."
BOUNDS=$(osascript << 'APPL'
tell application "System Events"
    tell process "Notes"
        if (count of windows) > 0 then
            set w to front window
            set p to position of w
            set s to size of w
            return ((item 1 of p) as string) & "," & ((item 2 of p) as string) & "," & ((item 1 of s) as string) & "," & ((item 2 of s) as string)
        else
            return "no_window"
        end if
    end tell
end tell
APPL)
echo "   Result: $BOUNDS"

if [[ "$BOUNDS" == no_window* ]]; then
    echo "   ❌ System Events cannot see the Notes window."
    echo "      → Make sure Terminal has Accessibility access:"
    echo "        System Settings → Privacy & Security → Accessibility → Terminal ✓"
    exit 1
fi
echo "   ✓ Window bounds: $BOUNDS"

# ── Step 3: screencapture full screen ───────────────────────
echo ""
echo "3️⃣  Testing screencapture (full screen)..."
screencapture -x /tmp/lmt_test_fullscreen.png 2>&1
if [ ! -f /tmp/lmt_test_fullscreen.png ]; then
    echo "   ❌ screencapture failed to create the file."
    echo "      → Grant Terminal Screen Recording access:"
    echo "        System Settings → Privacy & Security → Screen Recording → Terminal ✓"
    exit 1
fi
SIZE=$(wc -c < /tmp/lmt_test_fullscreen.png | tr -d ' ')
echo "   File created: $SIZE bytes"
if [ "$SIZE" -lt 10000 ]; then
    echo "   ❌ File is too small ($SIZE bytes) — Screen Recording permission likely missing."
    echo "      → System Settings → Privacy & Security → Screen Recording → Terminal ✓"
    rm -f /tmp/lmt_test_fullscreen.png
    exit 1
fi
echo "   ✓ Full-screen capture works."
rm -f /tmp/lmt_test_fullscreen.png

# ── Step 4: screencapture using window region ───────────────
echo ""
echo "4️⃣  Testing window-region capture..."
IFS=',' read -r X Y W H <<< "$BOUNDS"
screencapture -x -R "${X},${Y},${W},${H}" /tmp/lmt_test_region.png 2>&1
if [ ! -f /tmp/lmt_test_region.png ]; then
    echo "   ❌ Region capture failed."
else
    SIZE=$(wc -c < /tmp/lmt_test_region.png | tr -d ' ')
    echo "   ✓ Region capture works ($SIZE bytes)."
    echo "   Opening preview..."
    open /tmp/lmt_test_region.png
fi

echo ""
echo "═══════════════════════════════════════════════"
echo "✅  All steps passed — screenshot should work."
echo ""
echo "If the preview image above shows the Notes window"
echo "correctly, run the tool again:"
echo "   bash schedule.sh run"
echo "═══════════════════════════════════════════════"
