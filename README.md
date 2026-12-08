# PharmaSovereign-TN 

Plateforme distribuée Django 6 pour la chaîne d'approvisionnement des médicaments subventionnés entre la
**Pharmacie Centrale de Tunisie (PCT)** et les hôpitaux régionaux (Tunis, Sfax, Jendouba, Tataouine) :
**authenticité des lots**, **chaîne du froid** et **anti-fuite**.

> DS2 Capstone 2026-2027, ISG Tunis. Construit à partir du starter template TuniSovereign-AI.

---

## 1. Architecture

```text
 Simulateur  --gRPC + HMAC-->  Serveur gRPC  -->  Django 6 + PostgreSQL 16
                                                   |  REST (DRF + JWT, 4 rôles)
 n8n (frontière)                                   |  GraphQL (Strawberry + DataLoader)
   entrant : météo Open-Meteo  ---secret partagé-->|  Temps réel (Channels : WebSocket + SSE, Redis)
   sortant : alertes  ===webhook signé HMAC========|  ML : IsolationForest + Z-score
                                                   v  anomalie CRITICAL
                                     Agent LangGraph + FastMCP + Skills
                                                   v
                         Skill ZK : commitment SHA-256 salé (le sel reste en base)
                                                   v
                         Contrat Solidity sur Anvil (Web3.py) -> vrai tx_hash
                                                   v
                         OnChainZKReceipt + vérification -> Dashboard Streamlit
```

| Couche | Technologie | Dossier |
|---|---|---|
| Backend | Django 6, DRF, SimpleJWT, Strawberry GraphQL, Channels | `backend/` |
| Ingestion | gRPC (proto3), simulateur | `protos/`, `grpc_service/`, `simulator/` |
| Agent IA | LangGraph, FastMCP, Groq / Ollama | `agent/`, `mcp_server/` |
| Skills (testées) | GS1, chaîne du froid, ZK, Darja | `skills/`, `agent/skills/` |
| Blockchain | Solidity 0.8.20, Foundry / Anvil, Web3.py | `contracts/`, `chain/`, `test/` |
| Automatisation | n8n (aux frontières uniquement) | `workflows/` |
| Interface | Streamlit | `dashboard/` |

UML : `docs/uml_class.png` (classes, identique aux modèles) et `docs/uml_sequence.png` (séquence),
sources Mermaid dans `docs/uml/`. Graphe de l'agent : `docs/agent_graph.png`.
Contrats d'interface entre membres : `docs/CONTRACTS.md`.

### Pourquoi trois protocoles

| Protocole | Usage dans le projet | Pourquoi |
|---|---|---|
| REST (DRF + JWT) | CRUD, scan GS1 mobile, webhooks n8n, approbation de l'auditeur | simple, cacheable, compris par n8n et tout client |
| GraphQL (Strawberry + DataLoader) | établissement -> nœuds -> 10 anomalies, lignée de custody d'un lot, traces d'agent + reçus | une seule requête imbriquée, nombre de requêtes SQL constant (pas de N+1) |
| gRPC (proto3) | télémétrie haute fréquence du simulateur, audit urgent | binaire HTTP/2, streaming client, contrat typé `.proto` |

---

## 2. Prérequis

