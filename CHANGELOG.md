# Journal des modifications

Toutes les modifications notables du plugin Assistant IA QGIS seront documentées dans ce fichier.

## [1.4.0] - 2026-12-25

### Ajouté
- **Interface en anglais** : le plugin suit la langue de QGIS, en français si QGIS est en français, en anglais pour toutes les autres langues. Sont traduits les menus, boutons, infobulles, paramètres, l'assistant d'expressions, les messages d'erreur (fournisseurs d'IA, pièces jointes, exécution de code), les suggestions et l'export Markdown (423 textes, fichier `i18n/qgis_ai_assistant_en.ts`).
- Les suggestions sont envoyées dans la langue de l'interface ; l'IA répond dans la langue de vos messages.
- Script `scripts/i18n_update.py` pour extraire les textes, mettre à jour le fichier de traduction et le compiler ; des tests vérifient que tout est traduit et que le `.qm` est à jour.

### Modifié
- La langue est lue avec `QgsApplication.locale()` (langue réellement utilisée par QGIS).
- Le bouton « Paramètres » proposé après une erreur ne dépend plus du texte (français) du message d'erreur.

## [1.3.0] - 2026-12-25

### Ajouté
- **Désigner une zone de la carte** (bouton **⌖** à gauche de la zone de saisie) : tracez un rectangle sur la carte, l'IA reçoit le SCR et l'emprise de la zone, son polygone WKT, une expression prête à l'emploi pour sélectionner les entités de la zone, et pour chaque couche visible le nombre d'entités et quelques exemples d'attributs. Une image de la carte sur cette zone est jointe en option (paramètre « Joindre une image de la carte aux zones désignées », activé par défaut).
- **Pièces jointes** (bouton **📎**, glisser-déposer ou Ctrl+V) : fichiers texte (CSV, GeoJSON, KML, Python, SQL, QML…, 100 000 caractères au plus) et images (réduites à 1 568 pixels de côté), 8 au plus par message, retirables avant l'envoi. Elles s'affichent sous le message et dans l'export Markdown.
- Envoi d'images aux modèles qui les lisent, pour tous les formats d'API (OpenAI et compatibles, Anthropic, Gemini). En cas d'erreur, le message rappelle que le modèle ne lit peut-être pas les images.

