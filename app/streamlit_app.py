"""Interface utilisateur Streamlit — Bond Fair Value & Z-Spread Pricing Agent.

Conçue pour la fluidité, la transparence méthodologique et l'auditabilité Front Office :
- Test simultané sur deux dates d'observation découvertes dynamiquement.
- Mode formulaire structuré OU demande en langage naturel (analysée par l'Agent Principal).
- Visualisation du panel comparable (retenu + écarté), de la courbe swap EUR 6M, du Z-spread,
  du Yield Fair Value et de l'attractivité par rapport au marché primaire.
- Affichage clair du verdict et des alertes de l'Agent Contradictoire + simulation de perte
  d'information (test de résilience en direct).
- Suivi de la frugalité (tokens / appels MCP / SQL) et aperçu du rapport d'audit.

Lancement local :
    streamlit run app/streamlit_app.py
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pandas as pd
import streamlit as st

# Rendre la racine du projet importable quel que soit le répertoire d'exécution
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# Charger un éventuel fichier .env s'il existe (sans dépendance bloquante)
try:
    from dotenv import load_dotenv

    load_dotenv(PROJECT_ROOT / ".env")
except ImportError:
    pass

from agent import AuditMailer, MistralChatClient, build_agentic_workflow
from pricing import DEMO_TARGET_BONDS, TargetBond
from workflow import WorkflowState

st.set_page_config(
    page_title="Bond Pricing Agent — Z-Spread & Comparables",
    page_icon="📊",
    layout="wide",
)


# ---------------------------------------------------------------------------
# Utilitaires d'affichage
# ---------------------------------------------------------------------------

def _render_verdict_banner(state: WorkflowState) -> None:
    """Affiche le verdict de l'agent contradictoire avec un code couleur lisible."""
    cf = state.critic_feedback
    if cf is None:
        return

    header = (
        f"**Verdict Agent Contradictoire ({cf.source}) : `{cf.verdict}`** "
        f"— Indice de confiance : **{cf.score_confiance_pct} %**"
    )
    if cf.verdict == "VALIDE":
        st.success(f"{header}\n\n{cf.recommandation_gerant}")
    elif cf.verdict == "VALIDE_AVEC_RESERVES":
        st.warning(f"{header}\n\n{cf.recommandation_gerant}")
    else:
        st.error(f"{header}\n\n{cf.recommandation_gerant}")


