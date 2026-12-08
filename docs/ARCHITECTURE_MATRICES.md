# PharmaSovereign-TN : matrices de comparaison d'architecture

Chaque matrice compare les options possibles pour une partie du système et explique le choix retenu (✅).

## 1. Protocoles de communication

| Critère | REST (DRF) | GraphQL (Strawberry) | gRPC (proto3) | SSE | WebSocket (Channels) | Webhook n8n |
|---|---|---|---|---|---|---|
| Usage dans le projet | CRUD, login JWT, approbation de l'auditeur | Requêtes imbriquées (établissements → nœuds → anomalies, traçabilité d'un lot) | Flux de télémétrie des capteurs, audit urgent | Alertes en direct vers le dashboard (`/api/v1/stream/alerts/`) | Mêmes alertes pour un client interactif (`/ws/alerts/`) | Événements Django ↔ n8n (météo, darja, alertes) |
| Format | JSON | JSON, champs choisis par le client | Binaire Protobuf | Texte `data:` | JSON | JSON signé HMAC |
| Sens | Requête → réponse | Requête → réponse | Client-streaming + unaire | Serveur → client | Bidirectionnel | Événement entrant/sortant |
| Performance | Moyenne | Moyenne (1 seul appel) | Élevée (binaire, HTTP/2) | Élevée | Élevée | Faible (événementiel) |
| Typage / contrat | OpenAPI implicite | Schéma typé | `.proto` strict | Aucun | Aucun | Aucun (signature) |
| Problème évité | — | Sur-chargement, N+1 (DataLoader) | Coût JSON sur 751 mesures | Polling | Polling | Couplage fort avec Telegram/Open-Meteo |
| Sécurité | JWT + rôles | JWT + filtrage par rôle | HMAC-SHA256 par message | JWT | JWT | HMAC-SHA256 + secret partagé |
| Port | 8000 | 8000 `/graphql/` | 50051 | 8000 | 8000 `/ws/alerts/` | 5678 |

**Choix** : chaque protocole est utilisé là où il est le meilleur. gRPC pour le volume (capteurs), REST pour les actions, GraphQL pour la lecture riche, SSE (simple, sens unique) et WebSocket (bidirectionnel) pour le temps réel, tous deux alimentés par Redis via Django Channels et n8n à la frontière.

## 2. Détection d'anomalies (ML)

| Critère | Seuil fixe (8,5 °C / 30 min) | Z-score glissant (fenêtre 24) | Z-score vs autres frigos (médiane/MAD) | IsolationForest ✅ |
|---|---|---|---|---|
| Type | Règle métier | Statistique | Statistique robuste | ML non supervisé |
| Données d'entraînement | Aucune | Aucune | Aucune | Non étiquetées |
| Détecte | Excursion thermique franche | Saut brusque | Frigo qui dérive seul | Combinaisons inhabituelles |
| Explicabilité | Très forte | Forte | Forte | Moyenne (score) |
| Faux positifs | Faibles | Moyens (bruit) | Faibles | Réglés par `contamination=0.04` |
| Rôle dans le projet | Décide CRITICAL | Signal complémentaire | Signal complémentaire | Score principal (`isolation_forest_score`) |

**Choix** : combiner les quatre méthodes. La règle de seuil garantit la conformité de la chaîne du froid, l'IsolationForest repère les cas imprévus. Mesures détaillées (précision, rappel, F1) dans `docs/ML_REPORT.md`.

## 3. Orchestration de l'agent

| Critère | Script linéaire | Chaîne LangChain simple | LangGraph StateGraph ✅ |
|---|---|---|---|
| Boucles (replanification) | Non | Non | Oui (`MAX_REPLANS=3`) |
| Pause humaine | Non | Non | Oui (`interrupt()`) |
| Reprise après redémarrage | Non | Non | Oui (`PostgresSaver`) |
| Branches conditionnelles | `if` manuels | Limitées | Natives (routes) |
| Traçabilité | Logs | Logs | État + trace par étape (`skills_trace`) |

**Choix** : LangGraph, parce qu'un transfert CRITICAL doit pouvoir s'arrêter, attendre un auditeur, puis reprendre au même point, même si le serveur redémarre.

## 4. Fournisseur de LLM

| Critère | Groq (llama-3.3-70b) ✅ par défaut | Ollama (local) | Plan de secours déterministe |
|---|---|---|---|
| Internet requis | Oui | Non | Non |
| Données hors du pays | Oui (API) | Non (souveraineté) | Non |
| Qualité du raisonnement | Élevée | Moyenne (modèle 3B) | Règles fixes |
| Coût | Gratuit (quota) | Gratuit (CPU/GPU local) | Nul |
| Disponibilité | Dépend du réseau | Dépend de la machine | Toujours |

**Choix** : `LLM_PROVIDER` configurable. Groq pour la démo, Ollama pour un déploiement souverain, et un plan déterministe si aucun LLM ne répond : le système ne tombe jamais en panne à cause de l'IA.

## 5. Accès aux données par l'agent

| Critère | SQL direct depuis l'agent | Appels REST internes | Serveur MCP (FastMCP) ✅ |
|---|---|---|---|
| Couplage agent ↔ base | Fort | Moyen | Faible |
| Outils découvrables par un LLM | Non | Non | Oui (tools, resources, prompts) |
| Réutilisable par d'autres agents | Non | Partiellement | Oui (standard MCP, SSE port 8765) |
| Mode test sans base | Non | Non | Oui (`MCP_DATA_SOURCE=mock`) |

**Choix** : MCP, un standard qui expose `query_national_stock` et `plan_emergency_rebalancing` à n'importe quel agent.

## 6. Preuve et stockage de la décision

| Critère | Base PostgreSQL seule | Blockchain publique (mainnet) | Blockchain locale Anvil + commitment ✅ |
|---|---|---|---|
| Modifiable par un administrateur | Oui | Non | Non (pour la démo) |
| Coût par transaction | Nul | Frais réels (gas) | Nul |
| Confidentialité | Bonne | Mauvaise si données en clair | Bonne : seul le hash SHA-256 salé est publié |
| Vérifiable par un auditeur | Non (confiance) | Oui | Oui (5 contrôles) |
| Règles imposées | Code Django | Contrat | Contrat : `units ≤ max`, pas de double ancrage |

**Choix** : PostgreSQL pour les données, et seulement une empreinte (commitment) sur la blockchain. Le sel reste hors chaîne, donc aucune donnée de lot ou de patient n'est publique. Anvil (chain 31337) pour la démo ; le même contrat peut être déployé sur un réseau réel.

## 7. Déploiement

| Critère | Lancement manuel (plusieurs terminaux) | Docker Compose ✅ | Kubernetes |
|---|---|---|---|
| Démarrage | ~10 commandes | `docker compose up -d` | Manifests + cluster |
| Ordre de démarrage | Manuel | `healthcheck` + `depends_on` | Probes |
| Reproductible sur un autre PC | Faible | Élevée | Élevée |
| Complexité pour le projet | Faible | Adaptée | Excessive |

**Choix** : Docker Compose, avec 9 services (db, redis, anvil, contracts, backend, grpc, mcp, dashboard, n8n), des healthchecks et un profil `sim` pour rejouer le simulateur.
