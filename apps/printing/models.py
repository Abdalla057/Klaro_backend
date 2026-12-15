from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone


class PrinterProfile(models.Model):
    class ConnectionType(models.TextChoices):
        BROWSER = "BROWSER", "Imprimante système (navigateur)"
        USB = "USB", "USB"
        BLUETOOTH = "BLUETOOTH", "Bluetooth"
        NETWORK = "NETWORK", "Réseau (IP)"
        PDF = "PDF", "PDF"

    class Capability(models.TextChoices):
        PDF = "PDF", "PDF"
        HTML = "HTML", "HTML"
        ESC_POS = "ESC_POS", "ESC/POS"
        IMAGE_RASTER = "IMAGE_RASTER", "Raster image"

    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "Active"
        INACTIVE = "INACTIVE", "Inactive"

    fournisseur = models.ForeignKey(
        "fournisseurs.Fournisseur",
        on_delete=models.CASCADE,
        related_name="printer_profiles",
    )
    name = models.CharField(max_length=120)
    brand = models.CharField(max_length=80, blank=True, default="")
    model = models.CharField(max_length=120, blank=True, default="")
    connection_type = models.CharField(max_length=20, choices=ConnectionType.choices)
    capability = models.CharField(
        max_length=20, choices=Capability.choices, default=Capability.HTML
    )
    paper_width_mm = models.PositiveSmallIntegerField(
        default=80,
        validators=[MinValueValidator(48), MaxValueValidator(297)],
        help_text="Largeur papier en mm (58, 80, 105, 148, 210...).",
    )
    is_default = models.BooleanField(default=False)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE)
    # Non-sensitive connection metadata (no secrets). Examples: IP/port, USB vendor hints.
    connection_config = models.JSONField(default=dict, blank=True)
    last_seen_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-is_default", "name", "id"]
        indexes = [
            models.Index(fields=["fournisseur", "is_default"]),
            models.Index(fields=["fournisseur", "status"]),
        ]

    def __str__(self):
        return f"{self.name} ({self.fournisseur})"