def _render_single_date_details(state: WorkflowState) -> None:
    """Affiche l'ensemble des détails analytiques, critiques et d'audit pour une date donnée."""
    pr = state.pricing_result
    cf = state.critic_feedback
    if pr is None or cf is None:
        st.error("Résultat de pricing indisponible pour cette date.")
        return

    # 1. Synthèse métier + Contrôle contradictoire
    col_synth, col_critic = st.columns([1.2, 1.0])
    with col_synth:
        st.subheader("Synthèse Front Office & Méthodologie")
        st.info(state.executive_summary or pr.explication_deterministe)
        st.caption(f"Méthode appliquée ({pr.niveau_complexite}) : {pr.methode_retenue}")

        if pr.attractivite_primaire:
            att = pr.attractivite_primaire
            verdict_att = att["verdict_attractivite"]
            msg_att = f"**Attractivité primaire : `{verdict_att}`** — {att['commentaire']}"
            if verdict_att == "ATTRACTIVE":
                st.success(msg_att)
            elif verdict_att == "CHERE":
                st.error(msg_att)
            else:
                st.info(msg_att)

    with col_critic:
        st.subheader("Contrôle Contradictoire & Alertes")
        _render_verdict_banner(state)

        if cf.alertes:
            st.markdown("**Alertes / Points de vigilance :**")
            for alerte in cf.alertes:
                st.markdown(f"- ⚠️ {alerte}")
        else:
            st.markdown("- ✅ Aucune alerte particulière signalée.")

        if cf.points_forts:
            st.markdown("**Points forts vérifiés :**")
            for pf in cf.points_forts:
                st.markdown(f"- ✅ {pf}")

    st.divider()

    # 2. Panel d'obligations comparables retenues + visuel Z-spread
    st.subheader(f"Panel d'obligations comparables retenues ({len(pr.panel_retenu)} titres)")
    panel_rows = [
        {
            "ISIN": c.bond.isin,
            "Émetteur": c.bond.emetteur,
            "Secteur": c.bond.secteur,
            "Rating": c.bond.rating,
            "Séniorité": c.bond.seniorite,
            "Maturité (ans)": c.bond.maturite_annees,
            "Call": c.bond.type_call,
            "ESG": c.bond.label_esg,
            "Z-spread brut (bps)": round(c.bond.z_spread_bps, 1),
            "Ajustement (bps)": round(c.ajustement_individuel_bps, 1),
            "Z-spread ajusté (bps)": round(c.z_spread_ajuste_bps, 1),
            "Score": round(c.score_similarite, 2),
            "Poids (%)": round(c.poids_pricing * 100.0, 1),
            "Motif": c.motif_selection_exclusion,
        }
        for c in pr.panel_retenu
    ]
    df_panel = pd.DataFrame(panel_rows)
    st.dataframe(df_panel, use_container_width=True, hide_index=True)

    col_chart1, col_chart2 = st.columns(2)
    with col_chart1:
        st.markdown("**Comparaison des Z-spreads du panel (bps)**")
        df_spread_chart = pd.DataFrame(
            {
                "Titre": [f"{c.bond.emetteur} ({c.bond.maturite_annees:.1f}Y)" for c in pr.panel_retenu]
                + [f"CIBLE: {pr.target_bond.emetteur}"],
                "Z-spread brut": [c.bond.z_spread_bps for c in pr.panel_retenu] + [pr.z_spread_estime_bps],
                "Z-spread ajusté": [c.z_spread_ajuste_bps for c in pr.panel_retenu]
                + [pr.z_spread_estime_bps],
            }
        ).set_index("Titre")
        st.bar_chart(df_spread_chart)

    with col_chart2:
        st.markdown("**Courbe Swap EUR 6M & Ajustements**")
        if state.swap_curve:
            df_swap = pd.DataFrame(
                {
                    "Maturité (ans)": [p.maturite_annees for p in state.swap_curve],
                    "Taux Swap EUR 6M (%)": [p.taux_swap_pct for p in state.swap_curve],
                }
            ).set_index("Maturité (ans)")
            st.line_chart(df_swap)

        if pr.ajustements_bps:
            adj_str = " | ".join(f"`{k}`: **{v:+.1f} bps**" for k, v in pr.ajustements_bps.items())
            st.caption(f"Décomposition des ajustements : {adj_str}")

    # 3. Résilience Leave-One-Out & titres écartés (transparence)
    col_res, col_exc = st.columns(2)
    with col_res:
        with st.expander(
            f"Test de résilience Leave-One-Out (écart max : {pr.resilience.max_ecart_bps:.1f} bps)",
            expanded=False,
        ):
            st.write(
                f"Fourchette LOO : **[{pr.resilience.min_z_spread_loo_bps:.1f} ; "
                f"{pr.resilience.max_z_spread_loo_bps:.1f}] bps** "
                f"(référence : **{pr.resilience.z_spread_reference_bps:.1f} bps**)."
            )
            if pr.resilience.obligation_la_plus_influente:
                st.write(f"Titre le plus influent : `{pr.resilience.obligation_la_plus_influente}`")
            if pr.resilience.scenarios_loo:
                st.dataframe(
                    pd.DataFrame(pr.resilience.scenarios_loo),
                    use_container_width=True,
                    hide_index=True,
                )

    with col_exc:
        with st.expander(
            f"Obligations écartées du panel ({len(pr.obligations_ecartees)} titres tracés)",
            expanded=False,
        ):
            exc_rows = [
                {
                    "ISIN": c.bond.isin,
                    "Émetteur": c.bond.emetteur,
                    "Secteur": c.bond.secteur,
                    "Rating": c.bond.rating,
                    "Z-spread (bps)": c.bond.z_spread_bps,
                    "Bid-Ask (bps)": c.bond.bid_ask_spread_bps,
                    "Motif d'exclusion": c.motif_selection_exclusion,
                }
                for c in pr.obligations_ecartees[:12]
            ]
            st.dataframe(pd.DataFrame(exc_rows), use_container_width=True, hide_index=True)

    # 4. Traçabilité, Frugalité ESG & Aperçu du mail d'audit
    with st.expander(
        f"Traçabilité, Frugalité ESG & Mail d'audit (`{state.audit_mail_statut}`)",
        expanded=False,
    ):
        fg = state.frugality
        m1, m2, m3, m4, m5 = st.columns(5)
        m1.metric("Tokens LLM", fg.total_tokens)
        m2.metric("Requêtes SQL", fg.sql_requetes_nb)
        m3.metric("Appels MCP", fg.mcp_appels_nb)
        m4.metric("Durée (ms)", fg.duree_totale_ms)
        m5.metric("Mail audit", state.audit_mail_statut)
        st.caption(
            f"Run ID : `{state.run_id}` | Modèle : `{fg.llm_modele}` | "
            f"Persisté dans le schéma d'audit SQL : `{state.db_persisted}`"
        )

        st.markdown("**Journal pas à pas du workflow :**")
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "#": ev.step_order,
                        "Étape": ev.step_name,
                        "Acteur": ev.actor,
                        "Statut": ev.status,
                        "Durée (ms)": ev.duration_ms,
                        "Détail": ev.message,
                    }
                    for ev in state.events
                ]
            ),
            use_container_width=True,
            hide_index=True,
        )

        if state.audit_mail_payload:
            st.markdown(f"**Destinataire :** `{state.audit_mail_payload.get('to')}`")
            st.markdown(f"**Objet :** `{state.audit_mail_payload.get('subject')}`")
            st.code(state.audit_mail_payload.get("body_text", ""), language="text")

        st.download_button(
            label=f"Télécharger la trace complète JSON ({state.date_observation})",
            data=json.dumps(state.to_dict(), indent=2, ensure_ascii=False),
            file_name=f"audit_uc3_{state.date_observation}_{state.run_id[:8]}.json",
            mime="application/json",
            key=f"dl_{state.run_id}",
        )


