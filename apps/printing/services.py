"""Services Print Engine.

Le moteur ne touche jamais au stock/ventes: il lit des documents existants
et produit un payload d'impression + un suivi de jobs.
"""
from __future__ import annotations

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from apps.commerce.models import Facture

from .models import PrintHistory, PrintJob, PrinterProfile, PrintingSettings, PrintTemplate


def get_or_create_settings(fournisseur):
    settings_obj, _ = PrintingSettings.objects.get_or_create(
        fournisseur=fournisseur,
        defaults={
            "company_name": getattr(fournisseur, "nom_entreprise", "") or "",
            "company_address": getattr(fournisseur, "adresse", "") or "",
            "company_phone": getattr(fournisseur, "telephone", "") or "",
        },
    )
    # Keep defaults in sync with profile when empty (non-destructive).
    changed = []
    if not settings_obj.company_name and getattr(fournisseur, "nom_entreprise", ""):
        settings_obj.company_name = fournisseur.nom_entreprise
        changed.append("company_name")
    if not settings_obj.company_address and getattr(fournisseur, "adresse", ""):
        settings_obj.company_address = fournisseur.adresse
        changed.append("company_address")
    if not settings_obj.company_phone and getattr(fournisseur, "telephone", ""):
        settings_obj.company_phone = fournisseur.telephone
        changed.append("company_phone")
    if changed:
        settings_obj.save(update_fields=changed + ["updated_at"])
    return settings_obj


def _paper_width_for_format(paper_format: str) -> int:
    return {
        PrintingSettings.PaperFormat.A4: 210,
        PrintingSettings.PaperFormat.A5: 148,
        PrintingSettings.PaperFormat.THERMAL_80: 80,
        PrintingSettings.PaperFormat.THERMAL_58: 58,
    }.get(paper_format, 80)


def resolve_printer_for_settings(settings_obj: PrintingSettings, printer_id=None):
    qs = PrinterProfile.objects.filter(
        fournisseur=settings_obj.fournisseur, status=PrinterProfile.Status.ACTIVE
    )
    if printer_id:
        printer = qs.filter(pk=printer_id).first()
        if printer is None:
            raise ValidationError({"printer": "Imprimante introuvable ou inactive."})
        return printer
    if settings_obj.default_printer_id:
        printer = qs.filter(pk=settings_obj.default_printer_id).first()
        if printer:
            return printer
    return qs.order_by("-is_default", "id").first()


def serialize_invoice_for_print(facture: Facture, settings_obj: PrintingSettings):
    vente = facture.vente
    fournisseur = vente.fournisseur
    lignes = []
    for ligne in facture.lignes or []:
        nom = (ligne.get("nom_produit") or ligne.get("description") or "Article").strip()
        lignes.append(
            {
                "name": nom,
                "description": (ligne.get("description") or "").strip(),
                "unit": (ligne.get("unite_nom") or "").strip(),
                "quantity": str(ligne.get("quantite") or "0"),
                "unit_price": str(ligne.get("prix_unitaire") or "0"),
                "discount": str(ligne.get("remise") or "0"),
                "total": str(ligne.get("sous_total") or "0"),
            }
        )
    payments = facture.modes_paiement or []
    if isinstance(payments, dict):
        payments = list(payments.values())
    return {
        "document_type": "INVOICE",
        "document_id": facture.id,
        "number": facture.numero,
        "issued_at": facture.date_emission.isoformat() if facture.date_emission else None,
        "currency": facture.devise or "XOF",
        "seller": {
            "name": settings_obj.company_name or facture.nom_commerce or fournisseur.nom_entreprise,
            "address": settings_obj.company_address or facture.fournisseur_adresse or fournisseur.adresse or "",
            "phone": settings_obj.company_phone or facture.fournisseur_telephone or fournisseur.telephone or "",
            "email": settings_obj.company_email or "",
            "tax_id": settings_obj.tax_id or "",
            "logo_url": settings_obj.logo.url if settings_obj.show_logo and settings_obj.logo else None,
        },
        "customer": {
            "name": facture.client_nom or vente.client_nom_affiche,
            "phone": facture.client_telephone or vente.client_telephone_affiche or "",
            "address": facture.client_adresse or vente.client_adresse_affiche or "",
        },
        "lines": lignes,
        "totals": {
            "total": str(facture.montant_total),
            "paid": str(vente.montant_paye),
            "paid_at_issue": str(facture.montant_paye),
            "remaining": str(vente.reste_a_payer),
            "remaining_at_issue": str(facture.reste_a_payer),
            "status": vente.get_statut_display(),
            "payment_modes": payments,
        },
        "meta": {
            "sale_reference": vente.reference,
            "sale_status": vente.statut,
            "is_paid": vente.reste_a_payer <= 0,
        },
        "rendering": {
            "paper_format": settings_obj.paper_format,
            "paper_width_mm": _paper_width_for_format(settings_obj.paper_format),
            "margin_mm": settings_obj.margin_mm,
            "font_size": settings_obj.font_size,
            "line_spacing": float(settings_obj.line_spacing),
            "header_color": settings_obj.header_color,
            "accent_color": settings_obj.accent_color,
            "footer_text": settings_obj.footer_text if settings_obj.show_footer_message else "",
            "show_footer_message": settings_obj.show_footer_message,
            "show_logo": settings_obj.show_logo,
            "show_tax_id": settings_obj.show_tax_id,
        },
    }


