from rest_framework import serializers

from .escpos import validate_network_endpoint
from .models import PrintHistory, PrintJob, PrinterProfile, PrintingSettings, PrintTemplate
from .services import printer_family, printer_transport


class PrinterProfileSerializer(serializers.ModelSerializer):
    family = serializers.SerializerMethodField()
    transport = serializers.SerializerMethodField()
    can_test_remotely = serializers.SerializerMethodField()

    class Meta:
        model = PrinterProfile
        fields = [
            "id",
            "name",
            "brand",
            "model",
            "connection_type",
            "capability",
            "paper_width_mm",
            "is_default",
            "status",
            "connection_config",
            "family",
            "transport",
            "can_test_remotely",
            "last_seen_at",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "family",
            "transport",
            "can_test_remotely",
            "last_seen_at",
            "created_at",
            "updated_at",
        ]

    def get_family(self, obj):
        return printer_family(obj)

    def get_transport(self, obj):
        return printer_transport(obj)

    def get_can_test_remotely(self, obj):
        return printer_transport(obj) == "NETWORK_ESC_POS"

    def validate_connection_config(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError("Doit être un objet.")
        forbidden = {"password", "secret", "token", "api_key", "private_key"}
        lowered = {str(k).lower() for k in value.keys()}
        if lowered & forbidden:
            raise serializers.ValidationError("Ce champ ne doit pas contenir de secret.")
        return value

    def validate(self, attrs):
        instance = self.instance

        def value(field, default=None):
            if field in attrs:
                return attrs.get(field)
            return getattr(instance, field, default)

        name = (value("name") or "").strip()
        if not name:
            raise serializers.ValidationError({"name": "Le nom de l'imprimante est requis."})

        brand = (value("brand") or "").strip()
        model = (value("model") or "").strip()
        capability = value("capability")
        connection_type = value("connection_type")
        width = int(value("paper_width_mm") or 0)
        config = value("connection_config") or {}
        label = f"{brand} {model}".strip().lower()
        family = "XPRINTER" if ("xprinter" in label or label.startswith("xp-") or " xp-" in label) else (
            "HP" if ("hp" in label or "laserjet" in label) else "GENERIC"
        )

        if capability == PrinterProfile.Capability.ESC_POS and width not in (58, 80):
            raise serializers.ValidationError(
                {"paper_width_mm": "ESC/POS Xprinter accepte uniquement 58 mm ou 80 mm."}
            )
        if family == "XPRINTER" and width not in (58, 80):
            raise serializers.ValidationError(
                {"paper_width_mm": "Une Xprinter utilise un rouleau 58 mm ou 80 mm."}
            )
        if family == "HP":
            if capability in (PrinterProfile.Capability.ESC_POS, PrinterProfile.Capability.IMAGE_RASTER):
                raise serializers.ValidationError(
                    {"capability": "Une HP LaserJet utilise HTML ou PDF, pas ESC/POS."}
                )
            if width not in (105, 148, 210):
                raise serializers.ValidationError(
                    {"paper_width_mm": "Une HP LaserJet P1102/P1102w utilise A4 (210), A5 (148) ou A6 (105)."}
                )
            p1102_only = "p1102" in label and "p1102w" not in label
            if p1102_only and connection_type == PrinterProfile.ConnectionType.NETWORK:
                raise serializers.ValidationError(
                    {"connection_type": "La HP P1102 sans 'w' n'a pas de Wi-Fi intégré. Utilisez USB."}
                )
            if connection_type == PrinterProfile.ConnectionType.BLUETOOTH:
                raise serializers.ValidationError(
                    {"connection_type": "Les HP LaserJet P1102/P1102w n'ont pas de Bluetooth."}
                )

        orientation = str(config.get("orientation") or "").upper()
        if orientation:
            if orientation not in {"PORTRAIT", "LANDSCAPE"}:
                raise serializers.ValidationError(
                    {"connection_config": "Orientation attendue : PORTRAIT ou LANDSCAPE."}
                )
            config = dict(config)
            config["orientation"] = orientation
            attrs["connection_config"] = config

        if connection_type == PrinterProfile.ConnectionType.NETWORK:
            host = config.get("host") or config.get("ip")
            try:
                validate_network_endpoint(host, config.get("port", 9100))
            except ValueError as exc:
                raise serializers.ValidationError({"connection_config": str(exc)}) from exc

        if connection_type == PrinterProfile.ConnectionType.BLUETOOTH and family == "XPRINTER":
            if not (config.get("bluetooth_address") or config.get("system_printer_name")):
                raise serializers.ValidationError(
                    {"connection_config": "Renseignez l'adresse Bluetooth ou le nom de l'imprimante système."}
                )

        if connection_type in (
            PrinterProfile.ConnectionType.USB,
            PrinterProfile.ConnectionType.BROWSER,
            PrinterProfile.ConnectionType.BLUETOOTH,
        ) and not config.get("system_printer_name"):
            config = dict(config)
            config.setdefault("system_printer_name", name)
            attrs["connection_config"] = config

        return attrs


class PrintingSettingsSerializer(serializers.ModelSerializer):
    default_printer_detail = PrinterProfileSerializer(source="default_printer", read_only=True)
    logo_url = serializers.SerializerMethodField()

    class Meta:
        model = PrintingSettings
        fields = [
            "id",
            "default_printer",
            "default_printer_detail",
            "paper_format",
            "orientation",
            "company_name",
            "company_activity",
            "company_address",
            "company_phone",
            "company_email",
            "company_rc",
            "company_ninea",
            "tax_id",
            "logo",
            "logo_url",
            "footer_text",
            "show_logo",
            "show_tax_id",
            "show_footer_message",
            "font_size",
            "margin_mm",
            "line_spacing",
            "copies",
            "auto_print_after_sale",
            "header_color",
            "accent_color",
            "updated_at",
            "created_at",
        ]
        read_only_fields = ["id", "updated_at", "created_at", "logo_url"]

    def get_logo_url(self, obj):
        request = self.context.get("request")
        if not obj.logo:
            return None
        url = obj.logo.url
        return request.build_absolute_uri(url) if request else url

    def validate_default_printer(self, value):
        if value is None:
            return value
        request = self.context.get("request")
        fournisseur = getattr(getattr(request, "user", None), "fournisseur_profile", None)
        if fournisseur and value.fournisseur_id != fournisseur.id:
            raise serializers.ValidationError("Imprimante invalide.")
        return value


class PrintHistorySerializer(serializers.ModelSerializer):
    actor_name = serializers.CharField(source="actor.get_full_name", read_only=True)

    class Meta:
        model = PrintHistory
        fields = ["id", "status", "message", "details", "actor", "actor_name", "created_at"]


class PrintJobSerializer(serializers.ModelSerializer):
    printer_name = serializers.CharField(source="printer.name", read_only=True)
    printer_family = serializers.SerializerMethodField()
    transport = serializers.SerializerMethodField()
    requested_by_name = serializers.CharField(source="requested_by.get_full_name", read_only=True)

    class Meta:
        model = PrintJob
        fields = [
            "id",
            "printer",
            "printer_name",
            "printer_family",
            "transport",
            "document_type",
            "document_id",
            "document_number",
            "status",
            "copies",
            "paper_format",
            "connection_type",
            "client_request_id",
            "payload_snapshot",
            "error_message",
            "requested_by",
            "requested_by_name",
            "acknowledged_at",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_printer_family(self, obj):
        return printer_family(obj.printer)

    def get_transport(self, obj):
        return printer_transport(obj.printer)


class PrintJobCreateSerializer(serializers.Serializer):
    document_type = serializers.ChoiceField(choices=PrintJob.DocumentType.choices)
    document_id = serializers.IntegerField(min_value=1)
    printer = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    copies = serializers.IntegerField(min_value=1, max_value=10, required=False)
    client_request_id = serializers.CharField(max_length=80, required=False, allow_blank=True, default="")


class PrintJobStatusSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=PrintJob.Status.choices)
    message = serializers.CharField(required=False, allow_blank=True, default="")
    details = serializers.DictField(required=False, default=dict)


class PrintTemplateSerializer(serializers.ModelSerializer):
    class Meta:
        model = PrintTemplate
        fields = ["id", "name", "is_default", "config", "created_at", "updated_at"]
        read_only_fields = ["id", "created_at", "updated_at"]
