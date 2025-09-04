#!/usr/bin/env python3
"""
Claude Desktop + WordPress automation (macOS)

This script:
- Launches Claude Desktop and navigates to the "Projets" view, searches "wordpress",
  then opens the "Wordpress Posts" project.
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
- "Wordpress Posts" item (after typing "wordpress")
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

    def get_scheduled_for_tomorrow(self, per_page: int = 100) -> List[Dict[str, Any]]:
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
                    "status": "future",
                    "per_page": per_page,
                    "page": page,
                    "_fields": "id,title,content,date,date_gmt,link",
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
    print("Vous allez pointer successivement sur 4 éléments dans Claude.")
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
    print("Tapez 'wordpress' dans ce champ avant de capturer l'élément suivant.")
    points["item_wordpress_posts"] = prompt_point("l'item de liste 'Wordpress Posts' (ou similaire)")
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
    pyperclip.copy(text)
    pyautogui.hotkey("command", "v")


# -------------
# App focus/wait
# -------------

def _osascript(cmd: str) -> str:
    try:
        out = subprocess.check_output(["osascript", "-e", cmd], text=True).strip()
        return out
    except subprocess.CalledProcessError:
        return ""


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
    # On French AZERTY keyboard, to get Cmd+A (Select All), we press Cmd+Q
    pyautogui.hotkey("command", "q")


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
            # Select all - using proper French keyboard mapping
            select_all_french_keyboard()
            time.sleep(0.1)
            
            # Verify Claude is still running after selection
            if not is_claude_running() or claude_window_count() == 0:
                print("Claude Desktop s'est fermé pendant la sélection")
                return None
                
            # Copy the selection
            pyautogui.hotkey("command", "c")
            time.sleep(0.2)
            
        except Exception as e:
            print(f"Erreur lors de la sélection: {e}")
            time.sleep(0.5)
            continue
            
        data = (pyperclip.paste() or "").strip()
        if not data or data == (last_clip or ""):
            # Try to force redraw/scroll to ensure newest is in view
            pyautogui.scroll(-1200)
            time.sleep(0.3)
            last_clip = data
            continue
        last_clip = data

        # Extract all JSONs and pick the last one that is not seen yet
        objs = _extract_all_json_with_key(data, key="best_seo_title")
        if not objs:
            time.sleep(0.25)
            continue
        # Iterate from last to first to find a new one
        for obj in reversed(objs):
            if not is_json_seen(site_key, obj):
                return obj

        # If all seen, wait a bit and try again (new answer may still be coming)
        time.sleep(0.4)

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

    # Paste to avoid keyboard layout issues (e.g., AZERTY mapping)
    paste_text("wordpress")
    time.sleep(1.0)

    click_point(points["item_wordpress_posts"])  # Open the project
    # Give time for project to load
    time.sleep(2.5)


INITIAL_INSTRUCTION = (
    "Nous allons connecter un site WordPress via l'API et récupérer, pour le MÊME SITE, tous les articles prévus pour demain.\n"
    "Pour chaque article, je collerai intégralement le contenu. Réponds UNIQUEMENT avec un JSON strict de la forme: \n"
    "{\n  \"best_seo_title\": \"Titre optimisé\"\n}\n"
    "Sans texte additionnel, pas de commentaires. Lorsque je fournis un nouvel article, reste dans la même conversation et renvoie uniquement ce JSON."
)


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
    posts = wp.get_scheduled_for_tomorrow()
    if not posts:
        print("Aucun article programmé pour demain.")
        return

    print(f"{len(posts)} article(s) trouvé(s). Ouverture du projet Claude…")
    goto_wordpress_project(points)
    # Ensure chat area is ready (no initial instruction — project already configured)
    focus_claude()
    click_point(points["chat_input"])  # Focus input
    time.sleep(1.0)

    for i, post in enumerate(posts, start=1):
        print(f"Traitement article {i}/{len(posts)} — id={post['id']} {post['link']}")
        content_html = post.get("content", {}).get("rendered", "")
        if not content_html:
            print("Contenu vide, passage à l'article suivant…")
            continue

        focus_claude()
        
        # For subsequent articles (2+), ensure we scroll down and click "Répondre à Claude"
        if i > 1:
            # Scroll down to make sure we see the latest response and input area
            pyautogui.scroll(-800)  # Scroll down significantly
            time.sleep(0.5)
            
        click_point(points["chat_input"])  # Click on reply box ("Répondre à Claude")
        time.sleep(0.6)
        
        # Paste only the WordPress post content (instructions are defined in the project)
        paste_text(content_html)
        time.sleep(0.5)
        pyautogui.press("enter")
        print("Contenu envoyé à Claude. Récupération auto (Sélectionner tout)…")

        result = try_select_all_last_json(points, site.key, timeout=45.0)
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
            # Mark this JSON as seen so it won't be reused for the next post in the same conversation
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


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nInterrompu par l'utilisateur.")
        sys.exit(130)
    except Exception as e:
        print(f"Erreur: {e}")
        sys.exit(1)
