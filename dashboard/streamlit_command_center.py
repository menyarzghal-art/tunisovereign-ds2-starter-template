"""
Centre de commande PharmaSovereign-TN (Streamlit).
Lit l'API Django avec le JWT : carte, températures, console agent, vérificateur, temps réel.
"""
import base64
import json
import math
import os
import random
import time
from datetime import datetime, timedelta, timezone

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import requests
import streamlit as st

API = os.environ.get("API_URL", "http://127.0.0.1:8000").rstrip("/")

GOV_COORDS = {
    "Tunis": (36.8065, 10.1815), "Sfax": (34.7406, 10.7603), "Jendouba": (36.5011, 8.7802),
    "Tataouine": (32.9297, 10.4518), "Kasserine": (35.1676, 8.8365), "Sidi Bouzid": (35.0382, 9.4849),
    "Gafsa": (34.4250, 8.7842), "Kairouan": (35.6781, 10.0963), "Sousse": (35.8256, 10.6369),
    "Bizerte": (37.2744, 9.8739), "Tozeur": (33.9197, 8.1335), "Kebili": (33.7044, 8.9690),
}
SEV_ICON = {"CRITICAL": "🔴", "MEDIUM": "🟠", "LOW": "🟡"}

st.set_page_config(page_title="PharmaSovereign-TN", page_icon="💊", layout="wide")


# ===================== Accès à l'API =====================
def claims(token: str) -> dict:
    payload = token.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    return json.loads(base64.urlsafe_b64decode(payload))


def do_login(username: str, password: str):
    try:
        r = requests.post(f"{API}/api/auth/login/", json={"username": username, "password": password}, timeout=15)
    except requests.RequestException as e:
        return f"Serveur injoignable ({API}) : {e}"
    if r.status_code != 200:
        return "Identifiants refusés."
    data = r.json()
    c = claims(data["access"])
    st.session_state.update(
        access=data["access"], refresh=data["refresh"], username=username,
        role=c.get("role"), governorate=c.get("governorate"),
    )
    return None


def refresh_token() -> bool:
    try:
        r = requests.post(f"{API}/api/auth/refresh/", json={"refresh": st.session_state.get("refresh")}, timeout=15)
    except requests.RequestException:
        return False
    if r.status_code == 200:
        st.session_state["access"] = r.json()["access"]
        return True
    return False


def api(method: str, path: str, **kw):
    """Appel authentifié. Renvoie (réponse, erreur). Renouvelle le token expiré."""
    for attempt in range(2):
        headers = {"Authorization": f"Bearer {st.session_state.get('access', '')}"}
        try:
            r = requests.request(method, f"{API}{path}", headers=headers, timeout=20, **kw)
        except requests.RequestException as e:
            return None, f"Serveur injoignable : {e}"
        if r.status_code == 401 and attempt == 0 and refresh_token():
            continue
        return r, None
    return r, None


def fetch_all(path: str, max_pages: int = 5, **params) -> list:
    rows = []
    for page in range(1, max_pages + 1):
        r, err = api("GET", path, params={**params, "page": page})
        if err or r is None or r.status_code != 200:
            break
        data = r.json()
        if isinstance(data, list):
            return data
        rows += data.get("results", [])
        if not data.get("next"):
            break
    return rows


def load_context():
    facs = fetch_all("/api/v1/facilities/")
    nodes = fetch_all("/api/v1/nodes/")
    fac_by_id = {f["id"]: f for f in facs}
    node_info = {
        n["id"]: {"code": n["node_code"], "governorate": fac_by_id.get(n["facility"], {}).get("governorate", "?")}
        for n in nodes
    }
    return facs, nodes, node_info


# ===================== Barre latérale : connexion =====================
st.sidebar.title("💊 PharmaSovereign-TN")
if "access" not in st.session_state:
    st.sidebar.subheader("Connexion")
    u = st.sidebar.text_input("Utilisateur", value="admin_national")
    p = st.sidebar.text_input("Mot de passe", type="password", value="Demo1234!")
    if st.sidebar.button("Se connecter", type="primary"):
        err = do_login(u, p)
        if err:
            st.sidebar.error(err)
        else:
            st.rerun()
    st.title("Centre de commande PharmaSovereign-TN")
    st.info("Connecte-toi dans la barre latérale (le serveur Django doit tourner).")
    st.stop()

st.sidebar.success(f"{st.session_state['username']}\n\nRôle : {st.session_state['role']}\n\nGouvernorat : {st.session_state['governorate']}")
st.sidebar.caption(f"API : {API}")
if st.sidebar.button("Se déconnecter"):
    for k in ("access", "refresh", "username", "role", "governorate"):
        st.session_state.pop(k, None)
    st.rerun()
