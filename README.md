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

UML : `docs/uml_class.png` (classes) et `docs/uml_sequence.png` (séquence).

---

## 2. Prérequis

- **Docker Desktop** (Windows / Mac) ou Docker Engine + Compose v2 (Linux).
- Hors Docker : **Python 3.12 ou plus récent** (Django 6 ne s'installe pas en 3.11).

---

## 3. Démarrage

```bash
# 1. Configuration
cp .env.example .env                 # Windows : copy .env.example .env

# 2. Tous les services
docker compose --profile app up -d --build

# 3. Compiler le contrat puis le déployer sur Anvil
docker run --rm -v "$PWD:/app" -w /app --user root --entrypoint forge ghcr.io/foundry-rs/foundry:latest build
docker compose exec backend python chain/deploy.py

# 4. Importer les workflows n8n, puis cliquer sur "Publish" dans chaque workflow
docker compose exec n8n n8n import:workflow --separate --input=/workflows
```

Windows : dans PowerShell remplacer `$PWD` par `${PWD}`, dans l'invite de commandes par `%cd%`.

Au démarrage, le service `backend` applique les migrations, crée les données de démo (`seed_data`) puis
lance Django avec Daphne (HTTP + WebSocket). L'ordre est garanti par les `healthcheck` et
`depends_on: condition: service_healthy` (PostgreSQL, Redis et Anvil d'abord).

| Service | URL |
|---|---|
| Dashboard | http://localhost:8501 |
| API REST | http://localhost:8000/api/v1/ |
| Admin Django | http://localhost:8000/admin/ |
| GraphQL | http://localhost:8000/graphql/ |
| n8n | http://localhost:5678 |
| gRPC | localhost:50051 |
| Anvil (blockchain locale, chain id 31337) | http://localhost:8545 |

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
| `pharma_alertes_sortant.json` | sortant | Django envoie `{payload, signature HMAC-SHA256}` quand une anomalie est CRITICAL ; n8n vérifie la signature puis alerte sur Telegram (ou alerte simulée sans bot) |

Telegram (optionnel) : créer un bot avec @BotFather, remplir `TELEGRAM_BOT_TOKEN` et `TELEGRAM_CHAT_ID`
dans `.env`, puis `docker compose up -d n8n`.

---

## 7. Tests

```bash
# Contrat Solidity (6 tests)
docker run --rm -v "$PWD:/app" -w /app --user root --entrypoint forge ghcr.io/foundry-rs/foundry:latest test -vv

# Skill ZK (8 tests)
python -m pytest tests -v

# Django (dans le conteneur)
docker compose exec backend sh -c "cd backend && python -m pytest -q"
```

---

## 8. Dépannage

| Problème | Solution |
|---|---|
| `failed to connect to the docker API` | Démarrer Docker Desktop et attendre « Engine running ». |
| `port is already allocated` (5432) | Mettre `POSTGRES_PORT=5433` dans `.env`, ou arrêter l'autre projet. |
| `No matching distribution found for django>=6.0` | Python trop ancien : l'image utilise `python:3.12-slim` ; hors Docker, installer Python 3.12 ou plus récent. |
| `Blockchain injoignable` / contrat absent | Anvil redémarré (blockchain en mémoire) : relancer l'étape 3 (build + `deploy.py`). |
| Django utilise une ancienne adresse de contrat | Apres `deploy.py` : `docker compose --profile app up -d --force-recreate backend` (le conteneur relit `.env`). |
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
| A | Backend, sécurité, interface (Django, JWT, REST, GraphQL, Channels, dashboard) | `GS1BarcodeAndLotVerifierSkill` |
| B | Données, gRPC, ML (simulateur, IsolationForest, P/R/F1) | `ColdChainThermalDriftSkill` |
| C | Agent IA (LangGraph, FastMCP, Groq / Ollama) | `DarjaIntentParserSkill` |
| D | Blockchain, ZK, n8n, Docker (contrat, Web3.py, commitments, workflows, README) | `ZKBatchCustodyProverSkill` |

