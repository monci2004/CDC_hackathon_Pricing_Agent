# Architecture & Workflow — Orchestration à 3 Agents

> **Principe :** Un workflow clair à **3 agents spécialisés** — **1 Agent Principal (extraction LLM si besoin + modèle de pricing)**, **1 Agent de Contrôle Métier (tests unitaires métier prédéfinis)**, et **1 Agent Contradictoire en parallèle (modèle challenger indépendant)** — convergeant vers une **trace d'audit complète et explicable**.

---

## 1. Schéma visuel du Workflow (Mermaid)

```mermaid
flowchart LR
    USER["Gérant Crédit\n(Interface Streamlit\nTexte libre / Fiche / Scénarios)"]
    PG_RO[("PostgreSQL\npricing (RO)\nUnivers obligataire + euribor_6m")]

    subgraph ORCH["Orchestration — Workflow à 3 Agents"]
        A1["Agent 1 — Principal\n(Appel LLM si besoin +\nModèle principal XGBoost +\nCourbe Swap EUR 6M -> Z-spread & Yield)"]

        A2["Agent 2 — Contrôle Métier\n(Tests unitaires métier prédéfinis :\nsi échec -> garde le Z-spread\n+ alerte 'à vérifier' au gérant)"]

        A3["Agent 3 — Contradictoire (Parallèle)\n(Modèle challenger : Régression Linéaire\nvs XGBoost -> écart de Z-spread\n+ commentaire contradictoire LLM)"]

        AUDIT["Synthèse Traçabilité & Explicabilité\n(Consolidation des 3 agents +\nDecision Record SHA-256)"]
    end

    subgraph PERSIST["Infrastructure & Audit"]
        PG_RW[("PostgreSQL\napp_audit (RW)\nruns + panel + events")]
        MCP["Serveur MCP (/mcp)\nPOST JSON-RPC 2.0\nOutil mail_send + PJ JSON"]
        MAIL["Boîte d'audit\n(audit@example.com)"]
    end

    USER --> A1
    PG_RO --> A1
    PG_RO --> A3

    A1 -->|"Z-spread XGBoost +\nPanel + Yield"| A2
    A1 -->|"Caractéristiques cible +\nZ-spread XGBoost"| A3

    A2 -->|"Statut tests métier\n+ Alertes éventuelles"| AUDIT
    A3 -->|"Z-spread Régression Linéaire\n+ Récapitulatif contradictoire"| AUDIT

    AUDIT --> USER
    AUDIT --> PG_RW
    AUDIT --> MCP --> MAIL
```

---

## 2. Rôle exact de chaque brique

| Acteur | Rôle concret | Valeur ajoutée |
|---|---|---|
| **Agent 1 — Principal** *(LLM si besoin + Modèle principal)* | Appelle le LLM **uniquement si la demande est en texte libre** (0 token sur fiche structurée), puis exécute le modèle de pricing + courbe swap EUR 6M pour produire le **Z-spread**, le **panel comparable** et le **Yield**. | **Frugalité + Précision** : zéro calcul arithmétique par le LLM. |
| **Agent 2 — Contrôle Métier** *(Tests unitaires métier)* | Applique une batterie de **tests unitaires métier prédéfinis** à la sortie de l'Agent 1. **Même si un test échoue**, le Z-spread modélisé reste affiché, accompagné d'une **alerte claire** invitant le gérant à vérifier le pricing. | **Transparence & Sécurité métier** : non bloquant, zéro anomalie silencieuse. |
| **Agent 3 — Contradictoire** *(En parallèle — Modèle challenger)* | Tourne **en parallèle** avec un **modèle challenger indépendant** (ex. **Régression Linéaire** face à **XGBoost**, architecture ouverte à tout autre modèle), compare les deux Z-spreads et génère un **récapitulatif contradictoire** commenté par LLM. | **Challenge indépendant** : quantifie le risque de modèle. |
| **Synthèse Traçabilité & Audit** | Agrège les résultats et alertes des 3 agents dans un **résumé d'explicabilité complet**, signe le `decision_record` (**SHA-256**), archive dans **`app_audit`** et expédie le rapport d'audit via MCP **`mail_send`**. | **Traçabilité 100 % auditable** et reproductible. |