if st.sidebar.button("🔄 Rafraîchir les données"):
    st.rerun()

facilities, nodes, node_info = load_context()
anomalies = fetch_all("/api/v1/anomalies/")
is_admin = st.session_state["role"] == "NATIONAL_ADMIN"

st.title("Centre de commande PharmaSovereign-TN")
tab_map, tab_temp, tab_agent, tab_chain, tab_live = st.tabs(
    ["🗺️ Carte", "🌡️ Températures", "🤖 Console agent", "⛓️ Vérificateur", "⚡ Temps réel"]
)

# ===================== 1. Carte =====================
with tab_map:
    receipts = fetch_all("/api/v1/zk-receipts/")
    critical = [a for a in anomalies if a["severity"] == "CRITICAL"]
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Établissements", len(facilities))
    c2.metric("Nœuds", len(nodes))
    c3.metric("Anomalies", len(anomalies))
    c4.metric("Critiques", len(critical))
    c5.metric("Reçus on-chain", len(receipts))

    rows = []
    for gov in sorted({f["governorate"] for f in facilities}):
        if gov not in GOV_COORDS:
            continue
        a_gov = [a for a in anomalies if node_info.get(a["node"], {}).get("governorate") == gov]
        n_crit = sum(1 for a in a_gov if a["severity"] == "CRITICAL")
        rows.append({
            "Gouvernorat": gov, "lat": GOV_COORDS[gov][0], "lon": GOV_COORDS[gov][1],
            "Établissements": sum(1 for f in facilities if f["governorate"] == gov),
            "Anomalies": len(a_gov), "Critiques": n_crit,
            "Statut": "ALERTE" if n_crit else "OK", "taille": 14 + 8 * n_crit,
        })
    if rows:
        df = pd.DataFrame(rows)
        args = dict(lat="lat", lon="lon", color="Statut", size="taille", hover_name="Gouvernorat",
                    hover_data=["Établissements", "Anomalies", "Critiques"],
                    color_discrete_map={"ALERTE": "#d62728", "OK": "#2ca02c"}, zoom=5.2, height=480,
                    center={"lat": 35.0, "lon": 9.5})
        try:
            fig = px.scatter_map(df, map_style="open-street-map", **args)
        except AttributeError:
            fig = px.scatter_mapbox(df, mapbox_style="open-street-map", **args)
        fig.update_layout(margin=dict(l=0, r=0, t=0, b=0))
        st.plotly_chart(fig, width="stretch")
    else:
        st.warning("Aucun établissement visible : lance `python manage.py seed_data`.")

    st.subheader("Dernières anomalies")
    if anomalies:
        table = pd.DataFrame([{
            " ": SEV_ICON.get(a["severity"], ""), "Nœud": node_info.get(a["node"], {}).get("code", a["node"]),
            "Gouvernorat": node_info.get(a["node"], {}).get("governorate", "?"),
            "Type": a["anomaly_type"], "Sévérité": a["severity"],
            "Score IF": round(a["isolation_forest_score"], 3), "Détectée": a["detected_at"],
        } for a in anomalies[:20]])
        st.dataframe(table, width="stretch", hide_index=True)
    else:
        st.info("Aucune anomalie pour le moment.")

