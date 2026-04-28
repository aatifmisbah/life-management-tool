#!/bin/bash
# ═══════════════════════════════════════════════════════
#  Life Management Tool — Setup Script
#  Run this once to install dependencies and configure
#  your API key. Then run schedule.sh to enable daily runs.
# ═══════════════════════════════════════════════════════

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON=$(which python3)

echo ""
echo "╔══════════════════════════════════════════╗"
echo "║   Life Management Tool — Setup           ║"
echo "╚══════════════════════════════════════════╝"
echo ""

# ── 1. Check Python ──────────────────────────────────
echo "1️⃣  Checking Python..."
if ! command -v python3 &>/dev/null; then
    echo "❌  Python 3 not found. Install it from https://python.org or via Homebrew:"
    echo "    brew install python3"
    exit 1
fi
PYTHON_VERSION=$($PYTHON --version)
echo "   ✓ Found: $PYTHON_VERSION"

# ── 2. Install Anthropic SDK ─────────────────────────
echo ""
echo "2️⃣  Installing Anthropic Python SDK..."
$PYTHON -m pip install --upgrade anthropic --quiet
echo "   ✓ anthropic SDK installed"

# ── 3. Set up API key ────────────────────────────────
echo ""
echo "3️⃣  Anthropic API Key"
echo "   You need an API key from https://console.anthropic.com/"
echo ""

SHELL_CONFIG=""
if [[ "$SHELL" == *"zsh"* ]]; then
    SHELL_CONFIG="$HOME/.zshrc"
elif [[ "$SHELL" == *"bash"* ]]; then
    SHELL_CONFIG="$HOME/.bash_profile"
else
    SHELL_CONFIG="$HOME/.profile"
fi

if grep -q "ANTHROPIC_API_KEY" "$SHELL_CONFIG" 2>/dev/null; then
    echo "   ✓ ANTHROPIC_API_KEY already set in $SHELL_CONFIG"
else
    echo -n "   Enter your Anthropic API key (starts with sk-ant-): "
    read -r API_KEY
    if [[ -z "$API_KEY" ]]; then
        echo "   ⚠️  No key entered. You can add it manually later:"
        echo "       echo 'export ANTHROPIC_API_KEY=sk-ant-your-key' >> $SHELL_CONFIG"
    else
        echo "" >> "$SHELL_CONFIG"
        echo "# Life Management Tool — Anthropic API Key" >> "$SHELL_CONFIG"
        echo "export ANTHROPIC_API_KEY=\"$API_KEY\"" >> "$SHELL_CONFIG"
        export ANTHROPIC_API_KEY="$API_KEY"
        echo "   ✓ API key saved to $SHELL_CONFIG"
    fi
fi

# ── 4. Create summaries folder ───────────────────────
echo ""
echo "4️⃣  Creating summaries folder..."
mkdir -p "$SCRIPT_DIR/summaries"
echo "   ✓ $SCRIPT_DIR/summaries/"

# ── 5. Make scripts executable ───────────────────────
echo ""
echo "5️⃣  Setting permissions..."
chmod +x "$SCRIPT_DIR/life_manager.py"
chmod +x "$SCRIPT_DIR/setup.sh"
chmod +x "$SCRIPT_DIR/schedule.sh"
echo "   ✓ Scripts are executable"

# ── 6. Test run (dry run) ────────────────────────────
echo ""
echo "6️⃣  Running a quick test (dry run — no calendar writes)..."
echo ""
source "$SHELL_CONFIG" 2>/dev/null || true
$PYTHON "$SCRIPT_DIR/life_manager.py" --dry-run --days 7

echo ""
echo "═══════════════════════════════════════════════"
echo "✅  Setup complete!"
echo ""
echo "Next steps:"
echo "  • Run manually:   python3 life_manager.py"
echo "  • Enable daily:   ./schedule.sh install"
echo "  • View summaries: open $SCRIPT_DIR/summaries/"
echo "═══════════════════════════════════════════════"
echo ""
