import uuid
from django.db import models
from django.contrib.auth.models import AbstractUser


class StakeholderUser(AbstractUser):
    class Role(models.TextChoices):
        PHARMACIST = "PHARMACIST", "Pharmacien hôpital / opérateur"
        REGIONAL_AUDITOR = "REGIONAL_AUDITOR", "Auditeur régional PCT"
        NATIONAL_ADMIN = "NATIONAL_ADMIN", "Admin national"
        AGENT_SERVICE = "AGENT_SERVICE", "Agent IA / service MCP"

    role = models.CharField(max_length=24, choices=Role.choices, default=Role.PHARMACIST)
    governorate = models.CharField(max_length=64, db_index=True, default="Tunis")
    wallet_address = models.CharField(max_length=42, blank=True, null=True)
    preferred_dialect = models.CharField(max_length=16, default="ar-TN")


class MedicalFacility(models.Model):
    class FacilityType(models.TextChoices):
        DEPOT = "DEPOT", "Dépôt PCT"
        HOSPITAL = "HOSPITAL", "Pharmacie d'hôpital"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=120)
    facility_type = models.CharField(max_length=16, choices=FacilityType.choices)
    governorate = models.CharField(max_length=64, db_index=True)
    track_domain = models.CharField(max_length=64, default="Track_02_PharmaSovereign")
    stock_quota_limit = models.PositiveIntegerField(help_text="Capacité / quota de stock maximal")
    contract_address = models.CharField(max_length=42, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name


class PharmacyNode(models.Model):
    facility = models.ForeignKey(MedicalFacility, on_delete=models.CASCADE, related_name="nodes")
    owner = models.ForeignKey(StakeholderUser, on_delete=models.CASCADE, related_name="owned_nodes")
    node_code = models.CharField(max_length=32, unique=True)
    node_type = models.CharField(max_length=32, default="FRIDGE")
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.node_code


class MedicineBatch(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    gtin = models.CharField(max_length=14)
    lot_number = models.CharField(max_length=32)
    expiry_date = models.DateField()
    assigned_governorate = models.CharField(max_length=64, db_index=True)
    quantity = models.PositiveIntegerField()
    current_facility = models.ForeignKey(MedicalFacility, on_delete=models.PROTECT, related_name="batches")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["gtin", "lot_number"], name="uniq_gtin_lot")]

    def __str__(self):
        return f"{self.gtin}/{self.lot_number}"


class CustodyTransfer(models.Model):
    class Status(models.TextChoices):
        PENDING = "PENDING", "En attente"
        COMPLETED = "COMPLETED", "Terminé"
        REJECTED = "REJECTED", "Rejeté"

    batch = models.ForeignKey(MedicineBatch, on_delete=models.CASCADE, related_name="transfers")
    from_facility = models.ForeignKey(MedicalFacility, on_delete=models.PROTECT, related_name="outgoing")
    to_facility = models.ForeignKey(MedicalFacility, on_delete=models.PROTECT, related_name="incoming")
    quantity = models.PositiveIntegerField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    timestamp = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["batch", "-timestamp"])]


class TelemetryReading(models.Model):
    class MetricType(models.TextChoices):
        TEMPERATURE = "TEMP", "Température chaîne du froid (°C)"
        SCAN = "SCAN", "Scan code-barres GS1"

    node = models.ForeignKey(PharmacyNode, on_delete=models.CASCADE, related_name="readings")
    timestamp = models.DateTimeField(db_index=True)
    metric_type = models.CharField(max_length=16, choices=MetricType.choices)
    value = models.FloatField()
    scan_payload = models.JSONField(default=dict, blank=True)
    ingestion_protocol = models.CharField(max_length=16, default="gRPC")

    class Meta:
        indexes = [models.Index(fields=["node", "metric_type", "-timestamp"])]


class AnomalyAndForecastEvent(models.Model):
    class Severity(models.TextChoices):
        LOW = "LOW", "Faible"
        MEDIUM = "MEDIUM", "Moyenne"
        CRITICAL = "CRITICAL", "Critique"

    class AnomalyType(models.TextChoices):
        THERMAL_EXCURSION = "THERMAL_EXCURSION", "Excursion thermique"
        DIVERSION = "DIVERSION", "Détournement"
        STOCKOUT_FORECAST = "STOCKOUT_FORECAST", "Rupture de stock prévue"

    node = models.ForeignKey(PharmacyNode, on_delete=models.CASCADE, related_name="anomalies")
    batch = models.ForeignKey(MedicineBatch, on_delete=models.SET_NULL, null=True, blank=True, related_name="anomalies")
    detected_at = models.DateTimeField(auto_now_add=True)
    anomaly_type = models.CharField(max_length=32, choices=AnomalyType.choices)
    severity = models.CharField(max_length=16, choices=Severity.choices)
    isolation_forest_score = models.FloatField()
    forecasted_deficit_24h = models.FloatField(default=0.0)

    class Meta:
        indexes = [models.Index(fields=["node", "-detected_at"])]


class AgentLoopExecution(models.Model):
    thread_id = models.CharField(max_length=64, db_index=True)
    trigger_source = models.CharField(max_length=64)
    darja_transcript = models.TextField(blank=True)
    parsed_intent_json = models.JSONField(default=dict)
    mcp_tools_invoked = models.JSONField(default=list)
    skills_executed = models.JSONField(default=list)
    final_recommendation = models.TextField(blank=True, default="")
    confidence_score = models.FloatField(default=0.0)
    created_at = models.DateTimeField(auto_now_add=True)


class OnChainZKReceipt(models.Model):
    agent_execution = models.OneToOneField(AgentLoopExecution, on_delete=models.CASCADE, related_name="zk_receipt")
    zk_commitment_hash = models.CharField(max_length=66, unique=True)
    salt_hex = models.CharField(max_length=64, blank=True, default="")  # sel du commitment : hors chaine, jamais expose
    public_inputs_json = models.JSONField(default=dict)
    tx_hash = models.CharField(max_length=66, unique=True)
    block_number = models.PositiveIntegerField()
    network_name = models.CharField(max_length=32, default="Foundry-Anvil-Local")
    is_verified_on_chain = models.BooleanField(default=False)  # True apres relecture du contrat
    created_at = models.DateTimeField(auto_now_add=True)


class ExternalWeatherContext(models.Model):
    """Meteo exterieure recue de n8n (Open-Meteo) : risque pour la chaine du froid (membre D)."""

    class Risk(models.TextChoices):
        LOW = "LOW", "Faible"
        MEDIUM = "MEDIUM", "Moyen"
        HIGH = "HIGH", "Eleve"

    governorate = models.CharField(max_length=64, db_index=True)
    date = models.DateField()
    temp_max_c = models.FloatField()
    excursion_risk = models.CharField(max_length=8, choices=Risk.choices)
    source = models.CharField(max_length=32, default="open-meteo")
    received_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["governorate", "date"], name="uniq_weather_gov_date")]