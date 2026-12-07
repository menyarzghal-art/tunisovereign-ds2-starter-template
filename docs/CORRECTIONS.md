# Corrections et améliorations de la version finale

Ce fichier résume ce qui a changé entre notre version de travail et la version remise.
Chaque membre doit savoir expliquer les lignes de sa partie.

## Bugs corrigés

| # | Problème constaté en faisant tourner le flux réel | Correction | Membre |
|---|---|---|---|
| 1 | Deux anomalies CRITICAL dans le même flux gRPC lançaient l'agent en parallèle : les deux appelaient `PostgresSaver.setup()` en même temps, PostgreSQL refusait la 2e création de table (UniqueViolation) et l'agent repassait **silencieusement en MemorySaver**. Résultat : ce thread ne pouvait plus être repris par l'auditeur. | `setup()` une seule fois par processus, sous verrou (`agent/checkpoint.py`) + test | C |
| 2 | L'excursion thermique de la démo (Sfax) arrivait sans lot : l'agent utilisait un GTIN de démo et ne fonctionnait qu'avec les données « mock » du MCP. | Lot `LOT-INS-2026S` livré au frigo `SFA-HOP-01` dans `seed_data` ; `MCP_DATA_SOURCE=db` par défaut ; les GTIN du seed ajoutés au mock | A, C |
| 3 | La quantité « manifeste PCT » envoyée au contrat était le stock du gouvernorat, pas celle du lot. | `max_units` = quantité du lot (règle Track 2) | C, D |
| 4 | La Skill Darja existait et était testée mais **n'était jamais appelée par le graphe** : `darja_input` était ignoré. | Nouveau nœud `understand_command` (arête conditionnelle depuis START), recherche du lot en base, statut `ANSWERED` pour les questions (vérifier un lot, stock) | C |
| 5 | `TriggerUrgentAudit` (RPC unaire) renvoyait `NOT_IMPLEMENTED_YET`. | Lance l'agent sur le nœud et renvoie statut + tx_hash ; option `simulator.py --audit NODE` | B |
| 6 | `forge build` / `forge test` échouaient sur une machine propre : `lib/forge-std` n'était pas dans le dépôt (`.gitignore`). | forge-std (MIT) fourni dans `lib/` ; service Docker `contracts` qui compile avant le backend | D |
| 7 | Après un redémarrage d'Anvil, le contrat disparaissait et il fallait relancer à la main build + deploy + recreate. | `deploy.py --if-missing` au démarrage du backend ; `chain/client.py` relit l'adresse dans `.env` à chaque appel | D |
| 8 | Le workflow n8n météo envoyait le secret en dur (`change-me`) ; le workflow Darja contenait le mot de passe. | `$env.WEBHOOK_SHARED_SECRET`, `$env.N8N_DARJA_USER/PASSWORD` | D |
| 9 | n8n savait traiter `receipt.anchored` mais Django ne l'envoyait jamais. | Signal `post_save` sur `OnChainZKReceipt` -> webhook signé (sans le sel) | D |
| 10 | `.env.example` : dernière ligne cassée (`TELEGRAM_CHAT_ID=AGENT_AUTORUN=true`), comptes de démo différents du seed, variables `COLD_CHAIN_MAX_C`, `ZSCORE_WINDOW`... jamais lues par le code. | Fichier réécrit ; seuils lus depuis `.env` (modifiables en direct à l'oral) ; JWT et ALLOWED_HOSTS aussi | A, B, D |
| 11 | Code mort : 2 fonctions `darja_intent_webhook` dans `api_rest.py`, 2 classes `BaseAgentSkill`, fichiers du Track 1 (eau) dont `contracts/web3_zk_client.py` qui **inventait un faux tx_hash**. | Supprimés ; une seule `skills/base.py` | Tous |
| 12 | Les tests Django dépendaient du `.env` du développeur. | `backend/conftest.py` fixe mock MCP, parseur Darja sans réseau, pas de n8n | A |

## Ajouts liés au barème

- **django-filter** sur tous les ViewSets (`?node=`, `?metric_type=`, `?severity=`, `?ordering=`) - critère 1.1.
- **MCP** : un `@mcp.prompt()` en plus des 2 resources et 2 tools ; transport SSE dans Docker (port 8765) - critère 4.2.
- **LLM** : `LLM_PROVIDER=ollama` comme secours local de Groq - critère 4.1.
- **Lignée de custody** : chaque transfert ancré par l'agent crée un `CustodyTransfer` (visible dans `batchLineage` GraphQL).
- **Dashboard** : porte humaine (approuver/refuser un thread en pause), vérification réelle on-chain d'un reçu, trace de boucle lisible, températures filtrées côté serveur - critère 6.1.
- **Docker** : `docker compose up -d --build` lance tout le système, dans l'ordre - critère 6.2.
- **UML** régénérés depuis les modèles exacts (y compris `salt_hex`, `ExternalWeatherContext`, TextChoices, contraintes, index) + diagramme de séquence avec la porte humaine et n8n ; sources Mermaid dans `docs/uml/` - critère 2.1.
- **Docs** : `docs/CONTRACTS.md`, `docs/skills/darja/SKILL.md`, `docs/agent_graph.png`.
- **Tests** : 6 forge + 76 + 100 pytest (14 nouveaux : nœud Darja, checkpointer, prompt MCP, webhook reçu, filtres, RPC unaire).

## Ce qui reste à faire par l'équipe

- Slides `.pptx` + `.pdf` (UML, architecture, matrice des protocoles, captures, tableau des métriques de `docs/ML_REPORT.md`).
- Vidéo `.mp4` de 5 à 10 minutes : suivre le « Scénario de démo » du README.
- Mettre une vraie clé Groq dans `.env` (jamais dans l'archive) pour montrer le LLM ; sans clé, le repli déterministe fonctionne.
- Tester `docker compose up -d --build` sur la machine d'un autre membre avant l'envoi.
