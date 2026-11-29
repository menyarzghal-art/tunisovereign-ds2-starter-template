from django.contrib import admin
from django.urls import path, include
from rest_framework.routers import DefaultRouter
from rest_framework_simplejwt.views import TokenRefreshView
from tunisovereign_core.realtime import alerts_sse
from tunisovereign_core import api_rest as api
from tunisovereign_core import api_weather  # Membre D
from tunisovereign_core import api_chain  # Membre D
from django.views.decorators.csrf import csrf_exempt
from tunisovereign_core.schema_graphql import schema, JWTAsyncGraphQLView

router = DefaultRouter()
router.register("facilities", api.MedicalFacilityViewSet)
router.register("nodes", api.PharmacyNodeViewSet)
router.register("batches", api.MedicineBatchViewSet)
router.register("custody-transfers", api.CustodyTransferViewSet)
router.register("telemetry", api.TelemetryReadingViewSet)
router.register("anomalies", api.AnomalyAndForecastEventViewSet)
router.register("zk-receipts", api.OnChainZKReceiptViewSet)

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/auth/register/", api.RegisterView.as_view()),
    path("api/auth/login/", api.SovereignTokenObtainPairView.as_view()),
    path("api/auth/refresh/", TokenRefreshView.as_view()),
    path("api/v1/darja-intent/", api.darja_intent_webhook),
    path("api/v1/stream/alerts/", alerts_sse),
    path("graphql/", csrf_exempt(JWTAsyncGraphQLView.as_view(schema=schema))),
    path("api/v1/scan/", api.scan_barcode),
    path("api/v1/external-weather/", api_weather.external_weather),  # Membre D
    path("api/v1/custody-transfers/<int:pk>/anchor/", api_chain.anchor_transfer),  # Membre D
    path("api/v1/zk-receipts/<int:pk>/verify/", api_chain.verify_zk_receipt),  # Membre D
    path("api/v1/", include(router.urls)),
]