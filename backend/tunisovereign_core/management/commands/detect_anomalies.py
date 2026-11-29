from django.core.management.base import BaseCommand

from tunisovereign_core.detection_service import run_detection


class Command(BaseCommand):
    help = "Run the cold-chain anomaly detectors on stored readings and create events."

    def add_arguments(self, parser):
        parser.add_argument("--contamination", type=float, default=0.04)

    def handle(self, *args, **opts):
        s = run_detection(contamination=opts["contamination"])
        self.stdout.write(f"new events: CRITICAL={s['critical']} (incl. {s['diversion']} diversion) "
                          f"MEDIUM={s['medium']}")
