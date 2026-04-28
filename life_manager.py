#!/usr/bin/env python3
from __future__ import annotations
"""
Life Management Tool
====================
Reads Apple Notes from the last 7 days, analyzes them with Claude AI,
generates categorized summaries, highlights follow-ups, and adds events
to Apple Calendar and Reminders.

Usage:
    python3 life_manager.py
    python3 life_manager.py --days 14          # Look back 14 days
    python3 life_manager.py --no-calendar      # Skip calendar integration
    python3 life_manager.py --dry-run          # Analyze only, no calendar writes
"""

import subprocess
import json
import os
import sys
import argparse
import base64
import tempfile
import shutil
import time
import hashlib
from datetime import datetime, timedelta
from pathlib import Path
import anthropic

# ─────────────────────────────────────────────
#  CONFIGURATION
# ─────────────────────────────────────────────

# Folder where summaries are saved (this script's directory)
OUTPUT_DIR = Path(__file__).parent / "summaries"

# Cache file that stores a content hash for every note seen on the last run.
# Used to detect iCloud sync touches (timestamp changes with no content change).
NOTE_CACHE_FILE = Path(__file__).parent / "notes_cache.json"

# Claude model to use for analysis
# Sonnet is ~5x cheaper than Opus and nearly as capable for note summarisation
CLAUDE_MODEL = "claude-sonnet-4-6"

# Default calendar name for new events (change to your preferred calendar)
DEFAULT_CALENDAR = "Home"

# Default Reminders list name
DEFAULT_REMINDERS_LIST = "Life Management"

# Maximum characters sent per note to Claude (keeps token use predictable)
# Long notes are truncated with a notice; set to None to disable truncation
MAX_NOTE_CHARS = 3000

# Maximum images processed per note (prevents runaway processing when a note
# has many attachments or the screenshot fallback fires repeatedly)
MAX_IMAGES_PER_NOTE = 10

# Default email recipient for the summary (leave empty to disable by default)
# Override at runtime with --email your@address.com
EMAIL_RECIPIENT = ""


# ─────────────────────────────────────────────
#  NOTE CONTENT CACHE (iCloud sync filter)
# ─────────────────────────────────────────────

def _note_key(note: dict) -> str:
    """Stable cache key from folder + title."""
    return f"{note.get('folder', '')}||{note.get('title', '')}"

def _note_hash(note: dict) -> str:
    """MD5 of the note body — fast enough, no security requirement."""
    return hashlib.md5(note.get("body", "").encode("utf-8", errors="replace")).hexdigest()

def load_note_cache() -> dict:
    """Load the content-hash cache from disk. Returns {} if missing."""
    if NOTE_CACHE_FILE.exists():
        try:
            with open(NOTE_CACHE_FILE, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}

def save_note_cache(notes: list[dict], hashes: dict) -> None:
    """
    Persist the content hash for every note in the current run.
    Accepts pre-computed hashes to avoid recomputing them.
    """
    cache = {_note_key(note): hashes.get(_note_key(note), _note_hash(note))
             for note in notes}
    try:
        with open(NOTE_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(cache, f, indent=2)
    except Exception as e:
        print(f"   ⚠️  Could not save note cache: {e}")

def filter_sync_only_notes(notes: list[dict], cache: dict) -> tuple[list[dict], dict]:
    """
    Remove notes whose content is identical to the last run.
    These are notes whose modification timestamp was bumped by an iCloud sync
    but whose body text has not actually changed.
    Notes that are genuinely new (not in the cache) are always kept.
    Returns (kept_notes, hash_map) — hash_map reused by save_note_cache
    to avoid computing hashes twice.
    """
    kept, skipped = [], []
    hashes = {}
    for note in notes:
        key = _note_key(note)
        h = _note_hash(note)
        hashes[key] = h
        if key in cache and cache[key] == h:
            skipped.append(note["title"])
        else:
            kept.append(note)
    if skipped:
        print(f"   ⏭️  Skipped {len(skipped)} note(s) with no content change "
              f"since last run (iCloud sync touch):")
        for t in skipped:
            print(f"      • {t}")
    return kept, hashes


# ─────────────────────────────────────────────
#  APPLE NOTES: FETCH LAST N DAYS
# ─────────────────────────────────────────────

def fetch_apple_notes(days: int = 7) -> list[dict]:
    """
    Uses AppleScript to read Apple Notes modified in the last `days` days.
    Returns a list of dicts with keys: title, body, modified_date, folder.
    Apple Notes automatically performs OCR on handwritten content, which is
    returned via the 'plaintext' property.
    """
    script = f'''
    -- Build cutoff as midnight at the START of the lookback period.
    -- e.g. --days 1 → midnight yesterday, so ALL of yesterday is included
    -- regardless of what time the tool runs today.
    set cutoffDate to (current date)
    set time of cutoffDate to 0  -- reset to midnight of today
    set cutoffDate to cutoffDate - ({days} * days)  -- go back N whole days
    set noteData to {{}}

    tell application "Notes"
        repeat with aFolder in every folder
            set folderName to name of aFolder
            repeat with aNote in every note of aFolder
                try
                    set noteDate to modification date of aNote
                    if noteDate >= cutoffDate then
                        set noteTitle to name of aNote
                        set noteBody to plaintext of aNote
                        set dateStr to (noteDate as string)
                        set entry to noteTitle & "|||" & dateStr & "|||" & folderName & "|||" & noteBody & "~~~END~~~"
                        set end of noteData to entry
                    end if
                end try
            end repeat
        end repeat
    end tell

    set output to ""
    repeat with entry in noteData
        set output to output & entry & return
    end repeat
    return output
    '''

    result = subprocess.run(
        ['osascript', '-e', script],
        capture_output=True, text=True, timeout=120
    )

    if result.returncode != 0:
        print(f"⚠️  Warning: Could not read Apple Notes: {result.stderr.strip()}")
        print("   Make sure you've granted Terminal (or the app running this script)")
        print("   access to Notes in System Settings > Privacy & Security > Automation.")
        return []

    notes = []
    raw = result.stdout.strip()
    if not raw:
        return []

    for entry in raw.split("~~~END~~~"):
        entry = entry.strip()
        if not entry:
            continue
        parts = entry.split("|||", 3)
        if len(parts) == 4:
            notes.append({
                "title": parts[0].strip(),
                "modified_date": parts[1].strip(),
                "folder": parts[2].strip(),
                "body": parts[3].strip()
            })

    return notes


# ─────────────────────────────────────────────
#  ATTACHMENTS: EXTRACT & ANALYSE IMAGES
# ─────────────────────────────────────────────

MEDIA_TYPES = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".png": "image/png",  ".gif": "image/gif",
    ".webp": "image/webp"
}