# ===================== 2. Températures =====================
with tab_temp:
    if not nodes:
        st.warning("Aucun nœud visible.")
    else:
        codes = {n["node_code"]: n["id"] for n in nodes}
        code = st.selectbox("Nœud (réfrigérateur / entrepôt)", sorted(codes), key="node_temp")
        node_id = codes[code]

        # filtres django-filter cote serveur : seulement ce noeud, seulement TEMP, les plus recentes
        readings = fetch_all("/api/v1/telemetry/", max_pages=6, node=node_id,
                             metric_type="TEMP", ordering="-timestamp")
        if readings:
            tdf = pd.DataFrame(readings)
            tdf["timestamp"] = pd.to_datetime(tdf["timestamp"])
            tdf = tdf.sort_values("timestamp")
            fig = go.Figure()
            fig.add_hrect(y0=2, y1=8, fillcolor="green", opacity=0.08, line_width=0,
                          annotation_text="Plage 2-8 °C", annotation_position="top left")
            fig.add_hline(y=8.5, line_dash="dash", line_color="red", annotation_text="Seuil critique 8,5 °C")
            fig.add_trace(go.Scatter(x=tdf["timestamp"], y=tdf["value"], mode="lines+markers",
                                     name="Température (°C)"))
            node_anoms = [a for a in anomalies if a["node"] == node_id]
            if node_anoms:
                fig.add_trace(go.Scatter(
                    x=pd.to_datetime([a["detected_at"] for a in node_anoms]),
                    y=[max(9.0, float(tdf["value"].max()))] * len(node_anoms),
                    mode="markers", marker=dict(color="red", size=14, symbol="x"), name="Anomalie détectée"))
            fig.update_layout(height=450, yaxis_title="°C", xaxis_title="Temps")
            st.plotly_chart(fig, width="stretch")
        else:
            st.info("Aucune mesure de température pour ce nœud (le simulateur de B n'a pas encore envoyé de données).")

        if is_admin:
            with st.expander("🛠️ Outils de démo (admin)"):
                if st.button("Injecter 48 mesures de test (avec excursion thermique)"):
                    now = datetime.now(timezone.utc)
                    random.seed(7)
                    ok = 0
                    for i in range(48):
                        ts = now - timedelta(minutes=30 * (47 - i))
                        value = 5 + 1.5 * math.sin(i / 4) + random.uniform(-0.3, 0.3)
                        if i >= 42:  # 3 dernières heures : excursion
                            value = 9.0 + random.uniform(0, 0.8)
                        r, err = api("POST", "/api/v1/telemetry/", json={
                            "node": node_id, "timestamp": ts.isoformat(), "metric_type": "TEMP",
                            "value": round(value, 2), "ingestion_protocol": "REST"})
                        ok += 1 if r is not None and r.status_code == 201 else 0
                    st.success(f"{ok}/48 mesures créées.")
                    st.rerun()
                if st.button("Créer une anomalie CRITICAL de démo"):
                    r, err = api("POST", "/api/v1/anomalies/", json={
                        "node": node_id, "anomaly_type": "THERMAL_EXCURSION",
                        "severity": "CRITICAL", "isolation_forest_score": -0.42})
                    if r is not None and r.status_code == 201:
                        st.success("Anomalie créée (elle part aussi en temps réel).")
                        st.rerun()
                    else:
                        st.error(err or r.text)

# ===================== 3. Console agent =====================
is_auditor = st.session_state["role"] in ("REGIONAL_AUDITOR", "NATIONAL_ADMIN")


def show_agent_result(out: dict):
    """Affiche le resultat de run_agent / resume_agent : statut, conclusion, trace pas a pas."""
    status_icon = {"ANCHORED": "⛓️", "PAUSED": "⏸️", "ANSWERED": "💬", "NO_ACTION": "✅",
                   "ESCALATED": "🚨", "FAILED": "❌"}
    st.success(f"{status_icon.get(out.get('status'), '')} Statut : {out.get('status')} "
               f"(thread {out.get('thread_id')})")
    if out.get("final_explanation"):
        st.markdown(f"**Conclusion :** {out['final_explanation']}")
    if out.get("tx_hash"):
        st.code(out["tx_hash"], language=None)
    trace = out.get("skills_trace") or []
    if trace:
        st.subheader("Trace de la boucle LangGraph")
        for step in trace:
            label = f"{step.get('step')}. {step.get('name')}"
            if step.get("detail"):
                label += f" — {step['detail']}"
            st.markdown(f"- {label}")
    if out.get("status") == "PAUSED":
        st.session_state["paused_thread"] = out.get("thread_id")
        st.warning("Anomalie CRITICAL : un auditeur doit approuver (section « Porte humaine » ci-dessous).")
    with st.expander("Réponse complète (JSON)"):
        st.json(out)


