from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import mixins, permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.abonnements.permissions import AbonnementActifPourEcriture
from apps.commerce.permissions import EstFournisseurCommerce

from .models import PrintHistory, PrintJob, PrinterProfile, PrintingSettings, PrintTemplate
from .serializers import (
    PrintHistorySerializer,
    PrintJobCreateSerializer,
    PrintJobSerializer,
    PrintJobStatusSerializer,
    PrinterProfileSerializer,
    PrintingSettingsSerializer,
    PrintTemplateSerializer,
)
from .services import (
    PrintTransportError,
    create_print_job,
    get_invoice_for_fournisseur,
    get_or_create_settings,
    printer_family,
    printer_transport,
    send_printer_test_ticket,
    serialize_invoice_for_print,
    test_printer_connection,
    transmit_print_job,
    update_print_job_status,
)

PERMISSIONS_FOURNISSEUR = [
    permissions.IsAuthenticated,
    EstFournisseurCommerce,
    AbonnementActifPourEcriture,
]
PERMISSIONS_FOURNISSEUR_READ = [permissions.IsAuthenticated, EstFournisseurCommerce]


def _fournisseur(request):
    fournisseur = getattr(request.user, "fournisseur_profile", None)
    if fournisseur is None:
        raise PermissionDenied("Aucun profil fournisseur associé à ce compte.")
    return fournisseur


class PrinterProfileViewSet(viewsets.ModelViewSet):
    serializer_class = PrinterProfileSerializer

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [p() for p in PERMISSIONS_FOURNISSEUR_READ]
        return [p() for p in PERMISSIONS_FOURNISSEUR]

    def get_queryset(self):
        return PrinterProfile.objects.filter(fournisseur=_fournisseur(self.request)).order_by("-is_default", "name", "id")

    def perform_create(self, serializer):
        fournisseur = _fournisseur(self.request)
        is_default = serializer.validated_data.get("is_default", False)
        with transaction.atomic():
            if is_default:
                PrinterProfile.objects.filter(fournisseur=fournisseur, is_default=True).update(is_default=False)
            printer = serializer.save(fournisseur=fournisseur)
            settings_obj = get_or_create_settings(fournisseur)
            if is_default or settings_obj.default_printer_id is None:
                settings_obj.default_printer = printer
                settings_obj.save(update_fields=["default_printer", "updated_at"])

    def perform_update(self, serializer):
        fournisseur = _fournisseur(self.request)
        is_default = serializer.validated_data.get("is_default", serializer.instance.is_default)
        with transaction.atomic():
            if is_default:
                PrinterProfile.objects.filter(fournisseur=fournisseur, is_default=True).exclude(pk=serializer.instance.pk).update(is_default=False)
            printer = serializer.save()
            settings_obj = get_or_create_settings(fournisseur)
            if is_default:
                settings_obj.default_printer = printer
                settings_obj.save(update_fields=["default_printer", "updated_at"])
            elif settings_obj.default_printer_id == printer.id and not printer.is_default:
                replacement = PrinterProfile.objects.filter(fournisseur=fournisseur).exclude(pk=printer.pk).order_by("-is_default", "id").first()
                settings_obj.default_printer = replacement
                settings_obj.save(update_fields=["default_printer", "updated_at"])

    def perform_destroy(self, instance):
        fournisseur = _fournisseur(self.request)
        with transaction.atomic():
            settings_obj = get_or_create_settings(fournisseur)
            was_default = settings_obj.default_printer_id == instance.id
            instance.delete()
            if was_default:
                replacement = PrinterProfile.objects.filter(fournisseur=fournisseur).order_by("-is_default", "id").first()
                settings_obj.default_printer = replacement
                settings_obj.save(update_fields=["default_printer", "updated_at"])
                if replacement and not replacement.is_default:
                    PrinterProfile.objects.filter(pk=replacement.pk).update(is_default=True)

    @action(detail=True, methods=["post"], url_path="set-default")
    def set_default(self, request, pk=None):
        printer = self.get_object()
        fournisseur = _fournisseur(request)
        with transaction.atomic():
            PrinterProfile.objects.filter(fournisseur=fournisseur, is_default=True).exclude(pk=printer.pk).update(is_default=False)
            printer.is_default = True
            printer.save(update_fields=["is_default", "updated_at"])
            settings_obj = get_or_create_settings(fournisseur)
            settings_obj.default_printer = printer
            settings_obj.save(update_fields=["default_printer", "updated_at"])
        return Response(self.get_serializer(printer).data)

    @action(detail=True, methods=["post"], url_path="touch")
    def touch(self, request, pk=None):
        printer = self.get_object()
        printer.last_seen_at = timezone.now()
        printer.save(update_fields=["last_seen_at", "updated_at"])
        return Response(self.get_serializer(printer).data)

    @action(detail=True, methods=["post"], url_path="test-connection")
    def test_connection(self, request, pk=None):
        printer = self.get_object()
        return Response(test_printer_connection(printer))

    @action(detail=True, methods=["post"], url_path="test-print")
    def test_print(self, request, pk=None):
        printer = self.get_object()
        try:
            result = send_printer_test_ticket(printer)
        except PrintTransportError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_502_BAD_GATEWAY)
        return Response(result)