# File types that can be sent directly to Claude Vision
DIRECT_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp"}

# File types that need conversion to a raster image before OCR/Vision
NEEDS_RENDER_EXTS  = {".heic", ".tiff", ".tif", ".bmp", ".qvg", ".drawing"}

# All attachment extensions worth processing (images + Apple Pencil drawing formats)
PROCESSABLE_EXTS = DIRECT_IMAGE_EXTS | NEEDS_RENDER_EXTS

# Path to the Vision OCR Swift script (lives next to this file)
OCR_SWIFT_SCRIPT = Path(__file__).parent / "ocr_vision.swift"


def convert_to_png(source_path: str, temp_dir: str) -> str:
    """
    Convert any image or drawing file to PNG using macOS sips or qlmanage.
    sips handles raster formats; qlmanage handles Apple-specific formats like .qvg.
    Returns path to the PNG, or the original path if conversion is not needed/fails.
    """
    src = Path(source_path)
    ext = src.suffix.lower()

    # Already a directly usable raster — no conversion needed
    if ext in DIRECT_IMAGE_EXTS:
        return source_path

    png_path = os.path.join(temp_dir, src.stem + "_rendered.png")

    # sips handles HEIC, TIFF, BMP well
    if ext in {".heic", ".tiff", ".tif", ".bmp"}:
        r = subprocess.run(
            ["sips", "-s", "format", "png", source_path, "--out", png_path],
            capture_output=True, text=True
        )
        if r.returncode == 0 and os.path.exists(png_path):
            return png_path

    # qlmanage renders Apple-specific formats (.qvg Apple Pencil drawings, etc.)
    # It outputs <filename>.png inside the given directory
    render_dir = os.path.join(temp_dir, "ql_render")
    os.makedirs(render_dir, exist_ok=True)
    r = subprocess.run(
        ["qlmanage", "-t", "-s", "1600", "-o", render_dir, source_path],
        capture_output=True, text=True, timeout=20
    )
    # qlmanage names the output "<original_filename>.png"
    rendered = Path(render_dir) / (src.name + ".png")
    if rendered.exists():
        shutil.copy2(str(rendered), png_path)
        return png_path

    return source_path   # fall back to original


def run_vision_ocr(image_path: str) -> str:
    """
    Run Apple Vision framework OCR on a PNG/JPEG using the bundled Swift script.
    Returns extracted text, or empty string on failure.
    Requires: macOS 10.15+, Xcode Command Line Tools.
    Callers must check swift_available before calling — no subprocess overhead here.
    """
    result = subprocess.run(
        ["swift", str(OCR_SWIFT_SCRIPT), image_path],
        capture_output=True, text=True, timeout=45
    )
    return result.stdout.strip() if result.returncode == 0 else ""


def extract_attachments_from_note(note_title: str, note_folder: str,
                                   temp_dir: str) -> list[dict]:
    """
    Extract ALL visual attachments from a note — including Apple Pencil drawings
    (.qvg), photos, and scanned documents — using two strategies:
      1. AppleScript 'save' on every attachment (no extension filter)
      2. Scan the Notes container on disk as a fallback
    Returns list of dicts with 'path' and 'name' keys.
    """
    safe_title  = note_title.replace("\\", "\\\\").replace('"', '\\"')
    safe_folder = note_folder.replace("\\", "\\\\").replace('"', '\\"')

    # ── Strategy 1: AppleScript save (ALL attachments, no extension filter) ──
    # Apple Pencil drawings have content type com.apple.notes.drawing and are
    # named "Drawing.qvg" or similar — they won't match an image-only filter.
    script = f'''
    set tempDir to "{temp_dir}"
    set savedList to ""
    tell application "Notes"
        repeat with aFolder in every folder
            if name of aFolder is "{safe_folder}" then
                repeat with aNote in every note of aFolder
                    if name of aNote is "{safe_title}" then
                        set attIndex to 0
                        repeat with att in attachments of aNote
                            set attIndex to attIndex + 1
                            try
                                set attName to name of att
                                if attName is "" or attName is missing value then
                                    set attName to "attachment_" & attIndex
                                end if
                                set destPath to tempDir & "/" & attName
                                save att in POSIX file destPath
                                set savedList to savedList & destPath & "|||"
                            end try
                        end repeat
                    end if
                end repeat
            end if
        end repeat
    end tell
    return savedList
    '''
    result = subprocess.run(['osascript', '-e', script],
                            capture_output=True, text=True, timeout=120)
    found = [p.strip() for p in result.stdout.strip().split("|||") if p.strip()]
    # Keep only files that actually exist and have a processable extension
    attachments = [
        {"path": p, "name": os.path.basename(p)}
        for p in found
        if os.path.exists(p) and Path(p).suffix.lower() in PROCESSABLE_EXTS
    ]
    if attachments:
        return attachments

    # ── Strategy 2: Scan Notes container on disk ─────────────────────────────
    # Includes .qvg (Apple Pencil drawings) as well as standard image types.
    # Single rglob('*') pass — much faster than 10 separate pattern passes.
    container_roots = [
        Path.home() / "Library" / "Group Containers" / "group.com.apple.notes",
        Path.home() / "Library" / "Containers" / "com.apple.Notes" / "Data",
    ]
    # Cutoff matches the note lookback window (passed in via note_mod_days),
    # with a minimum of 7 days so short --days values don't miss attachments.
    # Apple placeholder/system images that are never real note content:
    SKIP_FILENAMES = {"FallbackImage.png", "DefaultAccountImage.png"}
    candidates = []
    for root in container_roots:
        if not root.exists():
            continue
        for f in root.rglob("*"):
            if f.name in SKIP_FILENAMES:
                continue
            if f.suffix.lower() not in PROCESSABLE_EXTS:
                continue
            try:
                candidates.append(f)
            except OSError:
                pass

    if not candidates:
        return []

    # Match by modification timestamp within ±3 hours of the note's mod date
    mod_date_script = f'''
    tell application "Notes"
        repeat with aFolder in every folder
            if name of aFolder is "{safe_folder}" then
                repeat with aNote in every note of aFolder
                    if name of aNote is "{safe_title}" then
                        return modification date of aNote as string
                    end if
                end repeat
            end if
        end repeat
    end tell
    '''
    dr = subprocess.run(['osascript', '-e', mod_date_script],
                        capture_output=True, text=True, timeout=10)
    note_mtime = None
    if dr.returncode == 0 and dr.stdout.strip():
        try:
            from email.utils import parsedate_to_datetime
            note_mtime = parsedate_to_datetime(dr.stdout.strip()).timestamp()
        except Exception:
            note_mtime = None

    matched = []
    for f in candidates:
        try:
            mtime = f.stat().st_mtime
            if note_mtime is None or abs(mtime - note_mtime) < 10800:
                dest = os.path.join(temp_dir, f.name)
                if os.path.exists(dest):
                    dest = os.path.join(temp_dir, f"{f.stem}_{int(mtime)}{f.suffix}")
                shutil.copy2(str(f), dest)
                matched.append({"path": dest, "name": f.name})
        except OSError:
            pass

    return matched


