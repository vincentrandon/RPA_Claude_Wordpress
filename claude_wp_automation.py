#!/usr/bin/env python3
"""
Claude Desktop + WordPress automation (macOS)

This script:
- Launches Claude Desktop and navigates to the "Projets" view, searches your language-specific project (e.g., "Discover - Title FR/EN/DE"), then opens it.
- Sends an initial instruction in French describing the workflow.
- For each configured WordPress site, retrieves posts scheduled for tomorrow (status=future),
  sends each post content to Claude, then waits for you to copy Claude's JSON reply
  (containing best_seo_title) to the clipboard. It parses the title and updates the post.

Because full UI element introspection is brittle across systems, this uses a one-time
calibration to capture on-screen coordinates for key clicks in Claude. Run:
    python claude_wp_automation.py calibrate
then follow prompts to point at:
- "Projets" button
- "Rechercher des projets" input
- The list item matching your project label (e.g., "Discover - Title …")
- First conversation in the project (after opening the project)
- Chat input area ("Comment puis-je vous aider ?" / "Répondre à Claude...")

Usage examples:
- Calibrate UI points:
    python claude_wp_automation.py calibrate
- Run for a single site key from config/sites.yaml:
    python claude_wp_automation.py run --site mysite
- Run for all sites:
    python claude_wp_automation.py run --all

Requirements: pyautogui, requests, pyyaml, pyperclip
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional
import threading
import signal

import pyautogui
import pyperclip
import requests
import yaml
import re
import hashlib


# -------------------------
# Configuration data models
# -------------------------

CONFIG_DIR = os.path.join("config")
SITES_YAML = os.path.join(CONFIG_DIR, "sites.yaml")
UI_POINTS_JSON = os.path.join(CONFIG_DIR, "ui_points.json")
STATE_DIR = os.path.join("state")
SEEN_JSON_FILE = os.path.join(STATE_DIR, "claude_seen.json")


@dataclass
class SiteConfig:
    key: str
    base_url: str
    username: str
    application_password: str
    languages: Optional[List[str]] = None
    exclude_languages: Optional[List[str]] = None


def load_sites_config() -> Dict[str, SiteConfig]:
    if not os.path.exists(SITES_YAML):
        raise FileNotFoundError(
            f"Missing sites config: {SITES_YAML}. Create it from the sample in README."
        )
    with open(SITES_YAML, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    sites: Dict[str, SiteConfig] = {}
    for key, data in (raw.get("sites") or {}).items():
        sites[key] = SiteConfig(
            key=key,
            base_url=data["base_url"].rstrip("/"),
            username=data["username"],
            application_password=data["application_password"],
            languages=[str(x).lower() for x in (data.get("languages") or [])] or None,
            exclude_languages=[str(x).lower() for x in (data.get("exclude_languages") or [])] or None,
        )
    if not sites:
        raise ValueError("No sites found in config/sites.yaml under key 'sites'.")
    return sites


def ensure_config_dir():
    os.makedirs(CONFIG_DIR, exist_ok=True)
    os.makedirs(STATE_DIR, exist_ok=True)


def _json_compact(obj: Dict[str, Any]) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _hash_str(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def load_seen_json() -> Dict[str, Dict[str, Any]]:
    if not os.path.exists(SEEN_JSON_FILE):
        return {}
    try:
        with open(SEEN_JSON_FILE, "r", encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:
        return {}


def save_seen_json(data: Dict[str, Dict[str, Any]]):
    ensure_config_dir()
    with open(SEEN_JSON_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def mark_json_seen(site_key: str, obj: Dict[str, Any]):
    data = load_seen_json()
    site = data.setdefault(site_key, {})
    seen = site.setdefault("seen_hashes", [])
    h = _hash_str(_json_compact(obj))
    if h not in seen:
        seen.append(h)
    save_seen_json(data)


def is_json_seen(site_key: str, obj: Dict[str, Any]) -> bool:
    data = load_seen_json()
    site = data.get(site_key) or {}
    seen = site.get("seen_hashes") or []
    h = _hash_str(_json_compact(obj))
    return h in seen


# --------------------
# WordPress REST client
# --------------------

class WordPressClient:
    def __init__(self, site: SiteConfig, timeout: int = 20):
        self.site = site
        self.base_api = f"{site.base_url}/wp-json/wp/v2"
        self.auth = (site.username, site.application_password)
        self.timeout = timeout

    def _req(self, method: str, path: str, **kwargs) -> requests.Response:
        url = f"{self.base_api}{path}"
        resp = requests.request(
            method,
            url,
            auth=self.auth,
            timeout=self.timeout,
            **kwargs,
        )
        if not resp.ok:
            raise requests.HTTPError(f"{method} {url} -> {resp.status_code}: {resp.text}")
        return resp

    def get_scheduled_for_tomorrow(self, per_page: int = 100, lang: Optional[str] = None) -> List[Dict[str, Any]]:
        # Fetch future posts and filter locally to tomorrow (site local time assumed ≈ system time)
        posts: List[Dict[str, Any]] = []
        page = 1
        # Compute tomorrow local date bounds
        now = dt.datetime.now()
        tomorrow = (now + dt.timedelta(days=1)).date()
        start = dt.datetime.combine(tomorrow, dt.time.min)
        end = dt.datetime.combine(tomorrow, dt.time.max)

        while True:
            resp = self._req(
                "GET",
                "/posts",
                params={
                    k: v for k, v in {
                        "status": "future",
                        "per_page": per_page,
                        "page": page,
                        "_fields": "id,title,content,date,date_gmt,link",
                        # WPML/Polylang commonly support `lang` to filter posts.
                        "lang": (lang or None),
                    }.items() if v is not None
                },
            )
            batch = resp.json()
            if not batch:
                break
            for p in batch:
                # Parse scheduled date in local time (WordPress returns local time in 'date')
                try:
                    d = dt.datetime.fromisoformat(p["date"].replace("Z", "+00:00"))
                except Exception:
                    # Fallback to date_gmt
                    d = dt.datetime.fromisoformat(p["date_gmt"].replace("Z", "+00:00"))
                if start <= d <= end:
                    posts.append(p)
            # Pagination: break if less than per_page
            if len(batch) < per_page:
                break
            page += 1
        return posts

    def update_post_title(self, post_id: int, new_title: str) -> Dict[str, Any]:
        resp = self._req(
            "POST",
            f"/posts/{post_id}",
            json={"title": new_title},
            headers={"Content-Type": "application/json"},
        )
        return resp.json()


# -----------------------
# Claude UI interactions
# -----------------------

def get_project_search_term(lang: str) -> str:
    """Return the Claude project search label for a given language.
    Example outputs: "Discover - Title FR", "Discover - Title EN", "Discover - Title DE".
    Defaults to upper-cased language code.
    """
    code = (lang or "").strip() or "FR"
    return f"Discover - Title {code.upper()}"

def launch_claude() -> None:
    # Try common app names
    candidates = ["Claude", "Claude Desktop"]
    launched = False
    for app_name in candidates:
        try:
            subprocess.run(["open", "-a", app_name], check=True)
            launched = True
            break
        except subprocess.CalledProcessError:
            continue
    if not launched:
        # Fallback to app bundle paths
        for path in ["/Applications/Claude.app", "/Applications/Claude Desktop.app"]:
            if os.path.exists(path):
                subprocess.run(["open", path], check=True)
                launched = True
                break
    if not launched:
        raise RuntimeError("Unable to launch Claude Desktop. Please install/open it manually.")
    # Give it time to become frontmost
    time.sleep(3.5)


def read_ui_points() -> Dict[str, Dict[str, int]]:
    if not os.path.exists(UI_POINTS_JSON):
        raise FileNotFoundError(
            f"Missing UI points file: {UI_POINTS_JSON}. Run 'calibrate' first."
        )
    with open(UI_POINTS_JSON, "r", encoding="utf-8") as f:
        return json.load(f)


def save_ui_points(points: Dict[str, Dict[str, int]]) -> None:
    ensure_config_dir()
    with open(UI_POINTS_JSON, "w", encoding="utf-8") as f:
        json.dump(points, f, indent=2)


def prompt_point(label: str) -> Dict[str, int]:
    print(f"Positionnez votre curseur sur: {label}, puis appuyez Entrée ici…", flush=True)
    input()
    x, y = pyautogui.position()
    print(f"Enregistré {label} à ({x}, {y})")
    return {"x": x, "y": y}


def calibrate_ui_points() -> None:
    ensure_config_dir()
    print("Calibration Claude Desktop — assurez-vous que la fenêtre est au premier plan et stable.")
    print("Vous allez pointer successivement sur 5 éléments dans Claude.")
    print("Astuce: maximisez la fenêtre de Claude pour une meilleure stabilité.")
    time.sleep(1)

    # Optionally launch Claude
    try:
        launch_claude()
    except Exception as e:
        print(f"Avertissement: lancement Claude non garanti ({e}). Continuez si déjà ouvert.")

    points = {}
    points["btn_projets"] = prompt_point("le bouton 'Projets'")
    points["input_rechercher_projets"] = prompt_point("le champ 'Rechercher des projets'")
    print("Dans le champ de recherche, tapez votre libellé de projet (ex: 'Discover - Title') avant de capturer l'élément suivant.")
    points["item_wordpress_posts"] = prompt_point("l'item de liste correspondant au projet (ex: 'Discover - Title …')")
    print("Cliquez maintenant sur cet item pour ouvrir le projet, attendez l'affichage des conversations.")
    points["first_conversation"] = prompt_point("la première conversation de la liste du projet")
    points["chat_input"] = prompt_point("la zone de saisie du chat (en bas)")

    save_ui_points(points)
    print(f"Calibration enregistrée dans {UI_POINTS_JSON}")


def click_point(pt: Dict[str, int], y_safety_offset: int = 0):
    x, y = pt["x"], pt["y"]
    if y < 50:
        y += max(6, y_safety_offset)
    pyautogui.moveTo(x, y, duration=0.2)
    pyautogui.click()


def type_text(text: str, delay: float = 0.0):
    pyautogui.typewrite(text, interval=delay)


def paste_text(text: str):
    # Place text into clipboard then Cmd+V for reliability with special chars
    # Use macOS pbcopy for large payloads to avoid transient clipboard issues
    try:
        p = subprocess.Popen(["pbcopy"], stdin=subprocess.PIPE)
        _ = p.communicate(input=text.encode("utf-8"))
    except Exception:
        # Fallback to pyperclip if pbcopy unavailable
        pyperclip.copy(text)
    # Give the system time to register large clipboards
    time.sleep(0.6 if len(text or "") > 20000 else 0.2)
    # Prefer menu-based paste (handles complex focus/IME better), fallback to Cmd+V
    if not paste_via_menu():
        print("DEBUG: Menu paste failed; using Cmd+V fallback…")
        try:
            pyautogui.keyDown("command")
            pyautogui.press("v")
            pyautogui.keyUp("command")
        except Exception:
            # Fallback to hotkey
          pyautogui.hotkey("command", "v")


def paste_via_menu() -> bool:
    """Trigger Edit→Paste (French: Modifier/Édition → Coller) via AppleScript.
    Returns True if the click command succeeded.
    """
    script = (
        'tell application "System Events"\n'
        '  repeat with pname in {"Claude", "Claude Desktop"}\n'
        '    try\n'
        '      tell process pname\n'
        '        set frontmost to true\n'
        '        repeat with m in {"Modifier", "Édition", "Edition", "Edit"}\n'
        '          try\n'
        '            click menu item "Coller" of menu m of menu bar 1\n'
        '            return "ok"\n'
        '          end try\n'
        '          try\n'
        '            click menu item "Paste" of menu m of menu bar 1\n'
        '            return "ok"\n'
        '          end try\n'
        '        end repeat\n'
        '      end tell\n'
        '    end try\n'
        '  end repeat\n'
        'end tell\n'
        'return "fail"'
    )
    out = _osascript(script)
    if out.strip().lower() == 'ok':
        print("DEBUG: Pasted via menu ‘Coller/Paste’.")
        return True
    return False


def select_all_via_menu() -> bool:
    """Trigger Edit/Modifier → Select All/Tout sélectionner via AppleScript."""
    script = (
        'tell application "System Events"\n'
        '  repeat with pname in {"Claude", "Claude Desktop"}\n'
        '    try\n'
        '      tell process pname\n'
        '        set frontmost to true\n'
        '        repeat with m in {"Modifier", "Édition", "Edition", "Edit"}\n'
        '          try\n'
        '            click menu item "Tout sélectionner" of menu m of menu bar 1\n'
        '            return "ok"\n'
        '          end try\n'
        '          try\n'
        '            click menu item "Select All" of menu m of menu bar 1\n'
        '            return "ok"\n'
        '          end try\n'
        '        end repeat\n'
        '      end tell\n'
        '    end try\n'
        '  end repeat\n'
        'end tell\n'
        'return "fail"'
    )
    out = _osascript(script)
    if out.strip().lower() == 'ok':
        print("DEBUG: Selected all via menu ‘Tout sélectionner/Select All’.")
        return True
    return False


def copy_via_menu() -> bool:
    """Trigger Edit/Modifier → Copy/Copier via AppleScript."""
    script = (
        'tell application "System Events"\n'
        '  repeat with pname in {"Claude", "Claude Desktop"}\n'
        '    try\n'
        '      tell process pname\n'
        '        set frontmost to true\n'
        '        repeat with m in {"Modifier", "Édition", "Edition", "Edit"}\n'
        '          try\n'
        '            click menu item "Copier" of menu m of menu bar 1\n'
        '            return "ok"\n'
        '          end try\n'
        '          try\n'
        '            click menu item "Copy" of menu m of menu bar 1\n'
        '            return "ok"\n'
        '          end try\n'
        '        end repeat\n'
        '      end tell\n'
        '    end try\n'
        '  end repeat\n'
        'end tell\n'
        'return "fail"'
    )
    out = _osascript(script)
    if out.strip().lower() == 'ok':
        print("DEBUG: Copied via menu ‘Copier/Copy’.")
        return True
    return False


def focus_chat_input(points: Dict[str, Dict[str, int]]):
    """Robustly focus the chat input ("Répondre à Claude") with a few retries/offsets."""
    cx = points["chat_input"]["x"]
    cy = points["chat_input"]["y"]
    focus_claude()
    # Ensure we're near the bottom of the conversation
    try:
        pyautogui.scroll(-1200)
        time.sleep(0.2)
    except Exception:
        pass
    # Try a sequence of clicks to catch the editable area
    for dx, dy in [(0, 0), (0, -10), (50, -6), (80, -8), (120, -10)]:
        pyautogui.moveTo(cx + dx, cy + dy, duration=0.18)
        pyautogui.click()
        time.sleep(0.24)
        # Tiny type/backspace to lock focus without polluting content
        try:
            pyautogui.typewrite(" ")
            time.sleep(0.05)
            pyautogui.press("backspace")
        except Exception:
            pass
    # Final click directly on the calibrated point
    pyautogui.moveTo(cx, cy, duration=0.15)
    pyautogui.click()
    time.sleep(0.2)


# Note: menu-based single paste is reliable; chunking is no longer needed.


def send_message_html(points: Dict[str, Dict[str, int]], html: str):
    """Focus the chat input, paste HTML content, and send with Enter."""
    payload_len = len(html or "")
    print(f"DEBUG: Preparing to send payload of {payload_len} chars")
    print("DEBUG: Focusing chat input…")
    # Ensure focus and small settle
    focus_chat_input(points)
    time.sleep(0.5)
    # Re-click input right before actions to avoid losing focus
    try:
        click_point(points["chat_input"])  # ensure focus retained
    except Exception:
        pass
    time.sleep(0.2)
    # Marker technique: type a marker, move cursor left, paste, then delete marker
    print("DEBUG: Typing marker 'a' to assert focus…")
    pyautogui.typewrite("a")
    time.sleep(0.08)
    pyautogui.press("left")
    time.sleep(0.08)
    print("DEBUG: Pasting full payload via menu…")
    paste_text(html)
    # Allow UI to insert content
    time.sleep(0.8 if payload_len > 20000 else 0.5)
    print("DEBUG: Deleting marker 'a' after paste…")
    pyautogui.press("delete")
    time.sleep(0.1)
    # Send
    print("DEBUG: Pressing Enter to send…")
    pyautogui.press("enter")
    # Give Claude time to register the message
    time.sleep(0.6)
    # Try a gentle scroll to ensure newest input area remains visible
    try:
        pyautogui.scroll(-400)
    except Exception:
        pass


# -------------
# App focus/wait
# -------------

def _osascript(cmd: str) -> str:
    try:
        out = subprocess.check_output(["osascript", "-e", cmd], text=True).strip()
        return out
    except subprocess.CalledProcessError:
        return ""


def show_completion_notification(title: str, message: str, sound: str = "default"):
    """Display a native macOS notification using osascript."""
    # Use proper AppleScript string formatting
    script = [
        'display notification',
        f'"{message}"',
        'with title',
        f'"{title}"',
        'sound name',
        f'"{sound}"'
    ]
    try:
        _osascript(' '.join(script))
    except Exception as e:
        print(f"Erreur lors de l'affichage de la notification: {e}")


def show_completion_dialog(title: str, message: str):
    """Display a native macOS dialog box using osascript."""
    # Use proper AppleScript string formatting
    script = [
        'display dialog',
        f'"{message}"',
        'with title',
        f'"{title}"',
        'buttons {"OK"}',
        'default button "OK"',
        'with icon note'
    ]
    try:
        _osascript(' '.join(script))
    except Exception as e:
        print(f"Erreur lors de l'affichage de la boîte de dialogue: {e}")


def is_claude_running() -> bool:
    for name in ("Claude", "Claude Desktop"):
        out = _osascript(f'tell application "System Events" to (name of processes) contains "{name}"')
        if out.lower() in ("true", "vrai"):
            return True
    return False


def claude_window_count() -> int:
    count = 0
    for name in ("Claude", "Claude Desktop"):
        out = _osascript(
            'tell application "System Events" to try\n'
            f'  count windows of process "{name}"\n'
            'on error\n'
            '  0\n'
            'end try'
        )
        try:
            count += int(out) if out else 0
        except ValueError:
            pass
    return count


def is_claude_frontmost() -> bool:
    for name in ("Claude", "Claude Desktop"):
        out = _osascript(
            'tell application "System Events" to try\n'
            f'  frontmost of process "{name}"\n'
            'on error\n'
            '  false\n'
            'end try'
        )
        if out.lower() in ("true", "vrai"):
            return True
    return False


def _activate_app(name: str):
    _osascript(
        'try\n'
        f'  tell application "{name}" to activate\n'
        'end try'
    )


def focus_claude():
    # Try activate by name without surfacing AppleScript errors
    for name in ("Claude", "Claude Desktop"):
        _activate_app(name)
    time.sleep(0.8)


def set_claude_window_bounds(x: int, y: int, w: int, h: int):
    script = (
        'tell application "System Events"\n'
        '  repeat with pname in {"Claude", "Claude Desktop"}\n'
        '    try\n'
        '      tell process pname\n'
        '        if (count of windows) > 0 then\n'
        f'          set position of window 1 to {{{x}, {y}}}\n'
        f'          set size of window 1 to {{{w}, {h}}}\n'
        '        end if\n'
        '      end tell\n'
        '    end try\n'
        '  end repeat\n'
        'end tell'
    )
    _osascript(script)


def wait_until(predicate, timeout: float = 15.0, interval: float = 0.3) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            if predicate():
                return True
        except Exception:
            pass
        time.sleep(interval)
    return False


# -----------------------------
# Read Claude reply automatically
# -----------------------------

JSON_OBJ_RE = re.compile(r"\{[\s\S]*?\}")


def _extract_json_with_key(text: str, key: str = 'best_seo_title') -> Optional[Dict[str, Any]]:
    candidates = JSON_OBJ_RE.findall(text or "")
    last_good = None
    for chunk in candidates:
        if key not in chunk:
            continue
        try:
            obj = json.loads(chunk)
            if isinstance(obj, dict) and key in obj:
                last_good = obj
        except Exception:
            continue
    return last_good


def _extract_all_json_with_key(text: str, key: str = 'best_seo_title') -> List[Dict[str, Any]]:
    found: List[Dict[str, Any]] = []
    for chunk in JSON_OBJ_RE.findall(text or ""):
        if key not in chunk:
            continue
        try:
            obj = json.loads(chunk)
            if isinstance(obj, dict) and key in obj:
                found.append(obj)
        except Exception:
            continue
    return found


def try_copy_last_assistant_json(points: Dict[str, Dict[str, int]], timeout: float = 25.0) -> Optional[Dict[str, Any]]:
    # Simplified: reuse Select-All strategy
    return try_select_all_last_json(points, site_key="_default", timeout=timeout)


def select_all_french_keyboard():
    """Execute Cmd+A for French AZERTY keyboard.
    On AZERTY, the physical Q key produces the 'A' character for Select All.
    """
    # Regardless of layout, pyautogui expects the logical key 'a' for Select All
    pyautogui.hotkey("command", "a")


def try_select_all_last_json(points: Dict[str, Dict[str, int]], site_key: str, timeout: float = 25.0) -> Optional[Dict[str, Any]]:
    """Select all conversation text, copy, and parse the last new JSON for this site.
    This approach is robust to UI structure and avoids per-bubble selection.
    """
    focus_claude()
    end = time.time() + timeout

    # Click conversation area (not input) to ensure selection targets the thread, not the input box
    base_x = points["chat_input"]["x"]
    base_y = max(100, points["chat_input"]["y"] - 240)

    last_clip = pyperclip.paste()

    while time.time() < end:
        # Ensure Claude is still running before attempting selection
        if not is_claude_running() or claude_window_count() == 0:
            print("Claude Desktop fermé pendant la sélection. Arrêt...")
            return None
            
        # Focus Claude and ensure proper window state
        focus_claude()
        if not wait_until(is_claude_frontmost, timeout=3.0):
            print("Impossible de mettre Claude au premier plan")
            return None
            
        # Click in conversation area to focus it
        pyautogui.moveTo(base_x, base_y, duration=0.2)
        pyautogui.click()
        time.sleep(0.3)  # Give time for focus to settle
        
        # Verify Claude is still frontmost after click
        if not is_claude_frontmost():
            print("Claude a perdu le focus après le clic")
            time.sleep(0.5)
            continue
            
        # Use Cmd+A properly adapted for French AZERTY keyboard
        try:
            # Prefer menu-based Select All to avoid keyboard layout issues
            if not select_all_via_menu():
                select_all_french_keyboard()
            time.sleep(0.15)

            # Verify Claude is still running after selection
            if not is_claude_running() or claude_window_count() == 0:
                print("Claude Desktop s'est fermé pendant la sélection")
                return None

            # Copy via menu for reliability; fallback to Cmd+C
            if not copy_via_menu():
                pyautogui.hotkey("command", "c")
            time.sleep(0.25)

        except Exception as e:
            print(f"Erreur lors de la sélection/copie: {e}")
            time.sleep(0.4)
            continue
            
        data = (pyperclip.paste() or "").strip()
        if not data or data == (last_clip or ""):
            # Try to force redraw/scroll to ensure newest is in view
            pyautogui.scroll(-1200)
            time.sleep(0.3)
            last_clip = data
            continue
        last_clip = data

        # Extract all JSONs and prefer the last; if seen-filter applies, pick last unseen
        objs = _extract_all_json_with_key(data, key="best_seo_title")
        if not objs:
            time.sleep(0.2)
            continue
        # Prefer newest unseen
        for obj in reversed(objs):
            if not is_json_seen(site_key, obj):
                return obj
        # Otherwise, return the last one
        return objs[-1]

    return None


# (OCR fallback removed per copy-only strategy)


# (macOS Accessibility fallback removed per copy-only strategy)


def goto_wordpress_project(points: Dict[str, Dict[str, int]]):
    # Ensure app focused
    focus_claude()
    wait_until(lambda: is_claude_running() and claude_window_count() > 0, timeout=20)

    # Normalize window position/size so calibrated points remain valid
    sw, sh = pyautogui.size()
    target_x, target_y = 20, 40
    target_w, target_h = max(1000, sw - 40), max(700, sh - 80)
    set_claude_window_bounds(target_x, target_y, target_w, target_h)
    time.sleep(0.8)

    click_point(points["btn_projets"], y_safety_offset=10)  # Open Projets
    time.sleep(1.2)

    click_point(points["input_rechercher_projets"])  # Focus search field
    time.sleep(0.6)

    # # Clear existing text: select all then delete
    # pyautogui.hotkey("command", "a")
    # time.sleep(0.2)
    # pyautogui.press("backspace")
    # time.sleep(0.2)

    # Select any existing text (triple-click) then paste search term
    try:
        pyautogui.click(clicks=3, interval=0.15)
        time.sleep(0.2)
    except Exception:
        pass
    # Paste to avoid keyboard layout issues (e.g., AZERTY mapping)
    # Search for the project using the new phrasing
    paste_text("Discover - Title")
    time.sleep(1.0)

    # Prefer keyboard navigation: open first result with Down + Enter
    try:
        pyautogui.press("down")
        time.sleep(0.1)
        pyautogui.press("enter")
    except Exception:
        # Fallback to calibrated click if needed
        click_point(points["item_wordpress_posts"])  # Open the project
    # Give time for project to load
    time.sleep(2.5)

    # Click the first conversation within the project, if calibrated
    try:
        fc = points.get("first_conversation")
        if fc:
            click_point(fc)
            time.sleep(1.2)
    except Exception:
        # If not available, proceed — later steps will still target chat input
        pass


INITIAL_INSTRUCTION = (
    "Nous allons connecter un site WordPress via l'API et récupérer, pour le MÊME SITE, tous les articles prévus pour demain.\n"
    "Pour chaque article, je collerai intégralement le contenu. Réponds UNIQUEMENT avec un JSON strict de la forme: \n"
    "{\n  \"best_seo_title\": \"Titre optimisé\"\n}\n"
    "Sans texte additionnel, pas de commentaires. Lorsque je fournis un nouvel article, reste dans la même conversation et renvoie uniquement ce JSON."
)


def _detect_lang_from_link(link: str) -> Optional[str]:
    try:
        from urllib.parse import urlparse, parse_qs
        u = urlparse(link or "")
        # Query param hints (WPML/Polylang)
        qs = parse_qs(u.query or "")
        for key in ("lang", "wpml_language"):
            v = qs.get(key)
            if v and isinstance(v, list) and v[0]:
                return v[0].lower()
        # Path segment hints like /en/ or /fr/
        parts = [p for p in (u.path or "").split("/") if p]
        if parts:
            head = parts[0].lower()
            if head in ("en", "fr", "en-us", "en-gb", "fr-fr"):
                # Normalize common variants
                if head.startswith("en"):
                    return "en"
                if head.startswith("fr"):
                    return "fr"
        # Subdomain like en.domain.tld
        host = (u.hostname or "").lower()
        if host.startswith("en."):
            return "en"
        if host.startswith("fr."):
            return "fr"
    except Exception:
        pass
    return None


def goto_language_project(points: Dict[str, Dict[str, int]], lang: str):
    term = get_project_search_term(lang)
    # Ensure app focused and window normalized
    focus_claude()
    wait_until(lambda: is_claude_running() and claude_window_count() > 0, timeout=20)
    sw, sh = pyautogui.size()
    set_claude_window_bounds(20, 40, max(1000, sw - 40), max(700, sh - 80))
    time.sleep(0.6)

    click_point(points["btn_projets"], y_safety_offset=10)
    time.sleep(0.8)
    click_point(points["input_rechercher_projets"])  # Focus search
    time.sleep(0.4)
    # Triple-click to select existing search, clear, then paste
    try:
        pyautogui.click(clicks=3, interval=0.12)
        time.sleep(0.15)
    except Exception:
        pass
    try:
        pyautogui.press("backspace")
        time.sleep(0.1)
    except Exception:
        pass
    paste_text(term)
    time.sleep(1.0)
    # Try keyboard open of the first result
    try:
        pyautogui.press("down")
        time.sleep(0.12)
        pyautogui.press("enter")
    except Exception:
        pass
    time.sleep(0.8)
    # Fallback: click a calibrated item if available (lang-specific first)
    lang_item_key = f"item_wordpress_posts_{lang.lower()}"
    target_item = points.get(lang_item_key) or points.get("item_wordpress_posts")
    if target_item:
        click_point(target_item)
        time.sleep(1.2)
    # Enter first conversation and be ready to paste
    fc = points.get("first_conversation")
    if fc:
        click_point(fc)
        time.sleep(0.8)
    # Focus chat input area (even if we couldn't click first_conversation)
    click_point(points["chat_input"])  # bottom input
    time.sleep(0.6)

class ClaudeWatchdog(threading.Thread):
    def __init__(self, interval: float = 1.0, grace_seconds: float = 8.0, try_relaunch: bool = True, relaunch_wait: float = 4.0):
        super().__init__(daemon=True)
        self.interval = interval
        self.grace_seconds = grace_seconds
        self.try_relaunch = try_relaunch
        self.relaunch_wait = relaunch_wait
        self._stop = threading.Event()
        self._bad_since: Optional[float] = None
        self._relaunched_this_cycle = False

    def stop(self):
        self._stop.set()

    def _interrupt(self, reason: str):
        print("\n" + reason)
        try:
            os.kill(os.getpid(), signal.SIGINT)
        except Exception:
            os._exit(2)

    def run(self):
        # Periodically check if Claude is running and has a window
        while not self._stop.is_set():
            running = is_claude_running()
            windows = claude_window_count() if running else 0
            healthy = running and windows > 0

            if healthy:
                # Reset bad state
                self._bad_since = None
                self._relaunched_this_cycle = False
            else:
                now = time.time()
                if self._bad_since is None:
                    self._bad_since = now
                elapsed = now - self._bad_since

                if elapsed >= self.grace_seconds:
                    # Optionally try a relaunch once per bad cycle
                    if self.try_relaunch and not self._relaunched_this_cycle:
                        print("\nClaude Desktop inactif — tentative de relance…")
                        try:
                            launch_claude()
                            focus_claude()
                        except Exception as e:
                            print(f"Relance Claude échouée: {e}")
                        time.sleep(self.relaunch_wait)
                        # After relaunch wait, give another grace window
                        self._bad_since = time.time()
                        self._relaunched_this_cycle = True
                    else:
                        self._interrupt("Détection persistante: Claude Desktop fermé (application ou fenêtre). Interruption…")
                        break

            time.sleep(self.interval)


def wait_for_clipboard_json(prompt: str = "") -> Dict[str, Any]:
    raise RuntimeError("Manual clipboard prompt disabled in copy-only mode")


def run_for_site(site: SiteConfig, points: Dict[str, Dict[str, int]]):
    print(f"Site: {site.key} — récupération des articles programmés pour demain…")
    wp = WordPressClient(site)

    # Determine languages to fetch. Default to fr/en if not specified.
    languages = (site.languages or ["fr", "en"])
    # Apply exclusion list if provided
    if site.exclude_languages:
        excl = set(site.exclude_languages)
        languages = [l for l in languages if l not in excl]
    if not languages:
        print("Aucune langue à traiter après exclusion. Passage du site…")
        return

    posts_by_lang: Dict[str, List[Dict[str, Any]]] = {}
    total = 0
    for lang in languages:
        try:
            batch = wp.get_scheduled_for_tomorrow(lang=lang)
        except Exception as e:
            print(f"Avertissement: échec de récupération pour langue '{lang}': {e}")
            batch = []
        # Annotate language (fallback to detection from URL)
        annotated: List[Dict[str, Any]] = []
        for p in batch:
            p2 = dict(p)
            p2["_lang"] = lang or _detect_lang_from_link(p.get("link", "")) or lang
            annotated.append(p2)
        if annotated:
            posts_by_lang[lang] = annotated
            total += len(annotated)

    # Fallback: if nothing found for configured languages, try without lang filter
    if total == 0:
        try:
            batch = wp.get_scheduled_for_tomorrow()
        except Exception as e:
            print(f"Échec de récupération des articles: {e}")
            batch = []
        for p in batch:
            lang = _detect_lang_from_link(p.get("link", "")) or (languages[0] if languages else "fr")
            posts_by_lang.setdefault(lang, []).append(dict(p, _lang=lang))
        total = sum(len(v) for v in posts_by_lang.values())

    if total == 0:
        print("Aucun article programmé pour demain.")
        return

    print(f"{total} article(s) trouvé(s) au total — FR/EN.")

    # Process by language to keep the right Claude project selected
    for lang, posts in posts_by_lang.items():
        print(f"Ouverture du projet Claude pour la langue: {lang}")
        goto_language_project(points, lang)

        for i, post in enumerate(posts, start=1):
            print(f"[{lang}] Article {i}/{len(posts)} — id={post['id']} {post.get('link','')}")
            content_html = post.get("content", {}).get("rendered", "")
            if not content_html:
                print("Contenu vide, passage à l'article suivant…")
                continue
            # Debug: preview payload
            preview = (content_html or "")
            print(f"DEBUG: Payload length={len(preview)} chars; sha256={hashlib.sha256(preview.encode('utf-8')).hexdigest()[:12]}")
            print(f"DEBUG: Payload head=\n{preview[:400]}")

            focus_claude()
            # Ensure we see the latest response and the input area
            if i > 1:
                pyautogui.scroll(-800)
                time.sleep(0.4)

            # Focus input and send the content
            send_message_html(points, content_html)
            # Small settle delay before scanning for JSON
            time.sleep(0.4)
            print("Contenu envoyé à Claude. Récupération auto (Sélectionner tout)…")

            # Faster retrieval: reduce timeout since responses arrive quickly
            result = try_select_all_last_json(points, site.key, timeout=20.0)
            if not result:
                print("Aucun JSON détecté automatiquement pour cet article. Passage au suivant.")
                continue
            new_title = result.get("best_seo_title", "").strip()
            if not new_title:
                print("Titre vide, passage.")
                continue

            try:
                updated = wp.update_post_title(post["id"], new_title)
                print(f"Titre mis à jour: {updated.get('title', {}).get('rendered', new_title)}")
                try:
                    mark_json_seen(site.key, result)
                except Exception:
                    pass
            except Exception as e:
                print(f"Échec mise à jour titre pour post {post['id']}: {e}")


def main():
    parser = argparse.ArgumentParser(description="Automatisation Claude Desktop + WordPress")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("calibrate", help="Capturer les coordonnées UI de Claude Desktop")

    run_p = sub.add_parser("run", help="Exécuter l'automatisation")
    g = run_p.add_mutually_exclusive_group(required=True)
    g.add_argument("--site", help="Clé du site (config/sites.yaml)")
    g.add_argument("--all", action="store_true", help="Traiter tous les sites")

    args = parser.parse_args()

    # Safety: enable pyautogui failsafe
    pyautogui.FAILSAFE = True
    pyautogui.PAUSE = 0.2

    if args.cmd == "calibrate":
        calibrate_ui_points()
        return

    if args.cmd == "run":
        sites = load_sites_config()
        points = read_ui_points()
        # Ensure Claude is running and frontmost
        launch_claude()

        # Start watchdog to auto-interrupt if Claude closes
        watchdog = ClaudeWatchdog(interval=1.0)
        watchdog.start()

        if args.all:
            for site in sites.values():
                run_for_site(site, points)
        else:
            key = args.site
            if key not in sites:
                print(f"Site '{key}' introuvable. Sites disponibles: {', '.join(sites.keys())}")
                sys.exit(2)
            run_for_site(sites[key], points)

        # Stop watchdog cleanly
        try:
            watchdog.stop()
        except Exception:
            pass
        
        # Show completion notification
        show_completion_notification(
            "Automation WordPress", 
            "Le processus d'automatisation s'est termine avec succes!"
        )
        show_completion_dialog(
            "Processus termine", 
            "L'automatisation WordPress Claude s'est terminee avec succes."
        )


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nInterrompu par l'utilisateur.")
        sys.exit(130)
    except Exception as e:
        print(f"Erreur: {e}")
        sys.exit(1)
