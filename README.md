# Bond Pricing Agent — Valorisation Obligataire par Comparables (IA Agentique + Moteur Déterministe)

> **Prototype institutionnel Front Office Crédit** : estimation du **Z-spread** et du **Yield Fair Value** d'une nouvelle obligation sur le marché primaire à partir d'un panel d'obligations comparables, de la **courbe swap EUR 6M**, d'un **contrôle contradictoire indépendant** et d'une **traçabilité d'audit complète**.

![Architecture & Workflow — Orchestration à 3 Agents](workflow_architecture_uc3.png)

---

## 1. Problématique métier

Lorsqu'un gérant crédit analyse une nouvelle émission obligataire sur le marché primaire, il doit évaluer rapidement son attractivité par rapport au marché secondaire tout en pouvant justifier chaque hypothèse de valorisation devant les équipes Risques et Audit.

Cette solution repose sur une architecture **hybride, explicable et frugale en tokens** :
- **Zéro arithmétique par le LLM** : 100 % des calculs financiers (filtrage d'outliers, scoring du panel comparable, estimation du Z-spread, interpolation sur la courbe swap EUR 6M, calcul du Yield, test de résilience *Leave-One-Out*) sont réalisés en Python déterministe.
- **Agents IA ciblés (Mistral AI)** : extraction de demandes en langage naturel, contrôle contradictoire indépendant sur un digest JSON compact, et synthèse métier fidèle aux chiffres calculés.
- **Adaptation sur 3 niveaux de complexité** :
  - **Cas simple** : courbe propre de l'émetteur fournie (interpolation linéaire directe).
  - **Cas intermédiaire** : panel de pairs sectoriels directs pondérés avec ajustements de rating et de pente de maturité.
  - **Cas complexe** : absence de courbe propre et attributs spécifiques (`NR`, clause `CALLABLE`, label `GREEN`/ESG) traités par élargissement contrôlé, ajustements séparés et fourchette d'incertitude élargie.
- **Traçabilité & Résilience** : journalisation pas à pas, persistance PostgreSQL (`app_audit`), export JSON et génération de rapport d'audit prêt à être expédié via **MCP (JSON-RPC 2.0)** ou API mail.

> **Avertissement données :** Toutes les données embarquées dans ce dépôt (`pricing/mock_data.py`) sont **100 % synthétiques et fictives** à des fins de démonstration. Aucune donnée financière réelle ou confidentielle n'est incluse.

---

## 2. Démarrage rapide (30 secondes en mode `mock`, sans clé API)

### Option 1 — En local avec Python & Streamlit

```bash
git clone https://github.com/monci2004/CDC_hackathon_Pricing_Agent.git
cd <NOM_DU_REPO>

python -m venv .venv
# Linux / macOS :
source .venv/bin/activate
# Windows (PowerShell) :
# .\.venv\Scripts\Activate.ps1

pip install -r requirements.txt
streamlit run app/streamlit_app.py
```

Ouvre ensuite **`http://localhost:8501`** dans ton navigateur.
- En mode **`mock`** (actif par défaut), aucun serveur PostgreSQL ni aucune clé Mistral n'est nécessaire : les 3 scénarios (*Simple*, *Intermédiaire*, *Complexe*), la comparaison sur 2 dates d'observation et la simulation de perte d'information fonctionnent immédiatement.

### Option 2 — Avec Docker Compose

```bash
docker compose up --build
```

Puis ouvre **`http://localhost:8501`** (image `python:3.11-slim`, utilisateur non-root `appuser`, `HEALTHCHECK` intégré).

---

## 3. Configuration optionnelle (PostgreSQL, Mistral AI & MCP)

Pour brancher l'application sur une base PostgreSQL réelle, l'API Mistral AI ou un serveur MCP :

```bash
cp .env.example .env
```

Variables principales dans `.env` (jamais commité grâce à `.gitignore`) :
- `DATA_SOURCE_MODE` : `mock` (défaut) ou `postgresql`
- `PG_HOST`, `PG_PORT`, `PG_DATABASE`, `PG_USER`, `PG_PASSWORD` + `PRICING_SCHEMA` / `DATA_APP_SCHEMA`
- `MISTRAL_API_KEY`, `MISTRAL_MODEL` (`mistral-small-latest` par défaut pour la frugalité)
- `MCP_SERVER_URL`, `MCP_API_KEY`, `MCP_AUTH_MODE` (`apim` | `bearer` | `none`)
- `AUDIT_MAIL_ENDPOINT`, `AUDIT_MAIL_TO`, `AUDIT_MAIL_DRY_RUN` (`true` par défaut)

Initialisation idempotente des tables d'audit dans PostgreSQL :

```bash
psql -h <PG_HOST> -U <PG_USER> -d <PG_DATABASE> -f sql/03_init_data_app_schema.sql
```

---

## 4. Architecture & Arborescence du dépôt

```text
.
├── README.md                       # Documentation globale & Quickstart
├── workflow.md                     # Description détaillée du workflow à 3 agents (Mermaid)
├── workflow_architecture_uc3.png   # Schéma d'architecture haute définition (16:9)
├── workflow_architecture_uc3.pdf   # Version vectorielle du schéma d'architecture
├── requirements.txt                # Dépendances Python minimalistes
├── .env.example                    # Modèle de variables d'environnement (sans secrets)
├── Dockerfile                      # Image conteneurisée non-root + healthcheck
├── docker-compose.yml              # Lancement reproductible en local
├── sql/                            # Scripts PostgreSQL (inspection RO + tables audit RW)
│   ├── 01_inspect_pricing_schema.sql
│   ├── 02_queries_pricing_read.sql
│   ├── 03_init_data_app_schema.sql
│   └── 04_queries_data_app_rw.sql
├── pricing/                        # Moteur financier déterministe (0 hallucination)
│   ├── models.py                   # Structures typées sérialisables (TargetBond, MarketBond, PricingResult...)
│   ├── mock_data.py                # Jeu de données synthétiques sur 2 dates + 3 scénarios démo
│   ├── swap_curve.py               # Interpolation courbe swap EUR 6M, calcul Yield & attractivité primaire
│   ├── panel_selector.py           # Filtres durs, détection d'outliers MAD, scoring multicritère
│   └── zspread_engine.py           # Estimation Z-spread (Simple/Intermédiaire/Complexe) + Leave-One-Out
├── workflow/                       # Orchestration structurée & accès données
│   ├── state.py                    # État partagé, journal d'audit & métriques de frugalité
│   ├── data_repository.py          # Connecteur unifié Mock / PostgreSQL avec découverte dynamique & cache
│   └── pricing_workflow.py         # Pipeline en 5 étapes + comparaison automatique sur 2 dates
├── agent/                          # Couche IA agentique & connecteurs externes
│   ├── mistral_client.py           # Client HTTP frugal vers Mistral AI (compteur exact de tokens)
│   ├── primary_agent.py            # Agent principal (extraction demande libre + synthèse Front Office)
│   ├── critic_agent.py             # Agent contradictoire indépendant (invariants + challenge LLM)
│   ├── mcp_client.py               # Client MCP JSON-RPC 2.0 en POST
│   ├── audit_mailer.py             # Expédition / simulation de la trace d'audit par email
│   └── factory.py                  # Assemblage en une ligne : build_agentic_workflow()
└── app/                            # Interface utilisateur Streamlit
    └── streamlit_app.py            # Comparaison 2 dates, panel, courbe swap, stress-test & audit
```

---

## 5. Points forts techniques

- **Explicabilité complète** : chaque comparable retenu ou écarté est tracé avec son score de similarité, son poids, ses ajustements en bps et son motif.
- **Robustesse & Résilience** : détection d'outliers par déviation absolue médiane (MAD), test *Leave-One-Out* automatique et simulation de perte d'information en direct dans Streamlit.
- **Frugalité en tokens** : filtrage et calculs côté Python/SQL, cache mémoire par date, prompts compacts sur digests JSON et repli déterministe automatique si aucune clé LLM n'est fournie.
- **Sécurité par conception** : aucun secret dans le code, conteneur Docker non-root, requêtes SQL paramétrées et découverte dynamique des tables.
