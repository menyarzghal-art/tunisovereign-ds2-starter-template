from datetime import date, timedelta
from django.core.management.base import BaseCommand
from tunisovereign_core.models import (
    StakeholderUser, MedicalFacility, PharmacyNode, MedicineBatch,
)

PASSWORD = "Demo1234!"


def gtin13(body12: str) -> str:
    """Ajoute la clé de contrôle GS1 à un code de 12 chiffres."""
    total = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(body12)))
    return body12 + str((10 - total % 10) % 10)


class Command(BaseCommand):
    help = "Crée les données de démo du Track 2 (comptes, établissements, lots)."

    def handle(self, *args, **options):
        # --- Comptes : un par rôle ---
        users_def = [
            ("pharmacist_tunis", "PHARMACIST", "Tunis"),
            ("pharmacist_sfax", "PHARMACIST", "Sfax"),
            ("auditor_pct", "REGIONAL_AUDITOR", "Tunis"),
            ("admin_national", "NATIONAL_ADMIN", "Tunis"),
            ("agent_service", "AGENT_SERVICE", "Tunis"),
        ]
        users = {}
        for username, role, gov in users_def:
            user, created = StakeholderUser.objects.get_or_create(
                username=username,
                defaults={"role": role, "governorate": gov, "email": f"{username}@demo.tn"},
            )
            if created:
                user.set_password(PASSWORD)
                if role == "NATIONAL_ADMIN":
                    user.is_staff = True
                    user.is_superuser = True
                user.save()
            users[username] = user
        admin = users["admin_national"]
        owner_by_gov = {"Tunis": users["pharmacist_tunis"], "Sfax": users["pharmacist_sfax"]}

        # --- Établissements ---
        facilities_def = [
            ("PCT Dépôt Tunis", "DEPOT", "Tunis", 100000, "TUN-DEP-01"),
            ("Hôpital Charles Nicolle", "HOSPITAL", "Tunis", 20000, "TUN-HOP-01"),
            ("Hôpital Hédi Chaker Sfax", "HOSPITAL", "Sfax", 15000, "SFA-HOP-01"),
            ("Hôpital Régional Jendouba", "HOSPITAL", "Jendouba", 8000, "JEN-HOP-01"),
            ("Hôpital Régional Tataouine", "HOSPITAL", "Tataouine", 6000, "TAT-HOP-01"),
        ]
        facilities = {}
        for name, ftype, gov, quota, node_code in facilities_def:
            fac, _ = MedicalFacility.objects.get_or_create(
                name=name,
                defaults={"facility_type": ftype, "governorate": gov, "stock_quota_limit": quota},
            )
            PharmacyNode.objects.get_or_create(
                node_code=node_code,
                defaults={"facility": fac, "owner": owner_by_gov.get(gov, admin)},
            )
            facilities[name] = fac

        # --- Lots (GTIN avec clé de contrôle valide) ---
        depot = facilities["PCT Dépôt Tunis"]
        charles = facilities["Hôpital Charles Nicolle"]
        sfax = facilities["Hôpital Hédi Chaker Sfax"]
        batches_def = [
            ("619901000011", "LOT-INS-2026A", "Sfax", 5000, depot),
            # lot deja livre au frigo SFA-HOP-01 : c'est lui que l'agent deplace en cas d'excursion
            ("619901000011", "LOT-INS-2026S", "Sfax", 1200, sfax),
            ("619901000028", "LOT-VAC-2026B", "Jendouba", 3000, depot),
            ("619901000035", "LOT-ONC-2026C", "Tunis", 2000, charles),
            ("619901000042", "LOT-DIA-2026D", "Tataouine", 1500, depot),
        ]
        for body, lot, gov, qty, fac in batches_def:
            MedicineBatch.objects.get_or_create(
                gtin=gtin13(body), lot_number=lot,
                defaults={
                    "expiry_date": date.today() + timedelta(days=365),
                    "assigned_governorate": gov,
                    "quantity": qty,
                    "current_facility": fac,
                },
            )

        self.stdout.write(self.style.SUCCESS("Données de démo créées."))
        self.stdout.write(f"Comptes : {', '.join(users)}  |  mot de passe : {PASSWORD}")