with tab_agent:
    st.write("Envoie une commande (Darja ou français) : elle déclenche la boucle LangGraph.")
    codes_a = sorted(n["node_code"] for n in nodes) or ["TUN-HOP-01"]
    node_code = st.selectbox("Nœud concerné", codes_a, key="node_agent")
    st.caption("Exemples : « nheb nverifi lot LOT-INS-2026S » (vérification GS1), "
               "« kadech stock mta3 6199010000118 » (stock national), "
               "« nba3ath 200 boites mel lot LOT-INS-2026S » (transfert ancré on-chain).")
    text = st.text_area("Commande du pharmacien", value="nheb nverifi lot LOT-INS-2026S")
    if st.button("▶ Lancer l'agent", type="primary"):
        thread_id = f"dash-{int(time.time())}"
        with st.spinner("L'agent réfléchit..."):
            r, err = api("POST", "/api/v1/darja-intent/", json={
                "darja_input": text, "node_code": node_code, "thread_id": thread_id})
        if err:
            st.error(err)
        elif r.status_code not in (200, 202):
            st.error(f"Erreur {r.status_code} : {r.text[:500]}")
        else:
            show_agent_result(r.json())

    st.divider()
    st.subheader("🧑‍⚖️ Porte humaine (interrupt LangGraph)")
    st.caption("Les cas CRITICAL s'arrêtent avant le commitment ZK. L'état est sauvegardé dans "
               "PostgreSQL (PostgresSaver) : la reprise fonctionne même après un redémarrage.")
    if not is_auditor:
        st.info("Réservé aux rôles REGIONAL_AUDITOR et NATIONAL_ADMIN.")
    else:
        paused = st.text_input("thread_id en pause", value=st.session_state.get("paused_thread", ""),
                               placeholder="anomaly-1")
        c_ok, c_no = st.columns(2)
        decision = None
        if c_ok.button("✅ Approuver le transfert", disabled=not paused):
            decision = True
        if c_no.button("⛔ Refuser", disabled=not paused):
            decision = False
        if decision is not None:
            with st.spinner("Reprise du thread..."):
                r, err = api("POST", "/api/v1/agent/approve/",
                             json={"thread_id": paused.strip(), "approved": decision})
            if err:
                st.error(err)
            elif r.status_code != 200:
                st.error(f"Erreur {r.status_code} : {r.text[:500]}")
            else:
                st.session_state.pop("paused_thread", None)
                show_agent_result(r.json())

        st.subheader("Dernières exécutions de l'agent")
        r, err = api("GET", "/api/v1/agent/executions/")
        if r is not None and r.status_code == 200 and r.json():
            st.dataframe(pd.DataFrame(r.json()), width="stretch", hide_index=True)
        else:
            st.caption("Aucune exécution enregistrée.")

# ===================== 4. Vérificateur =====================
with tab_chain:
    receipts = fetch_all("/api/v1/zk-receipts/")
    st.write("Reçus d'ancrage on-chain enregistrés (hash d'engagement + transaction).")
    if receipts:
        rdf = pd.DataFrame(receipts)[["block_number", "tx_hash", "zk_commitment_hash", "network_name", "is_verified_on_chain"]]
        st.dataframe(rdf, width="stretch", hide_index=True)
    else:
        st.info("Aucun reçu pour le moment (il apparaît quand l'agent ancre une transaction sur la blockchain).")
    tx = st.text_input("Vérifier un tx_hash", placeholder="0x...")
    if tx:
        match = [r for r in receipts if r["tx_hash"].lower() == tx.strip().lower()]
        if match:
            m = match[0]
            st.success(f"✅ Transaction connue : bloc {m['block_number']} sur {m['network_name']}")
            st.json(m)
            if not is_auditor:
                st.info("La relecture du contrat est réservée aux auditeurs.")
            elif st.button("🔎 Relire le contrat sur la blockchain et recalculer le commitment"):
                r, err = api("GET", f"/api/v1/zk-receipts/{m['id']}/verify/")
                if err:
                    st.error(err)
                elif r.status_code != 200:
                    st.error(f"Erreur {r.status_code} : {r.text[:300]}")
                else:
                    res = r.json()
                    if res.get("verified"):
                        st.success("✅ Vérifié on-chain : le contrat contient ce commitment, les quantités "
                                   "correspondent et le commitment recalculé avec le sel est identique.")
                    else:
                        st.error("❌ Vérification échouée : voir le détail des contrôles.")
                    st.json(res)
        else:
            st.error("❌ Aucun reçu avec ce tx_hash dans la base.")
    st.caption("Seul le hash d'engagement est public : aucune donnée de lot ou de patient n'est écrite on-chain.")

# ===================== 5. Temps réel (SSE) =====================
with tab_live:
    st.write("Écoute le flux SSE `/api/v1/stream/alerts/` pendant quelques secondes.")
    seconds = st.slider("Durée d'écoute (s)", 5, 60, 20)
    if st.button("🎧 Écouter", type="primary"):
        box = st.empty()
        events, start = [], time.time()
        box.info("Connexion au flux... crée une anomalie maintenant (onglet Températures, outils de démo).")
        try:
            headers = {"Authorization": f"Bearer {st.session_state['access']}"}
            with requests.get(f"{API}/api/v1/stream/alerts/", headers=headers, stream=True, timeout=(5, 25)) as resp:
                if resp.status_code != 200:
                    box.error(f"Erreur {resp.status_code} : {resp.text[:300]}")
                else:
                    for line in resp.iter_lines(decode_unicode=True):
                        if time.time() - start > seconds:
                            break
                        if line and line.startswith("data:"):
                            events.append(json.loads(line[5:].strip()))
                            box.dataframe(pd.DataFrame(events), width="stretch", hide_index=True)
        except requests.RequestException as e:
            box.error(f"Flux interrompu : {e}")
        if not events:
            box.warning("Aucun événement reçu pendant l'écoute.")