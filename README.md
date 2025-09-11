Claude Desktop + WordPress Automation (macOS)
===========================================

This tool automates a workflow in Claude Desktop to generate SEO titles for scheduled WordPress posts and updates them via the WordPress REST API.

What it does
- Opens Claude Desktop, goes to `Projets`, searches `Discover - Title FR` or `Discover - Title EN` (or `Discover - Title DE`, etc.) depending on post language, opens the matching project, then pastes content.
- Sends an initial instruction (in French) that asks Claude to respond only with a strict JSON containing `best_seo_title`.
- For each WordPress site, fetches posts scheduled for tomorrow (status `future`), sends the post content to Claude, then waits for you to copy Claude's JSON reply to the clipboard. The script parses it and updates the WordPress post title.

Prerequisites
- macOS with Claude Desktop installed.
- Allow Accessibility for your terminal app (System Settings → Privacy & Security → Accessibility).
- Python 3.9+ and a virtual environment.
- WordPress Application Passwords enabled for each site (Users → Profile → Application Passwords).

Quick start (macOS)
- Run the bootstrap script to install system deps, create venv and install Python packages:
  ./setup_mac.sh
- French guide available at docs/guide_fr.md

Install
1) Create and activate venv, then install requirements:
   python -m venv venv
   source venv/bin/activate
   pip install -r requirements.txt

2) Configure your sites:
   - Copy `config/sites.yaml.sample` → `config/sites.yaml`
   - Fill in `base_url`, `username`, and `application_password` for each site

3) Calibrate Claude UI points once (keeps coordinates in `config/ui_points.json`):
   python claude_wp_automation.py calibrate
   Follow prompts to point at:
   - Projets button
   - Rechercher des projets input
   - Project list item matching your label (e.g., "Discover - Title …")
   - First conversation in the project (after opening the project)
   - Chat input area

Run
- For a single site:
  python claude_wp_automation.py run --site your_site_key

- For all configured sites:
  python claude_wp_automation.py run --all

Multilingual notes
- If you use WPML/Polylang, add optional `languages` under each site in `config/sites.yaml`, e.g. `languages: [fr, en, de]`.
- You can exclude languages per site with `exclude_languages`, e.g. `exclude_languages: [fr]` to process only English.
- The script fetches scheduled posts per language via the REST API (param `lang`) and switches Claude projects by searching: `Discover - Title FR` / `Discover - Title EN` / `Discover - Title DE` (based on language code).

Workflow notes
- After sending each post, the script pauses and asks you to copy Claude’s reply (Cmd+C). Press Enter in the terminal to continue. The script reads the clipboard, parses JSON, and updates the post.
- This semi-automated step avoids brittle UI scraping for Claude’s response.

Troubleshooting
- If clicks don’t hit the right UI elements, re-run calibration and ensure the Claude window is maximized and not moved between calibration and runs.
- If your WordPress site returns errors, verify Application Password permissions and that the REST API is enabled.
- If Claude outputs anything except the strict JSON, copy only the JSON or re-ask Claude to output only the JSON block.