- **Docker Desktop** (Windows / Mac) ou Docker Engine + Compose v2 (Linux).
- Hors Docker : **Python 3.12 ou plus récent** (Django 6 ne s'installe pas en 3.11).

---

## 3. Démarrage (une seule commande)

```bash
cp .env.example .env                 # Windows : copy .env.example .env
docker compose up -d --build
```

C'est tout. L'ordre est garanti par les `healthcheck` et `depends_on` :
PostgreSQL, Redis et Anvil (sains) -> `contracts` (`forge build`, puis s'arrête) -> `backend`
(migrations, `seed_data`, déploiement du contrat **seulement s'il est absent**, Daphne) -> gRPC, MCP,
dashboard. Anvil garde la blockchain en mémoire : après un redémarrage, le backend redéploie tout seul
le contrat à la même adresse.

Workflows n8n (une fois) : `docker compose exec n8n n8n import:workflow --separate --input=/workflows`,
puis ouvrir chaque workflow et cliquer sur **Publish**.

| Service | URL |
|---|---|
| Dashboard | http://localhost:8501 |
| API REST | http://localhost:8000/api/v1/ |
| Admin Django | http://localhost:8000/admin/ |
| GraphQL | http://localhost:8000/graphql/ |
| Flux SSE / WebSocket | http://localhost:8000/api/v1/stream/alerts/ , ws://localhost:8000/ws/alerts/?token=JWT |
| n8n | http://localhost:5678 |
| gRPC | localhost:50051 |
| Serveur MCP (SSE, pour MCP Inspector) | http://localhost:8765/sse |
| Anvil (blockchain locale, chain id 31337) | http://localhost:8545 |

### Scénario de démo (2 minutes, rejouable à l'identique)

```bash
docker compose --profile sim up simulator      # ou, hors Docker : python demo.py --yes
```

1. Le simulateur envoie 12 h de températures + scans GS1 signés HMAC en **gRPC** (client-streaming).
2. La détection (IsolationForest + Z-score + seuil 8,5 °C) crée 2 anomalies CRITICAL :
   excursion thermique à `SFA-HOP-01` et détournement (lot de Sfax scanné à Tataouine).
3. Les anomalies partent en temps réel (SSE/WebSocket) et vers n8n (Telegram).
4. L'agent LangGraph se lance : le détournement est **escaladé** (GS1 : WRONG_GOVERNORATE) ;
   l'excursion passe par MCP, le planner (LLM) et la policy gate (replan : 1200 -> 900 unités),
   puis **se met en pause** (cas CRITICAL, état sauvé dans PostgreSQL).
5. Dashboard, onglet *Console agent*, connecté en `auditor_pct` : section *Porte humaine*,
   thread `anomaly-1`, **Approuver**. L'agent reprend (même dans un autre processus), crée le
   commitment ZK, l'ancre sur Anvil et enregistre le reçu : statut `ANCHORED`, vrai `tx_hash`.
6. Onglet *Vérificateur* : coller le `tx_hash`, **Relire le contrat** : 5 contrôles verts.
7. Console agent : `nheb nverifi lot LOT-INS-2026S` depuis `SFA-HOP-01` (ANSWERED) puis depuis
   `TUN-HOP-01` (ESCALATED : détournement), `nba3ath 200 boites mel lot LOT-INS-2026S` (ANCHORED).
8. RPC unaire : `docker compose exec grpc python simulator/simulator.py --audit JEN-HOP-01 --target localhost:50051`.

Hors Docker (Python 3.12+, PostgreSQL, Redis, Foundry installés) :

```bash
pip install -r requirements.txt && cp .env.example .env
anvil &                                   # blockchain locale
forge build && python chain/deploy.py
cd backend && python manage.py migrate && python manage.py seed_data
daphne -p 8000 config.asgi:application &  # HTTP + WebSocket + SSE
cd .. && python grpc_service/server.py &
streamlit run dashboard/streamlit_command_center.py
python demo.py --yes
```

---

## 4. Comptes de démo

Mot de passe commun : **`Demo1234!`**

| Utilisateur | Rôle |
|---|---|
| `pharmacist_tunis`, `pharmacist_sfax` | PHARMACIST |
| `auditor_pct` | REGIONAL_AUDITOR |
| `admin_national` | NATIONAL_ADMIN (accès à l'admin Django) |
| `agent_service` | AGENT_SERVICE |

```bash
curl -X POST http://localhost:8000/api/auth/login/ -H "Content-Type: application/json" \
     -d '{"username":"auditor_pct","password":"Demo1234!"}'
```

---

## 5. Blockchain et commitments

**On-chain :** seulement le commitment (32 octets), le gouvernorat, l'identifiant de thread de l'agent,
la quantité transférée (`allocatedUnits`) et la quantité du manifeste PCT (`maxQuotaUnits`).
**Hors chaîne :** le sel (32 octets aléatoires) et le détail du transfert, dans `OnChainZKReceipt`
(le sel n'est jamais renvoyé par l'API).

```
commitment = SHA-256(batch_id | lot_number | from_facility | to_facility | quantity || sel)
```

Le contrat `TuniSovereignLedger.sol` refuse (revert) tout transfert au-dessus du manifeste
(`Quota breach rejected by smart contract`) et tout double ancrage (`Commitment already anchored`).

**Limite assumée :** c'est un commitment salé, pas une preuve ZK-SNARK. Il cache les données et prouve leur
intégrité, mais la vérification exige de révéler données + sel au vérificateur (l'auditeur).

| Action | Commande / route |
|---|---|
| Démo du client (ancrage, relecture, 2 refus) | `python chain/client.py` |
| Ancrer un transfert (auditeur) | `POST /api/v1/custody-transfers/{id}/anchor/` |
| Vérifier un reçu (auditeur) | `GET /api/v1/zk-receipts/{id}/verify/` |

La vérification relit le contrat, compare quantités et gouvernorat, puis recalcule le commitment avec le sel.

---

## 6. n8n aux frontières

n8n ne contient aucune logique métier : il relie le système à l'extérieur.

| Workflow | Sens | Rôle |
|---|---|---|
| `pharma_meteo_entrant.json` | entrant | Chaque jour à 6h : Open-Meteo (4 gouvernorats), calcul du risque chaîne du froid, puis `POST /api/v1/external-weather/` (en-tête `X-Webhook-Secret`) |
| `pharma_darja_entrant.json` | entrant | Webhook Telegram/WhatsApp (`/webhook/darja-message`) : connexion JWT pharmacien puis `POST /api/v1/darja-intent/`, réponse de l'agent renvoyée |
| `pharma_alertes_sortant.json` | sortant | Django envoie `{payload, signature HMAC-SHA256}` pour `anomaly.critical` (pharmacien) et `receipt.anchored` (tx_hash à l'auditeur) ; n8n vérifie la signature puis alerte sur Telegram (ou alerte simulée sans bot) |

Telegram (optionnel) : créer un bot avec @BotFather, remplir `TELEGRAM_BOT_TOKEN` et `TELEGRAM_CHAT_ID`
dans `.env`, puis `docker compose up -d n8n`.

---

## 7. Tests

| Suite | Commande | Nombre |
|---|---|---|
| Contrat Solidity (Foundry, forge-std fourni dans `lib/`) | `forge test -vv` | 6 (dont 1 fuzz) |
| Skills, graphe LangGraph, MCP, LLM (sans réseau ni base) | `python -m pytest tests -q` | 76 |
| Django : REST, JWT, GraphQL N+1, temps réel, gRPC, ML, agent + base | `cd backend && python -m pytest -q` | 100 |

Dans Docker :

```bash
docker compose run --rm --entrypoint forge contracts test -vv
docker compose exec backend python -m pytest tests -q
docker compose exec backend sh -c "cd backend && python -m pytest -q"
```

Rapport précision / rappel / F1 : `docs/ML_REPORT.md` (régénéré par `python backend/evaluate_ml.py`).

### Modifications en direct (oral)

| Demande | Où |
|---|---|
| Seuil 8,5 °C, durée 30 min, fenêtre Z-score, contamination | `.env` : `COLD_CHAIN_MAX_C`, `EXCURSION_MIN_MINUTES`, `ZSCORE_WINDOW`, `IFOREST_CONTAMINATION` (puis redémarrer grpc/backend) |
| Quota maximal -> revert du contrat | `python chain/client.py` (cas 600 > 500) ou `forge test` |
| Nombre maximal de replans | `MAX_REPLANS` dans `agent/graph.py` |
| Modèle LLM / fournisseur | `.env` : `GROQ_MODEL`, `LLM_PROVIDER=ollama` |
| Ajouter un champ au `.proto` | `protos/tunisovereign.proto` puis `python -m grpc_tools.protoc -I protos --python_out=grpc_service --grpc_python_out=grpc_service protos/tunisovereign.proto` |
| Ajouter un champ à un modèle | `models.py` puis `python manage.py makemigrations && python manage.py migrate` |

---

## 8. Dépannage

| Problème | Solution |
|---|---|
| `failed to connect to the docker API` | Démarrer Docker Desktop et attendre « Engine running ». |
| `port is already allocated` (5432) | Mettre `POSTGRES_PORT=5433` dans `.env`, ou arrêter l'autre projet. |
| `No matching distribution found for django>=6.0` | Python trop ancien : l'image utilise `python:3.12-slim` ; hors Docker, installer Python 3.12 ou plus récent. |
| `Blockchain injoignable` / contrat absent | Anvil redémarré (blockchain en mémoire) : `docker compose restart backend` (redéploie si absent) ou `python chain/deploy.py`. |
| `ABI introuvable` | Le contrat n'est pas compilé : `docker compose run --rm contracts` (ou `forge build`). |
| L'agent répond « Deterministic fallback (LLM unavailable) » | Pas de clé Groq : mettre `GROQ_API_KEY` dans `.env`, ou `LLM_PROVIDER=ollama`. Le système reste fonctionnel sans LLM. |
| Thread introuvable à l'approbation | Seuls les cas CRITICAL se mettent en pause ; vérifier le `thread_id` (`anomaly-<id>`) dans la console. |
| n8n : `Cannot GET /` | n8n démarre encore : attendre « Editor is now accessible » dans `docker compose logs n8n`. |
| n8n : webhook 404 | Le workflow n'est pas publié : l'ouvrir et cliquer sur **Publish**. |
| n8n : `Conflicting Webhook Path` | Workflow importé deux fois : supprimer le doublon. |
| n8n : `Signature HMAC invalide` | `WEBHOOK_SHARED_SECRET` doit être identique pour Django et n8n (même `.env`). |
| Import FastMCP impossible | La version 2 de `mcp` a renommé FastMCP : `requirements.txt` garde la version 1. |
| Windows : `l'exécution de scripts est désactivée` | `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`. |

---

## 9. Équipe

| Membre | Rôle | Skill |
|---|---|---|
| A (Nour Elhouda Nasfi) | Backend, sécurité, interface (Django, JWT, REST, GraphQL, Channels, dashboard) | `GS1BarcodeAndLotVerifierSkill` |
| B (Dhouka Mbarki) | Données, gRPC, ML (simulateur, IsolationForest, P/R/F1) | `ColdChainThermalDriftSkill` |
| C (Yassine Belhaj) | Agent IA (LangGraph, FastMCP, Groq / Ollama) | `DarjaIntentParserSkill` |
| D (Menyar Zghal) | Blockchain, ZK, n8n, Docker (contrat, Web3.py, commitments, workflows, README) | `ZKBatchCustodyProverSkill` |