def analyze_image_with_claude(image_path: str, client: anthropic.Anthropic,
                               vision_ocr_text: str = "") -> str:
    """
    Analyses an image with Claude Vision.
    If Vision OCR text was already extracted, it is passed alongside the image
    so Claude can cross-reference and produce a more accurate transcription.
    """
    ext = Path(image_path).suffix.lower()
    if ext == ".heic":
        image_path = convert_heic_to_jpeg(image_path)
        ext = ".jpg"

    media_type = MEDIA_TYPES.get(ext, "image/jpeg")
    with open(image_path, "rb") as f:
        image_data = base64.standard_b64encode(f.read()).decode("utf-8")

    if vision_ocr_text:
        text_block = (
            f"Apple Vision OCR pre-extracted this text from the image:\n"
            f"---\n{vision_ocr_text}\n---\n\n"
            "Using the image AND the OCR text above, produce a clean, complete transcription "
            "of all handwriting and printed text. Correct any OCR errors you can see from the "
            "image. Then in 1-2 sentences summarise any diagrams, sketches, or visual content "
            "not captured by the text. Finally flag any action items or decisions visible."
        )
    else:
        text_block = (
            "Transcribe ALL text visible in this image — handwritten or printed — "
            "word for word, preserving layout where possible. "
            "Then in 1-2 sentences describe any diagrams, sketches, tables, or charts. "
            "Finally flag any action items, tasks, or decisions you can see."
        )

    response = client.messages.create(
        model="claude-haiku-4-5-20251001",
        max_tokens=400,
        messages=[{
            "role": "user",
            "content": [
                {"type": "image",
                 "source": {"type": "base64",
                            "media_type": media_type,
                            "data": image_data}},
                {"type": "text", "text": text_block}
            ]
        }]
    )
    return response.content[0].text.strip()


def screenshot_note_for_ocr(note_title: str, note_folder: str,
                            temp_dir: str) -> str | None:
    """
    Last-resort fallback for notes whose content (e.g. Apple Pencil drawings)
    is not accessible as file attachments.

    Opens the note in the Notes app, waits for it to render, screenshots the
    window using the region reported by System Events, and returns the path to
    the PNG.  Returns None if anything fails.

    Requires: Accessibility permission for Terminal in
              System Settings → Privacy & Security → Accessibility.
    """
    safe_title  = note_title.replace("\\", "\\\\").replace('"', '\\"')
    safe_folder = note_folder.replace("\\", "\\\\").replace('"', '\\"')
    output_path = os.path.join(temp_dir,
                               f"screenshot_{abs(hash(note_title)) % 10**8}.png")

    # 1. Open the note in Notes
    show_script = f'''
    tell application "Notes"
        activate
        repeat with aFolder in every folder
            if name of aFolder is "{safe_folder}" then
                repeat with aNote in every note of aFolder
                    if name of aNote is "{safe_title}" then
                        show aNote
                        return "ok"
                    end if
                end repeat
            end if
        end repeat
    end tell
    return "not_found"
    '''
    r = subprocess.run(['osascript', '-e', show_script],
                       capture_output=True, text=True, timeout=15)
    if r.returncode != 0:
        print(f"         ✗ Step 1 failed: could not activate Notes "
              f"(exit {r.returncode}: {r.stderr.strip()[:80]})")
        return None
    if "not_found" in r.stdout and "ok" not in r.stdout:
        print(f"         ✗ Step 1 failed: note not found in Notes app")
        return None

    # Wait for Notes to render (drawings can take a moment)
    time.sleep(2.5)

    # 2. Get the Notes window bounds via System Events
    bounds_script = '''
    tell application "System Events"
        tell process "Notes"
            if (count of windows) > 0 then
                set w to front window
                set p to position of w
                set s to size of w
                return ((item 1 of p) as string) & "," & ¬
                       ((item 2 of p) as string) & "," & ¬
                       ((item 1 of s) as string) & "," & ¬
                       ((item 2 of s) as string)
            end if
        end tell
    end tell
    '''
    br = subprocess.run(['osascript', '-e', bounds_script],
                        capture_output=True, text=True, timeout=10)

    captured = False
    if br.returncode == 0 and br.stdout.strip():
        try:
            x, y, w, h = [int(v.strip()) for v in br.stdout.strip().split(',')]
            subprocess.run(
                ['screencapture', '-x', '-R', f'{x},{y},{w},{h}', output_path],
                capture_output=True, timeout=10
            )
            captured = os.path.exists(output_path)
        except (ValueError, IndexError):
            print(f"         ✗ Step 2 failed: could not parse window bounds "
                  f"({br.stdout.strip()[:60]})")
    else:
        print(f"         ✗ Step 2 failed: System Events could not read Notes window bounds.")
        print(f"           → Ensure Terminal has Accessibility access:")
        print(f"             System Settings → Privacy & Security → Accessibility → Terminal ✓")

    if not captured:
        # Fallback: capture the full screen (Notes should be frontmost)
        print(f"         Falling back to full-screen capture...")
        subprocess.run(['screencapture', '-x', output_path],
                       capture_output=True, timeout=10)

    if not os.path.exists(output_path):
        print(f"         ✗ Step 3 failed: screencapture produced no file.")
        print(f"           → Ensure Terminal has Screen Recording access:")
        print(f"             System Settings → Privacy & Security → Screen Recording → Terminal ✓")
        return None

    size = os.path.getsize(output_path)
    if size < 10000:
        print(f"         ✗ Step 3 failed: screenshot is {size} bytes (too small — "
              f"Screen Recording permission likely missing).")
        print(f"           → System Settings → Privacy & Security → Screen Recording → Terminal ✓")
        return None

    return output_path