class PrintingSettings(models.Model):
    class PaperFormat(models.TextChoices):
        A4 = "A4", "A4 (210 x 297 mm)"
        A5 = "A5", "A5 (148 x 210 mm)"
        A6 = "A6", "A6 (105 x 148 mm)"
        THERMAL_80 = "THERMAL_80", "Ticket 80 mm"
        THERMAL_58 = "THERMAL_58", "Ticket 58 mm"

    class Orientation(models.TextChoices):
        PORTRAIT = "PORTRAIT", "Portrait"
        LANDSCAPE = "LANDSCAPE", "Paysage"


    fournisseur = models.OneToOneField(
        "fournisseurs.Fournisseur",
        on_delete=models.CASCADE,
        related_name="printing_settings",
    )
    default_printer = models.ForeignKey(
        PrinterProfile,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="default_for_settings",
    )
    paper_format = models.CharField(
        max_length=20, choices=PaperFormat.choices, default=PaperFormat.THERMAL_80
    )
    orientation = models.CharField(
        max_length=20, choices=Orientation.choices, default=Orientation.PORTRAIT
    )
    # Branding / document content
    company_name = models.CharField(max_length=255, blank=True, default="")
    company_activity = models.CharField(
        max_length=255, blank=True, default="", help_text="Activité commerciale affichée sur la facture."
    )
    company_address = models.CharField(max_length=255, blank=True, default="")
    company_phone = models.CharField(max_length=30, blank=True, default="")
    company_email = models.EmailField(blank=True, default="")
    company_rc = models.CharField(
        max_length=80, blank=True, default="", help_text="Registre de commerce (RC)."
    )
    company_ninea = models.CharField(
        max_length=80, blank=True, default="", help_text="Numéro NINEA."
    )
    tax_id = models.CharField(max_length=80, blank=True, default="")
    logo = models.ImageField(upload_to="printing/logos/", blank=True, null=True)
    footer_text = models.CharField(max_length=255, blank=True, default="Merci pour votre confiance.")
    show_logo = models.BooleanField(default=True)
    show_tax_id = models.BooleanField(default=True)
    show_footer_message = models.BooleanField(default=True)
    # Layout
    font_size = models.PositiveSmallIntegerField(
        default=11, validators=[MinValueValidator(8), MaxValueValidator(18)]
    )
    margin_mm = models.PositiveSmallIntegerField(
        default=4, validators=[MinValueValidator(0), MaxValueValidator(30)]
    )
    line_spacing = models.DecimalField(
        max_digits=3, decimal_places=1, default=1.3,
        validators=[MinValueValidator(1.0), MaxValueValidator(2.5)],
    )
    copies = models.PositiveSmallIntegerField(
        default=1, validators=[MinValueValidator(1), MaxValueValidator(10)]
    )
    auto_print_after_sale = models.BooleanField(default=False)
    header_color = models.CharField(max_length=20, blank=True, default="#0F172A")
    accent_color = models.CharField(max_length=20, blank=True, default="#16A34A")
    updated_at = models.DateTimeField(auto_now=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Paramètres impression ({self.fournisseur})"


class PrintJob(models.Model):
    class DocumentType(models.TextChoices):
        INVOICE = "INVOICE", "Facture"
        RECEIPT = "RECEIPT", "Ticket"
        SALE_SUMMARY = "SALE_SUMMARY", "Résumé vente"

    class Status(models.TextChoices):
        PENDING = "PENDING", "En attente"
        SENDING = "SENDING", "Envoi en cours"
        SENT = "SENT", "Envoyé"
        PRINTED_CONFIRMED = "PRINTED_CONFIRMED", "Imprimé (confirmé)"
        FAILED = "FAILED", "Échec"
        CANCELLED = "CANCELLED", "Annulé"

    fournisseur = models.ForeignKey(
        "fournisseurs.Fournisseur",
        on_delete=models.CASCADE,
        related_name="print_jobs",
    )
    printer = models.ForeignKey(
        PrinterProfile,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="print_jobs",
    )
    document_type = models.CharField(max_length=20, choices=DocumentType.choices)
    document_id = models.PositiveBigIntegerField()
    document_number = models.CharField(max_length=60, blank=True, default="")
    status = models.CharField(max_length=30, choices=Status.choices, default=Status.PENDING)
    copies = models.PositiveSmallIntegerField(default=1)
    paper_format = models.CharField(max_length=20, blank=True, default="")
    connection_type = models.CharField(max_length=20, blank=True, default="")
    # Idempotency key provided by client to prevent double prints on retries.
    client_request_id = models.CharField(max_length=80, blank=True, default="")
    payload_snapshot = models.JSONField(default=dict, blank=True)
    error_message = models.TextField(blank=True, default="")
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="print_jobs_requested",
    )
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["fournisseur", "-created_at"]),
            models.Index(fields=["fournisseur", "document_type", "document_id"]),
            models.Index(fields=["fournisseur", "status"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["fournisseur", "client_request_id"],
                condition=~models.Q(client_request_id=""),
                name="uniq_print_job_client_request",
            )
        ]

    def __str__(self):
        return f"PrintJob#{self.pk} {self.document_type} {self.document_id}"


class PrintHistory(models.Model):
    """Immutable-ish audit trail for print job state changes."""

    job = models.ForeignKey(PrintJob, on_delete=models.CASCADE, related_name="history")
    status = models.CharField(max_length=30)
    message = models.CharField(max_length=255, blank=True, default="")
    details = models.JSONField(default=dict, blank=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="print_history_actions",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.job_id} {self.status}"


class PrintTemplate(models.Model):
    """Optional named template; MVP uses a single default per supplier."""

    fournisseur = models.ForeignKey(
        "fournisseurs.Fournisseur",
        on_delete=models.CASCADE,
        related_name="print_templates",
    )
    name = models.CharField(max_length=100, default="Par défaut")
    is_default = models.BooleanField(default=True)
    config = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-is_default", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["fournisseur", "name"], name="uniq_print_template_name"
            )
        ]

    def __str__(self):
        return f"{self.name} ({self.fournisseur})"
