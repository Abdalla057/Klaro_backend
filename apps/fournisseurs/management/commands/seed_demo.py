import secrets
from datetime import timedelta
from decimal import Decimal
from io import StringIO

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.abonnements.models import PlanAbonnement
from apps.abonnements.services import souscrire
from apps.agents.models import Agent
from apps.agents.services import creer_agent
from apps.clients.models import Client
from apps.clients.services import creer_client
from apps.commerce.models import (
    CategorieProduit,
    Facture,
    MouvementStock,
    PaiementVente,
    Produit,
    ProduitUnite,
    Vente,
)
from apps.commerce.services import creer_facturation_rapide, entree_stock
from apps.encaissements.models import Encaissement
from apps.encaissements.services import (
    annuler_encaissement,
    confirmer_encaissement,
    creer_encaissement,
)
from apps.finances.models import DemandeDecaissement, TransactionFinanciere
from apps.finances.services import (
    confirmer_demande_decaissement,
    creer_demande_decaissement,
)
from apps.fournisseurs.models import Fournisseur

# Numéros volontairement factices.
TELEPHONE = "700000001"
ANCIENNETE_HEURES = 17 * 24 + 6

AGENTS = [
    ("700000101", "Cheikh", "Mbaye", "Médina"),
    ("700000102", "Mariama", "Bâ", "Parcelles Assainies"),
    ("700000103", "Ousmane", "Faye", "Pikine"),
]

# téléphone, prénom, nom, adresse, crédit initial, compte activé
CLIENTS = [
    ("700000201", "Awa", "Diop", "Médina, Dakar", 450000, True),
    ("700000202", "Moussa", "Ndiaye", "Grand Yoff, Dakar", 620000, True),
    ("700000203", "Fatou", "Sow", "Pikine, Dakar", 380000, True),
    ("700000204", "Ibrahima", "Fall", "Rufisque", 540000, True),
    ("700000205", "Aminata", "Sarr", "Ouakam, Dakar", 295000, True),
    ("700000206", "Mamadou", "Gueye", "Thiaroye, Dakar", 405000, True),
    ("700000207", "Khady", "Cissé", "Yoff, Dakar", 330000, True),
    ("700000208", "Abdoulaye", "Seck", "Guédiawaye", 480000, True),
    ("700000209", "Ndeye", "Thiam", "Mermoz, Dakar", 260000, True),
    ("700000210", "Pape", "Diouf", "Parcelles Assainies, Dakar", 415000, True),
    ("700000211", "Sokhna", "Mbengue", "Keur Massar", 180000, False),
    ("700000212", "Alioune", "Kane", "Liberté 6, Dakar", 220000, False),
]

# il y a N heures, position du client, montant, issue
ENCAISSEMENTS = [
    (383, 0, 45000, "CONFIRME"),
    (371, 3, 60000, "CONFIRME"),
    (356, 5, 85000, "CONFIRME"),
    (332, 1, 70000, "CONFIRME"),
    (317, 7, 40000, "CONFIRME"),
    (293, 2, 35000, "CONFIRME"),
    (279, 9, 50000, "ANNULE"),
    (267, 4, 25000, "CONFIRME"),
    (241, 6, 30000, "CONFIRME"),
    (227, 5, 90000, "CONFIRME"),
    (213, 8, 20000, "CONFIRME"),
    (188, 0, 55000, "CONFIRME"),
    (173, 1, 100000, "CONFIRME"),
    (161, 3, 75000, "CONFIRME"),
    (136, 9, 45000, "CONFIRME"),
    (123, 7, 65000, "CONFIRME"),
    (108, 2, 40000, "CONFIRME"),
    (95, 6, 25000, "CONFIRME"),
    (82, 5, 110000, "CONFIRME"),
    (68, 4, 30000, "CONFIRME"),
    (55, 8, 35000, "CONFIRME"),
    (42, 1, 80000, "CONFIRME"),
    (53, 3, 75000, "CONFIRME"),
    (48, 2, 30000, "ANNULE"),
    (26, 9, 40000, "CONFIRME"),
    (22, 0, 45000, "CONFIRME"),
    (5, 7, 60000, "CONFIRME"),
    (2, 1, 120000, "EN_ATTENTE"),
]