def enrich_notes_with_attachments(notes: list[dict],
                                   client: anthropic.Anthropic) -> list[dict]:
    """
    For each note, extracts image attachments, runs Vision OCR + Claude Vision
    on each, and appends the combined transcription to the note body.
    """
    # Check once whether swift/Vision OCR is available
    swift_available = (
        OCR_SWIFT_SCRIPT.exists() and
        subprocess.run(["which", "swift"], capture_output=True).returncode == 0
    )
    if swift_available:
        print("   (macOS Vision OCR available — handwriting will be transcribed locally first)")

    temp_dir = tempfile.mkdtemp(prefix="life_manager_attachments_")
    enriched = []

    try:
        for note in notes:
            attachments = extract_attachments_from_note(
                note["title"], note["folder"], temp_dir
            )

            if not attachments:
                # ── Screenshot fallback ───────────────────────────────────
                # Apple Pencil drawings are embedded in the note's data blob
                # and are invisible to AppleScript attachments and file scans.
                # Opening the note and screenshotting is the only reliable way.
                print(f"   📸  No file attachments found for «{note['title']}» "
                      f"— trying screenshot fallback...")
                screenshot = screenshot_note_for_ocr(
                    note["title"], note["folder"], temp_dir
                )
                if screenshot:
                    attachments = [{"path": screenshot,
                                    "name": "note_screenshot.png"}]
                    print(f"         Screenshot captured — running OCR...")
                else:
                    print(f"         Screenshot failed. To enable this, grant Terminal"
                          f" Accessibility access in System Settings → Privacy & Security.")
                    enriched.append(note)
                    continue

            image_descriptions = []
            for att in attachments:
                if len(image_descriptions) >= MAX_IMAGES_PER_NOTE:
                    remaining = len(attachments) - attachments.index(att)
                    print(f"   ⚠️   Image cap reached ({MAX_IMAGES_PER_NOTE}) — skipping {remaining} remaining attachment(s)")
                    break
                print(f"   🖼️   Processing: {att['name']}")
                try:
                    img_path = att["path"]
                    ext = Path(img_path).suffix.lower()

                    # Convert to PNG if needed (handles HEIC, .qvg drawings, TIFF, etc.)
                    if ext not in DIRECT_IMAGE_EXTS:
                        fmt = "Apple Pencil drawing" if ext in {".qvg", ".drawing"} else ext.lstrip(".")
                        print(f"         Rendering {fmt} → PNG via {'qlmanage' if ext in {'.qvg','.drawing'} else 'sips'}...")
                        img_path = convert_to_png(img_path, temp_dir)

                    # Step 1 — Vision OCR (local, accurate for handwriting)
                    ocr_text = ""
                    if swift_available:
                        ocr_text = run_vision_ocr(img_path)
                        if ocr_text:
                            print(f"         Vision OCR: {len(ocr_text.splitlines())} line(s) extracted")
                        else:
                            print(f"         Vision OCR: no text found")

                    # Step 2 — Claude Vision (cross-references OCR, describes diagrams)
                    description = analyze_image_with_claude(img_path, client, ocr_text)
                    image_descriptions.append(f"[Image: {att['name']}]\n{description}")

                except Exception as e:
                    print(f"   ⚠️   Could not process {att['name']}: {e}")

            if image_descriptions:
                note = dict(note)
                note["body"] = (
                    note["body"]
                    + "\n\n--- Attachments & Images ---\n"
                    + "\n\n".join(image_descriptions)
                )
                note["has_images"] = True
                print(f"   ✓  {len(image_descriptions)} image(s) processed for «{note['title']}»")

            enriched.append(note)

    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)

    return enriched


# ─────────────────────────────────────────────
#  CLAUDE AI: ANALYZE NOTES
# ─────────────────────────────────────────────

def analyze_notes_with_claude(notes: list[dict],
                               client: anthropic.Anthropic) -> dict:
    """
    Sends all notes to the Claude API and returns a structured analysis
    as a Python dict with categories, action items, calendar events,
    reminders, and insights.
    """
    if not notes:
        return {
            "summary": {"General": "No notes found for the specified period."},
            "action_items": [],
            "calendar_events": [],
            "reminders": [],
            "insights": ["No notes were found. Try increasing the lookback window with --days 14."]
        }

    # Build a readable notes block (each note body capped at MAX_NOTE_CHARS)
    notes_block = ""
    for i, note in enumerate(notes, 1):
        notes_block += f"\n--- Note {i}: {note['title']} ---\n"
        notes_block += f"Date: {note['modified_date']} | Folder: {note['folder']}\n"
        body = note["body"]
        if MAX_NOTE_CHARS and len(body) > MAX_NOTE_CHARS:
            body = body[:MAX_NOTE_CHARS] + f"\n[… truncated — {len(note['body']) - MAX_NOTE_CHARS} more chars]"
        notes_block += f"{body}\n"

    today = datetime.now().strftime("%A, %B %d, %Y")

    prompt = f"""Personal productivity assistant. Today: {today}.

Analyse my notes and return ONLY valid JSON (no markdown fences) with these keys:

{{"summary":{{"<Category>":" 2-3 sentence summary"}},"action_items":[{{"task":"","priority":"High|Medium|Low","suggested_deadline":"YYYY-MM-DD or This week or ASAP","context":""}}],"calendar_events":[{{"title":"","date":"YYYY-MM-DD","time":"HH:MM or All Day","duration_minutes":60,"notes":""}}],"reminders":[{{"title":"","due_date":"YYYY-MM-DD","priority":"High|Medium|Low","notes":""}}],"insights":[""]}}

Rules: extract all action items even if phrased casually; calendar events need a specific date; reminders for time-sensitive items without a fixed date; categories: Work/Personal/Health/Finance/Projects; insights must be specific to these notes; assume reasonable dates for ambiguous references.

MY NOTES:
{notes_block}
"""

    def call_claude(messages: list, max_tok: int) -> str:
        resp = client.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=max_tok,
            messages=messages
        )
        raw = resp.content[0].text.strip()
        if raw.startswith("```"):
            raw = raw.split("\n", 1)[1]
            raw = raw.rsplit("```", 1)[0]
        return raw

    def try_parse(raw: str) -> dict | None:
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return None

    print("🤖  Analysing notes with Claude...")
    raw_json = call_claude([{"role": "user", "content": prompt}], max_tok=8192)
    result = try_parse(raw_json)

    if result is None:
        # Response was likely truncated. Retry with a condensed notes block
        # (first 500 chars per note) and a higher token budget.
        print("⚠️  Response truncated — retrying with condensed notes...")
        condensed_block = ""
        for i, note in enumerate(notes, 1):
            snippet = note["body"][:500] + ("…" if len(note["body"]) > 500 else "")
            condensed_block += f"\n--- Note {i}: {note['title']} ---\n"
            condensed_block += f"Date: {note['modified_date']} | Folder: {note['folder']}\n"
            condensed_block += f"{snippet}\n"
        retry_prompt = prompt.replace(notes_block, condensed_block)
        raw_json = call_claude([{"role": "user", "content": retry_prompt}], max_tok=8192)
        result = try_parse(raw_json)

    if result is None:
        print(f"⚠️  Could not parse Claude's response as JSON even after retry.")
        print("    Raw response saved to debug_response.txt")
        OUTPUT_DIR.mkdir(exist_ok=True)
        (OUTPUT_DIR / "debug_response.txt").write_text(raw_json)
        return {"summary": {}, "action_items": [], "calendar_events": [],
                "reminders": [], "insights": ["Analysis failed — see debug_response.txt"]}

    return result


