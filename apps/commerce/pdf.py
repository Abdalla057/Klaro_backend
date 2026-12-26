from decimal import Decimal, InvalidOperation
from io import BytesIO

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, A5, A6, landscape, portrait
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.platypus import (
    KeepTogether,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)


def _montant(valeur, devise="XOF"):
    try:
        nombre = Decimal(str(valeur))
    except (InvalidOperation, TypeError, ValueError):
        return f"0 {devise}"
    return f"{nombre:,.0f} {devise}".replace(",", " ")


def _texte(valeur):
    return "" if valeur is None else str(valeur)


def _quantite(valeur):
    """Formate une quantité à la française (espace milliers, virgule décimale)."""
    try:
        nombre = Decimal(str(valeur))
    except (InvalidOperation, TypeError, ValueError):
        return "0"
    texte = format(nombre.normalize(), "f")
    entier, _, decimales = texte.partition(".")
    entier = f"{int(entier):,}".replace(",", " ")
    return f"{entier},{decimales}" if decimales else entier


def _total_articles(lignes):
    total = Decimal("0")
    for ligne in lignes:
        try:
            total += Decimal(str(ligne.get("quantite") or "0"))
        except (InvalidOperation, TypeError, ValueError):
            continue
    return _quantite(total)


def _numero_compte(facture):
    client_id = getattr(facture.vente, "client_id", None)
    if not client_id:
        return "-"
    return f"CL-{int(client_id):06d}"


def _printing_settings(facture):
    try:
        from apps.printing.models import PrintingSettings

        fournisseur_id = facture.vente.fournisseur_id
        return PrintingSettings.objects.filter(fournisseur_id=fournisseur_id).first()
    except Exception:  # pragma: no cover - défensif (app printing absente)
        return None


# Marge de sécurité intrinsèque identique au rendu HTML (invoiceTemplate.ts).
A4_SAFETY_MM = 6


def _safe_margin_mm(margin_mm, paper_format="A4"):
    paper = str(paper_format or "A4").upper()
    default = 4.0 if paper == "A4" else 8.0 if paper == "A5" else 5.0
    try:
        configured = float(margin_mm)
    except (TypeError, ValueError):
        configured = default
    if configured <= 0:
        configured = default
    if paper == "A4":
        return min(16.0, max(8.0, configured + A4_SAFETY_MM))
    if paper == "A6":
        return min(10.0, max(4.0, configured))
    return min(14.0, max(6.0, configured))


def _clamp(value, lower, upper):
    return min(max(value, lower), upper)


def _monetary_width_mm(values, devise, font_size, minimum, maximum, padding_mm=2.4):
    largest = 0.0
    for value in values:
        largest = max(largest, stringWidth(_montant(value, devise), "Helvetica", font_size) / mm)
    return _clamp(largest + padding_mm * 2 + 1, minimum, maximum)


def _items_columns_mm(content_width_mm, paper, lignes, devise, font_size):
    if paper != "A5":
        return [content_width_mm * ratio for ratio in (11 / 100, 53 / 100, 17 / 100, 19 / 100)]
    lignes = lignes or []
    price_width = _monetary_width_mm(
        [ligne.get("prix_unitaire") for ligne in lignes], devise, font_size, 20, 32
    )
    line_total_width = _monetary_width_mm(
        [ligne.get("sous_total") for ligne in lignes], devise, font_size, 22, 34
    )
    qty_width = _clamp(content_width_mm * 0.075, 8, 11)
    min_name_width = max(34, content_width_mm * 0.3)
    if qty_width + price_width + line_total_width + min_name_width > content_width_mm:
        scale = (content_width_mm - min_name_width - qty_width) / (price_width + line_total_width)
        price_width *= scale
        line_total_width *= scale
    name_width = content_width_mm - qty_width - price_width - line_total_width
    return [qty_width, name_width, price_width, line_total_width]


def _totals_columns_mm(content_width_mm, paper, amounts, devise, font_size):
    if paper != "A5" or content_width_mm > 150:
        return [content_width_mm * ratio for ratio in (18 / 100, 27 / 100, 27 / 100, 28 / 100)]
    widths = [_monetary_width_mm([amount], devise, font_size, 22, 36, 3) for amount in amounts]
    first_width = _clamp(content_width_mm * 0.17, 18, 24)
    available_width = content_width_mm - first_width
    amounts_width = sum(widths)
    if amounts_width > available_width:
        scale = available_width / amounts_width
        widths = [width * scale for width in widths]
    else:
        extra_width = available_width - amounts_width
        headroom = [36 - width for width in widths]
        capacity = sum(headroom)
        if capacity > 0:
            addition = min(extra_width, capacity)
            widths = [
                width + addition * space / capacity
                for width, space in zip(widths, headroom)
            ]
    first_width = content_width_mm - sum(widths)
    return [first_width, *widths]


