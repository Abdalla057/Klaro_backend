import re
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from rest_framework.exceptions import ValidationError

from apps.commerce.models import Facture, Vente
from apps.commerce.pdf import (
    _items_columns_mm,
    _safe_margin_mm,
    _totals_columns_mm,
    generer_pdf_facture,
)
from apps.fournisseurs.models import Fournisseur
from apps.printing.escpos import render_invoice_receipt, render_test_ticket, validate_network_endpoint
from apps.printing.models import PrintHistory, PrintJob, PrinterProfile
from apps.printing.serializers import PrinterProfileSerializer
from apps.printing.services import (
    PrintTransportError,
    create_print_job,
    printer_family,
    printer_supports_network_escpos,
    transmit_print_job,
)


def printer_payload(**overrides):
    payload = {
        "name": "Caisse test",
        "brand": "Xprinter",
        "model": "XP-80",
        "connection_type": "USB",
        "capability": "ESC_POS",
        "paper_width_mm": 80,
        "connection_config": {},
    }
    payload.update(overrides)
    return payload


class EscPosTests(SimpleTestCase):
    def test_test_ticket_contains_cp858_and_cut_when_requested(self):
        data = render_test_ticket(80, cut=True)
        self.assertTrue(data.startswith(b"\x1b@"))
        self.assertIn(b"\x1bt\x13", data)
        self.assertIn(b"\x1dVB\x00", data)
        self.assertGreater(len(data), 300)

    def test_receipt_wraps_and_encodes_french_characters(self):
        payload = {
            "number": "FAC-001",
            "issued_at": "2026-01-01T10:00:00",
            "currency": "XOF",
            "seller": {"name": "Épicerie Aïssata", "phone": "000000000"},
            "customer": {"name": "Awa Traoré"},
            "lines": [
                {
                    "name": "Produit très long avec accents éàçù",
                    "description": "Ligne de contrôle",
                    "quantity": "2",
                    "unit_price": "1500",
                    "discount": "0",
                    "total": "3000",
                }
            ],
            "totals": {"total": "3000", "paid": "1000", "remaining": "2000", "status": "Partielle"},
            "meta": {"sale_reference": "V-001"},
            "rendering": {"footer_text": "Merci à très bientôt"},
        }
        data = render_invoice_receipt(payload, paper_width=58, cut=False, copies=1)
        self.assertIn(b"\x1b@", data)
        self.assertIn(b"\x1bt\x13", data)
        self.assertIn(b"FAC-001", data)
        self.assertNotIn(b"\x1dVB\x00", data)

    def test_network_endpoint_rejects_public_loopback_and_invalid_port(self):
        self.assertEqual(validate_network_endpoint("192.168.1.50", 9100), ("192.168.1.50", 9100))
        self.assertEqual(validate_network_endpoint("10.0.0.2", 9101), ("10.0.0.2", 9101))
        for host in ("8.8.8.8", "127.0.0.1", "0.0.0.0", "224.0.0.1", "not-an-ip", ""):
            with self.assertRaises(ValueError):
                validate_network_endpoint(host, 9100)
        with self.assertRaises(ValueError):
            validate_network_endpoint("192.168.1.50", 0)
        with self.assertRaises(ValueError):
            validate_network_endpoint("192.168.1.50", 70000)


