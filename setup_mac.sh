#!/usr/bin/env bash
# Bootstrap pour l'automatisation Claude + WordPress (macOS)
# - Installe Homebrew (si nécessaire)
# - Installe dépendances système (python, tesseract, claude optionnel)
# - Crée un venv Python et installe requirements
# - Prépare la configuration (config/sites.yaml)
# - Propose de lancer la calibration UI

set -euo pipefail

# Couleurs et style (fallback si non TTY)
if [[ -t 1 ]] && command -v tput >/dev/null 2>&1; then
  BOLD="$(tput bold)"; DIM="\033[2m"; RESET="$(tput sgr0)"
  RED="\033[31m"; GREEN="\033[32m"; YELLOW="\033[33m"; BLUE="\033[34m"; CYAN="\033[36m"; MAGENTA="\033[35m"
else
  BOLD=""; DIM=""; RESET=""; RED=""; GREEN=""; YELLOW=""; BLUE=""; CYAN=""; MAGENTA=""
fi

CHECK="✔"; CROSS="✖"; INFO_ICON="ℹ"; WARN_ICON="⚠"; ARROW="➜"; BULLET="•"

rule() { printf "%b\n" "${DIM}────────────────────────────────────────────────────────${RESET}"; }
title() {
  printf "\n%bs %b%s%b\n" "$ARROW" "$BOLD$CYAN" "$*" "$RESET";
  rule
}
section() { printf "\n%b%s%b\n" "$BOLD$BLUE" "$*" "$RESET"; }
info()    { printf "%b %b%s%b\n" "$INFO_ICON" "$DIM" "$*" "$RESET"; }
ok()      { printf "%b %b%s%b\n" "$CHECK" "$GREEN" "$*" "$RESET"; }
warn()    { printf "%b %b%s%b\n" "$WARN_ICON" "$YELLOW" "$*" "$RESET"; }
error()   { printf "%b %b%s%b\n" "$CROSS" "$RED" "$*" "$RESET"; }
prompt()  { printf "%b %s %b" "$BULLET" "$*" "$RESET"; }

title "Installation Claude + WordPress (macOS)"
info "Ce script installe Homebrew, dépendances système, venv Python et prépare la configuration."

# 1) OS check
if [[ "$(uname -s)" != "Darwin" ]]; then
  error "Ce script est prévu pour macOS uniquement."
  exit 1
fi

REPO_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$REPO_DIR"

section "Préparation système"
info "Vérification des outils de ligne de commande Xcode…"
if ! xcode-select -p >/dev/null 2>&1; then
  warn "Outils de ligne de commande Xcode manquants. Une invite d'installation peut apparaître."
  xcode-select --install || true
else
  ok "Outils de ligne de commande présents."
fi

section "Homebrew"
if ! command -v brew >/dev/null 2>&1; then
  info "Homebrew non trouvé. Installation…"
  /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
  ok "Homebrew installé."
else
  ok "Homebrew détecté."
fi

# Assure que brew est dans le PATH (Apple Silicon vs Intel)
if [[ -f /opt/homebrew/bin/brew ]]; then
  eval "$(/opt/homebrew/bin/brew shellenv)"
elif [[ -f /usr/local/bin/brew ]]; then
  eval "$(/usr/local/bin/brew shellenv)"
fi

info "Mise à jour des formules Homebrew…"
brew update || warn "Échec update Homebrew (continuation)."

section "Dépendances système"
info "Installation de python et tesseract via Homebrew…"
brew install python tesseract || warn "Certaines dépendances n'ont pas pu être installées."

# Claude Desktop (optionnel via cask)
if ! ls "/Applications" | grep -qi "Claude"; then
  prompt "Installer Claude Desktop via Homebrew Cask ? [o/N] "
  read -r REPLY
  if [[ "${REPLY:-N}" =~ ^[oOyY]$ ]]; then
    info "Installation de Claude Desktop…"
    brew install --cask claude || warn "Impossible d'installer le cask 'claude'. Installez-le depuis https://www.anthropic.com/claude"
  else
    info "Installation de Claude Desktop ignorée (vous pourrez l'installer plus tard)."
  fi
else
  ok "Claude Desktop semble déjà installé."
fi

# 5) Environnement Python
section "Environnement Python"
info "Recherche de python3…"
PYTHON_BIN="$(command -v python3 || true)"
if [[ -z "${PYTHON_BIN}" ]]; then
  error "python3 introuvable même après installation Homebrew."
  exit 2
fi

if [[ ! -d venv ]]; then
  info "Création du virtualenv local (./venv)…"
  "${PYTHON_BIN}" -m venv venv
  ok "Virtualenv créé."
else
  ok "Virtualenv existant détecté."
fi
source venv/bin/activate
info "Mise à niveau de pip/wheel/setuptools…"
python -m pip install --upgrade pip wheel setuptools

info "Installation des dépendances Python (requirements.txt)…"
pip install -r requirements.txt

# 6) Préparation de la config
section "Configuration"
mkdir -p config state
if [[ ! -f config/sites.yaml ]]; then
  cp -n config/sites.yaml.sample config/sites.yaml || true
  ok "Fichier créé: config/sites.yaml"
  info "Veuillez renseigner: base_url, username, application_password."
else
  ok "config/sites.yaml déjà présent."
fi

# 7) Rappels de permissions Accessibilité
section "Permissions macOS (Accessibilité)"
printf "%b\n" "${BULLET} Autorisez votre application Terminal/iTerm2 dans:"
printf "  %b%s%b\n" "$BOLD" "Réglages Système → Confidentialité et sécurité → Accessibilité" "$RESET"
printf "%b\n" "${BULLET} Sans cela, PyAutoGUI ne pourra pas contrôler l'UI de Claude."

# 8) Calibration (optionnelle maintenant)
printf "\n"
prompt "Lancer la calibration de Claude Desktop maintenant ? [o/N] "
read -r CAL
if [[ "${CAL:-N}" =~ ^[oOyY]$ ]]; then
  section "Lancement de la calibration"
  python claude_wp_automation.py calibrate || warn "Calibration interrompue ou échouée. Vous pourrez la relancer: python claude_wp_automation.py calibrate"
fi

title "Installation terminée"
ok "L'environnement est prêt."
printf "\n%b Prochaines étapes:%b\n" "$BOLD" "$RESET"
printf "  %b %s\n" "$BULLET" "Ouvrez et complétez le fichier: ${BOLD}config/sites.yaml${RESET}"
printf "  %b %s %s\n" "$BULLET" "Si non fait: ${BOLD}python claude_wp_automation.py calibrate${RESET}" "(en venv)"
printf "  %b %s\n" "$BULLET" "Exécuter pour un site: ${BOLD}python claude_wp_automation.py run --site VOTRE_CLE${RESET}"
printf "  %b %s\n" "$BULLET" "Exécuter pour tous: ${BOLD}python claude_wp_automation.py run --all${RESET}"
printf "\n%b Conseil:%b activez toujours le venv avant d'exécuter\n" "$BOLD" "$RESET"
printf "  %s\n" "source venv/bin/activate"