# ─────────────────────────────────────────────
#  APPLE CALENDAR: ADD EVENTS
# ─────────────────────────────────────────────

def add_to_calendar(events: list[dict], calendar_name: str = DEFAULT_CALENDAR) -> int:
    """
    Adds events to Apple Calendar via AppleScript.
    Returns the number of events successfully added.

    Calendar can be slow to respond when first launched by launchd, causing
    AppleEvent timeouts (-1712).  We mitigate this by:
      1. Activating Calendar once upfront and waiting for it to be ready
      2. Retrying each event once if the first attempt times out
      3. Adding a short pause between events so Calendar can keep up
    """
    if not events:
        return 0

    # Wake Calendar up before we start adding events — this prevents the
    # first few calls from timing out while the app is still launching.
    print("   ⏳  Waking Calendar...")
    subprocess.run(
        ['osascript', '-e', 'tell application "Calendar" to activate'],
        capture_output=True, timeout=30
    )
    time.sleep(3)  # give Calendar a moment to fully open

    added = 0
    for event in events:
        title = event.get("title", "Untitled Event")
        date_str = event.get("date", "")
        time_str = event.get("time", "09:00")
        duration = event.get("duration_minutes", 60)
        notes = event.get("notes", "")

        if not date_str:
            continue

        # Parse date
        try:
            event_date = datetime.strptime(date_str, "%Y-%m-%d")
        except ValueError:
            print(f"   ⚠️  Skipping event '{title}' — invalid date: {date_str}")
            continue

        all_day = (not time_str or time_str.strip().lower() in ("all day", "all-day", ""))
        if not all_day:
            try:
                hour, minute = map(int, time_str.strip().split(":"))
                start_dt = event_date.replace(hour=hour, minute=minute)
            except (ValueError, AttributeError):
                start_dt = event_date.replace(hour=9, minute=0)
            end_dt = start_dt + timedelta(minutes=max(duration, 1))

            # AppleScript date format: "Monday, April 7, 2026 at 9:00 AM"
            start_str = start_dt.strftime("%A, %B %-d, %Y at %-I:%M %p")
            end_str = end_dt.strftime("%A, %B %-d, %Y at %-I:%M %p")

            script = f'''
            tell application "Calendar"
                tell calendar "{calendar_name}"
                    set startDate to date "{start_str}"
                    set endDate to date "{end_str}"
                    make new event at end with properties {{summary:"{title}", start date:startDate, end date:endDate, description:"{notes}"}}
                end tell
            end tell
            '''
        else:
            day_str = event_date.strftime("%A, %B %-d, %Y")
            # Calendar requires an end date even for all-day events
            end_day_str = (event_date + timedelta(days=1)).strftime("%A, %B %-d, %Y")
            script = f'''
            tell application "Calendar"
                tell calendar "{calendar_name}"
                    set eventDate to date "{day_str}"
                    set endDate to date "{end_day_str}"
                    make new event at end with properties {{summary:"{title}", start date:eventDate, end date:endDate, allday event:true, description:"{notes}"}}
                end tell
            end tell
            '''

        # Try up to 2 times — Calendar may still be warming up on first attempt
        success = False
        for attempt in range(2):
            result = subprocess.run(['osascript', '-e', script],
                                    capture_output=True, text=True, timeout=60)
            if result.returncode == 0:
                added += 1
                print(f"   📅  Added to Calendar: {title}")
                success = True
                break
            elif "-1712" in result.stderr and attempt == 0:
                print(f"   ⏳  Calendar timeout on '{title}' — retrying in 5s...")
                time.sleep(5)
            else:
                print(f"   ⚠️  Failed to add '{title}': {result.stderr.strip()}")
                break

        if success:
            time.sleep(1)  # brief pause between events so Calendar can keep up

    return added


# ─────────────────────────────────────────────
#  APPLE REMINDERS: ADD REMINDERS
# ─────────────────────────────────────────────

def add_to_reminders(reminders: list[dict],
                     list_name: str = DEFAULT_REMINDERS_LIST) -> int:
    """
    Adds items to Apple Reminders via AppleScript.
    Creates the list if it doesn't exist.
    Returns the number of reminders added.

    Same AppleEvent timeout mitigation as add_to_calendar: activate upfront,
    retry once on -1712, and pause briefly between items.
    """
    if not reminders:
        return 0

    # Wake Reminders and ensure the list exists in one script
    print("   ⏳  Waking Reminders...")
    ensure_script = f'''
    tell application "Reminders"
        activate
        if not (exists list "{list_name}") then
            make new list with properties {{name:"{list_name}"}}
        end if
    end tell
    '''
    subprocess.run(['osascript', '-e', ensure_script], capture_output=True, timeout=30)
    time.sleep(3)  # give Reminders a moment to fully open

    added = 0
    for reminder in reminders:
        title = reminder.get("title", "Untitled Reminder")
        due_date_str = reminder.get("due_date", "")
        priority_str = reminder.get("priority", "Medium")
        notes = reminder.get("notes", "")

        # Map priority
        priority_map = {"High": 1, "Medium": 5, "Low": 9}
        priority_num = priority_map.get(priority_str, 5)

        if due_date_str:
            try:
                due_dt = datetime.strptime(due_date_str, "%Y-%m-%d").replace(hour=9)
                due_apple = due_dt.strftime("%A, %B %-d, %Y at 9:00 AM")
                script = f'''
                tell application "Reminders"
                    tell list "{list_name}"
                        set dueDate to date "{due_apple}"
                        make new reminder with properties {{name:"{title}", due date:dueDate, priority:{priority_num}, body:"{notes}"}}
                    end tell
                end tell
                '''
            except ValueError:
                script = f'''
                tell application "Reminders"
                    tell list "{list_name}"
                        make new reminder with properties {{name:"{title}", priority:{priority_num}, body:"{notes}"}}
                    end tell
                end tell
                '''
        else:
            script = f'''
            tell application "Reminders"
                tell list "{list_name}"
                    make new reminder with properties {{name:"{title}", priority:{priority_num}, body:"{notes}"}}
                end tell
            end tell
            '''

        # Try up to 2 times — Reminders may still be warming up on first attempt
        success = False
        for attempt in range(2):
            result = subprocess.run(['osascript', '-e', script],
                                    capture_output=True, text=True, timeout=60)
            if result.returncode == 0:
                added += 1
                print(f"   🔔  Added to Reminders: {title}")
                success = True
                break
            elif "-1712" in result.stderr and attempt == 0:
                print(f"   ⏳  Reminders timeout on '{title}' — retrying in 5s...")
                time.sleep(5)
            else:
                print(f"   ⚠️  Failed to add reminder '{title}': {result.stderr.strip()}")
                break

        if success:
            time.sleep(1)  # brief pause between reminders so the app can keep up

    return added


