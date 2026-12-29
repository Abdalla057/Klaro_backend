from decimal import Decimal
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from apps.clients.models import Client
from apps.encaissements.models import Encaissement
from apps.finances.services import calculer_solde_client
from apps.fournisseurs.management.commands.seed_demo import TELEPHONE


# Le seeder hache une trentaine de codes et de mots de passe.
@override_settings(
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"]
)
class SeedDemoTests(TestCase):
    def _seed(self):
        sortie = StringIO()
        call_command("seed_demo", password="Demo-klaro-2026", stdout=sortie)
        return sortie.getvalue()

    def test_refuse_hors_developpement(self):
        with override_settings(DEBUG=False), self.assertRaises(CommandError):
            self._seed()
        self.assertFalse(get_user_model().objects.exists())

    @override_settings(DEBUG=True)
    def test_cree_un_compte_coherent_et_sans_doublon(self):
        self._seed()

        utilisateur = get_user_model().objects.get(telephone=TELEPHONE)
        self.assertEqual(utilisateur.first_name, "Alhassane")
        self.assertTrue(utilisateur.check_password("Demo-klaro-2026"))
        client_actif = Client.objects.filter(compte_active=True).first()
        self.assertTrue(client_actif.utilisateur.check_password("Demo-klaro-2026"))
        for client in Client.objects.all():
            self.assertEqual(client.solde_du, calculer_solde_client(client))
            self.assertGreater(client.solde_du, Decimal("0"))

        comptes = get_user_model().objects.count()
        encaissements = Encaissement.objects.count()
        self.assertIn("existe déjà", self._seed())
        self.assertEqual(get_user_model().objects.count(), comptes)
        self.assertEqual(Encaissement.objects.count(), encaissements)