class PrinterProfileSerializerTests(SimpleTestCase):
    def test_xprinter_usb_is_valid_and_gets_system_printer_name(self):
        serializer = PrinterProfileSerializer(data=printer_payload())
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(serializer.validated_data["connection_config"]["system_printer_name"], "Caisse test")

    def test_xprinter_escpos_requires_58_or_80(self):
        serializer = PrinterProfileSerializer(data=printer_payload(paper_width_mm=210))
        self.assertFalse(serializer.is_valid())
        self.assertIn("paper_width_mm", serializer.errors)

    def test_xprinter_network_requires_private_ip(self):
        serializer = PrinterProfileSerializer(
            data=printer_payload(
                connection_type="NETWORK",
                connection_config={"host": "8.8.8.8", "port": 9100},
            )
        )
        self.assertFalse(serializer.is_valid())
        self.assertIn("connection_config", serializer.errors)

    def test_xprinter_network_is_remotely_testable(self):
        serializer = PrinterProfileSerializer(
            data=printer_payload(
                connection_type="NETWORK",
                connection_config={"host": "192.168.1.50", "port": 9100, "cut": True},
            )
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(serializer.validated_data["connection_config"]["host"], "192.168.1.50")

    def test_connection_config_rejects_secrets(self):
        serializer = PrinterProfileSerializer(
            data=printer_payload(connection_config={"system_printer_name": "XP-80", "token": "secret"})
        )
        self.assertFalse(serializer.is_valid())
        self.assertIn("connection_config", serializer.errors)

    def test_connection_config_normalizes_orientation(self):
        serializer = PrinterProfileSerializer(
            data=printer_payload(
                brand="HP",
                model="LaserJet P1102",
                capability="HTML",
                paper_width_mm=210,
                connection_config={"system_printer_name": "HP", "orientation": "landscape"},
            )
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(serializer.validated_data["connection_config"]["orientation"], "LANDSCAPE")
        invalid = PrinterProfileSerializer(
            data=printer_payload(
                brand="HP",
                model="LaserJet P1102",
                capability="HTML",
                paper_width_mm=210,
                connection_config={"system_printer_name": "HP", "orientation": "DIAGONAL"},
            )
        )
        self.assertFalse(invalid.is_valid())
        self.assertIn("connection_config", invalid.errors)

    def test_hp_p1102_rejects_network(self):
        serializer = PrinterProfileSerializer(
            data=printer_payload(
                brand="HP",
                model="LaserJet P1102",
                capability="HTML",
                paper_width_mm=210,
                connection_type="NETWORK",
                connection_config={"host": "192.168.1.50", "port": 9100},
            )
        )
        self.assertFalse(serializer.is_valid())
        self.assertIn("connection_type", serializer.errors)

    def test_hp_p1102w_accepts_network(self):
        serializer = PrinterProfileSerializer(
            data=printer_payload(
                brand="HP",
                model="LaserJet P1102w",
                capability="HTML",
                paper_width_mm=210,
                connection_type="NETWORK",
                connection_config={"host": "192.168.1.50", "port": 9100},
            )
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)

    def test_hp_rejects_escpos_and_bluetooth(self):
        escpos = PrinterProfileSerializer(
            data=printer_payload(
                brand="HP",
                model="LaserJet P1102",
                capability="ESC_POS",
                paper_width_mm=58,
                connection_type="USB",
            )
        )
        self.assertFalse(escpos.is_valid())
        self.assertIn("capability", escpos.errors)
        bluetooth = PrinterProfileSerializer(
            data=printer_payload(
                brand="HP",
                model="LaserJet P1102w",
                capability="HTML",
                paper_width_mm=210,
                connection_type="BLUETOOTH",
                connection_config={"system_printer_name": "HP"},
            )
        )
        self.assertFalse(bluetooth.is_valid())
        self.assertIn("connection_type", bluetooth.errors)

    def test_xprinter_bluetooth_requires_reference(self):
        missing = PrinterProfileSerializer(data=printer_payload(connection_type="BLUETOOTH"))
        self.assertFalse(missing.is_valid())
        self.assertIn("connection_config", missing.errors)
        valid = PrinterProfileSerializer(
            data=printer_payload(
                connection_type="BLUETOOTH",
                connection_config={"bluetooth_address": "00:11:22:33:44:55"},
            )
        )
        self.assertTrue(valid.is_valid(), valid.errors)

    def test_family_and_transport_helpers(self):
        printer = PrinterProfile(
            brand="HP",
            model="LaserJet P1102",
            connection_type="NETWORK",
            capability="HTML",
            paper_width_mm=210,
        )
        self.assertEqual(printer_family(printer), "HP")
        self.assertFalse(printer_supports_network_escpos(printer))
        xprinter = PrinterProfile(
            brand="Xprinter",
            model="XP-80",
            connection_type="NETWORK",
            capability="ESC_POS",
            paper_width_mm=80,
        )
        self.assertEqual(printer_family(xprinter), "XPRINTER")
        self.assertTrue(printer_supports_network_escpos(xprinter))


class PrintJobServiceTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.user = user_model.objects.create_user(
            telephone="+221770000001",
            password="test-pass",
            role="fournisseur",
        )
        self.fournisseur = Fournisseur.objects.create(
            utilisateur=self.user,
            nom_entreprise="Boutique Test",
            adresse="Dakar",
            telephone="+221770000001",
        )
        self.vente = Vente.objects.create(
            fournisseur=self.fournisseur,
            montant_total=Decimal("2500"),
            montant_paye=Decimal("1000"),
            reste_a_payer=Decimal("1500"),
        )
        self.facture = Facture.objects.create(
            vente=self.vente,
            numero="FAC-TEST-001",
            nom_commerce="Boutique Test",
            fournisseur_adresse="Dakar",
            fournisseur_telephone="+221770000001",
            client_nom="Awa Traoré",
            montant_total=Decimal("2500"),
            montant_paye=Decimal("1000"),
            reste_a_payer=Decimal("1500"),
            lignes=[
                {
                    "nom_produit": "Riz 5 kg",
                    "description": "Sac",
                    "unite_nom": "pcs",
                    "quantite": "2",
                    "prix_unitaire": "1250",
                    "remise": "0",
                    "sous_total": "2500",
                }
            ],
        )
        self.printer = PrinterProfile.objects.create(
            fournisseur=self.fournisseur,
            name="Xprinter réseau",
            brand="Xprinter",
            model="XP-80",
            connection_type="NETWORK",
            capability="ESC_POS",
            paper_width_mm=80,
            connection_config={"host": "192.168.1.50", "port": 9100, "cut": True},
        )

    def _create_job(self, client_request_id="req-1"):
        job, _ = create_print_job(
            fournisseur=self.fournisseur,
            user=self.user,
            data={
                "document_type": "INVOICE",
                "document_id": self.facture.id,
                "printer": self.printer.id,
                "copies": 1,
                "client_request_id": client_request_id,
            },
        )
        return job

    def test_create_job_is_idempotent_and_does_not_modify_financials(self):
        job1, created1 = create_print_job(
            fournisseur=self.fournisseur,
            user=self.user,
            data={
                "document_type": "INVOICE",
                "document_id": self.facture.id,
                "printer": self.printer.id,
                "client_request_id": "req-idem",
            },
        )
        job2, created2 = create_print_job(
            fournisseur=self.fournisseur,
            user=self.user,
            data={
                "document_type": "INVOICE",
                "document_id": self.facture.id,
                "printer": self.printer.id,
                "client_request_id": "req-idem",
            },
        )
        self.assertTrue(created1)
        self.assertFalse(created2)
        self.assertEqual(job1.id, job2.id)
        self.assertEqual(PrintJob.objects.count(), 1)
        self.vente.refresh_from_db()
        self.assertEqual(self.vente.montant_total, Decimal("2500"))
        self.assertEqual(self.vente.montant_paye, Decimal("1000"))
        self.assertEqual(self.vente.reste_a_payer, Decimal("1500"))

    @mock.patch("apps.printing.services.send_network_bytes")
    def test_transmit_marks_sent_and_updates_last_seen(self, send_mock):
        send_mock.return_value = {
            "host": "192.168.1.50",
            "port": 9100,
            "bytes": 512,
            "latency_ms": 12.5,
        }
        job = self._create_job()
        result = transmit_print_job(job=job, user=self.user)
        self.assertEqual(result.status, PrintJob.Status.SENT)
        self.assertIsNotNone(result.acknowledged_at)
        self.assertEqual(PrintHistory.objects.filter(job=job, status="SENT").count(), 1)
        self.printer.refresh_from_db()
        self.assertIsNotNone(self.printer.last_seen_at)
        send_mock.assert_called_once()
        sent_bytes = send_mock.call_args.args[1]
        self.assertIn(b"\x1bt\x13", sent_bytes)

    @mock.patch("apps.printing.services.send_network_bytes", side_effect=OSError("connexion refusée"))
    def test_transmit_failure_marks_failed_and_raises(self, _send_mock):
        job = self._create_job()
        with self.assertRaises(PrintTransportError):
            transmit_print_job(job=job, user=self.user)
        job.refresh_from_db()
        self.assertEqual(job.status, PrintJob.Status.FAILED)
        self.assertIn("connexion refusée", job.error_message)
        self.assertEqual(PrintHistory.objects.filter(job=job, status="FAILED").count(), 1)

    def _media_box(self, pdf):
        match = re.search(rb"/MediaBox\s*\[\s*0\s+0\s+([0-9.]+)\s+([0-9.]+)\s*\]", pdf)
        self.assertIsNotNone(match, "MediaBox introuvable")
        return tuple(float(v) for v in match.groups())

    def test_pdf_a4_portrait_and_landscape_real_dimensions(self):
        portrait = generer_pdf_facture(self.facture, orientation="PORTRAIT", paper_format="A4")
        landscape_pdf = generer_pdf_facture(self.facture, orientation="LANDSCAPE", paper_format="A4")
        self.assertAlmostEqual(self._media_box(portrait)[0], 595.28, places=1)
        self.assertAlmostEqual(self._media_box(portrait)[1], 841.89, places=1)
        self.assertAlmostEqual(self._media_box(landscape_pdf)[0], 841.89, places=1)
        self.assertAlmostEqual(self._media_box(landscape_pdf)[1], 595.28, places=1)
        self.assertNotRegex(portrait + landscape_pdf, rb"/Rotate\s+(90|180|270)")

    def test_pdf_a5_always_portrait_and_a6_real_dimensions(self):
        cases = {
            ("A5", "PORTRAIT"): (419.53, 595.28),
            # L'A5 reste en portrait même si le paysage est demandé.
            ("A5", "LANDSCAPE"): (419.53, 595.28),
            ("A6", "PORTRAIT"): (297.64, 419.53),
            ("A6", "LANDSCAPE"): (419.53, 297.64),
        }
        for (paper, orientation), expected in cases.items():
            pdf = generer_pdf_facture(self.facture, orientation=orientation, paper_format=paper)
            width, height = self._media_box(pdf)
            self.assertAlmostEqual(width, expected[0], places=1, msg=f"{paper} {orientation} width")
            self.assertAlmostEqual(height, expected[1], places=1, msg=f"{paper} {orientation} height")
            self.assertNotRegex(pdf, rb"/Rotate\s+(90|180|270)")

    def test_pdf_safe_margin_matches_html_formula(self):
        # A4: marge configurée + 6 mm sécurité, bornée 8-16.
        self.assertEqual(_safe_margin_mm(4, "A4"), 10)
        self.assertEqual(_safe_margin_mm(12, "A4"), 16)
        self.assertEqual(_safe_margin_mm(0, "A4"), 10)
        self.assertEqual(_safe_margin_mm(30, "A4"), 16)
        self.assertEqual(_safe_margin_mm(None, "A4"), 10)
        # A5/A6 bornes compactes.
        self.assertEqual(_safe_margin_mm(8, "A5"), 8)
        self.assertEqual(_safe_margin_mm(2, "A6"), 4)

    def test_a5_columns_fit_content_width(self):
        lignes = [
            {
                "nom_produit": "Désignation très longue avec plusieurs mots pour forcer le retour à la ligne",
                "description": "Détail complémentaire particulièrement long pour contrôler la largeur",
                "quantite": "1",
                "prix_unitaire": "999999999999",
                "sous_total": "999999999999",
            }
            for _ in range(10)
        ]
        for content_width in (120, 124, 132, 182):
            items = _items_columns_mm(content_width, "A5", lignes, "XOF", 8.2)
            totals = _totals_columns_mm(
                content_width,
                "A5",
                ["999999999999", "999999999998", "1"],
                "XOF",
                7.5,
            )
            self.assertAlmostEqual(sum(items), content_width, places=2)
            self.assertAlmostEqual(sum(totals), content_width, places=2)
            self.assertGreaterEqual(items[1], 29)
            self.assertGreaterEqual(items[2], 18)
            self.assertGreaterEqual(items[3], 20)
            self.assertTrue(all(width > 0 for width in items))
            self.assertTrue(all(width > 0 for width in totals))

    def test_pdf_a5_line_counts_long_text_and_high_amounts(self):
        for count in (2, 5, 10, 35):
            self.facture.lignes = [
                {
                    "nom_produit": f"Article {index} avec une désignation très longue et détaillée",
                    "description": "Description complémentaire destinée à vérifier le retour à la ligne",
                    "quantite": "1",
                    "prix_unitaire": "999999999999",
                    "sous_total": "999999999999",
                }
                for index in range(count)
            ]
            self.facture.montant_total = Decimal("999999999999")
            self.facture.montant_paye = Decimal("500000000000")
            self.facture.reste_a_payer = Decimal("499999999999")
            pdf = generer_pdf_facture(self.facture, orientation="PORTRAIT", paper_format="A5")
            width, height = self._media_box(pdf)
            self.assertAlmostEqual(width, 419.53, places=1)
            self.assertAlmostEqual(height, 595.28, places=1)
            self.assertNotRegex(pdf, rb"/Rotate\s+(90|180|270)")
            page_count = len(re.findall(rb"/Type\s*/Page\b", pdf))
            self.assertGreaterEqual(page_count, 1)
            if count == 35:
                self.assertGreaterEqual(page_count, 2)

    def test_pdf_defaults_to_a4_portrait(self):
        pdf = generer_pdf_facture(self.facture)
        width, height = self._media_box(pdf)
        self.assertAlmostEqual(width, 595.28, places=1)
        self.assertAlmostEqual(height, 841.89, places=1)
        self.assertNotRegex(pdf, rb"/Rotate\s+90")

    def test_transmit_rejects_non_network_printer(self):
        usb_printer = PrinterProfile.objects.create(
            fournisseur=self.fournisseur,
            name="Xprinter USB",
            brand="Xprinter",
            model="XP-58",
            connection_type="USB",
            capability="ESC_POS",
            paper_width_mm=58,
            connection_config={"system_printer_name": "XP-58"},
        )
        job = PrintJob.objects.create(
            fournisseur=self.fournisseur,
            printer=usb_printer,
            document_type=PrintJob.DocumentType.INVOICE,
            document_id=self.facture.id,
            document_number=self.facture.numero,
            status=PrintJob.Status.PENDING,
            payload_snapshot={},
        )
        with self.assertRaises(ValidationError):
            transmit_print_job(job=job, user=self.user)