def _page_size_for(paper_format="A4", orientation="PORTRAIT"):
    paper = str(paper_format or "A4").upper()
    # Une facture A5 est toujours en portrait : 148 mm de large x 210 mm de haut.
    normalized = "PORTRAIT" if paper == "A5" else str(orientation or "PORTRAIT").upper()
    base = A4
    if paper == "A5":
        base = A5
    elif paper == "A6":
        base = A6
    return landscape(base) if normalized == "LANDSCAPE" else portrait(base)


def _draw_page_chrome(canvas, doc, *, document_number, footer_text, title):
    """Bandeau de continuité (pages 2+) et pied de page sur chaque page."""
    canvas.saveState()
    page_width, page_height = doc.pagesize
    left = doc.leftMargin
    right = page_width - doc.rightMargin

    if doc.page > 1:
        canvas.setFillColor(colors.HexColor("#475569"))
        canvas.setFont("Helvetica-Bold", 8)
        canvas.drawString(left, page_height - doc.topMargin + 5 * mm, title)

    footer_y = max(6 * mm, doc.bottomMargin - 9 * mm)
    canvas.setStrokeColor(colors.HexColor("#CBD5E1"))
    canvas.setLineWidth(0.4)
    canvas.line(left, footer_y + 6 * mm, right, footer_y + 6 * mm)
    canvas.setFillColor(colors.HexColor("#475569"))
    canvas.setFont("Helvetica", 7.5)
    canvas.drawString(left, footer_y, footer_text)
    canvas.drawRightString(right, footer_y, f"Page {doc.page} - {document_number}")
    canvas.restoreState()