def get_invoice_for_fournisseur(fournisseur, facture_id: int) -> Facture:
    facture = (
        Facture.objects.select_related("vente", "vente__fournisseur", "vente__client")
        .filter(pk=facture_id, vente__fournisseur=fournisseur)
        .first()
    )
    if facture is None:
        raise NotFound("Facture introuvable.")
    return facture


@transaction.atomic
def create_print_job(*, fournisseur, user, data):
    settings_obj = get_or_create_settings(fournisseur)
    document_type = data.get("document_type")
    document_id = data.get("document_id")
    client_request_id = (data.get("client_request_id") or "").strip()

    if client_request_id:
        existing = PrintJob.objects.filter(
            fournisseur=fournisseur, client_request_id=client_request_id
        ).select_related("printer").first()
        if existing:
            return existing, False

    if document_type != PrintJob.DocumentType.INVOICE:
        raise ValidationError({"document_type": "Type de document non supporté."})

    facture = get_invoice_for_fournisseur(fournisseur, int(document_id))
    printer = resolve_printer_for_settings(settings_obj, data.get("printer"))
    copies = int(data.get("copies") or settings_obj.copies or 1)
    copies = max(1, min(copies, 10))

    payload = serialize_invoice_for_print(facture, settings_obj)
    job = PrintJob.objects.create(
        fournisseur=fournisseur,
        printer=printer,
        document_type=document_type,
        document_id=facture.id,
        document_number=facture.numero,
        status=PrintJob.Status.PENDING,
        copies=copies,
        paper_format=settings_obj.paper_format,
        connection_type=printer.connection_type if printer else PrinterProfile.ConnectionType.BROWSER,
        client_request_id=client_request_id,
        payload_snapshot=payload,
        requested_by=user if getattr(user, "is_authenticated", False) else None,
    )
    PrintHistory.objects.create(
        job=job,
        status=job.status,
        message="Job d'impression créé.",
        actor=user if getattr(user, "is_authenticated", False) else None,
        details={"document_number": facture.numero},
    )
    return job, True


ALLOWED_TRANSITIONS = {
    PrintJob.Status.PENDING: {PrintJob.Status.SENDING, PrintJob.Status.SENT, PrintJob.Status.PRINTED_CONFIRMED, PrintJob.Status.FAILED, PrintJob.Status.CANCELLED},
    PrintJob.Status.SENDING: {PrintJob.Status.SENT, PrintJob.Status.PRINTED_CONFIRMED, PrintJob.Status.FAILED, PrintJob.Status.CANCELLED},
    PrintJob.Status.SENT: {PrintJob.Status.PRINTED_CONFIRMED, PrintJob.Status.FAILED},
    PrintJob.Status.FAILED: {PrintJob.Status.PENDING, PrintJob.Status.SENDING, PrintJob.Status.SENT, PrintJob.Status.CANCELLED},
    PrintJob.Status.PRINTED_CONFIRMED: set(),
    PrintJob.Status.CANCELLED: set(),
}


@transaction.atomic
def update_print_job_status(*, job: PrintJob, status: str, user, message: str = "", details=None):
    if status not in PrintJob.Status.values:
        raise ValidationError({"status": "Statut invalide."})
    if status != job.status and status not in ALLOWED_TRANSITIONS.get(job.status, set()):
        raise ValidationError({"status": f"Transition invalide: {job.status} -> {status}."})
    job.status = status
    if message:
        job.error_message = message if status == PrintJob.Status.FAILED else job.error_message
    if status == PrintJob.Status.SENT and not job.acknowledged_at:
        job.acknowledged_at = timezone.now()
    if status == PrintJob.Status.PRINTED_CONFIRMED:
        job.acknowledged_at = timezone.now()
        job.error_message = ""
    if status == PrintJob.Status.PENDING:
        job.error_message = ""
    job.save(update_fields=["status", "error_message", "acknowledged_at", "updated_at"])
    PrintHistory.objects.create(
        job=job,
        status=status,
        message=message or "",
        details=details or {},
        actor=user if getattr(user, "is_authenticated", False) else None,
    )
    return job
