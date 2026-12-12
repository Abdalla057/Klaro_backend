from decimal import Decimal, InvalidOperation
from io import BytesIO

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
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


# Marge de sécurité intrinsèque identique au rendu HTML (invoiceTemplate.ts).
A4_SAFETY_MM = 6


def _safe_margin_mm(margin_mm):
    try:
        configured = float(margin_mm)
    except (TypeError, ValueError):
        configured = 4.0
    if configured <= 0:
        configured = 4.0
    return min(16.0, max(8.0, configured + A4_SAFETY_MM))


def _draw_page_chrome(canvas, doc, *, document_number, footer_text, title):
    """En-tête courant (pages 2+) et pied de page sur chaque page.

    Le pied de page est dessiné dans la marge basse : il occupe donc bien
    l'extrémité opposée à l'en-tête sur l'axe des 210 mm de la feuille A4.
    """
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


def generer_pdf_facture(facture, orientation="LANDSCAPE", margin_mm=4):
    """Construit le PDF A4 d'une facture commerciale et retourne ses octets.

    Le modèle documentaire A4 de KLARO utilise une page de 297 x 210 mm :
    l'axe de 210 mm porte l'en-tête (haut) et le pied de page (bas), tandis que
    les articles se répartissent sur toute la longueur de 297 mm. Le paramètre
    ``orientation`` reste accepté pour compatibilité (A5/portrait explicite).

    ``margin_mm`` provient des réglages d'impression : la marge effective est
    calculée avec la même formule que le rendu HTML (marge configurée + 6 mm de
    sécurité, bornée entre 8 et 16 mm) afin que le PDF et l'impression physique
    partagent exactement les mêmes dimensions et marges.
    """
    vente = facture.vente
    devise = facture.devise or "XOF"
    normalized = str(orientation or "LANDSCAPE").upper()
    pagesize = A4 if normalized == "PORTRAIT" else landscape(A4)
    margin = _safe_margin_mm(margin_mm) * mm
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
    style_titre = ParagraphStyle(
        "TitreFacture",
        parent=styles["Title"],
        fontSize=19,
        leading=22,
        textColor=colors.HexColor("#0F172A"),
        spaceAfter=2,
    )
    style_sous_titre = ParagraphStyle(
        "SousTitreFacture",
        parent=styles["Normal"],
        fontSize=8.5,
        leading=11,
        textColor=colors.HexColor("#475569"),
    )
    style_section = ParagraphStyle(
        "SectionFacture",
        parent=styles["Heading3"],
        fontSize=10.5,
        leading=13,
        textColor=colors.HexColor("#0F172A"),
        spaceBefore=6,
        spaceAfter=3,
    )
    style_cellule = ParagraphStyle(
        "CelluleFacture",
        parent=styles["Normal"],
        fontSize=8.5,
        leading=10.5,
    )
    style_cellule_droite = ParagraphStyle(
        "CelluleFactureDroite",
        parent=style_cellule,
        alignment=2,
    )

    document_number = _texte(facture.numero)
    title = f"Facture {document_number} - {_texte(facture.nom_commerce)}"
    footer_text = "Merci pour votre confiance. Document généré par KLARO."

    elements = [
        Paragraph("FACTURE", style_titre),
        Paragraph(
            f"Numéro : <b>{document_number}</b> — "
            f"Émise le {facture.date_emission:%d/%m/%Y à %H:%M}",
            style_sous_titre,
        ),
        Spacer(1, 6),
    ]

    entete = Table(
        [
            [
                Paragraph(
                    f"<b>{_texte(facture.nom_commerce)}</b><br/>"
                    f"{_texte(facture.fournisseur_adresse)}<br/>"
                    f"Tél. : {_texte(facture.fournisseur_telephone)}",
                    style_cellule,
                ),
                Paragraph(
                    f"<b>Client</b><br/>"
                    f"{_texte(facture.client_nom)}<br/>"
                    f"{_texte(facture.client_adresse)}<br/>"
                    f"Tél. : {_texte(facture.client_telephone)}",
                    style_cellule,
                ),
            ]
        ],
        colWidths=[content_width / 2, content_width / 2],
    )
    entete.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F8FAFC")),
                ("LEFTPADDING", (0, 0), (-1, -1), 7),
                ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    elements.append(entete)
    elements.append(Paragraph("Détail des articles", style_section))

    lignes = facture.lignes or []
    donnees = [["Article", "Unité", "Qté", "Prix unitaire", "Remise", "Sous-total"]]
    for ligne in lignes:
        nom = _texte(ligne.get("nom_produit") or ligne.get("description") or "Article")
        desc = _texte(ligne.get("description"))
        if desc and desc != nom:
            nom = f"{nom}<br/><font size=7 color='#64748B'>{desc}</font>"
        donnees.append(
            [
                Paragraph(nom, style_cellule),
                Paragraph(_texte(ligne.get("unite_nom") or "-"), style_cellule),
                Paragraph(_texte(ligne.get("quantite")), style_cellule_droite),
                Paragraph(_montant(ligne.get("prix_unitaire"), devise), style_cellule_droite),
                Paragraph(_montant(ligne.get("remise") or 0, devise), style_cellule_droite),
                Paragraph(_montant(ligne.get("sous_total"), devise), style_cellule_droite),
            ]
        )

    tableau = Table(
        donnees,
        colWidths=[
            content_width * ratio
            for ratio in (56 / 174, 18 / 174, 14 / 174, 30 / 174, 24 / 174, 32 / 174)
        ],
        repeatRows=1,
    )
    tableau.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0F172A")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, 0), 8),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
                ("LEFTPADDING", (0, 0), (-1, -1), 5),
                ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                ("TOPPADDING", (0, 0), (-1, -1), 3.5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
            ]
        )
    )
    elements.append(tableau)
    elements.append(Spacer(1, 6))

    modes = ", ".join(facture.modes_paiement or [])

    totaux = Table(
        [
            ["Montant total", _montant(facture.montant_total, devise)],
            ["Montant payé à l'émission", _montant(facture.montant_paye, devise)],
            ["Reste à payer à l'émission", _montant(facture.reste_a_payer, devise)],
            ["Mode(s) de paiement", modes],
        ],
        colWidths=[content_width * (110 / 174), content_width * (64 / 174)],
        hAlign="RIGHT",
    )
    totaux.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
                ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 9),
                ("ALIGN", (1, 0), (1, -1), "RIGHT"),
                ("LINEBELOW", (0, 0), (-1, -2), 0.4, colors.HexColor("#E2E8F0")),
                ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#F8FAFC")),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    elements.append(KeepTogether([totaux]))
    elements.append(Spacer(1, 8))
    elements.append(Paragraph("Situation actuelle de la vente", style_section))
    situation = Table(
        [
            ["Statut", vente.get_statut_display()],
            ["Montant payé", _montant(vente.montant_paye, devise)],
            ["Reste à payer", _montant(vente.reste_a_payer, devise)],
            ["Dernier mode de paiement", vente.get_mode_paiement_display()],
        ],
        colWidths=[content_width * (110 / 174), content_width * (64 / 174)],
        hAlign="RIGHT",
    )
    situation.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 9),
                ("ALIGN", (1, 0), (1, -1), "RIGHT"),
                ("LINEBELOW", (0, 0), (-1, -2), 0.4, colors.HexColor("#E2E8F0")),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    elements.append(KeepTogether([situation]))
    elements.append(Spacer(1, 10))
    elements.append(
        Paragraph(
            "Cette facture a été générée automatiquement à la validation de la "
            "vente. Les informations commerciales sont figées à l'émission ; "
            "les paiements ultérieurs sont enregistrés séparément.",
            style_sous_titre,
        )
    )
    elements.append(Spacer(1, 16))
    signature = Table(
        [["Signature et cachet", ""]],
        colWidths=[content_width * 0.55, content_width * 0.45],
        hAlign="RIGHT",
    )
    signature.setStyle(
        TableStyle(
            [
                ("LINEABOVE", (0, 0), (0, 0), 0.5, colors.HexColor("#94A3B8")),
                ("TOPPADDING", (0, 0), (0, 0), 4),
                ("BOTTOMPADDING", (0, 0), (0, 0), 4),
                ("FONTSIZE", (0, 0), (0, 0), 8),
                ("TEXTCOLOR", (0, 0), (0, 0), colors.HexColor("#475569")),
                ("ALIGN", (0, 0), (0, 0), "RIGHT"),
            ]
        )
    )
    elements.append(KeepTogether([signature]))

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