# position du client, montant, déjà confirmée par un agent
DECAISSEMENTS = [(5, 50000, True), (3, 25000, False)]

# catégorie, nom, prix d'achat, prix de vente, stock, seuil d'alerte
PRODUITS = [
    ("Épicerie", "Riz parfumé 25 kg", 11500, 13500, 80, 15),
    ("Épicerie", "Huile végétale 5 L", 5200, 6000, 60, 12),
    ("Épicerie", "Sucre 1 kg", 550, 650, 200, 40),
    ("Boissons", "Eau minérale 1,5 L", 250, 400, 240, 48),
    ("Boissons", "Jus de bissap 1 L", 700, 1000, 90, 20),
    ("Entretien", "Savon de ménage", 300, 450, 10, 25),
]

# il y a N heures, client, [(produit, quantité)], part payée
VENTES = [
    (189, 0, [(0, 4), (1, 3)], Decimal("1")),
    (109, 3, [(0, 6), (2, 20)], Decimal("0.5")),
    (41, 5, [(3, 48), (4, 12)], Decimal("1")),
    (24, 1, [(0, 3), (5, 10)], Decimal("0")),
]


class Command(BaseCommand):
    help = (
        "Crée le compte de démonstration « Alhassane » avec agents, clients, "
        "encaissements, décaissements, produits et factures fictifs. "
        "Refuse de s'exécuter en production."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--password",
            help="Mot de passe des comptes de démonstration (généré si absent).",
        )

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError(
                "seed_demo est réservé au développement local (DEBUG=True)."
            )
        if get_user_model().objects.filter(telephone=TELEPHONE).exists():
            self.stdout.write(
                self.style.WARNING(
                    f"Le compte de démonstration {TELEPHONE} existe déjà : "
                    "rien n'a été modifié."
                )
            )
            return

        password = options["password"] or secrets.token_urlsafe(9)
        with transaction.atomic():
            self._creer(password)

        self.stdout.write(self.style.SUCCESS("Compte de démonstration créé."))
        self.stdout.write(f"Téléphone    : {TELEPHONE}")
        self.stdout.write(f"Mot de passe : {password}")

    def _creer(self, password):
        self.maintenant = timezone.now()
        utilisateur = get_user_model().objects.create_user(
            telephone=TELEPHONE,
            password=password,
            role="fournisseur",
            first_name="Alhassane",
        )
        fournisseur = Fournisseur.objects.create(
            utilisateur=utilisateur,
            nom_entreprise="Alhassane Distribution",
            adresse="Marché Sandaga, Dakar",
            telephone=TELEPHONE,
            pays="SN",
        )
        debut = self.maintenant - timedelta(hours=ANCIENNETE_HEURES)
        # Formule Premium : l'essai gratuit n'autorise qu'un seul agent.
        call_command("seed_plans", stdout=StringIO())
        souscrire(
            fournisseur,
            PlanAbonnement.objects.get(code="premium"),
            date_debut=debut,
            notes="Compte de démonstration.",
            paiement_confirme=True,
        )
        Fournisseur.objects.filter(pk=fournisseur.pk).update(date_creation=debut)

        agents = self._creer_agents(fournisseur, utilisateur.password)
        clients = self._creer_clients(fournisseur, utilisateur.password)
        self._creer_encaissements(clients, agents)
        self._creer_decaissements(clients, agents)
        self._creer_commerce(fournisseur, clients)

    def _antidater(self, modele, pk, heures, *champs):
        """Les dates de création sont automatiques : on les recule ensuite."""
        date = self.maintenant - timedelta(hours=heures)
        modele.objects.filter(pk=pk).update(**{champ: date for champ in champs})

    def _activer(self, profil, mot_de_passe):
        """Active le compte en réutilisant le mot de passe déjà haché.

        Un hachage par compte prendrait plusieurs dizaines de secondes.
        """
        profil.utilisateur.password = mot_de_passe
        profil.utilisateur.is_active = True
        profil.utilisateur.save(update_fields=["password", "is_active"])
        profil._invalider_code()
        profil.compte_active = True
        profil.save()

    def _creer_agents(self, fournisseur, mot_de_passe):
        agents = []
        for telephone, prenom, nom, zone in AGENTS:
            agent = creer_agent(fournisseur, telephone, nom=nom, prenom=prenom, zone=zone)
            self._activer(agent, mot_de_passe)
            self._antidater(Agent, agent.pk, 410, "date_creation", "date_activation")
            agents.append(Agent.objects.get(pk=agent.pk))
        return agents

    def _creer_clients(self, fournisseur, mot_de_passe):
        clients = []
        for telephone, prenom, nom, adresse, credit, actif in CLIENTS:
            client = creer_client(
                fournisseur,
                telephone,
                nom=nom,
                prenom=prenom,
                adresse=adresse,
                solde_initial=credit,
                auteur=fournisseur.utilisateur,
            )
            if actif:
                self._activer(client, mot_de_passe)
                self._antidater(Client, client.pk, 400, "date_activation")
            self._antidater(Client, client.pk, 405, "date_creation")
            TransactionFinanciere.objects.filter(client=client).update(
                date_creation=self.maintenant - timedelta(hours=405),
                date_validation=self.maintenant - timedelta(hours=405),
            )
            clients.append(Client.objects.get(pk=client.pk))
        return clients

    def _creer_encaissements(self, clients, agents):
        for index, (heures, position, montant, issue) in enumerate(ENCAISSEMENTS):
            client = Client.objects.get(pk=clients[position].pk)
            encaissement = creer_encaissement(client=client, montant=Decimal(montant))
            if issue == Encaissement.Statut.CONFIRME:
                confirmer_encaissement(encaissement, agents[index % len(agents)])
                self._antidater(
                    Encaissement, encaissement.pk, heures - 0.5, "date_confirmation"
                )
                TransactionFinanciere.objects.filter(encaissement=encaissement).update(
                    date_creation=self.maintenant - timedelta(hours=heures - 0.5),
                    date_validation=self.maintenant - timedelta(hours=heures - 0.5),
                )
            elif issue == Encaissement.Statut.ANNULE:
                annuler_encaissement(encaissement, client.utilisateur)
            self._antidater(Encaissement, encaissement.pk, heures, "date_creation")

    def _creer_decaissements(self, clients, agents):
        for position, montant, confirmee in DECAISSEMENTS:
            demande = creer_demande_decaissement(
                Client.objects.get(pk=clients[position].pk), Decimal(montant)
            )
            if confirmee:
                confirmer_demande_decaissement(demande, agents[0])
            self._antidater(DemandeDecaissement, demande.pk, 20, "date_creation")

    def _creer_commerce(self, fournisseur, clients):
        auteur = fournisseur.utilisateur
        produits = []
        for categorie, nom, achat, vente, stock, seuil in PRODUITS:
            produit = Produit.objects.create(
                fournisseur=fournisseur,
                categorie=CategorieProduit.objects.get_or_create(
                    fournisseur=fournisseur, nom=categorie
                )[0],
                nom=nom,
                prix_achat=achat,
                prix_vente=vente,
                seuil_alerte=seuil,
            )
            unite = ProduitUnite.objects.create(
                produit=produit, nom="unité", facteur_conversion=1, est_base=True
            )
            mouvement = entree_stock(produit, stock, motif="Stock initial", auteur=auteur)
            self._antidater(MouvementStock, mouvement.pk, 400, "date_creation")
            produits.append((produit, unite))

        for heures, position, contenu, part_payee in VENTES:
            total = sum(PRODUITS[p][3] * quantite for p, quantite in contenu)
            vente = creer_facturation_rapide(
                fournisseur=fournisseur,
                client=Client.objects.get(pk=clients[position].pk),
                lignes=[
                    {
                        "produit": produits[p][0],
                        "unite": produits[p][1],
                        "quantite": quantite,
                    }
                    for p, quantite in contenu
                ],
                montant_paye=(total * part_payee).quantize(Decimal("0.01")),
                auteur=auteur,
            )
            self._antidater(Vente, vente.pk, heures, "date_creation")
            self._antidater(
                Facture, vente.facture.pk, heures, "date_creation", "date_emission"
            )
            for paiement in vente.paiements.all():
                self._antidater(PaiementVente, paiement.pk, heures, "date_creation")
