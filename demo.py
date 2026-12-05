"""Démo de 2 minutes (membre B) : une excursion thermique + un détournement, rejouable à l'identique.

    python demo.py            # montre ce qui sera effacé, demande confirmation, rejoue le scénario
    python demo.py --yes      # sans confirmation
    python demo.py --dry-run  # montre le scénario et ce qui serait effacé, sans rien modifier

Prérequis : base migrée + seed_data, serveur gRPC lancé (python grpc_service\\server.py).

Pourquoi effacer d'abord : la détection ne recrée pas un événement déjà enregistré (un seul
DIVERSION par nœud et lot). Sans nettoyage, la 2e démo n'afficherait aucune alerte.
On n'efface QUE les mesures et les événements des 5 nœuds du simulateur : ni lots, ni
utilisateurs, ni exécutions de l'agent, ni reçus.
"""
import argparse
import importlib.util
import os
import sys
import time
from datetime import datetime

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "backend"))

SEED = 42
HOURS = 12
INTERVAL_MIN = 5
START = "2026-12-01T00:00:00+00:00"
EXCURSION_NODE = "SFA-HOP-01"
EXCURSION_FROM = 120                     # 10 h après le début : dans les 4 dernières heures de la série
EXCURSION_VALUES = [8.9, 9.0, 9.1, 9.2, 9.3, 9.3, 9.2, 9.1, 9.0, 8.9]   # 10 lectures = 45 min
DIVERSION_NODE = "TAT-HOP-01"
DIVERSION_AT = 100


def load_simulator():
    spec = importlib.util.spec_from_file_location(
        "pharma_simulator", os.path.join(ROOT, "simulator", "simulator.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def build_scenario(sim, secret):
    """Paquets signés : 12 h de températures normales + 1 excursion (SFA) + 1 scan détourné (TAT).

    Fixe et sans hasard en dehors de la graine : deux exécutions donnent les mêmes paquets.
    """
    start = datetime.fromisoformat(START)
    packets = sim.generate(SEED, HOURS, INTERVAL_MIN, start, secret)
    temps = sorted((p for p in packets if p["metric_type"] == "TEMP" and p["node_code"] == EXCURSION_NODE),
                   key=lambda p: p["iso_timestamp"])
    for p, value in zip(temps[EXCURSION_FROM:], EXCURSION_VALUES):
        p["value"] = value
        p["is_anomaly"], p["anomaly_type"] = 1, "THERMAL_EXCURSION"
        p["signature_hmac"] = sim.sign(secret, p["node_code"], p["governorate"], p["metric_type"],
                                       p["value"], p["iso_timestamp"], p["gtin"], p["lot_number"])
    node = next(n for n in sim.NODES if n["node_code"] == DIVERSION_NODE)
    seq = sorted((p for p in packets if p["metric_type"] == "TEMP" and p["node_code"] == DIVERSION_NODE),
                 key=lambda p: p["iso_timestamp"])
    sfax_batch = next(b for b in sim.BATCHES if b["governorate"] == "Sfax")
    scan = sim.make_packet(secret, node, "SCAN", 1.0, seq[DIVERSION_AT]["iso_timestamp"],
                           sfax_batch["gtin"], sfax_batch["lot_number"])
    scan["is_anomaly"], scan["anomaly_type"] = 1, "DIVERSION"
    packets.append(scan)
    packets.sort(key=lambda p: (p["iso_timestamp"], p["node_code"], p["metric_type"]))
    return packets


def setup_django():
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    import django
    django.setup()


def main():
    ap = argparse.ArgumentParser(description="Démo 2 minutes : excursion thermique + détournement")
    ap.add_argument("--yes", action="store_true", help="ne pas demander de confirmation")
    ap.add_argument("--dry-run", action="store_true", help="ne rien effacer ni envoyer")
    ap.add_argument("--target", default="localhost:50051", help="adresse du serveur gRPC")
    args = ap.parse_args()

    try:
        from dotenv import load_dotenv
        load_dotenv(os.path.join(ROOT, ".env"))
    except ImportError:
        pass
    secret = os.environ.get("GRPC_HMAC_SECRET", "dev-hmac-secret")

    sim = load_simulator()
    packets = build_scenario(sim, secret)
    codes = [n["node_code"] for n in sim.NODES]
    n_temp = sum(p["metric_type"] == "TEMP" for p in packets)
    n_scan = sum(p["metric_type"] == "SCAN" for p in packets)
    print(f"Scénario : {n_temp} températures + {n_scan} scans sur {len(codes)} nœuds ({HOURS} h).")
    print(f"  - excursion thermique : {EXCURSION_NODE}, 45 min entre 8.9 et 9.3 C")
    print(f"  - détournement        : lot de Sfax scanné à {DIVERSION_NODE} (Tataouine)")

    setup_django()
    from tunisovereign_core.models import AnomalyAndForecastEvent, TelemetryReading
    readings = TelemetryReading.objects.filter(node__node_code__in=codes)
    events = AnomalyAndForecastEvent.objects.filter(node__node_code__in=codes)
    print(f"\nÀ effacer (nœuds du simulateur seulement) : {readings.count()} mesures, {events.count()} événements.")
    print("Rien d'autre n'est touché : lots, utilisateurs, exécutions de l'agent et reçus restent.")
    if args.dry_run:
        print("\n--dry-run : rien n'a été effacé ni envoyé.")
        return
    if not args.yes and input("Taper 'yes' pour continuer : ").strip().lower() != "yes":
        print("Annulé, rien n'a été modifié.")
        return

    deleted_events = events.delete()[0]
    deleted_readings = readings.delete()[0]
    print(f"Effacé : {deleted_readings} mesures, {deleted_events} événements.")

    before = set(AnomalyAndForecastEvent.objects.values_list("id", flat=True))
    print(f"\nEnvoi au serveur gRPC {args.target} ...")
    try:
        sim.send_packets(packets, args.target)
    except Exception as exc:
        sys.exit(f"\nEnvoi impossible : {exc}\nLe serveur tourne-t-il ? (python grpc_service\\server.py)")

    created = list(AnomalyAndForecastEvent.objects.exclude(id__in=before)
                   .select_related("node", "batch").order_by("id"))
    print(f"\n{len(created)} événement(s) créé(s) :")
    for e in created:
        lot = f" lot {e.batch.lot_number}" if e.batch_id else ""
        print(f"  #{e.id} {e.node.node_code:<11} {e.anomaly_type:<17} {e.severity:<8}{lot}")
    critical = [e for e in created if e.severity == "CRITICAL"]
    if critical and os.getenv("AGENT_AUTORUN", "true").strip().lower() in ("1", "true", "yes", "on"):
        from tunisovereign_core.models import AgentLoopExecution
        print("\nAgent (lancé en arrière-plan par le serveur) :")
        for e in critical:
            thread = f"anomaly-{e.id}"
            found = False
            for _ in range(10):
                if AgentLoopExecution.objects.filter(thread_id=thread).exists():
                    found = True
                    break
                time.sleep(1)
            print(f"  {thread} : {'exécution enregistrée' if found else 'pas encore visible (voir la fenêtre du serveur)'}")
    print("\nDémo terminée. Pour la rejouer à l'identique : python demo.py")


if __name__ == "__main__":
    main()
