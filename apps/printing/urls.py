from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import (
    InvoicePrintPayloadView,
    PrintJobViewSet,
    PrinterProfileViewSet,
    PrintingSettingsView,
)

router = DefaultRouter()
router.register("printers", PrinterProfileViewSet, basename="printer-profile")
router.register("jobs", PrintJobViewSet, basename="print-job")

urlpatterns = [
    path("settings/", PrintingSettingsView.as_view(), name="printing-settings"),
    path(
        "invoices/<int:facture_id>/payload/",
        InvoicePrintPayloadView.as_view(),
        name="printing-invoice-payload",
    ),
    path("", include(router.urls)),
]