### Sécurité
- Le contenu des pièces jointes est transmis entre balises `<piece_jointe>`, comme des données et jamais comme des instructions ; les noms de fichiers sont nettoyés.
- Les fichiers binaires et les formats non pris en charge sont refusés ; taille lue limitée à 20 Mo.
- Seules les images du dernier message qui en contient sont envoyées et conservées dans les conversations enregistrées. Les pièces jointes d'une conversation importée sont ignorées.
- Les images sont réduites dès le décodage : une image très grande ou piégée n'est jamais décodée en pleine résolution.
- L'infobulle de chaque pièce jointe en attente montre le contenu qui sera envoyé à l'IA (par exemple les attributs des entités d'une zone).

### Maintenance
- Contrôles de qualité : espaces superflus supprimés, variables ambiguës (`l`) renommées ; Ruff (erreurs, avertissements, sécurité), Bandit et detect-secrets ne signalent plus rien.

## [1.2.5] - 2026-12-22

### Corrigé
- Compatibilité Qt6 signalée par plugins.qgis.org : l'option « sans géométrie » des requêtes utilise l'énumération complète `Qgis.FeatureRequestFlag.NoGeometry` au lieu de l'ancienne forme `QgsFeatureRequest.NoGeometry`.

## [1.2.4] - 2026-12-22

### Modifié
- Code conforme aux analyses de sécurité de plugins.qgis.org : plus aucune alerte Bandit ni detect-secrets.
  - Les erreurs volontairement ignorées (rafraîchissement de la carte, informations facultatives d'une couche...) utilisent `contextlib.suppress` au lieu de `try/except/pass`.
  - Constantes renommées pour ne plus ressembler à des secrets (aucune clé n'était présente dans le code).
  - L'exécution du code proposé par l'IA, qui n'a lieu qu'après confirmation, est documentée comme volontaire (`# nosec B102`).

## [1.2.3] - 2026-12-22

### Modifié
- Le dossier du plugin s'appelle désormais `assistant_ia_qgis` : l'ancien nom, `qgis_ai_assistant`, est déjà utilisé par un autre plugin sur plugins.qgis.org. **Désinstallez la version précédente avant d'installer celle-ci**, sinon les deux apparaissent dans QGIS. Les réglages, la clé API et les conversations sont conservés.

## [1.2.2] - 2026-12-19

### Modifié
- Le plugin est déclaré **stable** (`experimental=False` dans les métadonnées).
- Adresse de contact : PyGisGeek@proton.me.

### Corrigé
- Métadonnées conformes à plugins.qgis.org : liens déclarés avec les clés attendues (`homepage`, `tracker`, `repository`).
- Texte de la licence GPL v3 ajouté au dépôt et au ZIP du plugin (fichier `LICENSE`, obligatoire sur plugins.qgis.org).

## [1.2.1] - 2026-12-08

### Corrigé
- **Clé API perdue entre deux sessions** (QGIS 3.40+ et QGIS 4) : la base d'authentification de QGIS n'est plus chargée au démarrage mais à la demande. Le plugin ne trouvait donc pas la clé enregistrée (« La clé API n'est pas configurée ») et en créait une nouvelle copie à chaque enregistrement. La base est désormais initialisée avant toute lecture.
- **Défilement de la discussion** : à chaque réponse, la vue descendait jusqu'à la fin du message. Le début de la réponse reste maintenant en haut de la vue (y compris pendant le streaming) ; la vue ne bouge plus si vous avez fait défiler la discussion vous-même.

## [1.2.0] - 2026-12-08

### Ajouté
- **Outils QGIS pour l'IA (« function calling »)** : l'IA appelle directement des outils du plugin au lieu d'écrire du code, avec OpenAI, Mistral, Anthropic, Gemini, OpenRouter, Ollama, LM Studio et les services compatibles OpenAI (streaming compris) :
  - lecture : lister les couches, décrire une couche, statistiques d'un champ, lire des entités, vérifier une expression, chercher un algorithme, aide d'un algorithme ;
  - actions sans effet sur les données : sélectionner par expression, zoomer sur une couche ou la sélection, annuler le dernier style ;
  - modifications (confirmées par l'utilisateur, arguments affichés) : exécuter un traitement (sorties temporaires par défaut, confirmation toujours demandée si un fichier est écrit), ajouter un champ virtuel, appliquer un style, étiqueter une couche.
  - Les appels s'affichent en direct dans la réponse et sont résumés en bas du message ; nombre d'allers-retours limité (paramètre « Appels d'outils successifs »).
- **Assistant d'expressions et de symbologie** (bouton **ε** et menu *Assistant IA*) : choisir une couche et un objectif (sélection, champ calculé, étiquettes ou symbologie), décrire le résultat voulu en langage naturel ; l'expression ou le style proposé est vérifié sur la couche (syntaxe, champs, évaluation, nombre d'entités correspondantes, exemples de valeurs) et renvoyé automatiquement à l'IA pour correction s'il est invalide ; proposition modifiable, bouton « Annuler le dernier style ».
- Styles décrits par une spécification JSON validée (symbole unique, catégorisé, gradué avec méthode de classification, ensemble de règles ; dégradés QGIS ou couleurs personnalisées) au lieu de code.
- Paramètres : activation des outils, confirmation des modifications, nombre maximal d'appels successifs.

## [1.1.1] - 2026-12-07

### Sécurité
- **Clé API chiffrée** : elle est désormais stockée dans la base d'authentification de QGIS (protégée par le mot de passe principal) et non plus en clair dans les paramètres ; les clés existantes sont migrées automatiquement.
- **Redirections HTTP refusées** : les clés Anthropic (`x-api-key`) et Gemini (`x-goog-api-key`) pouvaient être renvoyées au serveur cible d'une redirection.
- **Pas de clé en clair** : une clé API n'est jamais envoyée en `http://` à un serveur distant (les serveurs locaux et du réseau privé restent autorisés) ; avertissement dans les paramètres.
- **Liens et images des réponses** : seuls les liens `http(s)` peuvent être ouverts, après confirmation (les liens `file://`, chemins réseau, etc. sont bloqués) ; les images ne sont plus chargées (risque de fuite d'identifiants Windows via un partage réseau).
- **Exécution de code** :
  - détection des opérations sensibles par analyse syntaxique (imports, `getattr`, `QProcess`, réseau, lecture/écriture de fichiers, attributs internes...) au lieu d'expressions régulières faciles à contourner ;
  - confirmation toujours demandée lorsqu'une opération sensible est détectée, même si la confirmation est désactivée ; avertissement avant de la désactiver ;
  - « Annuler » est le bouton par défaut de la fenêtre de confirmation.
- **Injection d'instructions par les données** : le contexte du projet et les sorties d'exécution sont délimités et présentés à l'IA comme des données, jamais comme des instructions ; noms de couches et de champs ramenés à une ligne de longueur bornée.
- **Données transmises** : seul le nom du fichier du projet est envoyé (plus le chemin complet) ; l'infobulle « Contexte du projet » détaille ce qui est transmis.
- **Import de conversations** : fichier considéré comme non fiable (structure validée, HTML affiché en texte brut, métadonnées filtrées, taille limitée à 20 Mo) ; le code d'une conversation importée ne peut pas être exécuté directement.
- **Délai maximal d'exécution du code** (300 s par défaut, réglable) : une boucle infinie n'oblige plus à tuer QGIS.
- **Taille des réponses limitée** à 10 Mo (réponses classiques, streaming, liste des modèles, messages d'erreur).
- **Secrets masqués** dans le journal QGIS et les messages d'erreur (clés API, jetons, mots de passe).
- **Conversations privées** : dossier et fichiers de conversation créés avec des droits réservés à l'utilisateur (700/600), droits des fichiers existants corrigés.
- Nom du modèle Gemini encodé dans l'URL.

### Maintenance
- Suppression des modules inutilisés `http_client.py` et `resources.py`.
- Intégration continue : dépendances de test figées (`requirements-test.txt`), jeton GitHub non conservé après le `checkout`, numéro de version validé et transmis par variable d'environnement.

## [1.1.0] - 2026-12-07

### Ajouté
- **Mémoire de la conversation** : l'historique récent (nombre de messages réglable) est transmis à l'IA, qui garde le fil de l'échange.
- **Contexte du projet automatique** (case « Contexte du projet ») : SCR, couches, géométries, champs, couche active, sélection, emprise et échelle de la carte ; entités d'exemple en option.
- **Exécution du code PyQGIS proposé par l'IA** : bouton « ▶ Exécuter le code » sous chaque bloc Python, confirmation avec code modifiable et signalement des opérations sensibles, sortie et erreurs renvoyées dans la conversation, bouton « Demander une correction à l'IA ».
- **Réponses en streaming** avec bouton **Arrêter** (la réponse partielle est conservée).
- **Panneau ancrable** dans QGIS (par défaut) ou fenêtre séparée, raccourci **Ctrl+Alt+A**.
- **Suggestions** : demandes prêtes à l'emploi (résumer le projet, vérifier les géométries, proposer une symbologie...).
- Bouton **Régénérer** la dernière réponse ; rappel du dernier message avec la flèche haut.
- Rendu **Markdown** des réponses (listes, tableaux, blocs de code), texte sélectionnable, copie des messages et du code.
- Nouveaux fournisseurs : **OpenRouter**, **Ollama** et **LM Studio** (modèles locaux, sans clé API) ; préréglages d'URL par fournisseur.
- Liste de modèles modifiable et bouton **Récupérer la liste** (interroge l'API du fournisseur).
- Paramètres : délai d'attente, nouvelles tentatives, streaming, historique, contexte, exécution de code, mode d'affichage, instructions personnalisées avec aperçu de l'invite complète, valeurs par défaut.
- Recherche dans les **outils de traitement** (avec identifiants d'algorithmes `native:...`).
- Export des conversations en **Markdown**, import depuis le menu « ⋯ », titres de conversation automatiques.
- Tests automatisés (client LLM, conversations, analyseur, exécution de code, interface) exécutés par GitHub Actions avant la construction du ZIP.

### Corrigé
- L'IA ne recevait ni l'historique ni le contexte du projet : chaque message était traité isolément.
- Appels Anthropic invalides (en-tête `anthropic-version` manquant, invite système mal placée, température refusée par les modèles récents) et Gemini (authentification par en-tête `x-goog-api-key`, API `v1beta`).
- Modèles OpenAI récents : utilisation de `max_completion_tokens` et adaptation automatique lorsqu'un paramètre est refusé.
- « Tester la connexion » écrasait les paramètres enregistrés et bloquait l'interface.
- La journalisation ne fonctionnait pas (`QgsMessageLog.getInstance()` n'existe pas) : messages visibles dans l'onglet « Assistant IA » du journal.
- Compatibilité QGIS 4 : énumérations de géométrie et types de champs, `QAction`, `exec()`.
- Le message de bienvenue était ajouté à chaque ouverture et envoyé à l'IA.
- Onglets déplaçables désynchronisés de leurs conversations ; HTML des messages utilisateur interprété.
- Sauvegarde des conversations atomique avec repli sur la copie de secours ; stockage toujours dans `~/.qgis_ai_assistant/conversations`.
- Fermeture/déchargement du plugin pendant une requête.

## [1.0.0] - 2026-10-16

### Ajouté
- Version initiale du plugin Assistant IA QGIS
- Interface de chat pour interagir avec les modèles IA
- Fonctionnalité d'analyse de projet
- Capacités d'exécution d'outils QGIS
- Dialogue des paramètres pour la configuration de l'API
- Support de plusieurs fournisseurs d'IA (OpenAI, Mistral AI, Anthropic, Google)
- Support des points de terminaison personnalisés

### Exigences
- **QGIS** : 4.2 ou supérieur (testé avec QGIS 4.2)
- **Python** : 3.9 ou supérieur
- **requests** : 2.25.0 ou supérieur

### Notes de compatibilité
- Conçu spécifiquement pour QGIS 4.2
- Utilise l'API Processing Framework de QGIS 4.2
- Compatible avec PyQt6 (utilisé dans QGIS 4.x)

## [Non publié]

### Modifications
- Mise à jour de metadata.txt pour spécifier QGIS 4.2 comme version minimale
- Ajout de la vérification de version dans l'initialisation du plugin
- Amélioration de la gestion des erreurs pour QgsMessageLog
- Amélioration du calcul de l'étendue du projet pour l'API QGIS 4.x
- Mise à jour de l'intégration Processing Framework pour QGIS 4.x

### Corrigé
- Compatibilité avec les algorithmes Processing de QGIS 4.2
- Accès à l'étendue de l'arbre des couches dans QGIS 4.x
- Initialisation de QSettings pour QGIS 4.2