# ---------------------------------------------------------------------------
# Corps principal de l'application Streamlit
# ---------------------------------------------------------------------------

def main() -> None:
    st.title("Bond Pricing Agent — Valorisation Obligataire par Comparables")
    st.caption(
        "Système hybride : Calcul financier déterministe (Z-spread & Courbe Swap EUR 6M) "
        "+ Agent Principal Mistral + Agent Contradictoire + Trace d'audit structurée"
    )

    # --- Barre latérale : Paramètres techniques & Scénarios rapides ---
    with st.sidebar:
        st.header("Configuration")

        default_mode = os.getenv("DATA_SOURCE_MODE", "mock").strip().lower()
        mode_index = 0 if default_mode != "postgresql" else 1
        data_source_mode = st.selectbox(
            "Source de données",
            options=["mock", "postgresql"],
            index=mode_index,
            help="Utilisez 'mock' hors ligne (données provisoires) ou 'postgresql' sur la VM Azure (schéma PRICING).",
        )

        mistral_ready = MistralChatClient().is_configured()
        mailer_ready = AuditMailer().is_live_ready()

        use_llm = st.toggle(
            "Activer les agents Mistral AI",
            value=True,
            help="Si MISTRAL_API_KEY n'est pas configurée, bascule automatiquement en mode déterministe.",
        )
        send_audit_mail = st.toggle(
            "Générer / expédier le rapport d'audit par mail",
            value=True,
            help="En l'absence d'endpoint/clé API réels, l'envoi passe proprement en mode SIMULE.",
        )

        st.markdown("**État des connecteurs :**")
        st.caption(f"- Mistral AI : {'🟢 Configuré' if mistral_ready else '🟡 Repli déterministe (clé provisoire)'}")
        st.caption(f"- Mail APIM : {'🟢 Live prêt' if mailer_ready else '🟡 Simulation (endpoint/clé provisoire)'}")
        st.caption(f"- Base données : `{data_source_mode}`")

        st.divider()
        st.subheader("Scénarios de démonstration")
        scenario_choice = st.radio(
            "Pré-remplir une obligation cible :",
            options=[
                "Cas Simple (EnergieCore SA)",
                "Cas Intermédiaire (EauTerritoires SA)",
                "Cas Complexe (HydroVert Infra — ESG + Call)",
                "Demande en texte libre (Agent Principal)",
            ],
        )

        st.divider()
        st.subheader("Test de résilience (Perte d'info)")
        workflow_preview = build_agentic_workflow(data_source_mode=data_source_mode, use_llm=False)
        if st.button("Rafraîchir cache données (post-reset)", use_container_width=True):
            workflow_preview.repository.clear_cache()
            st.toast("Cache vidé : les données seront relues dynamiquement.")

        try:
            available_dates = workflow_preview.repository.get_observation_dates()
            sample_bonds, _ = workflow_preview.repository.get_market_bonds(available_dates[0], "EUR")
            isin_options = [f"{b.isin} — {b.emetteur} ({b.maturite_annees:.1f}Y)" for b in sample_bonds[:250]]
        except Exception as exc:
            available_dates = []
            sample_bonds = []
            isin_options = []
            st.error(f"Erreur de lecture des données ({data_source_mode}) : {exc}")

        dropped_labels = st.multiselect(
            "Masquer volontairement des obligations du marché :",
            options=isin_options,
            help="Simule une perte d'information de marché pour vérifier que le pricing ne diverge pas.",
        )
        dropped_isins = [lbl.split(" — ")[0].strip() for lbl in dropped_labels]

    # --- Zone de saisie de l'obligation cible ---
    target_bond: TargetBond | None = None
    raw_request = ""

    if scenario_choice == "Demande en texte libre (Agent Principal)":
        st.subheader("Demande Front Office en langage naturel")
        raw_request = st.text_area(
            "Décrivez l'émission primaire proposée par la table d'intermédiation :",
            value=(
                "Bonjour, nous analysons une nouvelle obligation HydroVert Infrastructures SAS "
                "secteur Infrastructure notée BBB- maturité 7.5 ans Senior Unsecured "
                "structure CALLABLE_7NC5 label GREEN proposée à 175 bps."
            ),
            height=90,
        )
    else:
        preset_map = {
            "Cas Simple (EnergieCore SA)": DEMO_TARGET_BONDS["cas_simple"],
            "Cas Intermédiaire (EauTerritoires SA)": DEMO_TARGET_BONDS["cas_intermediaire"],
            "Cas Complexe (HydroVert Infra — ESG + Call)": DEMO_TARGET_BONDS["cas_complexe"],
        }
        preset = preset_map[scenario_choice]

        st.subheader("Caractéristiques de la nouvelle obligation à pricer")
        # Listes dynamiques enrichies automatiquement avec les valeurs réelles Bloomberg (PostgreSQL)
        base_sectors = ["Utilities", "Financials", "Infrastructure", "Industrie", "Souverain", "Corporate"]
        live_sectors = sorted({b.secteur for b in sample_bonds if b.secteur}) if sample_bonds else []
        sector_options = sorted(set(base_sectors + live_sectors))

        base_seniorities = [
            "1st Lien Secured",
            "Secured",
            "Sr Unsecured",
            "Senior Unsecured",
            "Senior Bail-In",
            "Subordinated Unsecured",
            "Jr Subordinated Unsecured",
            "Covered",
            "Senior Preferred",
            "Senior Non-Preferred",
            "Tier 2",
        ]
        live_seniorities = sorted({b.seniorite for b in sample_bonds if b.seniorite}) if sample_bonds else []
        seniority_options = list(dict.fromkeys(base_seniorities + live_seniorities))

        call_options = [
            "BULLET",
            "CALLABLE",
            "CALLABLE_7NC5",
            "CALLABLE_8NC6",
            "CALLABLE_10NC5",
            "EXTENDIBLE",
            "CALL/EXT",
            "PERP/CALL",
            "MAKE_WHOLE",
        ]
        coupon_options = ["FIXED", "VARIABLE", "STEP CPN", "ZERO COUPON"]

        c1, c2, c3, c4 = st.columns(4)
        emetteur = c1.text_input("Émetteur (ou Ticker Bloomberg)", value=preset.emetteur)
        secteur = c2.selectbox(
            "Secteur",
            options=sector_options,
            index=sector_options.index(preset.secteur) if preset.secteur in sector_options else 0,
        )
        ratings = ["AAA", "AA+", "AA", "AA-", "A+", "A", "A-", "BBB+", "BBB", "BBB-", "BB+", "BB", "BB-", "B+", "B", "B-"]
        rating = c3.selectbox("Rating", options=ratings, index=ratings.index(preset.rating) if preset.rating in ratings else 8)
        maturite = c4.number_input("Maturité (années)", min_value=0.5, max_value=60.0, value=float(preset.maturite_annees), step=0.5)

        c5, c6, c7, c8, c9 = st.columns(5)
        seniorite = c5.selectbox(
            "Rang de séniorité",
            options=seniority_options,
            index=seniority_options.index(preset.seniorite) if preset.seniorite in seniority_options else 2,
        )
        type_taux = c6.selectbox("Type de coupon", options=coupon_options, index=0)
        type_call = c7.selectbox(
            "Structure / Call",
            options=call_options,
            index=call_options.index(preset.type_call) if preset.type_call in call_options else 0,
        )
        esg_options = ["NONE", "GREEN", "SOCIAL", "GREEN+SOCIAL", "SLB"]
        label_esg = c8.selectbox(
            "Label ESG",
            options=esg_options,
            index=esg_options.index(preset.label_esg) if preset.label_esg in esg_options else 0,
        )
        z_propose_val = c9.number_input(
            "Z-spread proposé (bps, 0=aucun)",
            min_value=0.0,
            max_value=1500.0,
            value=float(preset.z_spread_propose_bps or 0.0),
            step=1.0,
        )

        target_bond = TargetBond(
            emetteur=emetteur,
            secteur=secteur,
            rating=rating,
            maturite_annees=float(maturite),
            seniorite=seniorite,
            devise="EUR",
            type_taux=type_taux,
            type_call=type_call,
            label_esg=label_esg,
            z_spread_propose_bps=float(z_propose_val) if z_propose_val > 0 else None,
        )

    # --- Lancement du pricing sur les 2 dates d'observation ---
    launch_btn = st.button(
        "Lancer le pricing sur les deux dates d'observation",
        type="primary",
        use_container_width=True,
        disabled=(len(available_dates) == 0),
    )

    if launch_btn:
        with st.spinner("Exécution du workflow (SQL/Mock → Panel → Pricing → Agent Contradictoire → Audit)..."):
            wf = build_agentic_workflow(data_source_mode=data_source_mode, use_llm=use_llm)
            runs: list[WorkflowState] = []
            parsed_bond = target_bond
            for obs_date in available_dates:
                st_run = wf.run(
                    date_observation=obs_date,
                    target_bond=parsed_bond,
                    raw_request="" if parsed_bond is not None else raw_request,
                    excluded_isins_for_resilience_test=dropped_isins or None,
                    send_audit_mail=send_audit_mail,
                    persist_to_db=(data_source_mode == "postgresql"),
                )
                if parsed_bond is None and st_run.target_bond is not None:
                    parsed_bond = st_run.target_bond
                runs.append(st_run)
            st.session_state["last_runs"] = runs

    # --- Affichage des résultats comparés sur les 2 dates ---
    runs_to_show: list[WorkflowState] = st.session_state.get("last_runs", [])
    if not runs_to_show:
        st.info(
            "Choisissez un scénario ou décrivez une obligation ci-dessus, puis cliquez sur "
            "**Lancer le pricing sur les deux dates d'observation**."
        )
        return

    st.divider()
    st.subheader("Comparaison synthétique sur les dates d'observation")

    if dropped_isins:
        st.warning(
            f"Mode simulation de perte d'information actif : **{len(dropped_isins)} obligation(s)** "
            f"masquée(s) (`{', '.join(dropped_isins)}`)."
        )

    cols = st.columns(len(runs_to_show))
    first_pr = runs_to_show[0].pricing_result
    for idx, (col, st_run) in enumerate(zip(cols, runs_to_show)):
        pr = st_run.pricing_result
        cf = st_run.critic_feedback
        if pr is None or cf is None:
            continue
        with col:
            st.markdown(f"### Date d'observation : `{st_run.date_observation}`")
            delta_z = (
                f"{pr.z_spread_estime_bps - first_pr.z_spread_estime_bps:+.1f} bps vs Date 1"
                if idx > 0 and first_pr is not None
                else f"IC [{pr.z_spread_ic_bas_bps:.1f} ; {pr.z_spread_ic_haut_bps:.1f}] bps"
            )
            delta_y = (
                f"{(pr.yield_estime_pct - first_pr.yield_estime_pct) * 100:+.1f} bps vs Date 1"
                if idx > 0 and first_pr is not None
                else f"Swap EUR 6M : {pr.taux_swap_eur6m_pct:.3f} %"
            )
            k1, k2, k3 = st.columns(3)
            k1.metric("Z-spread estimé", f"{pr.z_spread_estime_bps:.1f} bps", delta=delta_z)
            k2.metric("Yield Fair Value", f"{pr.yield_estime_pct:.3f} %", delta=delta_y)
            k3.metric("Complexité / Verdict", pr.niveau_complexite, delta=cf.verdict, delta_color="off")

    # Onglets détaillés par date
    tabs = st.tabs([f"Détail — {st_run.date_observation}" for st_run in runs_to_show])
    for tab, st_run in zip(tabs, runs_to_show):
        with tab:
            _render_single_date_details(st_run)


if __name__ == "__main__":
    main()