def generer_pdf_facture(facture, orientation="PORTRAIT", margin_mm=4, paper_format=None):
    """Construit le PDF documentaire (A4/A5/A6) d'une facture et retourne ses octets.

    - A4: modèle KLARO portrait 210x297 (header/footer sur largeur, lignes verticales).
    - A5: toujours portrait 148x210, quelle que soit l'orientation demandée.
    - A6: portrait ou paysage selon l'orientation demandée.
    Les marges sont alignées avec le rendu HTML pour éviter les coupes.
    """
    vente = facture.vente
    devise = facture.devise or "XOF"
    settings = _printing_settings(facture)
    paper = str(paper_format or (getattr(settings, "paper_format", None) or "A4")).upper()
    if paper not in {"A4", "A5", "A6"}:
        paper = "A4"
    normalized = str(orientation or "PORTRAIT").upper()
    if normalized not in {"PORTRAIT", "LANDSCAPE"}:
        normalized = "PORTRAIT"
    pagesize = _page_size_for(paper, normalized)
    margin = _safe_margin_mm(margin_mm, paper) * mm
    content_width = pagesize[0] - (margin * 2)
    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=pagesize,
        leftMargin=margin,
        rightMargin=margin,
        topMargin=margin,
        bottomMargin=margin,
        title=f"Facture {facture.numero}",
        author=facture.nom_commerce,
    )

    styles = getSampleStyleSheet()
    base_font = 13 if paper == "A4" else 10.5 if paper == "A5" else 9
    small_font = 8.2 if paper in {"A4", "A5"} else 7.2
    label_font = 7.5 if paper in {"A4", "A5"} else 6.8
    number_font = 13 if paper == "A4" else 11 if paper == "A5" else 9.5
    row_pad = 4 if paper == "A4" else 3 if paper == "A5" else 2.2
    style_brand = ParagraphStyle(
        "MarqueFacture",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=base_font + 2,
        leading=base_font + 4,
        textColor=colors.HexColor("#0F172A"),
    )
    style_activity = ParagraphStyle(
        "ActiviteFacture",
        parent=styles["Normal"],
        fontName="Helvetica-Oblique",
        fontSize=small_font,
        leading=small_font + 2.2,
        textColor=colors.HexColor("#334155"),
    )
    style_seller = ParagraphStyle(
        "VendeurFacture",
        parent=styles["Normal"],
        fontSize=small_font,
        leading=small_font + 2.4,
        textColor=colors.HexColor("#334155"),
    )
    style_client_label = ParagraphStyle(
        "ClientLabelFacture",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=label_font,
        leading=label_font + 2,
        textColor=colors.HexColor("#475569"),
    )
    style_client_value = ParagraphStyle(
        "ClientValueFacture",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=small_font,
        leading=small_font + 2.2,
        textColor=colors.HexColor("#0F172A"),
    )
    style_invoice_number = ParagraphStyle(
        "NumeroFacture",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=number_font,
        leading=number_font + 3,
        alignment=1,
        textColor=colors.HexColor("#0F172A"),
    )
    style_cellule = ParagraphStyle(
        "CelluleFacture",
        parent=styles["Normal"],
        fontSize=small_font,
        leading=small_font + 2.2,
    )
    style_cellule_droite = ParagraphStyle(
        "CelluleFactureDroite",
        parent=style_cellule,
        alignment=2,
    )
    style_cellule_centre = ParagraphStyle(
        "CelluleFactureCentre",
        parent=style_cellule,
        alignment=1,
    )
    style_visa = ParagraphStyle(
        "VisaFacture",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=label_font,
        leading=label_font + 2.5,
        textColor=colors.HexColor("#0F172A"),
    )
    style_entete_centre = ParagraphStyle(
        "EnteteFactureCentre",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=small_font,
        leading=small_font + 2,
        alignment=1,
        textColor=colors.HexColor("#0F172A"),
    )
    style_entete_gauche = ParagraphStyle(
        "EnteteFactureGauche",
        parent=style_entete_centre,
        alignment=0,
    )
    style_entete_droite = ParagraphStyle(
        "EnteteFactureDroite",
        parent=style_entete_centre,
        alignment=2,
    )
    style_entete_petit = ParagraphStyle(
        "EnteteFacturePetit",
        parent=style_entete_centre,
        fontSize=label_font,
        leading=label_font + 2,
    )

    document_number = _texte(facture.numero)
    title = f"Facture {document_number} - {_texte(facture.nom_commerce)}"
    footer_text = "Merci pour votre confiance. Document généré par KLARO."
    date_emission = facture.date_emission

    activity = _texte(getattr(settings, "company_activity", "") if settings else "")
    rc = _texte(getattr(settings, "company_rc", "") if settings else "")
    ninea = _texte(getattr(settings, "company_ninea", "") if settings else "")
    email = _texte(getattr(settings, "company_email", "") if settings else "")

    seller_lines = [f"<b>{_texte(facture.nom_commerce)}</b>"]
    if activity:
        seller_lines.append(f"<i>{activity}</i>")
    if facture.fournisseur_adresse:
        seller_lines.append(_texte(facture.fournisseur_adresse))
    if rc:
        seller_lines.append(f"RC : {rc}")
    if ninea:
        seller_lines.append(f"NINEA : {ninea}")
    if facture.fournisseur_telephone:
        seller_lines.append(f"Tél. : {_texte(facture.fournisseur_telephone)}")
    if email:
        seller_lines.append(email)
    seller_paragraph = Paragraph("<br/>".join(seller_lines), style_seller)

    client_rows = [
        [Paragraph("Date", style_client_label), Paragraph(date_emission.strftime("%d/%m/%Y"), style_client_value)],
        [Paragraph("Heure", style_client_label), Paragraph(date_emission.strftime("%H:%M"), style_client_value)],
        [Paragraph("Nom", style_client_label), Paragraph(_texte(facture.client_nom) or "-", style_client_value)],
        [Paragraph("N° compte", style_client_label), Paragraph(_numero_compte(facture), style_client_value)],
        [Paragraph("Téléphone", style_client_label), Paragraph(_texte(facture.client_telephone) or "-", style_client_value)],
    ]
    client_title = Paragraph(
        "<b>CLIENT</b>",
        ParagraphStyle(
            "ClientTitreFacture",
            parent=styles["Normal"],
            fontName="Helvetica-Bold",
            fontSize=8,
            leading=11,
            textColor=colors.HexColor("#0F172A"),
            spaceAfter=2,
        ),
    )
    client_inner_width = content_width * 0.38 - 12 * mm
    client_table = Table(
        client_rows,
        colWidths=[client_inner_width * 0.34, client_inner_width * 0.66],
        hAlign="LEFT",
    )
    client_table.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 1),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
            ]
        )
    )
    client_box = Table(
        [[client_title], [client_table]],
        colWidths=[content_width * 0.38],
    )
    client_box.setStyle(
        TableStyle(
            [
                ("BOX", (0, 0), (-1, -1), 0.8, colors.HexColor("#0F172A")),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LINEBELOW", (0, 0), (0, 0), 0.4, colors.HexColor("#94A3B8")),
            ]
        )
    )

    entete = Table(
        [[seller_paragraph, client_box]],
        colWidths=[content_width * 0.62 - 4 * mm, content_width * 0.38],
    )
    entete.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (0, 0), 0),
                ("RIGHTPADDING", (0, 0), (0, 0), 0),
                ("LEFTPADDING", (1, 0), (1, 0), 0),
                ("RIGHTPADDING", (1, 0), (1, 0), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ]
        )
    )

    numero = Table(
        [[Paragraph(f"FACTURE N° {document_number}", style_invoice_number)]],
        colWidths=[content_width],
    )
    numero.setStyle(
        TableStyle(
            [
                ("LINEABOVE", (0, 0), (-1, -1), 1, colors.HexColor("#0F172A")),
                ("LINEBELOW", (0, 0), (-1, -1), 1, colors.HexColor("#0F172A")),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )

    elements = [
        entete,
        Spacer(1, 8),
        numero,
        Spacer(1, 8),
    ]

    lignes = facture.lignes or []
    donnees = [
        [
            Paragraph("Qtés", style_entete_centre),
            Paragraph("Désignation", style_entete_gauche),
            Paragraph("P unitaire", style_entete_droite),
            Paragraph("Montant TTC", style_entete_droite),
        ]
    ]
    for ligne in lignes:
        nom = _texte(ligne.get("nom_produit") or ligne.get("description") or "Article")
        desc = _texte(ligne.get("description"))
        if desc and desc != nom:
            nom = f"{nom}<br/><font size=7 color='#64748B'>{desc}</font>"
        donnees.append(
            [
                Paragraph(_quantite(ligne.get("quantite")), style_cellule_centre),
                Paragraph(nom, style_cellule),
                Paragraph(_montant(ligne.get("prix_unitaire"), devise), style_cellule_droite),
                Paragraph(_montant(ligne.get("sous_total"), devise), style_cellule_droite),
            ]
        )

    tableau = Table(
        donnees,
        colWidths=[width * mm for width in _items_columns_mm(content_width / mm, paper, lignes, devise, small_font)],
        repeatRows=1,
    )
    tableau.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E2E8F0")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#0F172A")),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, 0), small_font),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#64748B")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 4 if paper != "A6" else 2.5),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4 if paper != "A6" else 2.5),
                ("TOPPADDING", (0, 0), (-1, -1), row_pad),
                ("BOTTOMPADDING", (0, 0), (-1, -1), row_pad),
            ]
        )
    )
    elements.append(tableau)
    elements.append(Spacer(1, 8))

    totaux = Table(
        [
            [
                Paragraph("TOTAL Articles", style_entete_petit),
                Paragraph("TOTAL", style_entete_petit),
                Paragraph("ACOMPTE", style_entete_petit),
                Paragraph("NET À PAYER", style_entete_petit),
            ],
            [
                Paragraph(_total_articles(lignes), style_cellule_centre),
                Paragraph(_montant(facture.montant_total, devise), style_cellule_droite),
                Paragraph(_montant(facture.montant_paye, devise), style_cellule_droite),
                Paragraph(_montant(facture.reste_a_payer, devise), style_cellule_droite),
            ],
        ],
        colWidths=[
            width * mm
            for width in _totals_columns_mm(
                content_width / mm,
                paper,
                [facture.montant_total, facture.montant_paye, facture.reste_a_payer],
                devise,
                label_font,
            )
        ],
    )
    totaux.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E2E8F0")),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, 0), label_font),
                ("ALIGN", (0, 0), (-1, 0), "CENTER"),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#64748B")),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 4 if paper != "A6" else 2.5),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4 if paper != "A6" else 2.5),
                ("TOPPADDING", (0, 0), (-1, -1), row_pad),
                ("BOTTOMPADDING", (0, 0), (-1, -1), row_pad),
            ]
        )
    )
    elements.append(KeepTogether([totaux]))

    modes = ", ".join(m for m in (facture.modes_paiement or []) if m)
    if modes:
        elements.append(Spacer(1, 4))
        elements.append(Paragraph(f"Paiement : {_texte(modes)}", style_seller))

    elements.append(Spacer(1, 14))
    visa_height = 23 * mm if paper == "A4" else 18 * mm if paper == "A5" else 14 * mm
    visas = Table(
        [
            [Paragraph("VISA RESPONSABLE DEPOT", style_visa), Paragraph("VISA LIVREUR", style_visa), Paragraph("VISA CAISSIER", style_visa)],
        ],
        colWidths=[content_width / 3, content_width / 3, content_width / 3],
        rowHeights=[visa_height],
    )
    visas.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#64748B")),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    elements.append(KeepTogether([visas]))

    document.build(
        elements,
        onFirstPage=lambda canvas, doc: _draw_page_chrome(
            canvas, doc, document_number=document_number, footer_text=footer_text, title=title
        ),
        onLaterPages=lambda canvas, doc: _draw_page_chrome(
            canvas, doc, document_number=document_number, footer_text=footer_text, title=title
        ),
    )
    return buffer.getvalue()