# ─────────────────────────────────────────────
#  GENERATE MARKDOWN SUMMARY
# ─────────────────────────────────────────────

def generate_markdown_summary(analysis: dict, notes: list[dict],
                               days: int) -> str:
    """Formats the Claude analysis as a readable Markdown file."""
    today = datetime.now().strftime("%A, %B %d, %Y")
    lines = [
        f"# Life Management Summary — {today}",
        f"*Generated automatically | {len(notes)} note(s) analysed | Last {days} day(s)*",
        "",
        "---",
        "",
        "## 📝 Notes Analysed",
        "",
    ]
    for note in notes:
        # Format the modified date more readably if possible
        try:
            mod_dt = datetime.strptime(note["modified_date"][:19], "%A, %B %d, %Y")
            mod_str = mod_dt.strftime("%b %d, %Y")
        except Exception:
            mod_str = note.get("modified_date", "unknown date")
        word_count = len(note.get("body", "").split())
        images_tag = " · 🖼️ images" if note.get("has_images") else ""
        lines += [
            f"- **{note['title']}**  "
            f"*(folder: {note['folder']} · modified: {mod_str} · ~{word_count} words{images_tag})*"
        ]
    lines += ["", "---", ""]

    # Summary
    lines += ["## 📋 Categorised Summary", ""]
    summary = analysis.get("summary", {})
    if summary:
        for category, text in summary.items():
            lines += [f"### {category}", text, ""]
    else:
        lines += ["*No summary generated.*", ""]

    # Action Items
    lines += ["---", "", "## ✅ Action Items & Follow-Ups", ""]
    action_items = analysis.get("action_items", [])
    if action_items:
        # Sort by priority
        priority_order = {"High": 0, "Medium": 1, "Low": 2}
        action_items.sort(key=lambda x: priority_order.get(x.get("priority", "Low"), 2))

        for item in action_items:
            priority = item.get("priority", "Medium")
            emoji = {"High": "🔴", "Medium": "🟡", "Low": "🟢"}.get(priority, "⚪")
            deadline = item.get("suggested_deadline", "No deadline")
            lines += [
                f"- {emoji} **{item.get('task', 'Unknown task')}**",
                f"  - Priority: {priority} | Deadline: {deadline}",
                f"  - *{item.get('context', '')}*",
                ""
            ]
    else:
        lines += ["*No action items identified.*", ""]

    # Calendar Events
    lines += ["---", "", "## 📅 Calendar Events Identified", ""]
    calendar_events = analysis.get("calendar_events", [])
    if calendar_events:
        for event in calendar_events:
            date = event.get("date", "TBD")
            time = event.get("time", "")
            duration = event.get("duration_minutes", 60)
            when = f"{date}" + (f" at {time}" if time and time != "All Day" else " (All Day)")
            lines += [
                f"- **{event.get('title', 'Untitled')}** — {when} ({duration} min)",
                f"  - {event.get('notes', '')}",
                ""
            ]
    else:
        lines += ["*No calendar events to add.*", ""]

    # Reminders
    lines += ["---", "", "## 🔔 Reminders Identified", ""]
    reminders = analysis.get("reminders", [])
    if reminders:
        for r in reminders:
            due = r.get("due_date", "No date")
            priority = r.get("priority", "Medium")
            lines += [
                f"- **{r.get('title', 'Untitled')}** — Due: {due} ({priority})",
                f"  - {r.get('notes', '')}",
                ""
            ]
    else:
        lines += ["*No reminders to set.*", ""]

    # Insights
    lines += ["---", "", "## 💡 Insights & Suggestions", ""]
    insights = analysis.get("insights", [])
    if insights:
        for insight in insights:
            lines += [f"- {insight}", ""]
    else:
        lines += ["*No insights generated.*", ""]

    lines += ["---", f"*Life Management Tool — {datetime.now().strftime('%Y-%m-%d %H:%M')}*"]

    return "\n".join(lines)


# ─────────────────────────────────────────────
#  EMAIL SUMMARY VIA MAIL.APP
# ─────────────────────────────────────────────

def send_email_summary(markdown: str, recipient: str, date_str: str) -> bool:
    """
    Sends the markdown summary as a plain-text email via Apple Mail.app
    using AppleScript.  Requires Mail.app to be configured with at least
    one outgoing account (e.g. Gmail).  No passwords or SMTP config needed.

    The body is written to a temp file and read by AppleScript — this avoids
    all string-escaping issues with newlines and special characters in the
    markdown content.

    Returns True on success, False on failure.
    """
    today = datetime.now().strftime("%A, %B %d, %Y")
    subject = f"Life Management Summary - {today}"  # plain dash avoids encoding issues

    # Write the body to a temp file so AppleScript reads it rather than
    # having it embedded as a string literal (which breaks on newlines/quotes)
    tmp = None
    try:
        import tempfile
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".txt", delete=False, encoding="utf-8"
        ) as f:
            f.write(markdown)
            tmp = f.name

        safe_subject   = subject.replace("\\", "\\\\").replace('"', '\\"')
        safe_recipient = recipient.replace("\\", "\\\\").replace('"', '\\"')
        safe_tmp       = tmp.replace("\\", "\\\\").replace('"', '\\"')

        script = f'''
set bodyFile to POSIX file "{safe_tmp}"
set bodyContent to read bodyFile as «class utf8»
tell application "Mail"
    set theMessage to make new outgoing message with properties {{subject:"{safe_subject}", content:bodyContent, visible:false}}
    tell theMessage
        make new to recipient at end of to recipients with properties {{address:"{safe_recipient}"}}
    end tell
    send theMessage
end tell
'''

        print(f"\n📧  Sending summary email to {recipient}...")
        try:
            result = subprocess.run(
                ["osascript", "-e", script],
                capture_output=True, text=True, timeout=120
            )
        except subprocess.TimeoutExpired:
            print("   ⚠️  Email timed out after 120s.")
            print("   Fix: open System Settings → Privacy & Security → Automation")
            print("   and enable Mail under bash (or /bin/bash).")
            return False

        if result.returncode != 0:
            print(f"   ⚠️  Email failed: {result.stderr.strip()}")
            print("   Make sure Mail.app is configured with an outgoing account.")
            return False

        print(f"   ✓ Email sent to {recipient}")
        return True

    finally:
        # Always clean up the temp file
        if tmp and os.path.exists(tmp):
            os.remove(tmp)


