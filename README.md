# Assistant IA QGIS (pour QGIS 4.2+)

*[English description](#english)*

Un plugin **Assistant IA pour QGIS** qui peut analyser des projets, exécuter des outils et répondre aux questions des utilisateurs.

> **Note**: Ce plugin est conçu spécifiquement pour QGIS 4.2 et peut ne pas fonctionner avec les versions antérieures.

## English

**AI Assistant for QGIS** adds a chat panel to QGIS 4.2+ that connects your project to a language model. It knows your project context (layers, fields, CRS, selection), answers questions, and can act on the map with your approval.

- **Many providers**: OpenAI, Mistral AI, Anthropic (Claude), Google (Gemini), OpenRouter, local models with Ollama or LM Studio, or any OpenAI-compatible service
- **QGIS tools for the AI**: it inspects layers and statistics, checks expressions, finds and runs Processing algorithms, selects, zooms, adds virtual fields, styles and labels layers. By default, you confirm any change
- **PyQGIS code execution**: run the code suggested by the AI from the chat, after reviewing it
- **Expression and symbology assistant**: describe a selection, a calculated field, labels or a style in plain language; the result is checked against the layer before you apply it
- **Map zones and attachments**: draw a rectangle on the map to point the AI at an area (extent, features and an image of the area), attach text files (CSV, GeoJSON, Python…) or images, paste a screenshot
- **Conversations**: streaming replies, multiple tabs, automatic saving, Markdown/JSON export

**Installation**: download the ZIP from the [releases page](https://github.com/Zoriak-DK/QGIS_LLM_Assistant/releases), then in QGIS open **Plugins > Manage and Install Plugins > Install from ZIP**. Set your provider and API key in the plugin settings (no key is needed for Ollama or LM Studio).

**Privacy**: your messages and, if enabled, the project description are sent to the provider you choose. Use a local model for sensitive data. API keys are encrypted in the QGIS authentication database when it is available.

**Languages**: the interface follows the QGIS language: French when QGIS is in French, English for every other language. The AI answers in the language you write in. The detailed documentation below is in French. License: GPL v3 or later.

## 🌟 Fonctionnalités

- **💬 Chat avec mémoire** : l'IA garde le fil de la conversation (historique transmis, longueur réglable)
- **🗺️ Contexte du projet automatique** : SCR, couches, géométries, champs, couche active, sélection, emprise et échelle de la carte sont joints à chaque requête (désactivable)
- **▶️ Exécution du code PyQGIS proposé** : un bouton « Exécuter le code » sous chaque bloc Python, avec confirmation, code modifiable et alerte sur les opérations sensibles ; la sortie (ou l'erreur) revient dans la conversation et l'IA peut corriger son code
- **⚡ Réponses en streaming** avec bouton **Arrêter**
- **📌 Panneau ancrable** dans QGIS (ou fenêtre séparée), raccourci **Ctrl+Alt+A**
- **💡 Suggestions** : demandes prêtes à l'emploi (résumer le projet, vérifier les géométries, proposer une symbologie, écrire une expression...)
- **🌐 Multi-fournisseurs** : OpenAI, Mistral AI, Anthropic (Claude), Google (Gemini), OpenRouter, **Ollama** et **LM Studio** (modèles locaux), ou tout service compatible OpenAI
- **📑 Conversations multiples** en onglets, titres automatiques, sauvegarde automatique, export Markdown/JSON et import
- **🧰 Outils QGIS pour l'IA** : l'IA consulte les couches, champs et statistiques, vérifie ses expressions, cherche et lance des algorithmes, sélectionne, zoome, crée des champs virtuels, style et étiquette les couches en appelant directement les outils du plugin (« function calling »), les modifications étant confirmées par l'utilisateur
- **⌖ Désigner une zone de la carte** : tracez un rectangle, l'IA reçoit son emprise, les entités qu'elle contient, une expression pour les sélectionner et, en option, une image de la zone
- **📎 Pièces jointes** : fichiers texte (CSV, GeoJSON, Python, SQL, QML…) et images, par le bouton 📎, par glisser-déposer ou en collant une capture d'écran (Ctrl+V)
- **ε Assistant d'expressions et de symbologie** : décrivez une sélection, un champ calculé, des étiquettes ou un style en langage naturel ; la proposition est vérifiée sur la couche, corrigée automatiquement si besoin, puis appliquée (style annulable)
- **🔧 Outils de traitement** : recherche dans les algorithmes disponibles avec leurs identifiants (`native:buffer`...)
- **🇫🇷 🇬🇧 Interface en français et en anglais** : elle suit la langue de QGIS, en français si QGIS est en français, en anglais pour toutes les autres langues

## 📥 Installation

### Méthode 1: Utilisation du Gestionnaire de plugins QGIS (Recommandé)

1. Ouvrez QGIS
2. Allez dans **Plugins > Gérer et installer des plugins**
3. Cliquez sur **Installer depuis un fichier ZIP**
4. Sélectionnez le fichier ZIP du plugin
5. Cliquez sur **Installer le plugin**

### Méthode 2: Installation manuelle

1. Fermez QGIS s'il est ouvert
2. Copiez le dossier `assistant_ia_qgis` dans votre répertoire de plugins QGIS :
   - **Windows**: `C:\Users\<VotreUtilisateur>\AppData\Roaming\QGIS\QGIS4\profiles\default\python\plugins\`
   - **Linux**: `~/.local/share/QGIS/QGIS4/profiles/default/python/plugins/`
   - **macOS**: `/Users/<VotreUtilisateur>/Library/Application Support/QGIS/QGIS4/profiles/default/python/plugins/`
3. Redémarrez QGIS
4. Activez le plugin dans **Plugins > Gérer et installer des plugins**

### Télécharger le ZIP depuis GitHub Actions

À chaque push ou pull request, GitHub Actions exécute les tests puis construit le ZIP installable du plugin. Pour le récupérer :

1. Ouvrez l'onglet **Actions** du dépôt et sélectionnez la dernière exécution réussie de **Build QGIS plugin ZIP**
2. Téléchargez l'artefact `Assistant_IA_QGIS_v<version>` : le ZIP obtenu contient directement le dossier `assistant_ia_qgis`
3. Installez ce ZIP tel quel depuis le gestionnaire de plugins QGIS (**Installer depuis un fichier ZIP**), sans le décompresser

Le plus simple reste de télécharger le ZIP joint à une [release](https://github.com/Zoriak-DK/QGIS_LLM_Assistant/releases).

> **macOS** : ne recompressez pas le dossier avec le Finder (« Compresser »). Le Finder ajoute un dossier `__MACOSX` que QGIS tente de charger comme une extension (« Impossible de charger l'extension '__MACOSX/assistant_ia_qgis' »). Safari décompresse aussi les ZIP téléchargés par défaut : utilisez le fichier ZIP d'origine, ou recréez-le dans le Terminal avec `zip -r -X assistant_ia_qgis.zip assistant_ia_qgis -x '*.DS_Store'`.

## 🚀 Utilisation

### Ouvrir l'Assistant IA

- Menu **Assistant IA > Ouvrir l'Assistant IA**, bouton de la barre d'outils ou raccourci **Ctrl+Alt+A** (modifiable dans *Préférences > Raccourcis clavier*).
- Par défaut, l'assistant s'ouvre dans un **panneau ancré** à droite de la carte ; vous pouvez choisir une fenêtre séparée dans les paramètres (onglet *Interface*).

### Configurer le fournisseur d'IA

1. Cliquez sur **⚙ Paramètres** (dans l'assistant ou le menu **Assistant IA**)
2. Onglet **Connexion** :
   - **Fournisseur** : remplit automatiquement l'URL de l'API
   - **Clé API** : non nécessaire pour Ollama et LM Studio
   - **Modèle** : choisissez dans la liste ou saisissez n'importe quel identifiant ; **Récupérer la liste** interroge le fournisseur pour lister ses modèles
3. Cliquez sur **Tester la connexion** (les paramètres saisis sont testés sans être enregistrés)
4. Cliquez sur **Enregistrer**

### Discuter avec l'IA

- **Entrée** envoie le message, **Maj+Entrée** insère un saut de ligne, **↑** (champ vide) rappelle le dernier message.
- La réponse s'affiche au fil de l'eau ; le bouton **Arrêter** l'interrompt (le début de la réponse est conservé).
- **↻ Régénérer** remplace la dernière réponse par une nouvelle.
- La case **Contexte du projet** joint la description de votre projet à chaque requête : l'IA connaît alors vos couches et vos champs.
- Clic droit sur un message : copier le message ou la sélection.

### Exécuter le code proposé par l'IA

Demandez une action, par exemple : *« Crée un tampon de 100 m autour de la couche routes »*.

1. L'IA répond avec un bloc de code Python (PyQGIS / Processing).
2. Cliquez sur **▶ Exécuter le code** sous le bloc.
3. Une fenêtre affiche le code (modifiable) et signale les opérations sensibles (suppression de fichiers ou d'entités, commandes système, accès réseau...). Cliquez sur **Exécuter**.
4. La sortie (`print`) ou l'erreur apparaît dans la conversation. En cas d'erreur, **Demander une correction à l'IA** lui renvoie l'erreur.

Le code dispose des variables `iface`, `project`, `canvas`, `processing` et des classes de `qgis.core`.

### Laisser l'IA utiliser les outils QGIS

Lorsque l'option est activée (par défaut), l'IA peut appeler des outils au lieu d'écrire du code :

| Catégorie | Outils | Confirmation |
|-----------|--------|--------------|
| Lecture | lister les couches, décrire une couche, statistiques d'un champ, lire des entités, vérifier une expression, chercher un algorithme, aide d'un algorithme | non |
| Affichage | sélectionner par expression, zoomer sur une couche ou la sélection, annuler le dernier style | non |
| Modification | exécuter un traitement, ajouter un champ virtuel, appliquer un style, étiqueter une couche | oui (désactivable, sauf si un traitement écrit un fichier) |

Exemple : *« Sélectionne les communes de plus de 10 000 habitants puis colore-les selon leur densité »*. Chaque appel s'affiche en direct dans la réponse ; la liste des outils utilisés figure en bas du message. Les sorties des traitements sont des couches temporaires sauf demande contraire.

Cette fonction nécessite un modèle compatible avec l'appel d'outils (la plupart des modèles récents ; pour Ollama, par exemple `qwen2.5` ou `llama3.1`).

### Assistant d'expressions et de symbologie

Bouton **ε** de l'assistant ou menu **Assistant IA > Assistant d'expressions et de symbologie…**

1. Choisissez la couche et l'objectif : **sélectionner des entités**, **créer un champ calculé** (virtuel), **étiqueter** ou **symbologie**.
2. Décrivez le résultat voulu, par exemple *« les routes de plus d'un kilomètre »* ou *« colorer selon la densité de population en 5 classes, du jaune au rouge »*, puis cliquez sur **Générer**.
3. La proposition est vérifiée sur la couche (syntaxe, champs existants, évaluation sur les premières entités) ; en cas d'erreur, elle est renvoyée automatiquement à l'IA pour correction (2 fois au plus). L'aperçu indique le nombre d'entités correspondantes ou des exemples de valeurs.
4. Modifiez si besoin l'expression ou le style JSON, **Vérifier**, puis **Appliquer**. **Annuler le dernier style** restaure la symbologie et les étiquettes précédentes.

Seuls les noms et types des champs sont transmis à l'IA, ainsi que quelques valeurs distinctes si des *entités d'exemple* sont autorisées dans les paramètres.

### Désigner une zone et joindre des fichiers

- **⌖ Désigner une zone** (à gauche de la zone de saisie) : tracez un rectangle sur la carte (Échap pour annuler). L'IA reçoit le SCR et l'emprise de la zone, son polygone WKT, une expression prête à l'emploi pour sélectionner les entités de la zone, et pour chaque couche visible le nombre d'entités et quelques exemples d'attributs. Une image de la carte sur cette zone est jointe si l'option est cochée dans les paramètres (onglet du contexte). Exemple : *« Dans la zone désignée, sélectionne les bâtiments de plus de 100 m² »*.
- **📎 Joindre des fichiers** : fichiers texte (TXT, CSV, TSV, JSON, GeoJSON, KML, GPX, Python, SQL, QML, SLD, XML…, 100 000 caractères au plus par fichier) et images (PNG, JPEG, GIF, WebP, BMP, TIFF ; réduites à 1 568 pixels de côté). Vous pouvez aussi déposer des fichiers dans la zone de saisie ou coller une image (Ctrl+V), par exemple une capture d'écran.
- Les pièces jointes en attente s'affichent au-dessus de la zone de saisie ; cliquez sur ✕ pour en retirer une. 8 pièces jointes au plus par message.
- Le texte des pièces jointes reste dans l'historique transmis à l'IA ; les images ne sont envoyées qu'avec le dernier message qui en contient, pour limiter la consommation de jetons.
- Les images nécessitent un modèle qui les lit (GPT-4o, GPT-5, Claude, Gemini, Pixtral, llava ou qwen2.5vl sous Ollama…). Les autres modèles renvoient une erreur : retirez l'image ou changez de modèle.

### Gérer les conversations

- **＋ Nouvelle conversation** : crée un onglet ; le titre est déduit de votre premier message
- **Renommer** : double-clic ou clic droit sur l'onglet
- **Exporter** (Markdown ou JSON) : clic droit sur l'onglet ou menu **⋯**
- **Importer** une conversation JSON, **Effacer** la conversation, **Supprimer toutes les conversations** : menu **⋯**
- **Fermer** : croix de l'onglet

### Boutons de la barre d'actions

| Bouton | Action |
|--------|--------|
| ＋ | Nouvelle conversation |
| Analyser le projet | Résumé local du projet (couches, types, SCR, étendue), sans appel à l'IA |
| Outils disponibles | Recherche d'algorithmes de traitement par nom ou identifiant |
| Suggestions | Demandes prêtes à l'emploi |
| ↻ | Régénérer la dernière réponse |
| ⋯ | Export, import, renommage, effacement |
| ⚙ | Paramètres |

## 🤖 Fournisseurs d'IA supportés

| Fournisseur | URL de l'API | Clé API |
|-------------|--------------|---------|
| OpenAI | `https://api.openai.com/v1` | [platform.openai.com](https://platform.openai.com/api-keys) |
| Mistral AI | `https://api.mistral.ai/v1` | [console.mistral.ai](https://console.mistral.ai/) |
| Anthropic (Claude) | `https://api.anthropic.com/v1` | [console.anthropic.com](https://console.anthropic.com/) |
| Google (Gemini) | `https://generativelanguage.googleapis.com/v1beta` | [aistudio.google.com](https://aistudio.google.com/apikey) |
| OpenRouter | `https://openrouter.ai/api/v1` | [openrouter.ai](https://openrouter.ai/keys) |
| Ollama (local) | `http://localhost:11434/v1` | aucune |
| LM Studio (local) | `http://localhost:1234/v1` | aucune |
| Personnalisé | toute API compatible OpenAI (`/chat/completions`) | facultative |

Le bouton **Récupérer la liste** affiche les modèles réellement disponibles avec votre clé. Les paramètres non pris en charge par un modèle (par exemple la température pour certains modèles de raisonnement) sont automatiquement retirés de la requête.

**Modèles locaux** : avec [Ollama](https://ollama.com), lancez `ollama serve` puis `ollama pull qwen2.5` (par exemple) ; vos données ne quittent pas votre poste.

## ⚙️ Options de configuration

| Onglet | Option | Description | Défaut |
|--------|--------|-------------|--------|
| Connexion | Fournisseur, URL, clé API, modèle | Accès au modèle | OpenAI, `gpt-5-mini` |
| Génération | Température | Créativité des réponses (0 à 2) | 0.7 |
| Génération | Tokens maximum | Longueur maximale d'une réponse | 4096 |
| Génération | Délai d'attente | Durée maximale d'une requête | 120 s |
| Génération | Nouvelles tentatives | En cas d'erreur temporaire (surcharge, débit, réseau) | 2 |
| Génération | Messages d'historique | Messages récents transmis à l'IA (0 = tous) | 20 |
| Génération | Streaming | Affichage des réponses au fil de l'eau | activé |
| Contexte et code | Contexte du projet | Joindre la description du projet | activé |
| Contexte et code | Liste des champs | Inclure les champs des couches vectorielles | activé |
| Contexte et code | Entités d'exemple | Lignes de la couche active envoyées à l'IA | 0 |
| Contexte et code | Couches décrites | Nombre maximal de couches décrites | 50 |
| Contexte et code | Outils QGIS | L'IA appelle directement les outils du plugin | activé |
| Contexte et code | Confirmation des outils | Avant les outils qui modifient le projet (toujours exigée si un traitement écrit un fichier) | activé |
| Contexte et code | Appels d'outils successifs | Allers-retours maximum avec les outils pour une question | 10 |
| Contexte et code | Exécution de code | Bouton « Exécuter » sous les blocs Python | activé |
| Contexte et code | Confirmation | Afficher le code et demander confirmation (toujours exigée si une opération sensible est détectée) | activé |
| Contexte et code | Délai maximal d'exécution | Interrompt le code exécuté au-delà de ce délai (0 = illimité) | 300 s |
| Instructions | Instructions personnalisées | Ajoutées à l'invite système (aperçu disponible) | (vide) |
| Interface | Affichage | Panneau ancré ou fenêtre séparée | panneau |

## 📋 Stockage et sécurité

### Stockage des conversations
- Les conversations sont sauvegardées automatiquement dans `~/.qgis_ai_assistant/conversations/conversations.json` (`%USERPROFILE%\.qgis_ai_assistant\conversations\` sous Windows), avec une copie de secours utilisée si le fichier principal est endommagé. Le dossier et les fichiers sont accessibles au seul utilisateur (droits 700/600 sous Linux et macOS).
- Les conversations de la version 1.0 sont reprises automatiquement.

### Sécurité
- **Clés API** : stockées chiffrées dans la base d'authentification de QGIS, protégée par le mot de passe principal (demandé par QGIS au premier usage). Si cette base est indisponible, la clé est conservée en clair dans les paramètres et un avertissement s'affiche.
- **Données envoyées** : vos messages, l'historique récent, les résultats des codes exécutés, vos pièces jointes (fichiers, images, zones désignées avec leurs valeurs attributaires) et, si l'option est active, la description du projet (nom du fichier du projet, noms de couches et de champs, SCR, emprise) sont envoyés au fournisseur. Les valeurs attributaires ne sont envoyées que si vous activez les *entités d'exemple*. Utilisez un modèle local (Ollama, LM Studio) pour les données sensibles.
- **Exécution de code** : le code s'exécute dans QGIS avec vos droits, sans bac à sable. Des noms de couches, de champs ou des valeurs piégés peuvent amener l'IA à proposer du code malveillant : gardez la confirmation activée et relisez le code. La confirmation est de toute façon exigée lorsque des opérations sensibles sont détectées (fichiers, commandes système, réseau...), mais cette détection est indicative. Le code d'une conversation importée ne peut pas être exécuté directement.
- **Liens** : seuls les liens web (`http`/`https`) des réponses peuvent être ouverts, après confirmation ; les images ne sont pas chargées.
- **Réseau** : les redirections HTTP ne sont jamais suivies et aucune clé API n'est envoyée en `http://` à un serveur distant ; utilisez des URL HTTPS pour les fournisseurs distants. La taille des réponses est limitée à 10 Mo.
- **Journal** : les clés API, jetons et mots de passe sont masqués dans le journal QGIS et dans les messages d'erreur.

## 🛠️ Exigences

- **QGIS**: Version 4.2 ou supérieure (testé avec QGIS 4.2)
- **Python**: 3.9 ou supérieur (inclus avec QGIS)
- **requests**: Bibliothèque Python pour les requêtes HTTP (généralement incluse avec QGIS)
- **Connexion Internet** : requise pour les fournisseurs distants (pas pour Ollama / LM Studio)

## 🧪 Développement et tests

Les tests s'exécutent sans QGIS grâce à un module `qgis` factice basé sur PyQt6 :

```bash
pip install -r requirements-test.txt
QT_QPA_PLATFORM=offscreen python -m pytest
```

Ils couvrent le client multi-fournisseurs (requêtes, streaming, appels d'outils, erreurs, nouvelles tentatives), les outils et les styles, les conversations, l'analyseur de projet, l'exécution de code et l'interface (widgets instanciés hors écran). GitHub Actions les exécute avant de construire le ZIP.

Structure du plugin :

| Module | Rôle |
|--------|------|
| `llm_client.py` | Client HTTP multi-fournisseurs, appels d'outils compris (sans dépendance QGIS) |
| `ai_tools.py` | Outils QGIS appelables par l'IA (définitions, validation, exécution) |
| `styling.py` | Spécifications de style : validation, application et annulation |
| `expression_assistant.py` | Invites et analyse des réponses de l'assistant d'expressions (sans QGIS) |
| `expression_dialog.py` | Fenêtre de l'assistant d'expressions et de symbologie |
| `prompts.py` | Invite système et suggestions |
| `code_runner.py` | Extraction, analyse et exécution des blocs de code |
| `config.py` | Paramètres typés et valeurs par défaut |
| `project_analyzer.py` | Analyse du projet et contexte transmis à l'IA |
| `conversation_manager.py` | Conversations, persistance, export/import |
| `main_dialog.py` | Interface de chat (panneau ou fenêtre) |
| `settings_dialog.py` | Dialogue des paramètres |
| `qgis_ai_assistant.py` | Intégration dans QGIS (menus, barre d'outils, panneau) |
| `i18n.py`, `i18n/` | Traduction de l'interface (`qgis_ai_assistant_en.ts` et `.qm`) |

### Traductions

Les textes de l'interface sont écrits en français dans le code (`self.tr("…")` dans les classes Qt, `tr("…")` ailleurs, `N_("…")` pour les constantes traduites à l'affichage). Après avoir ajouté ou modifié un texte :

```bash
python scripts/i18n_update.py          # met à jour i18n/qgis_ai_assistant_en.ts et recompile le .qm (lrelease)
```

Complétez les traductions marquées `unfinished` dans le fichier `.ts` (à la main ou avec Qt Linguist), puis relancez le script. `python scripts/i18n_update.py --check` échoue s'il reste un texte non traduit ; un test vérifie aussi que le `.qm` est à jour. Pour une nouvelle langue : `--lang es`, par exemple.

Les textes destinés uniquement à l'IA (invites, descriptions et résultats des outils, description des zones) restent en français : le modèle répond dans la langue de l'utilisateur.

## 🐛 Dépannage

Les messages du plugin sont visibles dans **Vue > Panneaux > Journal des messages**, onglet **Assistant IA**.

### Problèmes de connexion

1. **Clé API invalide (HTTP 401)** : vérifiez la clé et le fournisseur sélectionné
2. **Modèle ou URL introuvable (HTTP 404)** : utilisez **Récupérer la liste** pour choisir un modèle existant
3. **Limite de débit (HTTP 429)** : le plugin réessaie automatiquement ; augmentez le nombre de tentatives ou patientez
4. **Ollama / LM Studio injoignable** : vérifiez que le serveur local est lancé et que le modèle est téléchargé
5. **Pare-feu/Proxy** : configurez le proxy de votre système

### Problèmes de performance

1. **Réponses lentes** : activez le streaming, réduisez les *tokens maximum* ou le nombre de *messages d'historique*
2. **Délai dépassé** : augmentez le délai d'attente dans l'onglet *Génération*
3. **Projet volumineux** : réduisez le nombre de *couches décrites* ou désactivez la liste des champs

### Problèmes de plugin

1. **Plugin non chargé**: Assurez-vous que le nom du dossier est exactement `assistant_ia_qgis`
2. **Dépendances manquantes**: Vérifiez que toutes les bibliothèques Python requises sont disponibles
3. **Problèmes de permissions**: Sur Linux/macOS, assurez-vous d'avoir les permissions de fichiers appropriées
4. **« Impossible de charger l'extension '__MACOSX/assistant_ia_qgis' » (macOS)** : le ZIP a été recompressé par le Finder. Supprimez le dossier `__MACOSX` du dossier des extensions (`~/Library/Application Support/QGIS/QGIS4/profiles/default/python/plugins/`), puis réinstallez depuis un ZIP sans `__MACOSX` (voir [Télécharger le ZIP](#télécharger-le-zip-depuis-github-actions)). Le dossier `assistant_ia_qgis` installé à côté est, lui, correct.

## 📝 Historique des versions

Voir [CHANGELOG.md](CHANGELOG.md).

### Version 1.4.0 (2026-12-25)
- Interface en anglais (selon la langue de QGIS)

### Version 1.3.0 (2026-12-25)
- Désignation d'une zone de la carte (emprise, entités, expression de sélection, image)
- Pièces jointes : fichiers texte et images, glisser-déposer, capture d'écran collée

### Version 1.2.0 (2026-12-08)
- Outils QGIS appelables par l'IA (tous fournisseurs, streaming compris), avec confirmation des modifications
- Assistant d'expressions et de symbologie, avec vérification sur la couche et correction automatique

### Version 1.1.1 (2026-12-07)
- Correctifs de sécurité : clé API chiffrée, redirections refusées, liens filtrés, détection renforcée des opérations sensibles, protection contre l'injection d'instructions par les données, import de conversations sécurisé, délai maximal d'exécution, taille des réponses limitée, secrets masqués dans le journal, conversations privées

### Version 1.1.0 (2026-12-07)
- Historique de conversation et contexte du projet transmis à l'IA
- Exécution du code PyQGIS proposé, avec confirmation
- Streaming avec bouton Arrêter, régénération, suggestions
- Panneau ancrable, raccourci clavier
- OpenRouter, Ollama, LM Studio ; liste des modèles récupérable
- Export Markdown, nombreuses corrections (Anthropic, Gemini, QGIS 4, test de connexion)

### Version 1.0.0 (2026-10-16)
- Version initiale : chat, analyse de projet, multi-fournisseurs, conversations multiples

---

**Note**: Il s'agit d'un plugin communautaire et il n'est pas officiellement supporté par le projet QGIS.

## 🤝 Contribution

Les contributions sont les bienvenues ! Veuillez suivre ces étapes :

1. Forker le dépôt
2. Créer une branche de fonctionnalité
3. Effectuer vos modifications
4. Lancer les tests (`python -m pytest`)
5. Soumettre une pull request

## 📄 Licence

Ce plugin est publié sous la licence GNU General Public License (GPL) version 3 ou supérieure.

## 🆘 Support

Pour le support, veuillez :

1. Consulter la page [Problèmes](https://github.com/Zoriak-DK/QGIS_LLM_Assistant/issues) pour les problèmes connus
2. Créer un nouveau problème si votre problème n'est pas déjà signalé
3. Inclure autant de détails que possible (version de QGIS, fournisseur et modèle, étapes pour reproduire, messages du journal)

Contact : [PyGisGeek@proton.me](mailto:PyGisGeek@proton.me)
