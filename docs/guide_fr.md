Guide d’installation et d’utilisation (macOS)
============================================

Ce guide explique comment installer et utiliser l’automatisation « Claude Desktop + WordPress » pour générer et mettre à jour les titres SEO d’articles WordPress programmés pour demain.

Prérequis
- macOS avec droits administrateur
- Claude Desktop installé (via Homebrew Cask ou site officiel)
- WordPress avec « Application Passwords » activé (Utilisateur → Profil → Mots de passe d’application)
- Accès à un compte WordPress ayant les droits d’édition d’articles

Installation automatique
1) Ouvrez un terminal dans le dossier du projet, rendez le script exécutable puis lancez le bootstrap:
   chmod +x ./setup_mac.sh
   ./setup_mac.sh

   Ce script:
   - Installe Homebrew si nécessaire
   - Installe python et tesseract (dépendances système)
   - Crée un virtualenv Python local (./venv)
   - Installe les dépendances Python (requirements.txt)
   - Prépare config/sites.yaml à partir du modèle
   - Propose de lancer la calibration UI

2) Autorisez l’application Terminal/iTerm2 dans:
   Réglages Système → Confidentialité et sécurité → Accessibilité

3) Si la calibration n’a pas été faite pendant le script, exécutez:
   source venv/bin/activate
   python claude_wp_automation.py calibrate

Configuration
- Fichier: config/sites.yaml
- Exemple fourni: config/sites.yaml.sample

Champs obligatoires par site:
- base_url: URL de base du WordPress (ex: https://blog.exemple.com)
- username: identifiant WordPress (possédant les droits d’édition)
- application_password: mot de passe d’application WordPress généré sur votre profil

Options multilingues (si WPML/Polylang):
- languages: [fr, en] pour traiter par langue
- exclude_languages: [fr] pour exclure une langue

Calibration (une fois par machine)
La calibration enregistre des coordonnées UI pour Claude Desktop:
- Bouton « Projets »
- Champ « Rechercher des projets »
- Élément de la liste correspondant à votre projet (ex: « Discover - Title … »)
- Première conversation du projet
- Zone de saisie du chat

Commandes utiles:
- Lancer la calibration:
  python claude_wp_automation.py calibrate

Exécution
- Activer le venv (si ce n’est pas déjà fait):
  source venv/bin/activate

- Exécuter pour un seul site (clé définie dans config/sites.yaml):
  python claude_wp_automation.py run --site votre_cle

- Exécuter pour tous les sites:
  python claude_wp_automation.py run --all

Fonctionnement
- Le script ouvre/contrôle Claude Desktop (PyAutoGUI) pour envoyer le contenu HTML des articles programmés demain (status=future)
- Claude retourne un JSON strict: { "best_seo_title": "Titre optimisé" }
- Le script lit le presse-papiers (copie automatique via menu) et met à jour le titre de l’article via l’API WordPress

Conseils
- Maximisez la fenêtre de Claude Desktop et évitez de la déplacer après calibration
- Vérifiez que l’API REST WordPress est accessible et que les identifiants/mot de passe d’application sont corrects
- Si la sélection/copie échoue, assurez-vous que les permissions d’Accessibilité sont bien accordées

Dépannage
- « Impossible de cliquer correctement »: relancez la calibration et maximisez la fenêtre
- « Erreur 401/403 côté WP »: vérifiez l’utilisateur, les droits et le mot de passe d’application
- « Pas de JSON détecté »: assurez-vous que la réponse de Claude est uniquement un JSON, ou copiez-collez manuellement le bloc JSON dans le presse-papiers