# ─────────────────────────────────────────────
#  MAIN
# ─────────────────────────────────────────────

def select_notes(notes: list[dict]) -> list[dict]:
    """
    Displays all fetched notes and lets the user pick which ones to analyse.
    Supports individual selection by number, ranges (e.g. 1-3), and shortcuts.
    Returns the subset of notes the user selected.
    """
    if not notes:
        return []

    print(f"\n{'─'*50}")
    print(f"📓  NOTE SELECTION — {len(notes)} note(s) found")
    print(f"{'─'*50}")
    print("Which notes should be included in the analysis?\n")

    for i, note in enumerate(notes, 1):
        folder = note.get("folder", "")
        date = note.get("modified_date", "")[:16]   # trim seconds
        print(f"  [{i:>2}] {note['title']}")
        print(f"        {folder} — {date}")

    print()
    print("  Enter numbers to include (e.g. 1,3,5  or  1-4  or  all  or  none):")

    while True:
        raw = input("  Your selection: ").strip().lower()

        if raw in ("all", "a"):
            print(f"\n  ✓ All {len(notes)} notes selected\n")
            return notes

        if raw in ("none", "n", ""):
            print("\n  ✗ No notes selected — nothing to analyse.\n")
            return []

        # Parse numbers and ranges
        selected_indices = set()
        try:
            for part in raw.split(","):
                part = part.strip()
                if "-" in part:
                    start, end = part.split("-", 1)
                    selected_indices.update(range(int(start), int(end) + 1))
                else:
                    selected_indices.add(int(part))
        except ValueError:
            print("  Please enter numbers separated by commas (e.g. 1,2,4), a range (e.g. 1-3), 'all', or 'none'.")
            continue

        # Validate range
        invalid = [i for i in selected_indices if i < 1 or i > len(notes)]
        if invalid:
            print(f"  Numbers out of range: {sorted(invalid)}. Please choose between 1 and {len(notes)}.")
            continue

        chosen = [notes[i - 1] for i in sorted(selected_indices)]
        print(f"\n  ✓ {len(chosen)} note(s) selected:")
        for note in chosen:
            print(f"    • {note['title']}")
        print()
        return chosen


def confirm_calendar_events(events: list[dict]) -> list[dict]:
    """
    Shows the user each proposed calendar event and asks for confirmation.
    Returns only the events the user approved.
    """
    if not events:
        return []

    print(f"\n{'─'*50}")
    print(f"📅  CALENDAR — {len(events)} event(s) identified")
    print(f"{'─'*50}")
    print("Review each event and choose whether to add it:\n")

    approved = []
    for i, event in enumerate(events, 1):
        title = event.get("title", "Untitled")
        date = event.get("date", "TBD")
        time = event.get("time", "")
        duration = event.get("duration_minutes", 60)
        notes = event.get("notes", "")
        when = f"{date}" + (f" at {time}" if time and time != "All Day" else " (All Day)")

        print(f"  [{i}/{len(events)}] {title}")
        print(f"       When:     {when} ({duration} min)")
        if notes:
            print(f"       Notes:    {notes}")

        while True:
            choice = input("       Add to Calendar? [y]es / [n]o / [a]ll / [s]kip all: ").strip().lower()
            if choice in ("y", "yes"):
                approved.append(event)
                print("       ✓ Approved\n")
                break
            elif choice in ("n", "no"):
                print("       ✗ Skipped\n")
                break
            elif choice in ("a", "all"):
                approved.extend(events[i - 1:])
                print(f"       ✓ All remaining {len(events) - i + 1} event(s) approved\n")
                return approved
            elif choice in ("s", "skip all"):
                print("       ✗ Skipping all remaining events\n")
                return approved
            else:
                print("       Please enter y, n, a, or s.")

    return approved


def confirm_reminders(reminders: list[dict]) -> list[dict]:
    """
    Shows the user each proposed reminder and asks for confirmation.
    Returns only the reminders the user approved.
    """
    if not reminders:
        return []

    print(f"\n{'─'*50}")
    print(f"🔔  REMINDERS — {len(reminders)} reminder(s) identified")
    print(f"{'─'*50}")
    print("Review each reminder and choose whether to add it:\n")

    approved = []
    for i, reminder in enumerate(reminders, 1):
        title = reminder.get("title", "Untitled")
        due = reminder.get("due_date", "No date set")
        priority = reminder.get("priority", "Medium")
        notes = reminder.get("notes", "")
        emoji = {"High": "🔴", "Medium": "🟡", "Low": "🟢"}.get(priority, "⚪")

        print(f"  [{i}/{len(reminders)}] {emoji} {title}")
        print(f"       Due:      {due}  |  Priority: {priority}")
        if notes:
            print(f"       Notes:    {notes}")

        while True:
            choice = input("       Add to Reminders? [y]es / [n]o / [a]ll / [s]kip all: ").strip().lower()
            if choice in ("y", "yes"):
                approved.append(reminder)
                print("       ✓ Approved\n")
                break
            elif choice in ("n", "no"):
                print("       ✗ Skipped\n")
                break
            elif choice in ("a", "all"):
                approved.extend(reminders[i - 1:])
                print(f"       ✓ All remaining {len(reminders) - i + 1} reminder(s) approved\n")
                return approved
            elif choice in ("s", "skip all"):
                print("       ✗ Skipping all remaining reminders\n")
                return approved
            else:
                print("       Please enter y, n, a, or s.")

    return approved


