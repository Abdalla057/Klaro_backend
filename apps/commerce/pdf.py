from decimal import Decimal, InvalidOperation
from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, A5, A6, landscape, portrait
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen.canvas import Canvas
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


def _balisable(valeur):
    """Texte saisi, échappé pour un Paragraph ReportLab.

    Sans cela, ``<`` casse la génération et ``<img src=...>`` permettrait
    d'insérer un fichier du serveur dans la facture.
    """
    return escape(_texte(valeur))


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


def _nombre(valeur):
    return _montant(valeur, "").strip()


class _FactureA5:
    """Facture A5 en formulaire pleine page, identique à invoiceTemplate.ts.

    Les colonnes d'articles descendent jusqu'aux totaux, et totaux et visas
    restent en bas de la dernière feuille quel que soit le nombre d'articles.
    """

    LIGNE = 0.25 * mm
    RAYON = 2 * mm
    ENTETE = 7 * mm
    # Totaux (13), visas (22) et mentions (7) réservés en bas de feuille.
    BAS = 42 * mm
    BAS_SUITE = 5 * mm

    def __init__(self, facture, settings, margin):
        self.facture = facture
        self.settings = settings
        self.devise = facture.devise or "XOF"
        self.marge = margin
        self.largeur_page, self.hauteur_page = portrait(A5)
        self.largeur = self.largeur_page - 2 * margin
        self.lignes = facture.lignes or []
        self.colonnes = [
            largeur * mm
            for largeur in _items_columns_mm(self.largeur / mm, "A5", self.lignes, self.devise, 8.2)
        ]

    @staticmethod
    def _style(taille=8.2, police="Helvetica", alignement=0):
        # Un mot plus large que sa colonne est coupé au lieu de déborder.
        return ParagraphStyle(
            f"A5-{police}-{taille}-{alignement}",
            fontName=police,
            fontSize=taille,
            leading=taille * 1.25,
            alignment=alignement,
            splitLongWords=1,
        )

    def _cadre(self, x, haut, largeur, hauteur):
        self.canvas.roundRect(x, haut - hauteur, largeur, hauteur, self.RAYON)

    def _cadres(self, haut, hauteur, largeurs):
        x = self.marge
        for largeur in largeurs:
            self._cadre(x, haut, largeur, hauteur)
            x += largeur

    def _bloc(self, paragraphes, x, haut, largeur):
        """Dessine des paragraphes à la suite et retourne le bas du bloc."""
        for paragraphe in paragraphes:
            _, hauteur = paragraphe.wrap(largeur, self.hauteur_page)
            paragraphe.drawOn(self.canvas, x, haut - hauteur)
            haut -= hauteur
        return haut

    def _cellules(self, textes, style, haut, hauteur, largeurs):
        """Textes centrés verticalement dans une rangée de cellules."""
        x = self.marge
        for texte, largeur in zip(textes, largeurs):
            paragraphe = Paragraph(texte, style)
            _, prise = paragraphe.wrap(largeur - 2 * mm, hauteur)
            paragraphe.drawOn(self.canvas, x + mm, haut - (hauteur + prise) / 2)
            x += largeur

    def _vendeur(self):
        facture, settings = self.facture, self.settings
        lignes = [
            getattr(settings, "company_activity", ""),
            facture.fournisseur_adresse,
            ("RC : ", getattr(settings, "company_rc", "")),
            ("NINEA : ", getattr(settings, "company_ninea", "")),
            ("Tél : ", facture.fournisseur_telephone),
            getattr(settings, "company_email", ""),
        ]
        textes = []
        for ligne in lignes:
            prefixe, valeur = ligne if isinstance(ligne, tuple) else ("", ligne)
            if valeur:
                textes.append(f"{prefixe}{_balisable(valeur)}")
        return [
            Paragraph(_balisable(facture.nom_commerce), self._style(11.5, "Helvetica-BoldOblique", 1)),
            *(Paragraph(texte, self._style(8.2, "Helvetica-Oblique", 1)) for texte in textes),
        ]

    def _entete(self, page, pages):
        """Dessine le haut de feuille et retourne le haut du cadre des articles."""
        facture = self.facture
        haut = self.hauteur_page - self.marge
        largeur_client = self.largeur / 2
        x_client = self.marge + largeur_client
        interieur = largeur_client - 3 * mm

        client = [
            Paragraph("REF", self._style()),
            Spacer(1, 2 * mm),
            Paragraph(_balisable(facture.client_nom) or "Client", self._style(9, "Helvetica-BoldOblique")),
            Paragraph(f"Numéro compte : {_numero_compte(facture)}", self._style()),
        ]
        telephone = Paragraph(_balisable(facture.client_telephone), self._style())
        vendeur = self._vendeur()
        hauteur_client = sum(p.wrap(interieur, self.hauteur_page)[1] for p in client) + 14 * mm
        largeur_vendeur = self.largeur - largeur_client - 3 * mm
        hauteur_vendeur = sum(p.wrap(largeur_vendeur, self.hauteur_page)[1] for p in vendeur)
        hauteur = max(32 * mm, hauteur_client, hauteur_vendeur + mm)

        self._bloc(vendeur, self.marge, haut, largeur_vendeur)
        self._cadre(x_client, haut, largeur_client, hauteur)
        self.canvas.setFont("Helvetica", 8.2)
        self.canvas.drawString(
            x_client + 1.5 * mm, haut - 4 * mm, f"DATE : {facture.date_emission:%d/%m/%y}"
        )
        self.canvas.drawRightString(
            x_client + largeur_client - 1.5 * mm, haut - 4 * mm, f"HEURE : {facture.date_emission:%H:%M:%S}"
        )
        self._bloc(client, x_client + 1.5 * mm, haut - 5 * mm, interieur)
        self._bloc([telephone], x_client + 1.5 * mm, haut - hauteur + 5 * mm, interieur)

        haut -= hauteur + mm
        largeurs = [self.largeur * part for part in (0.19, 0.42, 0.39)]
        numero = f"N° {_balisable(facture.numero)}"
        if pages > 1:
            numero += f" (page {page}/{pages})"
        self._cadres(haut, 7 * mm, largeurs)
        self._cellules(
            ["FACTURE", numero, f"REF {_balisable(facture.vente.reference)}"],
            self._style(8.2, "Helvetica-Bold", 1),
            haut,
            7 * mm,
            largeurs,
        )
        return haut - 7.6 * mm

    def _rangees(self):
        """Cellules de chaque article, avec la hauteur de la rangée."""
        for ligne in self.lignes:
            nom = _balisable(ligne.get("nom_produit") or ligne.get("description") or "Article")
            description = _balisable(ligne.get("description"))
            if description and description != nom:
                nom = f"{nom}<br/><font size=7>{description}</font>"
            cellules = [
                Paragraph(_quantite(ligne.get("quantite")), self._style(alignement=1)),
                Paragraph(nom, self._style()),
                Paragraph(_nombre(ligne.get("prix_unitaire")), self._style(alignement=2)),
                Paragraph(_nombre(ligne.get("sous_total")), self._style(alignement=2)),
            ]
            hauteurs = [
                cellule.wrap(largeur - 2 * mm, self.hauteur_page)[1]
                for cellule, largeur in zip(cellules, self.colonnes)
            ]
            # Une désignation plus haute qu'une feuille continue sur la suivante.
            place = 80 * mm
            while hauteurs[1] > place:
                morceaux = cellules[1].split(self.colonnes[1] - 2 * mm, place)
                if len(morceaux) < 2:
                    break
                hauteur = max(morceaux[0].wrap(self.colonnes[1] - 2 * mm, place)[1], hauteurs[2], hauteurs[3])
                yield [cellules[0], morceaux[0], *cellules[2:]], hauteur + 2.6 * mm
                vide = Paragraph("", self._style())
                cellules = [vide, morceaux[1], vide, vide]
                hauteurs = [0, morceaux[1].wrap(self.colonnes[1] - 2 * mm, self.hauteur_page)[1], 0, 0]
            yield cellules, max(hauteurs) + 2.6 * mm

    @staticmethod
    def _repartir(rangees, place_suite, place_fin):
        """Répartit les rangées par feuille ; la dernière garde les totaux."""
        pages = []
        reste = list(rangees)
        while len(reste) > 1 and sum(hauteur for _, hauteur in reste) > place_fin:
            prises, utilise = 0, 0
            while prises < len(reste) - 1 and (
                prises == 0 or utilise + reste[prises][1] <= place_suite
            ):
                utilise += reste[prises][1]
                prises += 1
            pages.append(reste[:prises])
            reste = reste[prises:]
        pages.append(reste)
        return pages

    def _articles(self, rangees, haut, bas):
        self._cadres(haut, self.ENTETE, self.colonnes)
        self._cellules(
            ["Qté", "Désignation", "Px unitaire", "Montant TTC"],
            self._style(7.5, "Helvetica-Bold", 1),
            haut,
            self.ENTETE,
            self.colonnes,
        )
        haut -= self.ENTETE
        self._cadres(haut, haut - bas, self.colonnes)
        for cellules, hauteur in rangees:
            x = self.marge
            for cellule, largeur in zip(cellules, self.colonnes):
                _, prise = cellule.wrap(largeur - 2 * mm, self.hauteur_page)
                cellule.drawOn(self.canvas, x + mm, haut - 1.3 * mm - prise)
                x += largeur
            haut -= hauteur
            self.canvas.line(self.marge, haut, self.marge + self.largeur, haut)

    def _bas(self):
        facture, canvas = self.facture, self.canvas
        tiers = [self.largeur / 3] * 3
        gras = self._style(8.2, "Helvetica-Bold", 1)
        haut = self.marge + self.BAS - 2 * mm
        for textes in (
            ["TOTAL", "ACOMPTE", "NET À PAYER"],
            [
                _montant(valeur, self.devise)
                for valeur in (facture.montant_total, facture.montant_paye, facture.reste_a_payer)
            ],
        ):
            self._cadres(haut, 6 * mm, tiers)
            self._cellules(textes, gras, haut, 6 * mm, tiers)
            haut -= 6 * mm

        haut -= 2 * mm
        self._cadres(haut, 19 * mm, tiers)
        self._cellules(
            ["VISA RESPONSABLE DEPOT", "VISA LIVREUR", "VISA CAISSIER"],
            self._style(7, "Helvetica-Bold", 1),
            haut,
            4.5 * mm,
            tiers,
        )
        canvas.line(self.marge, haut - 4.5 * mm, self.marge + self.largeur, haut - 4.5 * mm)
        haut -= 19 * mm
        canvas.setFont("Helvetica-Oblique", 8.2)
        canvas.drawString(self.marge, haut - 4 * mm, "Arrêtée la présente facture à la somme de :")
        canvas.setFont("Helvetica-BoldOblique", 8.2)
        canvas.drawRightString(
            self.marge + self.largeur,
            haut - 5.5 * mm,
            "FACTURE À CRÉDIT" if facture.reste_a_payer > 0 else "FACTURE COMPTANT",
        )

    def generer(self):
        buffer = BytesIO()
        self.canvas = Canvas(buffer, pagesize=(self.largeur_page, self.hauteur_page))
        self.canvas.setTitle(f"Facture {self.facture.numero}")
        self.canvas.setAuthor(_texte(self.facture.nom_commerce))

        # Premier tracé à blanc pour connaître la hauteur du haut de feuille.
        document = self.canvas
        self.canvas = Canvas(BytesIO(), pagesize=(self.largeur_page, self.hauteur_page))
        haut = self._entete(1, 99)
        self.canvas = document

        place = haut - self.ENTETE - self.marge
        pages = self._repartir(self._rangees(), place - self.BAS_SUITE, place - self.BAS)
        for index, rangees in enumerate(pages, start=1):
            derniere = index == len(pages)
            self.canvas.setLineWidth(self.LIGNE)
            haut = self._entete(index, len(pages))
            self._articles(rangees, haut, self.marge + (self.BAS if derniere else self.BAS_SUITE))
            if derniere:
                self._bas()
            else:
                self.canvas.setFont("Helvetica-Oblique", 8.2)
                self.canvas.drawRightString(
                    self.marge + self.largeur, self.marge + mm, "Suite page suivante"
                )
            self.canvas.showPage()
        self.canvas.save()
        return buffer.getvalue()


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
    if paper == "A5":
        return _FactureA5(facture, settings, margin).generer()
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
    base_font = 13 if paper == "A4" else 9
    small_font = 8.2 if paper == "A4" else 7.2
    label_font = 7.5 if paper == "A4" else 6.8
    number_font = 13 if paper == "A4" else 9.5
    row_pad = 4 if paper == "A4" else 2.2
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

    activity = _balisable(getattr(settings, "company_activity", "") if settings else "")
    rc = _balisable(getattr(settings, "company_rc", "") if settings else "")
    ninea = _balisable(getattr(settings, "company_ninea", "") if settings else "")
    email = _balisable(getattr(settings, "company_email", "") if settings else "")

    seller_lines = [f"<b>{_balisable(facture.nom_commerce)}</b>"]
    if activity:
        seller_lines.append(f"<i>{activity}</i>")
    if facture.fournisseur_adresse:
        seller_lines.append(_balisable(facture.fournisseur_adresse))
    if rc:
        seller_lines.append(f"RC : {rc}")
    if ninea:
        seller_lines.append(f"NINEA : {ninea}")
    if facture.fournisseur_telephone:
        seller_lines.append(f"Tél. : {_balisable(facture.fournisseur_telephone)}")
    if email:
        seller_lines.append(email)
    seller_paragraph = Paragraph("<br/>".join(seller_lines), style_seller)

    client_rows = [
        [Paragraph("Date", style_client_label), Paragraph(date_emission.strftime("%d/%m/%Y"), style_client_value)],
        [Paragraph("Heure", style_client_label), Paragraph(date_emission.strftime("%H:%M"), style_client_value)],
        [Paragraph("Nom", style_client_label), Paragraph(_balisable(facture.client_nom) or "-", style_client_value)],
        [Paragraph("N° compte", style_client_label), Paragraph(_numero_compte(facture), style_client_value)],
        [Paragraph("Téléphone", style_client_label), Paragraph(_balisable(facture.client_telephone) or "-", style_client_value)],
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
        [[Paragraph(f"FACTURE N° {_balisable(document_number)}", style_invoice_number)]],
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
        nom = _balisable(ligne.get("nom_produit") or ligne.get("description") or "Article")
        desc = _balisable(ligne.get("description"))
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
            content_width * part for part in (0.18, 0.27, 0.27, 0.28)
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
        elements.append(Paragraph(f"Paiement : {_balisable(modes)}", style_seller))

    elements.append(Spacer(1, 14))
    visa_height = 23 * mm if paper == "A4" else 14 * mm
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
