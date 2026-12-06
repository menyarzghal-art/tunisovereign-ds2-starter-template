from django.core.management.base import BaseCommand

from tunisovereign_core.stock_forecast import HORIZON_DAYS, WINDOW_DAYS, run_stock_forecast


class Command(BaseCommand):
    help = "Prévision de rupture de stock (moyenne mobile des sorties) : crée des événements STOCKOUT_FORECAST."

    def add_arguments(self, parser):
        parser.add_argument("--window", type=int, default=WINDOW_DAYS, help="jours de la moyenne mobile")
        parser.add_argument("--horizon", type=float, default=HORIZON_DAYS, help="alerte si couverture <= N jours")

    def handle(self, *args, **opts):
        created = run_stock_forecast(window_days=opts["window"], horizon_days=opts["horizon"])
        if not created:
            self.stdout.write("Aucune rupture de stock prévue.")
        for c in created:
            self.stdout.write(f"#{c['event_id']} {c['facility']} : stock {c['stock']}, sorties {c['avg_daily_outflow']}/jour, "
                              f"couverture {c['cover_days']} jours")