# ─────────────────────────────────────────────
#  MAIN
# ─────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Life Management Tool — summarise Apple Notes with Claude AI"
    )
    parser.add_argument("--days", type=int, default=7,
                        help="Number of days to look back (default: 7)")
    parser.add_argument("--no-calendar", action="store_true",
                        help="Skip adding events to Apple Calendar")
    parser.add_argument("--no-reminders", action="store_true",
                        help="Skip adding items to Apple Reminders")
    parser.add_argument("--dry-run", action="store_true",
                        help="Analyse notes but don't write to Calendar or Reminders")
    parser.add_argument("--calendar", default=DEFAULT_CALENDAR,
                        help=f"Calendar name to add events to (default: {DEFAULT_CALENDAR})")
    parser.add_argument("--all-notes", action="store_true",
                        help="Skip note selection and analyse all notes found")
    parser.add_argument("--yes", action="store_true",
                        help="Auto-approve all calendar events and reminders (for unattended/scheduled runs)")
    parser.add_argument("--email", default=EMAIL_RECIPIENT, metavar="ADDRESS",
                        help="Send the summary email to this address via Mail.app (e.g. you@gmail.com)")
    args = parser.parse_args()

    if args.dry_run:
        args.no_calendar = True
        args.no_reminders = True

    print("\n╔══════════════════════════════════════╗")
    print("║      Life Management Tool            ║")
    print("╚══════════════════════════════════════╝\n")

    # Initialise Anthropic client once (used for both image analysis and note analysis)
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        print("❌  ANTHROPIC_API_KEY environment variable is not set.")
        print("   Run: export ANTHROPIC_API_KEY='your-key-here'")
        print("   Get your key at: https://console.anthropic.com/")
        sys.exit(1)
    client = anthropic.Anthropic(api_key=api_key)

    # 1. Fetch notes
    print(f"📓  Fetching Apple Notes from the last {args.days} days...")
    note_cache = load_note_cache()
    notes = fetch_apple_notes(days=args.days)

    if not notes:
        print("   No notes found. Check that Notes has content from the last",
              args.days, "days.")
        return
    else:
        print(f"   Found {len(notes)} note(s).")

    # Filter out notes whose content hasn't changed since the last run —
    # these are iCloud sync touches, not genuine edits.
    notes, note_hashes = filter_sync_only_notes(notes, note_cache)
    if not notes:
        print("   All notes are unchanged since last run (likely iCloud sync). Nothing to do.")
        return

    # 2. Select notes to analyse
    if args.all_notes:
        print(f"   Using all {len(notes)} notes (--all-notes flag set).\n")
    else:
        notes = select_notes(notes)
        if not notes:
            print("No notes selected. Exiting.")
            return

    # 3. Extract & analyse image attachments
    print("🖼️   Checking notes for image attachments...")
    notes = enrich_notes_with_attachments(notes, client)
    has_images = any(n.get("has_images") for n in notes)
    if not has_images:
        print("   No image attachments found.\n")
    else:
        print()

    # 4. Analyse with Claude
    analysis = analyze_notes_with_claude(notes, client)

    # 5. Add to Calendar (with confirmation, or auto-approve with --yes)
    calendar_events = analysis.get("calendar_events", [])
    if calendar_events and not args.no_calendar:
        if args.yes:
            approved_events = calendar_events  # unattended: approve all automatically
            print(f"📅  Auto-approving all {len(approved_events)} calendar event(s) (--yes)...")
        else:
            approved_events = confirm_calendar_events(calendar_events)
        if approved_events:
            print(f"📅  Adding {len(approved_events)} event(s) to Apple Calendar...")
            added = add_to_calendar(approved_events, calendar_name=args.calendar)
            print(f"   ✓ Added {added} / {len(approved_events)} events")
        else:
            print("📅  No calendar events added.")
    elif calendar_events and args.no_calendar:
        print(f"\n📅  (Skipping Calendar — {len(calendar_events)} events identified)")

    # 6. Add to Reminders (with confirmation, or auto-approve with --yes)
    reminders = analysis.get("reminders", [])
    if reminders and not args.no_reminders:
        if args.yes:
            approved_reminders = reminders  # unattended: approve all automatically
            print(f"🔔  Auto-approving all {len(approved_reminders)} reminder(s) (--yes)...")
        else:
            approved_reminders = confirm_reminders(reminders)
        if approved_reminders:
            print(f"🔔  Adding {len(approved_reminders)} reminder(s) to Apple Reminders...")
            added = add_to_reminders(approved_reminders)
            print(f"   ✓ Added {added} / {len(approved_reminders)} reminders")
        else:
            print("🔔  No reminders added.")
    elif reminders and args.no_reminders:
        print(f"\n🔔  (Skipping Reminders — {len(reminders)} reminders identified)")

    # 7. Save summary
    OUTPUT_DIR.mkdir(exist_ok=True)
    date_str = datetime.now().strftime("%Y-%m-%d")
    output_path = OUTPUT_DIR / f"summary_{date_str}.md"

    markdown = generate_markdown_summary(analysis, notes, args.days)
    output_path.write_text(markdown, encoding="utf-8")

    print(f"\n✅  Summary saved to: {output_path}")

    # Update the content-hash cache so next run can detect iCloud sync touches
    save_note_cache(notes, note_hashes)

    # Print a quick preview of action items
    action_items = analysis.get("action_items", [])
    if action_items:
        print(f"\n{'─'*40}")
        print(f"TOP ACTION ITEMS ({len(action_items)} total):")
        print(f"{'─'*40}")
        high_priority = [a for a in action_items if a.get("priority") == "High"]
        preview = high_priority[:3] if high_priority else action_items[:3]
        for item in preview:
            priority = item.get("priority", "Medium")
            emoji = {"High": "🔴", "Medium": "🟡", "Low": "🟢"}.get(priority, "⚪")
            print(f"{emoji} {item.get('task', '')}")
            print(f"   Deadline: {item.get('suggested_deadline', 'TBD')}")

    insights = analysis.get("insights", [])
    if insights:
        print(f"\n{'─'*40}")
        print("KEY INSIGHT:")
        print(f"{'─'*40}")
        print(f"💡 {insights[0]}")

    print(f"\n{'─'*40}")
    print("Open your summary:")
    print(f"   open \"{output_path}\"")
    print(f"{'─'*40}\n")

    # 8. Send email summary if an address was provided
    if args.email:
        send_email_summary(markdown, args.email, date_str)


if __name__ == "__main__":
    main()
