from rest_framework import serializers

from .models import PrintHistory, PrintJob, PrinterProfile, PrintingSettings, PrintTemplate


class PrinterProfileSerializer(serializers.ModelSerializer):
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
            "last_seen_at",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "last_seen_at", "created_at", "updated_at"]

    def validate_connection_config(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError("Doit être un objet.")
        # Guardrail: never store secrets.
        forbidden = {"password", "secret", "token", "api_key", "private_key"}
        lowered = {str(k).lower() for k in value.keys()}
        if lowered & forbidden:
            raise serializers.ValidationError("Ce champ ne doit pas contenir de secret.")
        return value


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
            "company_name",
            "company_address",
            "company_phone",
            "company_email",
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
    requested_by_name = serializers.CharField(source="requested_by.get_full_name", read_only=True)

    class Meta:
        model = PrintJob
        fields = [
            "id",
            "printer",
            "printer_name",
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