class PrintingSettingsView(APIView):
    def get_permissions(self):
        if self.request.method in ("GET", "HEAD", "OPTIONS"):
            return [p() for p in PERMISSIONS_FOURNISSEUR_READ]
        return [p() for p in PERMISSIONS_FOURNISSEUR]

    def get(self, request):
        settings_obj = get_or_create_settings(_fournisseur(request))
        return Response(PrintingSettingsSerializer(settings_obj, context={"request": request}).data)

    def patch(self, request):
        settings_obj = get_or_create_settings(_fournisseur(request))
        serializer = PrintingSettingsSerializer(
            settings_obj, data=request.data, partial=True, context={"request": request}
        )
        serializer.is_valid(raise_exception=True)
        printer = serializer.validated_data.get("default_printer")
        with transaction.atomic():
            obj = serializer.save()
            if printer and not printer.is_default:
                PrinterProfile.objects.filter(fournisseur=obj.fournisseur, is_default=True).exclude(pk=printer.pk).update(is_default=False)
                PrinterProfile.objects.filter(pk=printer.pk).update(is_default=True)
        return Response(PrintingSettingsSerializer(obj, context={"request": request}).data)

    def put(self, request):
        settings_obj = get_or_create_settings(_fournisseur(request))
        serializer = PrintingSettingsSerializer(
            settings_obj, data=request.data, partial=False, context={"request": request}
        )
        serializer.is_valid(raise_exception=True)
        obj = serializer.save()
        return Response(PrintingSettingsSerializer(obj, context={"request": request}).data)


class PrintJobViewSet(mixins.CreateModelMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    serializer_class = PrintJobSerializer

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [p() for p in PERMISSIONS_FOURNISSEUR_READ]
        return [p() for p in PERMISSIONS_FOURNISSEUR]

    def get_queryset(self):
        qs = (
            PrintJob.objects.filter(fournisseur=_fournisseur(self.request))
            .select_related("printer", "requested_by")
            .order_by("-created_at", "-id")
        )
        params = self.request.query_params
        for field in ("status", "document_type", "connection_type"):
            value = params.get(field)
            if value:
                qs = qs.filter(**{field: value})
        if params.get("document_id"):
            qs = qs.filter(document_id=params["document_id"])
        if params.get("printer"):
            qs = qs.filter(printer_id=params["printer"])
        return qs

    def get_serializer_class(self):
        if self.action == "create":
            return PrintJobCreateSerializer
        if self.action == "status_update":
            return PrintJobStatusSerializer
        return PrintJobSerializer

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        job, created = create_print_job(
            fournisseur=_fournisseur(request),
            user=request.user,
            data=serializer.validated_data,
        )
        out = PrintJobSerializer(job, context=self.get_serializer_context()).data
        return Response(out, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)

    @action(detail=True, methods=["post"], url_path="status")
    def status_update(self, request, pk=None):
        job = self.get_object()
        serializer = PrintJobStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        job = update_print_job_status(
            job=job,
            status=serializer.validated_data["status"],
            user=request.user,
            message=serializer.validated_data.get("message", ""),
            details=serializer.validated_data.get("details", {}),
        )
        return Response(PrintJobSerializer(job, context=self.get_serializer_context()).data)

    @action(detail=True, methods=["post"], url_path="transmit")
    def transmit(self, request, pk=None):
        job = self.get_object()
        try:
            job = transmit_print_job(job=job, user=request.user)
        except PrintTransportError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_502_BAD_GATEWAY)
        return Response(PrintJobSerializer(job, context=self.get_serializer_context()).data)

    @action(detail=True, methods=["post"], url_path="retry")
    def retry(self, request, pk=None):
        job = self.get_object()
        if job.status not in (PrintJob.Status.FAILED, PrintJob.Status.CANCELLED):
            return Response(
                {"detail": "Seul un job en échec ou annulé peut être relancé."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        job = update_print_job_status(job=job, status=PrintJob.Status.PENDING, user=request.user, message="Relance manuelle.")
        return Response(PrintJobSerializer(job, context=self.get_serializer_context()).data)

    @action(detail=True, methods=["get"], url_path="history")
    def history(self, request, pk=None):
        job = self.get_object()
        items = job.history.select_related("actor").all()
        return Response(PrintHistorySerializer(items, many=True).data)


class InvoicePrintPayloadView(APIView):
    """Retourne le payload d'impression normalisé pour une facture existante.

    Accessible au fournisseur propriétaire ou au client propriétaire de la facture.
    """

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, facture_id):
        user = request.user
        facture = None
        fournisseur = None
        if getattr(user, "role", None) == "fournisseur" and getattr(user, "fournisseur_profile", None):
            fournisseur = user.fournisseur_profile
            facture = get_invoice_for_fournisseur(fournisseur, facture_id)
        elif getattr(user, "role", None) == "client" and getattr(user, "client_profile", None):
            from apps.commerce.models import Facture
            facture = (
                Facture.objects.select_related("vente", "vente__fournisseur", "vente__client")
                .filter(pk=facture_id, vente__client=user.client_profile)
                .first()
            )
            if facture is None:
                raise PermissionDenied("Accès refusé.")
            fournisseur = facture.vente.fournisseur
        else:
            raise PermissionDenied("Accès refusé.")

        settings_obj = get_or_create_settings(fournisseur)
        payload = serialize_invoice_for_print(facture, settings_obj)
        printers = []
        # Only expose supplier printer profiles to the supplier.
        if getattr(user, "role", None) == "fournisseur":
            printers = PrinterProfileSerializer(
                PrinterProfile.objects.filter(fournisseur=fournisseur, status=PrinterProfile.Status.ACTIVE).order_by("-is_default", "name"),
                many=True,
                context={"request": request},
            ).data
        return Response(
            {
                "payload": payload,
                "settings": PrintingSettingsSerializer(settings_obj, context={"request": request}).data,
                "printers": printers,
            }
        )
